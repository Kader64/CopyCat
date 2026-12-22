"""NVIDIA NIM client (OpenAI-compatible, streaming): one selected model, the others are fallbacks.

At startup the primary model is checked with a tiny request; only if it does not answer, the next one is
tried, and so on. The first that works is selected and stays selected. A request goes to the selected model;
if that one is unavailable, the next in the list answers and becomes the selected one. The client never goes
back by itself: that is what ``!model`` (``select``) is for.
If the connection breaks in the middle of an answer, the rest is asked for once, from another model if there is one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Literal

import httpx

from copycat.brain.prompt import CONTINUE, USER_MESSAGE, time_passed
from copycat.brain.text import safe_name
from copycat.config import AIConfig

log = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
_BAD_REQUEST = {400, 413, 422}      # the fault of this request, says nothing about the model's availability
_BACKGROUND_THINKING_S = 120.0      # nobody is waiting for a background job


@dataclass(slots=True)
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    content: str = ""
    user_id: int | None = None
    username: str | None = None
    at: float | None = None         # user messages: when it was said (time.time)
    break_s: float | None = None    # user messages: how long nobody had talked to the bot before it

    def to_openai(self) -> dict:
        named = self.role == "user" and self.username
        return {"role": self.role,
                "content": time_passed(self.break_s) + USER_MESSAGE.format(username=self.username, text=self.content)
                if named else self.content}

    @classmethod
    def from_user(cls, user_id: int, username: str, content: str, *, at: float | None = None,
                  break_s: float | None = None) -> ChatMessage:
        # Nicknames are user-controlled: brackets or line breaks could pass for another speaker or an instruction.
        return cls("user", content, user_id, safe_name(username) or "unknown", at, break_s)

    @classmethod
    def from_assistant(cls, content: str) -> ChatMessage:
        return cls("assistant", content)

    @classmethod
    def system(cls, content: str) -> ChatMessage:
        return cls("system", content)


class NIMError(Exception):
    def __init__(self, message: str, *, retryable: bool = False, unavailable: bool = True):
        super().__init__(message)
        self.retryable = retryable        # worth another attempt on the same model
        self.unavailable = unavailable    # the model does not work: another one should be selected


class _FieldRejected(NIMError):
    """The model does not know one of the extra request fields; it has been removed, ask again."""


class AllModelsFailed(RuntimeError):
    pass


class NIMClient:
    def __init__(self, cfg: AIConfig):
        self.cfg = cfg
        self.models = cfg.all_models
        self._client: httpx.AsyncClient | None = None
        self._current = cfg.primary_model
        self._rejected_fields: dict[str, set[str]] = {}   # request fields a model refused (auto-detected)

    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            base_url=self.cfg.nim_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {self.cfg.nim_api_key.get_secret_value()}"},
            timeout=httpx.Timeout(self.cfg.request_timeout_s, connect=self.cfg.connect_timeout_s),
        )

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------ selected model

    @property
    def current_model(self) -> str:
        return self._current

    def _order(self) -> list[str]:
        """The selected model, then the ones after it in the list, then from the top."""
        i = self.models.index(self._current)
        return self.models[i:] + self.models[:i]

    def _select(self, model: str, reason: str) -> None:
        if model != self._current:
            log.info("Model selected | from=%s to=%s reason=%s", self._current, model, reason)
            self._current = model

    async def select_first_working(self) -> None:
        """Startup: checks one model after another and stops at the first that answers."""
        for model in self._order():
            if await self.check(model) is None:
                self._select(model, "startup")
                return
        log.error("No model answered at startup, keeping the selected one | model=%s", self._current)

    async def select(self, model: str) -> str | None:
        """``!model``: switches only if the model answers. Returns the problem, or None on success."""
        problem = await self.check(model)
        if problem is None:
            self._select(model, "command")
        return problem

    async def check(self, model: str) -> str | None:
        """One tiny request, over at the first sign of life. Returns the problem, or None if the model works."""
        messages, t0 = [ChatMessage("user", "Say hi.")], time.monotonic()
        try:
            async with asyncio.timeout(self.cfg.check_timeout_s):
                while True:
                    try:
                        async with aclosing(self._stream_once(model, messages, 16)) as events:
                            if await anext(events, None) is None:
                                raise NIMError("empty response")
                        break
                    except _FieldRejected:
                        continue   # ends: every round removes at least one field
        except TimeoutError:
            problem = f"no answer within {self.cfg.check_timeout_s:g}s"
        except NIMError as e:
            problem = str(e)
        else:
            log.info("Model check ok | model=%s latency_ms=%.0f", model, (time.monotonic() - t0) * 1000)
            return None
        log.warning("Model check failed | model=%s error=%r", model, problem[:200])
        return problem

    # ------------------------------------------------------------------ requests

    async def stream(
        self, messages: list[ChatMessage], *, max_tokens: int | None = None, thinking_timeout_s: float | None = None
    ) -> AsyncIterator[str]:
        """Yield text deltas, retrying and falling back until the first visible token arrives."""
        last: Exception | None = None
        selected, selected_failed = self._current, False
        for model in self._order():
            attempt = 0
            while True:
                said, t0 = "", time.monotonic()
                try:
                    async with aclosing(self._stream_once(model, messages, max_tokens)) as events:
                        first = await self._first_text(events, thinking_timeout_s or self.cfg.thinking_timeout_s)
                        # Not if someone used !model in the meantime: a manual choice wins.
                        if selected_failed and self._current == selected:
                            self._select(model, "fallback")
                        said = first
                        yield first
                        async for item in events:
                            if item:
                                said += item
                                yield item
                    return
                except _FieldRejected:
                    continue   # ends: every round removes at least one field
                except NIMError as e:
                    last = e
                    if said:
                        log.warning("Reply broke off, asking for the rest | model=%s chars=%d error=%r", model, len(said), str(e)[:200])
                        async with aclosing(self._rest(model, messages, said, max_tokens)) as rest:
                            async for item in rest:
                                yield item
                        return
                    log.warning("Model request failed | model=%s attempt=%d after_ms=%.0f error=%r",
                                model, attempt + 1, (time.monotonic() - t0) * 1000, str(e)[:200])
                    if e.retryable and attempt < self.cfg.max_retries_per_model:
                        await asyncio.sleep(self.cfg.retry_backoff_base_s * 2**attempt * (0.5 + random.random() / 2))
                        attempt += 1
                        continue
                    if model == selected:
                        selected_failed = e.unavailable
                    break
        raise AllModelsFailed(f"All NIM models failed. Last error: {last}")

    async def _rest(self, broken: str, messages: list[ChatMessage], said: str, max_tokens: int | None) -> AsyncIterator[str]:
        """The rest of an answer that broke off. The selected model stays selected; the broken one is asked last."""
        messages = [*messages, ChatMessage.from_assistant(said.rstrip()), ChatMessage("user", CONTINUE)]
        in_tag = said.rfind("[") > said.rfind("]")
        for model in sorted(self._order(), key=lambda m: m == broken):
            begun = False
            try:
                async with aclosing(self._stream_once(model, messages, max_tokens)) as events:
                    first = await self._first_text(events, self.cfg.thinking_timeout_s)
                    begun = True
                    yield first if in_tag or said[-1].isspace() or not first[0].isalnum() else " " + first
                    async for item in events:
                        yield item
                log.info("Reply completed | model=%s", model)
                return
            except NIMError as e:
                log.warning("Completing the reply failed | model=%s error=%r", model, str(e)[:200])
                if begun:
                    break
        log.error("Reply stays cut off | chars=%d", len(said))

    async def _first_text(self, events: AsyncIterator[str], thinking_timeout_s: float) -> str:
        """Waits for the first visible token. A model that is thinking is alive and gets more time."""
        try:
            async with asyncio.timeout(self.cfg.first_token_timeout_s):   # covers connect and headers
                item = await anext(events, None)
        except TimeoutError as e:
            raise NIMError(f"no token within {self.cfg.first_token_timeout_s:g}s") from e
        if item is None:
            raise NIMError("empty response")
        if item:
            return item
        try:
            async with asyncio.timeout(thinking_timeout_s):
                async for item in events:
                    if item:
                        return item
        except TimeoutError as e:
            raise NIMError(f"still thinking after {thinking_timeout_s:g}s", unavailable=False) from e
        raise NIMError("no answer after thinking (max_tokens used up?)", unavailable=False)

    async def complete(self, messages: list[ChatMessage], *, max_tokens: int | None = None) -> str:
        """The whole answer as one string (for short background jobs, not for the voice path)."""
        return "".join([delta async for delta in self.stream(
            messages, max_tokens=max_tokens, thinking_timeout_s=_BACKGROUND_THINKING_S)])

    def _extra_body(self, model: str) -> dict:
        extra = {**self.cfg.extra_body, **self.cfg.model_extra_body.get(model, {})}
        for field in self._rejected_fields.get(model, ()):
            extra.pop(field, None)
        return extra

    async def _stream_once(
        self, model: str, messages: list[ChatMessage], max_tokens: int | None
    ) -> AsyncIterator[str]:
        """Text deltas of one request; an empty string says once that the model has begun to think."""
        limit = max_tokens or self.cfg.max_tokens
        extra = self._extra_body(model)
        payload = {
            "model": model,
            "messages": [m.to_openai() for m in messages],
            "max_tokens": limit,
            "temperature": self.cfg.temperature,
            "top_p": self.cfg.top_p,
            "stream": True,
            **extra,
        }
        reasoning_chars, complete = 0, False
        try:
            async with self._client.stream("POST", "/chat/completions", json=payload) as resp:
                if resp.status_code >= 400:
                    await self._raise_for_error(model, resp, extra)
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        complete = True
                        break
                    try:
                        event = json.loads(data)
                    except ValueError:
                        continue
                    if error := event.get("error"):
                        raise NIMError(f"error in the stream: {error}", retryable=True)
                    choice = (event.get("choices") or [{}])[0]
                    delta = choice.get("delta") or {}
                    if reasoning := delta.get("reasoning_content") or delta.get("reasoning"):
                        if not reasoning_chars:
                            yield ""
                        reasoning_chars += len(reasoning)
                    complete = complete or bool(choice.get("finish_reason"))
                    if choice.get("finish_reason") == "length":
                        log.warning("Reply cut off at max_tokens; raise ai.max_tokens | "
                                    "model=%s max_tokens=%d reasoning_chars=%d", model, limit, reasoning_chars)
                    if delta.get("content"):
                        yield delta["content"]
                if not complete:   # without this check the reply would just stop in the middle of a sentence
                    raise NIMError("the stream ended early", retryable=True)
        except httpx.TimeoutException as e:
            raise NIMError(f"{type(e).__name__}: {e}") from e
        except httpx.HTTPError as e:
            raise NIMError(f"{type(e).__name__}: {e}", retryable=True) from e

    async def _raise_for_error(self, model: str, resp: httpx.Response, extra: dict) -> None:
        status = resp.status_code
        body = (await resp.aread()).decode("utf-8", "replace")[:300]
        if status in (400, 422):
            # A model that does not know one of the extra fields: drop it for this model and ask again.
            rejected = [k for k in extra if k in body or (k == "chat_template_kwargs" and "enable_thinking" in body)]
            if rejected:
                self._rejected_fields.setdefault(model, set()).update(rejected)
                log.warning("Model rejected request fields; leaving them out from now on | model=%s fields=%s",
                            model, ",".join(rejected))
                raise _FieldRejected(f"HTTP {status}: {body}")
        raise NIMError(f"HTTP {status}: {body}", retryable=status in _RETRYABLE_STATUS,
                       unavailable=status not in _BAD_REQUEST)
