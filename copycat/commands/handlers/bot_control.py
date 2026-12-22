"""Handlers that control the bot itself: join/leave, stats, memory, character, model, stop."""

from __future__ import annotations

import logging
import time
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import TYPE_CHECKING

import discord

from copycat.brain.text import safe_name
from copycat.commands.handlers import (
    Arg,
    CommandHandler,
    HandlerCall,
    register_handler,
    say,
)
from copycat.commands.models import CommandContext, Outcome

if TYPE_CHECKING:
    from copycat.bot import CopyCat

log = logging.getLogger(__name__)

# Order of deferred actions: moving comes before leaving, and leaving is always last.
PRIORITY_JOIN, PRIORITY_LEAVE = 0, 1


def _bot(call: HandlerCall) -> CopyCat:
    return call.ctx.bot  # type: ignore[return-value]


def _typing(ctx: CommandContext) -> AbstractAsyncContextManager:
    return ctx.channel.typing() if ctx.channel else nullcontext()


@register_handler
class JoinHandler(CommandHandler):
    name = "bot_join"
    arguments = (Arg("channel", "voice_channel", "Voice channel to go to (default: the speaker's channel)", required=False),)

    async def run(self, call: HandlerCall) -> Outcome:
        from copycat.voice.manager import (
            VoiceBusyError,  # lazy: voice dependencies are not needed to load commands
        )

        bot, ctx = _bot(call), call.ctx
        if not bot.fully_ready.is_set() or bot.switching:
            return Outcome.failed(say(call, "loading"))
        channel = call.args.get("channel")
        if channel is None:
            voice = ctx.actor.voice
            if voice is None or voice.channel is None:
                return Outcome.failed(say(call, "not_in_voice"))
            channel = voice.channel
        me = ctx.guild.me
        if bot.settings.discord.require_admin and not me.guild_permissions.administrator:
            return Outcome.failed("I need the **Administrator** permission on this server before I join anything.")
        perms = channel.permissions_for(me)
        if not (perms.connect and perms.speak):
            return Outcome.failed("I need the **Connect** and **Speak** permissions on that channel.")
        async with _typing(ctx):
            try:
                await bot.voice_manager.join(channel)
            except VoiceBusyError as e:
                return Outcome.failed(say(call, "busy", server=e.guild_name))
            except Exception as e:
                log.exception("Join failed")
                return Outcome.failed(f"Could not join: `{type(e).__name__}: {e}`")
        return Outcome.ok(say(call, "joined", channel=channel.name))


@register_handler
class LeaveHandler(CommandHandler):
    name = "bot_leave"

    async def run(self, call: HandlerCall) -> Outcome:
        if await _bot(call).voice_manager.leave(call.ctx.guild.id):
            return Outcome.ok(say(call, "left"))
        return Outcome.failed("I'm not in a voice channel.")


@register_handler
class StopHandler(CommandHandler):
    """Cuts the current reply (and the actions still waiting) short. What was already done stays done."""

    name = "bot_stop"

    async def run(self, call: HandlerCall) -> Outcome:
        bot, guild_id, by = _bot(call), call.ctx.guild.id, safe_name(call.ctx.actor.display_name) or "unknown"
        session = bot.voice_manager.get(guild_id)
        speaking = session is not None and session.interrupt(by)
        waiting = bot.command_system.background.cancel(guild_id, by)   # delayed actions (after a WAIT) too
        if speaking or waiting:
            return Outcome.ok(say(call, "stopped"))
        return Outcome.failed(say(call, "nothing_to_stop"))


@register_handler
class ClearMemoryHandler(CommandHandler):
    """Wipes the memory of the active character on THIS server (other servers are not touched)."""

    name = "bot_clear_memory"

    async def run(self, call: HandlerCall) -> Outcome:
        bot = _bot(call)
        if bot.characters.active is None:
            return Outcome.failed("No character is loaded yet.")
        await bot.memory.clear(call.ctx.guild.id, bot.characters.active.id)   # this server only
        return Outcome.ok(say(call, "cleared"))


