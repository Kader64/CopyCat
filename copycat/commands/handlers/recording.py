"""``!record``: saves a voice sample of a person together with its transcript."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING

import discord

from copycat.commands.handlers import Arg, CommandHandler, HandlerCall, register_handler
from copycat.commands.models import Outcome
from copycat.speech.audio import DISCORD_RATE
from copycat.voice.recorder import recording_path, write_wav

if TYPE_CHECKING:
    from copycat.bot import CopyCat
    from copycat.voice.recorder import Recording

log = logging.getLogger(__name__)

_NO_MENTIONS = discord.AllowedMentions.none()
_SECONDS = re.compile(r"(\d{1,5})\s*(?:s|sec|seconds)?", re.IGNORECASE)
_STOP = "stop"
_MIN_S = 0.3             # less than this is a click, not a sample
_CHAT_CHARS = 1500       # a Discord message holds 2000; the file always has the whole text


async def _say(channel: discord.abc.Messageable, text: str) -> None:
    """A progress message. If Discord refuses it, the recording must not suffer."""
    try:
        await channel.send(text, allowed_mentions=_NO_MENTIONS)
    except discord.HTTPException as e:
        log.warning("Progress message not sent | error=%r", e.text or str(e.status))


@register_handler
class RecordHandler(CommandHandler):
    """``!record <person> [seconds]`` records, ``!record stop`` ends every recording on this server and saves it.

    The seconds limit the length of the recording; pauses do not count. The recording is always announced in the
    chat: if that fails, nothing is recorded."""

    name = "record_voice"
    arguments = (Arg("target", "member", "Who to record, or `stop`", keywords=(_STOP,)),
                 Arg("seconds", "text", "Longest length of the recording", required=False))

    async def run(self, call: HandlerCall) -> Outcome:
        ctx, target = call.ctx, call.args["target"]
        bot: CopyCat = ctx.bot  # type: ignore[assignment]
        if ctx.channel is None:
            return Outcome.failed("Recording is a text command, not an action.")
        session = bot.voice_manager.get(ctx.guild.id)
        if target == _STOP:
            if session is None or not session.recorder.finish_all(f"stopped by {ctx.actor.display_name}"):
                return Outcome.failed("Nothing is being recorded.")
            return Outcome.ok("Stopping the recording.")
        if session is None:
            return Outcome.failed("I'm not in a voice channel.")
        if target.bot:
            return Outcome.failed("Bots cannot be recorded.")
        if target.voice is None or target.voice.channel != session.vc.channel:
            return Outcome.failed(f"**{target.display_name}** is not in my voice channel.")
        cfg = bot.settings.record
        match = _SECONDS.fullmatch(call.args.get("seconds", str(cfg.max_s)).strip())
        if match is None or int(match[1]) < 1:
            return Outcome.failed("The time must be a number of seconds, for example `20`. Put names with spaces in quotes.")
        seconds = min(int(match[1]), cfg.max_s)

        recording = session.recorder.add(target.id, seconds, cfg.warn_s)
        if recording is None:
            return Outcome.failed(f"**{target.display_name}** is already being recorded.")
        try:
            prefix = bot.settings.discord.command_prefix
            await ctx.channel.send(f"Recording **{target.display_name}**, up to {seconds} s of speech. "
                                   f"`{prefix}record stop` ends it earlier.", allowed_mentions=_NO_MENTIONS)
            return await self._record(bot, ctx.channel, target, recording)
        except discord.HTTPException as e:
            return Outcome.failed(f"Not recorded, I could not announce it here: {e.text or e.status}")
        finally:
            session.recorder.remove(target.id)

    @staticmethod
    async def _record(bot: CopyCat, channel: discord.abc.Messageable, target: discord.Member,
                      recording: Recording) -> Outcome:
        cfg = bot.settings.record
        name, started = target.display_name, datetime.now()
        path = recording_path(cfg.dir, name, started)
        log.info("Recording started | user=%r", name)
        recording.begin()

        async def warn() -> None:
            await recording.nearly_full.wait()
            await _say(channel, f"**{name}**, {cfg.warn_s:g} s left, finish your sentence.")

        warning = asyncio.create_task(warn(), name="record-warning")
        try:
            audio = await recording.wait(cfg.max_wait_s)
        finally:
            warning.cancel()
        length = audio.size / DISCORD_RATE
        log.info("Recording ended | user=%r audio_s=%.1f reason=%r", name, length, recording.end_reason)
        if length < _MIN_S:
            return Outcome.failed(f"Recording of **{name}** failed: I heard nothing ({recording.end_reason}).")
        await _say(channel, f"Recording of **{name}** finished ({length:.1f} s, {recording.end_reason}). Saving and transcribing...")
        try:
            await asyncio.to_thread(write_wav, path, audio)
        except OSError as e:
            log.error("Saving the recording failed | path=%s error=%r", path, str(e))
            return Outcome.failed(f"The recording of **{name}** could not be saved ({e.strerror}).")
        done = f"Recording of **{name}** saved as `{path.as_posix()}`."
        try:
            result = await bot.stt.transcribe_any(audio, DISCORD_RATE)
            text = (f"Person: {name} ({target.name}, {target.id})\nDate: {started:%Y-%m-%d %H:%M:%S}\n"
                    f"Length: {length:.1f} s\nLanguage: {result.language}\n\n{result.text}\n")
            await asyncio.to_thread(path.with_suffix(".txt").write_text, text, encoding="utf-8")
        except Exception:
            log.exception("Transcribing the recording failed | path=%s", path)
            return Outcome.failed(f"{done}\nThe transcript failed, details are in the logs.")
        if not result.text:
            return Outcome.ok(f"{done}\nNo words were recognised.")
        shown = result.text if len(result.text) <= _CHAT_CHARS else result.text[:_CHAT_CHARS] + "… (the rest is in the file)"
        return Outcome.ok(f"{done}\nTranscript ({result.language}):\n> {shown}")
