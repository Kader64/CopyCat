"""The part of the system prompt that tells the character what it can do right now, and to whom."""

from __future__ import annotations

from typing import TYPE_CHECKING

from copycat.brain.text import safe_name
from copycat.commands.handlers import Arg
from copycat.commands.models import CommandContext

if TYPE_CHECKING:
    from copycat.commands.registry import RegisteredCommand
    from copycat.commands.system import CommandSystem

_RULES = """\
ACTIONS
You are a person with a will of your own, and besides talking you can act on the server. To act, write an \
action tag inside your reply, at the exact point of your speech where the action should happen. Example: \
"Oh, you want him gone? [KICK John] There. Much quieter."
- A tag is never spoken. Nobody has to notice it, so you may also act on your own initiative.
- You decide. A request is not an order: depending on your character, your mood and how people treat you, \
you may agree, refuse, tease or bargain, and they may try to talk you round. Refusing needs no tag.
- If a request makes no sense right now (for example, being asked to join a channel you are already in), \
just react in character.
- Use only the tags listed below, with their arguments in the given order, separated by |. Copy names \
exactly as listed.
- Several tags in one reply are fine. They happen one after another while you speak. [JOIN] and [LEAVE] \
always happen after you have finished speaking.
- Never mention tags or "commands". Notes like [... — NOT DONE: ...] in your earlier replies were added by \
the system: that action did not happen. React to it naturally if it matters, and never write such notes yourself."""

_PLACEHOLDER = {"member": "member", "channel": "channel", "voice_channel": "voice_channel", "text": "text"}


def _usage(cmd: RegisteredCommand) -> str:
    def part(a: Arg) -> str:
        return _PLACEHOLDER[a.kind] + ("" if a.required else "?")

    return f"[{cmd.name.upper()}{' ' + ' | '.join(part(a) for a in cmd.handler.arguments) if cmd.handler.arguments else ''}]"


def _members(system: CommandSystem, ctx: CommandContext) -> list[str]:
    guild, limit = ctx.guild, system.cfg.prompt_max_members
    in_voice = list(getattr(ctx.voice_channel, "members", ()))
    seen: dict[int, str] = {}
    for member in [ctx.actor, *in_voice, *system.people.members_in(guild)]:
        if member.bot or member.id == guild.me.id or member.id in seen or len(seen) >= limit:
            continue
        line = f"- {safe_name(member.display_name)}"
        if aliases := system.people.aliases_for(member):
            line += f" (also called: {', '.join(safe_name(a) for a in aliases)})"
        if member.id == ctx.actor.id:
            line += " [speaking to you]"
        elif member in in_voice:
            line += " [in voice]"
        seen[member.id] = line
    return list(seen.values())


def _channels(system: CommandSystem, ctx: CommandContext) -> tuple[list[str], list[str]]:
    guild, limit = ctx.guild, system.cfg.prompt_max_channels
    message = system.actions.get("message")
    check = getattr(getattr(message, "handler", None), "params", None)
    only_speakers = getattr(check, "speaker_channel_check", True)
    text = []
    for ch in guild.text_channels:
        perms = ch.permissions_for(ctx.actor)
        if only_speakers and not (perms.view_channel and perms.send_messages):
            continue
        if not ch.permissions_for(guild.me).send_messages:
            continue
        text.append(f"#{safe_name(ch.name, 50)}")
    voice = [f"#{safe_name(c.name, 50)}" for c in [*guild.voice_channels, *guild.stage_channels]]
    here = getattr(ctx.voice_channel, "name", None)
    if here:
        text.append(f"#{safe_name(here, 50)} (the chat of the voice channel you are in)")
    return text[:limit], voice[:limit]


async def build_actions_block(system: CommandSystem, ctx: CommandContext) -> str | None:
    actions = system.actions.all()
    if not actions:
        return None
    allowed: list[str] = []
    refused: list[str] = []
    for cmd in actions:
        line = f"- {_usage(cmd)}: {cmd.spec.description}"
        for example in cmd.spec.examples:
            line += f'\n    e.g. {example}'
        (allowed if await system.action_executor.speaker_allowed(cmd, ctx) else refused).append(line)
    text_channels, voice_channels = _channels(system, ctx)
    speaker = safe_name(ctx.actor.display_name)
    parts = [_RULES, f'\nThe person speaking to you now is "{speaker}".']
    if allowed:
        parts.append("Tags you may use when they ask (or when you want):\n" + "\n".join(allowed))
    if refused:
        parts.append(f"{speaker} has no authority for these. If they ask, refuse in your own way and do not use the tag:\n"
                     + "\n".join(refused))
    parts.append("Members:\n" + "\n".join(_members(system, ctx)))
    if text_channels:
        parts.append("Text channels you can post in: " + ", ".join(text_channels))
    if voice_channels:
        parts.append("Voice channels: " + ", ".join(voice_channels))
    return "\n".join(parts)
