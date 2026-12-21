"""NVIDIA NIM client (OpenAI-compatible, streaming) with automatic model fallback.

Fallback chain: current model -> healthy others -> unhealthy others. Three consecutive failures mark a
model unhealthy and a successful fallback is promoted to current. A stream can only fall back before
its first token.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Literal

import httpx

from copycat.config import AIConfig

log = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
UNHEALTHY_AFTER = 3


@dataclass(slots=True)
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    content: str = ""
    user_id: int | None = None
    username: str | None = None

    def to_openai(self) -> dict:
        content = f"[{self.username}]: {self.content}" if self.role == "user" and self.username else self.content
        return {"role": self.role, "content": content}

    @classmethod
    def from_user(cls, user_id: int, username: str, content: str) -> ChatMessage:
        return cls("user", content, user_id, username)

    @classmethod
    def from_assistant(cls, content: str) -> ChatMessage:
        return cls("assistant", content)

    @classmethod
    def system(cls, content: str) -> ChatMessage:
        return cls("system", content)


@dataclass(slots=True)
class ModelHealth:
    consecutive_failures: int = 0
    healthy: bool = True
    last_error: str = ""


class NIMError(Exception):
    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class AllModelsFailed(RuntimeError):
    pass


class NIMClient:
    def __init__(self, cfg: AIConfig):
        self.cfg = cfg
        self._client: httpx.AsyncClient | None = None
        self._health = {m: ModelHealth() for m in cfg.all_models}
        self._current = cfg.primary_model
        self._lock = asyncio.Lock()
        self._rejected_fields: dict[str, set[str]] = {}   # request fields a model refused (auto-detected)
        self._warned_reasoning: set[str] = set()

    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            base_url=self.cfg.nim_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {self.cfg.nim_api_key.get_secret_value()}"},
            timeout=httpx.Timeout(self.cfg.request_timeout_s, connect=5.0),
        )

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    @property
    def current_model(self) -> str:
        return self._current

    def set_model(self, name: str) -> None:
        if name not in self._health:
            raise ValueError(f"Unknown model: {name}")
        self._current = name

    def model_status(self) -> dict[str, ModelHealth]:
        return dict(self._health)

    def _model_order(self) -> list[str]:
        others = [m for m in self._health if m != self._current]
        return [self._current, *(m for m in others if self._health[m].healthy),
                *(m for m in others if not self._health[m].healthy)]

    async def _record_success(self, model: str) -> None:
        async with self._lock:
            h = self._health[model]
            h.consecutive_failures, h.healthy, h.last_error = 0, True, ""
            if model != self._current:
                log.info("Promoting %s to primary (was %s)", model, self._current)
                self._current = model

    async def _record_failure(self, model: str, error: Exception) -> None:
        async with self._lock:
            h = self._health[model]
            h.consecutive_failures += 1
            h.last_error = f"{type(error).__name__}: {error}"[:200]
            if h.consecutive_failures >= UNHEALTHY_AFTER and h.healthy:
                h.healthy = False
                log.warning("Model %s marked unhealthy", model)
            if model == self._current:
                for m, other in self._health.items():
                    if m != model and other.healthy:
                        log.warning("Falling back from %s to %s", model, m)
                        self._current = m
                        break

    async def stream(self, messages: list[ChatMessage], *, max_tokens: int | None = None) -> AsyncIterator[str]:
        """Yield text deltas, retrying and falling back until the first token arrives."""
        last: Exception | None = None
        for model in self._model_order():
            for attempt in range(self.cfg.max_retries_per_model + 1):
                started = False
                try:
                    async with aclosing(self._stream_once(model, messages, max_tokens=max_tokens)) as events:
                        async for item in events:
                            if not started:
                                started = True
                                await self._record_success(model)
                            yield item
                    if not started:
                        raise NIMError("empty response")
                    return
                except NIMError as e:
                    last = e
                    if started:
                        log.error("Stream from %s broke mid-answer: %s", model, e)
                        await self._record_failure(model, e)
                        return
                    log.warning("Model %s attempt %d failed: %s", model, attempt + 1, e)
                    if not e.retryable:
                        break
                    if attempt < self.cfg.max_retries_per_model:
                        delay = self.cfg.retry_backoff_base_s * 2**attempt
                        await asyncio.sleep(delay * (0.5 + random.random() / 2))
            await self._record_failure(model, last or RuntimeError("unknown"))
        raise AllModelsFailed(f"All NIM models failed. Last error: {last}")

    async def complete(self, messages: list[ChatMessage], *, max_tokens: int | None = None) -> str:
        """The whole answer as one string (for short background jobs, not for the voice path)."""
        return "".join([delta async for delta in self.stream(messages, max_tokens=max_tokens)])

    def _extra_body(self, model: str) -> dict:
        extra = {**self.cfg.extra_body, **self.cfg.model_extra_body.get(model, {})}
        for field in self._rejected_fields.get(model, ()):
            extra.pop(field, None)
        return extra

    async def _stream_once(self, model: str, messages: list[ChatMessage], *, max_tokens: int | None = None) -> AsyncIterator[str]:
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
        first = True
        reasoning_chars = 0
        try:
            async with self._client.stream("POST", "/chat/completions", json=payload) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")[:300]
                    if resp.status_code in (400, 422):
                        # A model that does not know one of the extra fields: drop it for this model and try again.
                        rejected = [k for k in extra if k in body or (k == "chat_template_kwargs" and "enable_thinking" in body)]
                        if rejected:
                            self._rejected_fields.setdefault(model, set()).update(rejected)
                            log.warning("%s rejected the request field(s) %s; they are left out for this model from now on",
                                        model, ", ".join(rejected))
                            raise NIMError(f"HTTP {resp.status_code}: {body}", retryable=True)
                    raise NIMError(f"HTTP {resp.status_code}: {body}", retryable=resp.status_code in _RETRYABLE_STATUS)
                lines = resp.aiter_lines()
                while True:
                    try:
                        if first:
                            line = await asyncio.wait_for(lines.__anext__(), self.cfg.first_token_timeout_s)
                        else:
                            line = await lines.__anext__()
                    except StopAsyncIteration:
                        break
                    except TimeoutError as e:
                        raise NIMError(f"no data within {self.cfg.first_token_timeout_s}s") from e
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        choice = (json.loads(data).get("choices") or [{}])[0]
                    except ValueError:
                        continue
                    delta = choice.get("delta") or {}
                    reasoning_chars += len(delta.get("reasoning_content") or delta.get("reasoning") or "")
                    if choice.get("finish_reason") == "length":
                        log.warning("%s: the reply was CUT OFF at max_tokens=%d%s. Raise ai.max_tokens or switch the model's "
                                    "reasoning off (ai.extra_body / ai.model_extra_body).", model, limit,
                                    f" after {reasoning_chars} chars of hidden reasoning" if reasoning_chars else "")
                    if delta.get("content"):
                        first = False
                        yield delta["content"]
            if reasoning_chars and model not in self._warned_reasoning:
                self._warned_reasoning.add(model)
                log.warning("%s spent %d characters on hidden reasoning before answering: slow replies and a risk of cut-off "
                            "answers. Switch it off with ai.extra_body / ai.model_extra_body, or prefer a non-reasoning model.",
                            model, reasoning_chars)
        except httpx.HTTPError as e:
            raise NIMError(f"{type(e).__name__}: {e}") from e
