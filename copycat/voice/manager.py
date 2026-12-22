"""Voice connections: join/leave, one ``GuildVoiceSession`` per guild, auto-leave when the channel is empty."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import discord
from discord.ext import voice_recv

from copycat.voice.session import GuildVoiceSession

if TYPE_CHECKING:
    from copycat.bot import CopyCat

log = logging.getLogger(__name__)


class VoiceBusyError(RuntimeError):
    """``limits.max_voice_sessions`` is reached: the bot is already talking somewhere else."""

    def __init__(self, guild_name: str):
        super().__init__(f"voice session already active on {guild_name}")
        self.guild_name = guild_name


class VoiceManager:
    def __init__(self, bot: CopyCat):
        self.bot = bot
        self.sessions: dict[int, GuildVoiceSession] = {}
        self._empty_timers: dict[int, asyncio.Task] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._join_lock = asyncio.Lock()   # capacity check and connect must not interleave between servers

    def get(self, guild_id: int) -> GuildVoiceSession | None:
        return self.sessions.get(guild_id)

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    async def join(self, channel: discord.VoiceChannel | discord.StageChannel) -> GuildVoiceSession:
        guild = channel.guild
        async with self._join_lock, self._lock(guild.id):
            self._check_capacity(guild)
            existing = self.sessions.get(guild.id)
            if existing and existing.vc.channel == channel and existing.vc.is_connected():
                return existing
            if existing:
                await self._teardown(guild.id)
            if guild.voice_client is not None:
                await guild.voice_client.disconnect(force=True)

            vc = await channel.connect(cls=voice_recv.VoiceRecvClient, timeout=30.0, reconnect=True)
            session = GuildVoiceSession(self.bot, vc)
            try:
                await session.start()
            except Exception:
                await vc.disconnect(force=True)
                raise
            self.sessions[guild.id] = session
            self._check_empty(guild.id)
            return session

    def _check_capacity(self, guild: discord.Guild) -> None:
        limit = self.bot.settings.limits.max_voice_sessions
        if limit < 0 or guild.id in self.sessions:  # moving inside the same server is not a new session
            return
        if len(self.sessions) >= limit:
            other = next(iter(self.sessions.values())).guild
            raise VoiceBusyError(other.name)

    async def leave(self, guild_id: int) -> bool:
        async with self._lock(guild_id):
            return await self._teardown(guild_id)

    async def _teardown(self, guild_id: int) -> bool:
        timer = self._empty_timers.pop(guild_id, None)
        if timer:
            timer.cancel()
        session = self.sessions.pop(guild_id, None)
        if session is None:
            return False
        await session.stop()
        try:
            await session.vc.disconnect(force=True)
        except Exception:
            log.exception("Disconnect failed")
        return True

    async def leave_all(self) -> None:
        for guild_id in list(self.sessions):
            await self.leave(guild_id)

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
        guild = member.guild
        if self.bot.user and member.id == self.bot.user.id:
            if after.channel is None and guild.id in self.sessions:
                log.info("Bot disconnected from voice | guild=%r", guild.name)
                await self.leave(guild.id)
            elif after.channel is not None:   # somebody moved the bot: other people are around it now
                self._check_empty(guild.id)
            return
        if guild.id in self.sessions:
            self._check_empty(guild.id)

    def _check_empty(self, guild_id: int) -> None:
        minutes = self.bot.settings.discord.auto_leave_minutes
        session = self.sessions.get(guild_id)
        if not session or minutes <= 0:
            return
        humans = [m for m in getattr(session.vc.channel, "members", []) if not m.bot]
        if humans:
            if timer := self._empty_timers.pop(guild_id, None):
                timer.cancel()
        elif guild_id not in self._empty_timers:   # a running timer goes on, whatever happens in other channels
            self._empty_timers[guild_id] = asyncio.create_task(self._auto_leave(guild_id, minutes * 60))

    async def _auto_leave(self, guild_id: int, delay: float) -> None:
        await asyncio.sleep(delay)
        log.info("Leaving empty voice channel | guild_id=%s empty_min=%.0f", guild_id, delay / 60)
        self._empty_timers.pop(guild_id, None)
        await self.leave(guild_id)
