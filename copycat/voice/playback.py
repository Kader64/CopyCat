"""Audio output to a Discord voice client.

A single ``MixerSource`` is read by discord.py's player thread every 20 ms. It mixes the spoken reply
with short effects such as the activation sound, so an effect never interrupts speech. The source ends
by itself when nothing is left to play.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable

import discord
import numpy as np

from copycat.config import AudioConfig
from copycat.speech.audio import FRAME_BYTES

log = logging.getLogger(__name__)
_SILENCE = bytes(FRAME_BYTES)


class MixerSource(discord.AudioSource):
    """Mixes speech and effects. Speech goes through a jitter buffer: playback of a reply starts only once\n    ``prebuffer_ms`` of audio is queued, and after an underrun (TTS slower than real time) it pauses cleanly\n    until ``rebuffer_ms`` is queued again instead of stuttering frame by frame."""

    def __init__(self, prebuffer_ms: int = 600, rebuffer_ms: int = 400):
        self._prebuffer = int(prebuffer_ms / 20) * FRAME_BYTES
        self._rebuffer = int(rebuffer_ms / 20) * FRAME_BYTES
        self._buffering = True
        self._threshold = self._prebuffer
        self._lock = threading.Lock()
        self._speech = bytearray()
        self._effects = bytearray()
        self._speech_open = False
        self._speech_finished = False
        self._on_done: Callable[[], None] | None = None
        self._written = 0    # speech bytes queued since the reply began
        self._consumed = 0   # speech bytes already played
        self._cues: list[tuple[int, Callable[[], None]]] = []  # (position in the speech, callback)
        self.silent_ms = 0   # pauses inside the current reply because no audio was ready
        self.pauses = 0
        self.ended = False

    @property
    def speech_open(self) -> bool:
        return self._speech_open

    def _close_speech(self) -> Callable[[], None] | None:
        self._speech_open = False
        cb, self._on_done = self._on_done, None
        return cb

    def begin_speech(self, on_done: Callable[[], None]) -> bool:
        with self._lock:
            if self.ended:
                return False
            old = self._close_speech() if self._speech_open else None
            self._speech.clear()
            self._written = self._consumed = 0
            self.pauses = self.silent_ms = 0
            self._cues.clear()
            self._buffering, self._threshold = True, self._prebuffer
            self._speech_open, self._speech_finished, self._on_done = True, False, on_done
        if old:
            old()
        return True

    def write_speech(self, pcm: bytes) -> None:
        with self._lock:
            if self._speech_open:
                self._speech += pcm
                self._written += len(pcm)

    def finish_speech(self) -> None:
        with self._lock:
            self._speech_finished = True

    def add_cue(self, callback: Callable[[], None]) -> bool:
        """Call ``callback`` (on the player thread) when playback reaches the end of what is queued now."""
        with self._lock:
            if self.ended or not self._speech_open:
                return False
            self._cues.append((self._written, callback))
            return True

    def abort_speech(self) -> None:
        with self._lock:
            self._speech.clear()
            self._cues.clear()
            cb = self._close_speech() if self._speech_open else None
        if cb:
            cb()

    def add_effect(self, pcm: bytes) -> bool:
        with self._lock:
            if self.ended:
                return False
            self._effects += pcm
            return True

    def stop(self) -> None:
        with self._lock:
            self.ended = True
            self._speech.clear()
            self._cues.clear()
            self._effects.clear()
            cb = self._close_speech() if self._speech_open else None
        if cb:
            cb()

    def fail(self) -> None:
        """The player is gone (voice connection lost, playback error): end the reply now instead of waiting for
        audio that will never play. Actions still tied to the speech happen at once. No effect after a normal end."""
        with self._lock:
            if self.ended:
                return
            self.ended = True
            cues, self._cues = [cb for _, cb in self._cues], []
            self._speech.clear()
            self._effects.clear()
            speaking = self._speech_open
            done_cb = self._close_speech() if speaking else None
        if speaking:
            log.warning("Player is gone, the rest of the reply is not heard | pending_actions=%d", len(cues))
        self._run_callbacks(cues, done_cb)

    @staticmethod
    def _run_callbacks(cues: list[Callable[[], None]], done_cb: Callable[[], None] | None) -> None:
        for cue in cues:  # before done_cb: every action is queued before the reply counts as finished
            try:
                cue()
            except Exception:
                log.exception("Cue callback failed")
        if done_cb:
            done_cb()

    def read(self) -> bytes:
        done_cb = None
        due: list[Callable[[], None]] = []
        with self._lock:
            if self.ended:
                return b""
            speech = None
            if self._speech_open:
                if self._buffering and (len(self._speech) >= self._threshold or self._speech_finished):
                    self._buffering = False
                if self._buffering:
                    speech = _SILENCE
                    if self._consumed:
                        self.silent_ms += 20
                elif len(self._speech) >= FRAME_BYTES:
                    speech = bytes(self._speech[:FRAME_BYTES])
                    del self._speech[:FRAME_BYTES]
                    self._consumed += FRAME_BYTES
                elif self._speech_finished:
                    speech = bytes(self._speech).ljust(FRAME_BYTES, b"\x00") if self._speech else None
                    self._speech.clear()
                    self._consumed = self._written
                else:
                    # Underrun: wait until a safe amount of audio is buffered again.
                    self._buffering, self._threshold = True, self._rebuffer
                    speech = _SILENCE
                    self.pauses += 1
                    self.silent_ms += 20
                while self._cues and self._cues[0][0] <= self._consumed:
                    due.append(self._cues.pop(0)[1])
                if self._speech_finished and not self._speech:
                    done_cb = self._close_speech()
            effect = None
            if self._effects:
                effect = bytes(self._effects[:FRAME_BYTES]).ljust(FRAME_BYTES, b"\x00")
                del self._effects[:FRAME_BYTES]
            if speech is None and effect is None and not self._speech_open:
                self.ended = True
                frame = b""
            else:
                frame = self._mix(speech, effect)
        self._run_callbacks(due, done_cb)
        return frame

    @staticmethod
    def _mix(speech: bytes | None, effect: bytes | None) -> bytes:
        if effect is None:
            return speech if speech is not None else _SILENCE
        if speech is None:
            return effect
        out = np.frombuffer(speech, dtype=np.int16).astype(np.int32) + np.frombuffer(effect, dtype=np.int16)
        return np.clip(out, -32768, 32767).astype(np.int16).tobytes()

    def is_opus(self) -> bool:
        return False


class SpeechStream:
    """Handle for one spoken reply."""

    def __init__(self, source: MixerSource, done: asyncio.Event, loop: asyncio.AbstractEventLoop):
        self._source, self._done, self._loop = source, done, loop

    def enqueue(self, pcm: bytes) -> None:
        self._source.write_speech(pcm)

    def finish(self) -> None:
        self._source.finish_speech()

    def cue(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` on the event loop at the moment playback reaches this point of the reply
        (at once if the player is gone)."""
        loop = self._loop
        if not self._source.add_cue(lambda: loop.call_soon_threadsafe(callback)):
            callback()

    def pauses(self) -> tuple[int, int]:
        """How often the audio ran out during this reply, and for how many ms in total."""
        return self._source.pauses, self._source.silent_ms

    async def wait_done(self) -> None:
        await self._done.wait()


