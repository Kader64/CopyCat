"""Turns a text request into speech and actions: LLM stream -> sentences + tags -> TTS -> playback.

LLM generation and synthesis overlap: audio starts after the first sentence. Action tags written by the
model in the middle of its answer are placed in the speech as cue points: the action is triggered
exactly when the words before the tag are played (or at once if nothing has been spoken yet).

One kind of action needs an answer: reading a channel. When the model writes such a tag it stops there,
the result is fetched, and the model is called once more to continue its reply with the result in hand
(its first part is already being spoken meanwhile). That costs one more LLM call per reading, so the
number of readings per reply is limited.

The Replier does not touch the memory; the caller decides what to remember (see ``ReplyState``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Collection
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from copycat.brain.llm import ChatMessage, NIMClient
from copycat.brain.prompt import FOLLOW_UP
from copycat.brain.reply_state import ActionSegment, ReplyState
from copycat.brain.tags import ActionTag, TagStreamParser
from copycat.brain.text import SentenceSplitter, ThinkFilter, clean_for_tts
from copycat.speech.audio import DISCORD_RATE, StreamResampler
from copycat.speech.tts import TTSClient, TTSError

log = logging.getLogger(__name__)

SENTENCE_GAP = bytes(int(0.08 * DISCORD_RATE) * 4)


class SpeechStream(Protocol):
    def enqueue(self, pcm: bytes) -> None: ...
    def finish(self) -> None: ...
    def cue(self, callback: Callable[[], None]) -> None: ...
    def pauses(self) -> tuple[int, int]: ...
    async def wait_done(self) -> None: ...


class ActionSink(Protocol):
    def submit(self, tag: ActionTag, segment: ActionSegment) -> None: ...
    async def fetch(self, tag: ActionTag, segment: ActionSegment) -> str: ...


@dataclass(slots=True)
class ReplyRequest:
    user_id: int
    username: str
    text: str
    started: float = field(default_factory=time.monotonic)  # when the user stopped speaking
    context: object | None = None  # CommandContext of the speaker, if actions are possible
    at: float = field(default_factory=time.time)
    break_s: float | None = None   # since the previous conversation, set by the voice pipeline

    def message(self) -> ChatMessage:
        return ChatMessage.from_user(self.user_id, self.username, self.text, at=self.at, break_s=self.break_s)


@dataclass(slots=True)
class ReplyResult:
    ok: bool
    text: str = ""
    error: str = ""


@dataclass(slots=True)
class _Read:      # a reading that was already executed; only its place in the memory is queued
    segment: ActionSegment


@dataclass(slots=True)
class _Dropped:   # an action over the limit: never executed, remembered as not done
    tag: ActionTag
    reason: str


class Replier:
    def __init__(self, llm: NIMClient, tts: TTSClient):
        self.llm, self.tts = llm, tts

    async def reply(
        self,
        req: ReplyRequest,
        system_prompt: str,
        voice: str,
        history: list[ChatMessage],
        open_stream: Callable[[], Awaitable[SpeechStream]],
        sink: ActionSink,
        state: ReplyState,
        allowed_actions: Collection[str] = (),
        max_actions: int = 5,
        data_actions: Collection[str] = (),
        max_reads: int = 2,
    ) -> ReplyResult:
        messages = [ChatMessage.system(system_prompt), *history, req.message()]
        queue: asyncio.Queue[str | ActionTag | _Read | _Dropped | None] = asyncio.Queue()
        marks: dict[str, float] = {}

        async def produce() -> None:
            seen = reads = 0
            try:
                while True:
                    think, splitter = ThinkFilter(), SentenceSplitter(min_chars=60, first_min_chars=20, max_chars=260)
                    parser = TagStreamParser(allowed_actions)
                    written: list[str] = []          # this round as the model wrote it
                    pending: ActionTag | None = None

                    async def handle(text: str) -> bool:
                        """Feeds text to the speech; True = a reading was requested and this round ends."""
                        nonlocal seen, pending
                        for piece in parser.feed(text):
                            if not isinstance(piece, ActionTag):
                                written.append(piece)
                                for s in splitter.feed(piece):
                                    await queue.put(s)
                                continue
                            for s in splitter.flush():   # the words before the tag must be complete: that is where it fires
                                await queue.put(s)
                            seen += 1
                            if seen > max_actions:
                                log.warning("Action dropped, too many in one reply | action=%s limit=%d", piece.name, max_actions)
                                await queue.put(_Dropped(piece, f"too many actions in one reply (limit {max_actions})"))
                                continue
                            if piece.name in data_actions:
                                if reads >= max_reads:
                                    await queue.put(_Dropped(piece, f"too many readings in one reply (limit {max_reads})"))
                                    continue
                                written.append(piece.render(limit=200))
                                pending = piece
                                return True
                            written.append(piece.render(limit=200))
                            await queue.put(piece)
                        return False

                    async with aclosing(self.llm.stream(messages)) as deltas:
                        async for delta in deltas:
                            marks.setdefault("llm_first_token", time.monotonic())
                            if await handle(think.feed(delta)):
                                break
                    if pending is None and not await handle(think.flush()):
                        for rest in parser.finish():
                            written.append(rest)
                            for s in splitter.feed(rest):
                                await queue.put(s)
                    for s in splitter.flush():
                        await queue.put(s)
                    if pending is None:
                        return
                    segment = ActionSegment(pending)
                    await queue.put(_Read(segment))
                    reads += 1
                    note = await sink.fetch(pending, segment)    # runs while the first part is being spoken
                    messages.append(ChatMessage.from_assistant("".join(written).strip()))
                    messages.append(ChatMessage("user", FOLLOW_UP.format(tag=pending.render(limit=120), result=note)))
            finally:
                await queue.put(None)

        async def speak() -> None:
            stream: SpeechStream | None = None
            while (item := await queue.get()) is not None:
                if isinstance(item, ActionTag):
                    segment = state.add_action(item)
                    if stream is None:
                        sink.submit(item, segment)           # nothing spoken yet: act right away
                    else:
                        stream.cue(lambda i=item, s=segment: sink.submit(i, s))
                    continue
                if isinstance(item, _Read):
                    state.attach(item.segment)
                    continue
                if isinstance(item, _Dropped):
                    segment = state.add_action(item.tag)
                    segment.done, segment.failure = True, item.reason
                    continue
                text = clean_for_tts(item)
                if not text:
                    continue
                resampler = StreamResampler(self.tts.cfg.sample_rate)
                t0, samples = time.monotonic(), 0
                try:
                    async for chunk in self.tts.stream(text, voice):
                        samples += chunk.size
                        pcm = resampler.feed(chunk)
                        if not pcm:
                            continue
                        if stream is None:
                            stream = await open_stream()
                            marks["first_audio"] = time.monotonic()
                        stream.enqueue(pcm)
                    tail = resampler.feed(np.zeros(0, dtype=np.int16), last=True)
                    if stream is not None:
                        stream.enqueue(tail + SENTENCE_GAP)
                    state.add_text(item)
                    gen_s, audio_s = time.monotonic() - t0, samples / self.tts.cfg.sample_rate
                    if audio_s:
                        log.info("TTS done | chars=%d audio_s=%.1f took_s=%.1f rtf=%.2f slower_than_realtime=%s", len(text), audio_s, gen_s,
                                 gen_s / audio_s, "yes" if gen_s > audio_s else "no")
                except TTSError as e:
                    log.error("TTS failed | text=%r error=%r", text[:60], str(e))
            if stream is not None:
                stream.finish()
                await stream.wait_done()
                count, silent_ms = stream.pauses()
                if count:
                    log.warning("Speech had pauses, audio was not ready in time | pauses=%d silent_ms=%d", count, silent_ms)

        failure: Exception | None = None
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(produce())
                tg.create_task(speak())
        except* Exception as eg:
            failure = eg.exceptions[0]
        if failure is not None:
            return ReplyResult(False, error=str(failure))

        if not state.has_content:
            return ReplyResult(False, error="no audio produced")
        if "first_audio" in marks:
            log.info("Reply ok | first_audio_ms=%.0f llm_first_token_ms=%.0f",
                     (marks["first_audio"] - req.started) * 1000,
                     (marks.get("llm_first_token", req.started) - req.started) * 1000)
        return ReplyResult(True, text=state.text())
