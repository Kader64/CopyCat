"""Turns a text request into speech and actions: LLM stream -> sentences + tags -> TTS -> playback.

LLM generation and synthesis overlap: audio starts after the first sentence. Action tags written by the
model in the middle of its answer are placed in the speech as cue points: the action is triggered
exactly when the words before the tag are played (or at once if nothing has been spoken yet).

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
    async def wait_done(self) -> None: ...


class ActionSink(Protocol):
    def submit(self, tag: ActionTag, segment: ActionSegment) -> None: ...


@dataclass(slots=True)
class ReplyRequest:
    user_id: int
    username: str
    text: str
    started: float = field(default_factory=time.monotonic)  # when the user stopped speaking
    context: object | None = None  # CommandContext of the speaker, if actions are possible

    def message(self) -> ChatMessage:
        return ChatMessage.from_user(self.user_id, self.username, self.text)


@dataclass(slots=True)
class ReplyResult:
    ok: bool
    text: str = ""
    error: str = ""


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
        on_first_audio: Callable[[], None] | None = None,
    ) -> ReplyResult:
        messages = [ChatMessage.system(system_prompt), *history, req.message()]
        queue: asyncio.Queue[str | ActionTag | None] = asyncio.Queue()
        marks: dict[str, float] = {}

        async def produce() -> None:
            think, splitter = ThinkFilter(), SentenceSplitter(min_chars=60, first_min_chars=20, max_chars=260)
            parser = TagStreamParser(allowed_actions)

            async def handle(text: str) -> None:
                for piece in parser.feed(text):
                    if isinstance(piece, ActionTag):
                        for s in splitter.flush():  # the words before the tag must be complete: that is where it fires
                            await queue.put(s)
                        await queue.put(piece)
                    else:
                        for s in splitter.feed(piece):
                            await queue.put(s)

            try:
                async with aclosing(self.llm.stream(messages)) as deltas:
                    async for delta in deltas:
                        marks.setdefault("llm_first_token", time.monotonic())
                        await handle(think.feed(delta))
                await handle(think.flush())
                for rest in parser.finish():
                    for s in splitter.feed(rest):
                        await queue.put(s)
                for s in splitter.flush():
                    await queue.put(s)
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
                            if on_first_audio:
                                on_first_audio()
                        stream.enqueue(pcm)
                    tail = resampler.feed(np.zeros(0, dtype=np.int16), last=True)
                    if stream is not None:
                        stream.enqueue(tail + SENTENCE_GAP)
                    state.add_text(item)
                    gen_s, audio_s = time.monotonic() - t0, samples / self.tts.cfg.sample_rate
                    if audio_s:
                        log.info("TTS %.1fs audio in %.1fs (RTF %.2f)%s", audio_s, gen_s, gen_s / audio_s,
                                 " - SLOWER THAN REAL TIME" if gen_s > audio_s else "")
                except TTSError as e:
                    log.error("TTS failed for %r: %s", text[:60], e)
            if stream is not None:
                stream.finish()
                await stream.wait_done()

        failure: Exception | None = None
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(produce())
                tg.create_task(speak())
        except* Exception as eg:
            failure = eg.exceptions[0]
        if failure is not None:
            log.error("Reply failed: %s", failure)
            return ReplyResult(False, error=str(failure))

        if not state.has_content:
            return ReplyResult(False, error="no audio produced")
        if "first_audio" in marks:
            log.info("Reply ok: first audio %.0fms after end of speech, llm first token %.0fms",
                     (marks["first_audio"] - req.started) * 1000,
                     (marks.get("llm_first_token", req.started) - req.started) * 1000)
        return ReplyResult(True, text=state.text())