@register_handler
class CloneHandler(CommandHandler):
    """``!clone <name>`` switches the character, ``!clone list`` shows them. Affects every server."""

    name = "bot_clone"
    arguments = (Arg("name", "text", "Character name, or `list`", required=False),)

    async def run(self, call: HandlerCall) -> Outcome:
        bot, ctx = _bot(call), call.ctx
        chars = bot.characters
        query = (call.args.get("name") or "list").strip().strip('"“”\'').strip()
        if query.lower() in ("", "list"):
            return Outcome.ok(embed=self._list(bot))
        if not bot.fully_ready.is_set():
            return Outcome.failed(say(call, "loading"))
        char = chars.find(query)
        if char is None:
            unavailable = chars.failed.get(query.lower())
            hint = f" It failed to load: {unavailable.splitlines()[0].rstrip(':.')}." if unavailable else ""
            return Outcome.failed(f"No character called “{query}”.{hint} Try `{bot.settings.discord.command_prefix}clone list`.")
        if char.id == chars.active.id:
            return Outcome.ok(f"I'm already **{char.name}**.")
        async with _typing(ctx):
            await bot.switch_character(char)
        return Outcome.ok(say(call, "cloned", name=char.name))

    @staticmethod
    def _list(bot: CopyCat) -> discord.Embed:
        chars = bot.characters
        embed = discord.Embed(title="Characters", color=discord.Color.dark_magenta())
        for char in chars.characters.values():
            marker = " ◀ active" if char is chars.active else ""
            note = " *(speaker-only voice)*" if char.degraded_voice else ""
            embed.add_field(name=f"{char.name}{marker}", value=f"{char.spec.description}{note}", inline=False)
        for cid, reason in chars.failed.items():
            embed.add_field(name=f"{cid} — unavailable", value=reason.splitlines()[0][:200], inline=False)
        embed.set_footer(text=f"{bot.settings.discord.command_prefix}clone <name>")
        return embed


@register_handler
class ModelHandler(CommandHandler):
    """``!model <number or part of the name>`` selects the LLM, ``!model list`` shows them. Affects every server."""

    name = "bot_model"
    arguments = (Arg("name", "text", "Number or part of the model name, or `list`", required=False),)

    async def run(self, call: HandlerCall) -> Outcome:
        llm = _bot(call).llm
        query = call.args.get("name", "list").strip("\"' ").lower()
        if query in ("", "list"):
            return Outcome.ok("\n".join(f"{i}. `{m}`{' ◀ active' if m == llm.current_model else ''}"
                                        for i, m in enumerate(llm.models, 1)))
        if query.isdecimal():
            found = [m for i, m in enumerate(llm.models, 1) if i == int(query)]
        else:
            found = [m for m in llm.models if m.lower() == query] or [m for m in llm.models if query in m.lower()]
        if len(found) != 1:
            problem = "matches several models" if found else "matches no model"
            return Outcome.failed(f"“{query}” {problem}. Use a number from `list`.")
        model, previous = found[0], llm.current_model
        if model == previous:
            return Outcome.ok(f"`{model}` is already active.")
        async with _typing(call.ctx):
            problem = await llm.select(model)
        if problem is not None:
            return Outcome.failed(f"`{model}` does not work ({problem[:150]}). Staying with `{llm.current_model}`.")
        return Outcome.ok(f"Model changed: `{previous}` → `{model}`.")


@register_handler
class StatsHandler(CommandHandler):
    name = "bot_stats"

    async def run(self, call: HandlerCall) -> Outcome:
        from copycat.voice import dave

        bot = _bot(call)
        char = bot.characters.active  # None while the characters are still loading
        sessions = list(bot.voice_manager.sessions.values())
        limit = bot.settings.limits.max_voice_sessions
        name = char.name if char else "CopyCat"
        embed = discord.Embed(title=f"{name} · stats", color=discord.Color.dark_magenta())
        embed.add_field(name="Character", value=char.name if char else "loading...")
        embed.add_field(name="Voice sessions", value=f"{len(sessions)}/{'∞' if limit < 0 else limit}")
        embed.add_field(name="Servers", value=str(len(bot.guilds)))
        embed.add_field(name="Memory turns (this server)", value=str(len(bot.active_memory(call.ctx.guild.id))) if char else "-")
        embed.add_field(name="Uptime", value=f"{int(time.time() - bot.started_at) // 60} min")
        embed.add_field(name="TTS", value=bot.settings.tts.backend)
        embed.add_field(name="LLM", value=bot.llm.current_model, inline=False)
        for s in sessions:
            st = s.status()
            embed.add_field(name=f"Voice · {s.guild.name}", value=f"{st['channel']} · {st['state']} · {st['queries']} requests", inline=False)
        embed.set_footer(text=f"opus {'ok' if discord.opus.is_loaded() else 'MISSING'} · DAVE {dave.summary()}")
        return Outcome.ok(embed=embed)
