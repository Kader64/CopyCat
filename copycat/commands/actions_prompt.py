"""The part of the system prompt that tells the character what it can do right now, and to whom.

All wording is in ``brain/prompt.py``; this module only collects the live data and fills it in.

This is gate 1 of the permission model: the character learns which actions the speaker normally has the
authority to ask for, and which not, and decides for itself (see ``executor.py`` for gate 2).
"""

from __future__ import annotations

from itertools import chain
from typing import TYPE_CHECKING

from copycat.brain import prompt
from copycat.brain.text import safe_name
from copycat.commands.models import CommandContext

if TYPE_CHECKING:
    import discord

    from copycat.commands.registry import RegisteredCommand
    from copycat.commands.system import CommandSystem

def _usage(cmd: RegisteredCommand) -> str:
    args = " | ".join(a.name + ("" if a.required else "?") for a in cmd.handler.arguments)
    return f"[{cmd.name.upper()}{' ' + args if args else ''}]"


def _voice_channel_of(member: discord.Member):
    return member.voice.channel if getattr(member, "voice", None) and member.voice.channel else None


def _members(system: CommandSystem, ctx: CommandContext) -> list[str]:
    """Everybody the character may refer to, each with where they are: that decides what voice actions can do."""
    guild, limit, here = ctx.guild, system.cfg.prompt_max_members, ctx.voice_channel
    in_here = list(getattr(here, "members", ()))
    elsewhere = list(chain.from_iterable(c.members for c in (*guild.voice_channels, *guild.stage_channels)))
    seen: dict[int, str] = {}
    for member in [ctx.actor, *in_here, *elsewhere, *system.people.members_in(guild), *guild.members]:
        if member.bot or member.id == guild.me.id or member.id in seen or len(seen) >= limit:
            continue
        line = prompt.MEMBER_LINE.format(name=safe_name(member.display_name))
        if aliases := system.people.aliases_for(member):
            line += prompt.MEMBER_ALIASES.format(aliases=", ".join(safe_name(a) for a in aliases))
        if member.id == ctx.actor.id:
            line += prompt.MEMBER_SPEAKING
        channel = _voice_channel_of(member)
        if channel is None:
            line += prompt.MEMBER_NOT_IN_VOICE
        elif here is not None and channel.id == here.id:
            line += prompt.MEMBER_HERE
        else:
            line += prompt.MEMBER_ELSEWHERE.format(channel=safe_name(channel.name, 50))
        seen[member.id] = line
    return list(seen.values())


def _channel_lists(system: CommandSystem, ctx: CommandContext) -> list[str]:
    """Channel names the tags can refer to, with what the speaker can reach (gate 1 information)."""
    guild, speaker, limit = ctx.guild, ctx.actor, system.cfg.prompt_max_channels
    names = {c.name for c in system.actions.all()}
    parts: list[str] = []
    if names & {"message", "read_history"}:
        text = []
        for ch in guild.text_channels:
            if not ch.permissions_for(guild.me).view_channel:
                continue
            note = "" if ch.permissions_for(speaker).view_channel else prompt.HIDDEN_FROM_SPEAKER
            text.append(f"#{safe_name(ch.name, 50)}{note}")
        if here := getattr(ctx.voice_channel, "name", None):
            text.append(prompt.VOICE_CHAT.format(channel=safe_name(here, 50)))
        parts.append(prompt.TEXT_CHANNELS.format(channels=", ".join(text[:limit])))
    if names & {"move", "join"}:
        voice = [f"#{safe_name(c.name, 50)}" for c in [*guild.voice_channels, *guild.stage_channels]]
        parts.append(prompt.VOICE_CHANNELS.format(channels=", ".join(voice[:limit])))
    if names & {"create_text", "create_voice"}:
        cats = [safe_name(c.name, 50) for c in guild.categories]
        if cats:
            parts.append(prompt.CATEGORIES.format(categories=", ".join(cats[:limit])))
    if names & {"rename_channel", "set_topic", "set_limit", "delete_channel", "clear_messages"}:
        owned = system.bot.owned_channels.ids(guild.id)  # type: ignore[union-attr]
        mine = [f"#{safe_name(c.name, 50)}" for c in guild.channels if c.id in owned]
        parts.append(prompt.OWN_CHANNELS.format(channels=", ".join(mine[:limit]) or prompt.NO_OWN_CHANNELS))
    return parts


def _limits(system: CommandSystem, ctx: CommandContext) -> str:
    cfg, names = system.cfg, {c.name for c in system.actions.all()}
    items = [prompt.LIMIT_TAGS.format(count=cfg.max_actions_per_reply)]
    if "wait" in names:
        items.append(prompt.LIMIT_WAIT.format(seconds=cfg.max_wait_s))
    if names & {"create_text", "create_voice", "create_category"}:
        mine = system.bot.owned_channels.count(ctx.guild.id)  # type: ignore[union-attr]
        items.append(prompt.LIMIT_CHANNELS.format(count=cfg.max_created_channels, now=mine))
    if "clear_messages" in names:
        items.append(prompt.LIMIT_CLEAR.format(count=cfg.max_clear_messages))
    if "read_history" in names:
        items.append(prompt.LIMIT_READ.format(count=cfg.history_max_messages, readings=cfg.history_reads_per_reply))
    return prompt.LIMITS.format(items="; ".join(items))


async def build_actions_block(system: CommandSystem, ctx: CommandContext) -> str | None:
    actions = system.actions.all()
    if not actions:
        return None
    allowed: list[str] = []
    refused: list[str] = []
    for cmd in actions:
        line = prompt.TAG_LINE.format(usage=_usage(cmd), description=cmd.spec.description)
        for example in cmd.spec.examples:
            line += prompt.TAG_EXAMPLE.format(example=example)
        (allowed if await system.action_executor.speaker_allowed(cmd, ctx) else refused).append(line)
    names = {c.name for c in actions}
    speaker = safe_name(ctx.actor.display_name)
    extra = "\n" + prompt.ACTION_WAIT if "wait" in names else ""
    if system.data_action_names:
        extra += "\n" + prompt.ACTION_READ
    parts = [prompt.ACTION_RULES.format(extra=extra)]
    here = ctx.voice_channel
    if here is not None:
        people = [safe_name(m.display_name) for m in getattr(here, "members", ()) if not m.bot]
        parts.append(prompt.LOCATION.format(channel=safe_name(here.name, 50), server=safe_name(ctx.guild.name, 50),
                                            people=", ".join(people) or prompt.NOBODY_ELSE))
    parts.append(prompt.SPEAKER.format(speaker=speaker))
    parts.append(_limits(system, ctx))
    if allowed:
        parts.append(prompt.ALLOWED_TAGS.format(tags="\n".join(allowed)))
    if refused:
        parts.append(prompt.REFUSED_TAGS.format(speaker=speaker, tags="\n".join(refused)))
    parts.append(prompt.MEMBERS.format(members="\n".join(_members(system, ctx))))
    parts.extend(_channel_lists(system, ctx))
    return "\n".join(parts)
