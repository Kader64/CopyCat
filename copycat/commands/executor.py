"""Runs a command or action on behalf of a speaker: resolve targets, check rules and permissions, execute.

One code path for text commands and for actions the character triggers while talking. ``prepare``
does everything that can say "no"; ``run`` does the work (so a deferred action can be checked now
and executed later).

The speaker's permissions are the business of two gates:
  gate 1 (always)  the character is *told* what the speaker may ask for (``speaker_allowed``) and decides
                   by itself whether to act anyway.
  gate 2 (optional) ``enforce_speaker`` re-checks the permissions at execution time. Off: the character's
                   decision is final, because an action is its own will, not the speaker's command.
Text commands are issued by people, so they are always checked. Rules about *targets* (protected users,
channels the bot did not create, ...) apply regardless of the gates.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from copycat.commands.handlers import HandlerCall
from copycat.commands.models import CommandContext, Outcome
from copycat.commands.registry import CommandRegistry, RegisteredCommand
from copycat.commands.resolver import MemberResolver
from copycat.commands.spec import permission_label

if TYPE_CHECKING:
    import discord

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Prepared:
    cmd: RegisteredCommand
    ctx: CommandContext
    args: dict[str, Any]


class CommandExecutor:
    def __init__(self, registry: CommandRegistry, resolver: MemberResolver, protected_ids: Collection[int] = (),
                 *, enforce_speaker: bool = True):
        self.registry, self.resolver = registry, resolver
        self.protected_ids = frozenset(protected_ids)
        self.enforce_speaker = enforce_speaker   # gate 2 for actions (text commands are always enforced)

    async def execute(self, name: str, ctx: CommandContext, raw: Mapping[str, Any]) -> Outcome:
        prepared = await self.prepare(name, ctx, raw)
        return prepared if isinstance(prepared, Outcome) else await self.run(prepared)

    async def prepare(self, name: str, ctx: CommandContext, raw: Mapping[str, Any]) -> Prepared | Outcome:
        cmd = self.registry.get(name)
        if cmd is None:
            return Outcome.failed(f"`{name}` is not available.")
        enforce = ctx.source == "text" or self.enforce_speaker
        if enforce and not await self._owner_ok(cmd, ctx):
            return Outcome.denied("Only the bot owner can use that.")
        args = self._resolve_args(cmd, ctx, raw)
        if isinstance(args, Outcome):
            return args
        if (refusal := self._check_protected(cmd, ctx, args)) is not None:
            return refusal
        if (refusal := self._check_permissions(cmd, ctx, args, enforce)) is not None:
            return refusal
        if enforce and (problem := cmd.handler.speaker_access_problem(ctx, args)):
            return Outcome.denied(problem)
        return Prepared(cmd, ctx, args)

    async def run(self, prepared: Prepared) -> Outcome:
        try:
            return await prepared.cmd.handler.run(HandlerCall(prepared.ctx, prepared.args))
        except Exception:
            log.exception("Handler crashed | command=%s", prepared.cmd.name)
            return Outcome.failed("Something went wrong. Details are in the logs.")

    async def speaker_allowed(self, cmd: RegisteredCommand, ctx: CommandContext) -> bool:
        """May the speaker ask for this at all? (Used to tell the character what it can promise.)"""
        if not await self._owner_ok(cmd, ctx):
            return False
        if not cmd.spec.permissions:
            return True
        channel = ctx.voice_channel if cmd.handler.permission_scope == "voice_channel" else None
        have = channel.permissions_for(ctx.actor) if channel else ctx.actor.guild_permissions
        return all(getattr(have, p) for p in cmd.spec.permissions)

    # ------------------------------------------------------------------ steps

    @staticmethod
    async def _owner_ok(cmd: RegisteredCommand, ctx: CommandContext) -> bool:
        return not cmd.spec.owner_only or await ctx.bot.is_owner(ctx.actor)

    def _resolve_args(self, cmd: RegisteredCommand, ctx: CommandContext, raw: Mapping[str, Any]) -> dict[str, Any] | Outcome:
        args: dict[str, Any] = {}
        for arg in cmd.handler.arguments:
            value = str(raw.get(arg.name) or "").strip()
            if not value:
                if arg.required:
                    return Outcome.failed(f"Missing argument: {arg.name}.")
                continue
            if value.lower() in arg.keywords:
                args[arg.name] = value.lower()
            elif arg.kind == "text":
                args[arg.name] = value
            elif arg.kind == "member":
                found = self.resolver.resolve(value, ctx, arg.scope)
                if found.member is not None:
                    args[arg.name] = found.member
                elif found.ambiguous:
                    names = ", ".join(f"**{m.display_name}**" for m in found.ambiguous[:4])
                    return Outcome.not_found(f"“{value}” is ambiguous: {names}. Be more specific.")
                else:
                    where = "in a voice channel" if arg.scope == "voice" else "on this server"
                    return Outcome.not_found(f"No member matching “{value}” {where}.")
            else:  # channel / voice_channel / category / owned_channel
                owned = ctx.bot.owned_channels.ids(ctx.guild.id) if arg.kind == "owned_channel" else frozenset()  # type: ignore[attr-defined]
                found = self.resolver.resolve_channel(value, ctx.guild, arg.kind, owned)
                if found.channel is not None:
                    args[arg.name] = found.channel
                elif found.ambiguous:
                    names = ", ".join(f"**{c.name}**" for c in found.ambiguous[:4])
                    return Outcome.not_found(f"“{value}” is ambiguous: {names}. Be more specific.")
                elif arg.kind == "owned_channel":
                    return Outcome.not_found(f"I have not created a channel like “{value}”, so I may not touch it.")
                else:
                    return Outcome.not_found(f"No channel matching “{value}”.")
        return args

    def _check_protected(self, cmd: RegisteredCommand, ctx: CommandContext, args: dict[str, Any]) -> Outcome | None:
        for member in self._targets(cmd, args):
            if member.id == ctx.guild.me.id:
                return Outcome.denied("I will not do that to myself.")
            if member.id in self.protected_ids:
                return Outcome.denied(f"**{member.display_name}** is protected.")
        return None

    def _check_permissions(self, cmd: RegisteredCommand, ctx: CommandContext, args: dict[str, Any], enforce: bool) -> Outcome | None:
        needed = cmd.spec.permissions
        if not needed:
            return None
        channel = self._permission_channel(cmd, ctx, args)
        subjects = [(ctx.actor, Outcome.denied)] if enforce else []
        if not ctx.guild.me.guild_permissions.administrator:  # Administrator already covers everything
            subjects.append((ctx.guild.me, Outcome.failed))
        for who, refuse in subjects:
            have = channel.permissions_for(who) if channel else who.guild_permissions
            missing = [permission_label(p) for p in needed if not getattr(have, p)]
            if missing:
                subject = "You need" if who is ctx.actor else "I need"
                return refuse(f"{subject} the {', '.join(f'**{m}**' for m in missing)} permission"
                              f"{'s' if len(missing) > 1 else ''} for that.")
        return None

    @staticmethod
    def _targets(cmd: RegisteredCommand, args: dict[str, Any]) -> list[discord.Member]:
        return [args[a.name] for a in cmd.handler.arguments if a.kind == "member" and a.name in args and args[a.name] not in a.keywords]

    @staticmethod
    def _permission_channel(cmd: RegisteredCommand, ctx: CommandContext, args: dict[str, Any]):
        """Channel overwrites can change permissions, so check where the action happens."""
        if cmd.handler.permission_scope != "voice_channel":
            return None
        for member in CommandExecutor._targets(cmd, args):
            if member.voice and member.voice.channel:
                return member.voice.channel
        return ctx.voice_channel