class AudioPlayback:
    def __init__(self, voice_client, cfg: AudioConfig):
        self.vc = voice_client
        self._source: MixerSource | None = None
        self._prebuffer_ms = cfg.speech_prebuffer_ms
        self._rebuffer_ms = cfg.speech_rebuffer_ms

    @property
    def speaking(self) -> bool:
        return bool(self._source and not self._source.ended and self._source.speech_open)

    def _new_source(self) -> MixerSource:
        return MixerSource(self._prebuffer_ms, self._rebuffer_ms)

    def _start(self, source: MixerSource) -> None:
        if not self.vc.is_connected():
            source.fail()
            return
        if self.vc.is_playing():
            self._stop_player()
        self._source = source

        def after(error: Exception | None) -> None:   # called on the player thread, whatever the reason of the end
            if error:
                log.error("Playback failed | error=%r", str(error))
            source.fail()

        self.vc.play(source, after=after)

    def _stop_player(self) -> None:
        try:
            # VoiceRecvClient.stop() would also stop listening; only stop playing.
            (getattr(self.vc, "stop_playing", None) or self.vc.stop)()
        except Exception:
            log.exception("Stopping playback failed")

    def open_speech(self) -> SpeechStream:
        loop = asyncio.get_running_loop()
        done = asyncio.Event()

        def on_done() -> None:
            loop.call_soon_threadsafe(done.set)

        source = self._source
        if source is None or not source.begin_speech(on_done):
            source = self._new_source()
            source.begin_speech(on_done)
            self._start(source)
        return SpeechStream(source, done, loop)

    def play_effect(self, pcm: bytes) -> None:
        source = self._source
        if source is None or not source.add_effect(pcm):
            source = self._new_source()
            source.add_effect(pcm)
            self._start(source)

    def stop_speech(self) -> None:
        if self._source:
            self._source.abort_speech()

    def stop(self) -> None:
        if self._source:
            self._source.stop()
        self._source = None
        if self.vc.is_connected() and self.vc.is_playing():
            self._stop_player()
