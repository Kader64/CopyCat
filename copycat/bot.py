"""Discord client: wiring of all components. Commands live in ``config/commands.yaml`` (see ``copycat.commands``),
characters in ``characters/`` (see ``copycat.characters``). One instance = one active character for every server."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time

import discord
from discord.ext import commands

from copycat.brain.llm import NIMClient
from copycat.brain.memory import MemoryStore
from copycat.brain.replier import Replier
from copycat.characters import CharacterManager
from copycat.characters.builder import CharacterBuilder
from copycat.characters.models import Character
from copycat.commands import CommandSystem
from copycat.config import Settings
from copycat.speech.stt import FasterWhisperSTT
from copycat.speech.tts import TTSClient
from copycat.speech.vad import SileroVAD
from copycat.voice import dave
from copycat.voice.manager import VoiceManager
from copycat.voice.pipeline import VoiceRequestPipeline

log = logging.getLogger(__name__)


class CopyCat(commands.Bot):
    def __init__(self, settings: Settings):
        intents = discord.Intents.default()
        intents.message_content = True  # privileged: enable in the Developer Portal
        intents.voice_states = True
        intents.members = True  # privileged: needed to find members by name for commands
        # Start as "Do Not Disturb / Loading..." so the bot never shows as available before it can talk.
        super().__init__(command_prefix=settings.discord.command_prefix, intents=intents,
                         help_command=None,
                         status=discord.Status.dnd, activity=discord.Game(name="Loading..."))
        self.settings = settings
        models = settings.paths.models_dir
        self.vad = SileroVAD(models / "silero" / "silero_vad.onnx")
        self.stt = FasterWhisperSTT(settings.stt, models / "whisper")
        self.tts = TTSClient(settings.tts)
        self.llm = NIMClient(settings.ai)
        self.memory = MemoryStore(settings.ai.conversation_turns, settings.paths.data_dir)
        self.characters = CharacterManager(settings.characters, settings.paths.data_dir)
        self.command_system = CommandSystem(settings.commands)
        self.replier = Replier(self.llm, self.tts)
        self.voice_pipeline = VoiceRequestPipeline(self.replier, self.command_system)
        self.voice_manager = VoiceManager(self)
        self.started_at = time.time()
        self.models_ready = asyncio.Event()  # VAD + STT loaded
        self.fully_ready = asyncio.Event()   # speech models loaded AND characters built
        self.switching = False               # a character switch is in progress
        self._switch_lock = asyncio.Lock()
        self._loading_task: asyncio.Task | None = None

    async def is_owner(self, user: discord.abc.User) -> bool:
        if user.id in self.settings.discord.owner_ids:
            return True
        try:
            return await super().is_owner(user)
        except Exception:
            return False

    async def setup_hook(self) -> None:
        dave.install()
        self._ensure_opus()
        await self.llm.start()
        await self.tts.start()
        await self.command_system.start(self)
        self._loading_task = asyncio.create_task(self._load_models(), name="load-models")

    def active_memory(self):
        """Memory of the active character (shared by all servers)."""
        return self.memory.get(self.characters.active.id)

    async def _set_presence(self) -> None:
        """Online + listening when everything is ready, DND while loading or cloning."""
        if self.switching:
            await self.change_presence(status=discord.Status.dnd, activity=discord.Game(name="cloning..."))
        elif self.fully_ready.is_set():
            await self.change_presence(
                status=discord.Status.online,
                activity=discord.Activity(type=discord.ActivityType.listening, name=self.characters.active.status_text),
            )
        else:
            await self.change_presence(status=discord.Status.dnd, activity=discord.Game(name="Loading..."))

    # ------------------------------------------------------------------ characters

    def _apply_character_settings(self, char: Character) -> None:
        """Everything that follows the character: speech recognition hints and language, wake words."""
        self.stt.language = char.language
        self.stt.set_hotwords([*char.hotwords, *self.command_system.people.all_aliases()])
        for session in self.voice_manager.sessions.values():
            session.apply_character(char)

    async def apply_identity(self, char: Character, *, force: bool = False) -> None:
        """Server nickname and "About me" on every server. Unlike the global username (and avatar),
        the server profile has no hourly limit, so it is changed on every switch."""
        for guild in self.guilds:
            await self._apply_identity_to(guild, char, force)

    async def _apply_identity_to(self, guild: discord.Guild, char: Character, force: bool = False) -> None:
        me = guild.me
        digest = hashlib.sha1(f"{char.name}|{char.spec.description}".encode()).hexdigest()[:12]
        if me is None or (not force and self.characters.identity_hash(guild.id) == digest and me.nick == char.name):
            return
        reason = f"CopyCat: now {char.name}"
        try:
            try:
                await me.edit(nick=char.name, bio=char.spec.description, reason=reason)
            except discord.Forbidden:
                raise
            except discord.HTTPException as e:
                log.warning("%s: the server profile text was not accepted (%s); changing only the nickname", guild.name, e.text or e.status)
                await me.edit(nick=char.name, reason=reason)
        except discord.HTTPException as e:
            log.warning("%s: could not change the nickname (needs Change Nickname / Administrator): %s", guild.name, e.text or e.status)
            return
        self.characters.remember_identity(guild.id, digest)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        if self.fully_ready.is_set():
            await self._apply_identity_to(guild, self.characters.active)

    async def switch_character(self, char: Character) -> None:
        """``!clone``: busy status, deaf and silent while switching, then the new character takes over everywhere."""
        async with self._switch_lock:
            if char.id == self.characters.active.id:
                return
            log.info("Switching character: %s -> %s", self.characters.active.name, char.name)
            self.switching = True
            await self._set_presence()
            sessions = list(self.voice_manager.sessions.values())
            for session in sessions:
                session.hold()
            try:
                self.characters.set_active(char)
                self._apply_character_settings(char)
                await self.apply_identity(char, force=True)
            finally:
                self.switching = False
                for session in sessions:
                    session.release()
                await self._set_presence()
            log.info("Now speaking as %s", char.name)

    async def _load_models(self) -> None:
        """Runs in the background. The bot stays DND "Loading..." until speech models AND TTS are ready."""
        try:
            log.info("Loading models (first start downloads Whisper, this can take several minutes)...")

            async def load_speech() -> None:
                await asyncio.gather(asyncio.to_thread(self.vad.load), asyncio.to_thread(self.stt.load))
                self.models_ready.set()
                log.info("Speech models ready")

            # Speech models and the TTS server (compile + warm-up) load in parallel.
            _, tts_ok = await asyncio.gather(load_speech(), self.tts.wait_ready())
            await self.wait_until_ready()
            if tts_ok:
                # The loading pipeline of every character (see characters/builder.py).
                builder = CharacterBuilder(self.settings.characters, self.settings.tts, self.tts, self.llm,
                                           self.settings.paths.data_dir)
                await self.characters.load(builder)
                if self.characters.active is None:
                    await self.change_presence(status=discord.Status.dnd, activity=discord.Game(name="No character"))
                    log.error("No character could be loaded; staying unavailable (see the log above)")
                    return
                self._apply_character_settings(self.characters.active)
                await self.apply_identity(self.characters.active)
                self.fully_ready.set()
                await self._set_presence()
                log.info("CopyCat is ready as %s", self.characters.active.name)
            else:
                await self.change_presence(
                    status=discord.Status.dnd, activity=discord.Game(name="TTS unavailable")
                )
                log.error("TTS server is not ready; staying unavailable (check the copycat-tts container)")
        except Exception:
            log.exception("Model loading failed")

    @staticmethod
    def _ensure_opus() -> None:
        if discord.opus.is_loaded():
            return
        for name in ("libopus.so.0", "libopus.so", "opus"):
            try:
                discord.opus.load_opus(name)
                return
            except OSError:
                continue
        log.error("libopus not found: voice receive will not work")

    async def on_ready(self) -> None:
        log.info("Logged in as %s in %d guild(s)", self.user, len(self.guilds))
        self.command_system.report_unresolved(self.guilds)
        if self.settings.discord.require_admin:
            for guild in self.guilds:
                if not guild.me.guild_permissions.administrator:
                    log.warning("No Administrator permission on %r: !join will be refused there "
                                "(grant it, or set discord.require_admin: false)", guild.name)
        if not self.fully_ready.is_set():
            await self._set_presence()

    async def on_voice_state_update(self, member, before, after) -> None:
        await self.voice_manager.on_voice_state_update(member, before, after)

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        error = getattr(error, "original", error)
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, commands.NoPrivateMessage):
            await ctx.reply("This command only works in a server.")
        elif isinstance(error, commands.UserInputError):
            await ctx.reply(f"Bad argument: {error}")
        else:
            log.error("Command %s failed", ctx.command, exc_info=error)
            await ctx.reply("Something went wrong. Details are in the logs.")

    async def close(self) -> None:
        log.info("Shutting down...")
        if self._loading_task:
            self._loading_task.cancel()
        await self.voice_manager.leave_all()
        await self.llm.close()
        await self.tts.close()
        self.stt.close()
        await super().close()
