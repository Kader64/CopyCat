"""Records one person for ``!record``: speech parts are joined into one mono 48 kHz recording.

Audio is taken before anything is dropped for speech recognition, so a recording goes on while the bot talks.
Discord sends nothing while somebody is silent: a pause does not end the recording and does not use up its
length, it is only shortened to ``PAUSE_S``.
"""

from __future__ import annotations

import asyncio
import re
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

from copycat.speech.audio import DISCORD_RATE

PAUSE_S = 0.3          # longest pause kept between two speech parts
_GAP_S = 0.25          # no audio for this long is a pause and not network jitter
_SILENCE_PEAK = 16     # int16; Discord and noise suppression send (almost) zeros at the edges of speech


class Recording:
    """Filled on the voice-recv thread (``feed``), awaited on the event loop (``wait``)."""

    def __init__(self, max_s: float, warn_s: float = 0.0):
        self._limit = int(max_s * DISCORD_RATE)
        # A warning in a recording that is hardly longer than the warning itself would only disturb.
        self._warn_at = self._limit - int(warn_s * DISCORD_RATE) if 0 < warn_s <= max_s / 2 else None
        self.nearly_full = asyncio.Event()   # ``warn_s`` of speech are left
        self._loop = asyncio.get_running_loop()
        self._done = asyncio.Event()
        self._parts: list[np.ndarray] = []
        self._size = self._quiet = 0
        self._last = 0.0
        self._running = False
        self.end_reason = ""

    def begin(self) -> None:
        self._running = not self.end_reason

    def feed(self, mono: np.ndarray, now: float | None = None) -> None:
        if not self._running:
            return
        if int(np.abs(mono.astype(np.int32)).max()) < _SILENCE_PEAK:
            self._quiet += mono.size
            return
        now = time.monotonic() if now is None else now
        if self._parts:
            gap = now - self._last
            pause = PAUSE_S if gap > _GAP_S else min(self._quiet / DISCORD_RATE, PAUSE_S)
            self._append(np.zeros(int(pause * DISCORD_RATE), dtype=np.int16))
        self._append(mono)
        self._quiet, self._last = 0, now
        if self._warn_at is not None and self._size >= self._warn_at:
            self._warn_at = None
            self._loop.call_soon_threadsafe(self.nearly_full.set)
        if self._size >= self._limit:
            self.finish("time limit")

    def _append(self, samples: np.ndarray) -> None:
        samples = samples[: self._limit - self._size]
        if samples.size:
            self._parts.append(samples)
            self._size += samples.size

    def finish(self, reason: str) -> None:
        """From any thread. What has been recorded so far is kept."""
        self._running = False
        self.end_reason = self.end_reason or reason
        self._loop.call_soon_threadsafe(self._done.set)

    async def wait(self, timeout_s: float) -> np.ndarray:
        try:
            await asyncio.wait_for(self._done.wait(), timeout_s)
        except TimeoutError:
            self.finish("waited too long for more speech")
        return np.concatenate(self._parts) if self._parts else np.zeros(0, dtype=np.int16)


class VoiceRecorder:
    """The running recordings of one voice session, at most one per person."""

    def __init__(self) -> None:
        self._active: dict[int, Recording] = {}

    def add(self, user_id: int, max_s: float, warn_s: float = 0.0) -> Recording | None:
        """Reserves a recording (it starts with ``begin``); None if this person is already being recorded."""
        if user_id in self._active:
            return None
        recording = self._active[user_id] = Recording(max_s, warn_s)
        return recording

    def remove(self, user_id: int) -> None:
        self._active.pop(user_id, None)

    def get(self, user_id: int) -> Recording | None:
        return self._active.get(user_id)

    def finish_all(self, reason: str) -> int:
        recordings = list(self._active.values())
        for recording in recordings:
            recording.finish(reason)
        return len(recordings)


def recording_path(root: Path, name: str, started: datetime) -> Path:
    """``<root>/<name>/<name>_<date>_<time>.wav``, without characters that a file name cannot have."""
    safe = re.sub(r"[^\w\-. ]+", "_", name).strip("._ ") or "unknown"
    return Path(root) / safe / f"{safe}_{started:%Y-%m-%d_%H-%M-%S}.wav"


def write_wav(path: Path, mono: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(DISCORD_RATE)
        w.writeframes(mono.astype("<i2").tobytes())
