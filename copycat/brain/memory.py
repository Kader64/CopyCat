"""Conversation memory: a short sliding window per server and character, persisted as JSON.

``data/memory/<guild id>/<character id>.json``: what was said on one server never reaches another."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections import deque
from pathlib import Path

from copycat.brain.llm import ChatMessage

log = logging.getLogger(__name__)


class ConversationMemory:
    def __init__(self, max_turns: int, path: Path):
        self.path = Path(path)
        self._turns: deque[tuple[ChatMessage, ChatMessage]] = deque(maxlen=max_turns)
        self._save_lock = asyncio.Lock()   # a reply and late background actions may save at the same time
        self._load()

    def history(self) -> list[ChatMessage]:
        return [m for turn in self._turns for m in turn]

    def __len__(self) -> int:
        return len(self._turns)

    def break_before(self, at: float) -> float | None:
        """Seconds between the last remembered turn and ``at``; None if there is none (or it has no time)."""
        last = self._turns[-1][0].at if self._turns else None
        return None if last is None else max(0.0, at - last)

    def add_turn(self, user: ChatMessage, assistant: ChatMessage) -> None:
        self._turns.append((user, assistant))

    def update_assistant(self, user: ChatMessage, assistant: ChatMessage) -> bool:
        """Replaces the answer of a stored turn (found by its user message), e.g. when a delayed action failed."""
        for i in range(len(self._turns) - 1, -1, -1):
            if self._turns[i][0] is user:
                self._turns[i] = (user, assistant)
                return True
        return False

    def clear(self) -> None:
        self._turns.clear()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            for item in json.loads(self.path.read_text(encoding="utf-8")).get("turns", []):
                u, a = item["user"], item["assistant"]
                self._turns.append((
                    ChatMessage.from_user(u["user_id"], u["username"], u["content"], at=u.get("at"), break_s=u.get("break_s")),
                    ChatMessage.from_assistant(a["content"]),
                ))
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("Unreadable memory file ignored | path=%s error=%r", self.path, str(e))

    def _dump(self) -> str:
        return json.dumps({"turns": [
            {"user": {"user_id": u.user_id, "username": u.username, "content": u.content,
                      "at": u.at, "break_s": u.break_s},
             "assistant": {"content": a.content}}
            for u, a in self._turns
        ]}, ensure_ascii=False)

    def _write(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)

    async def save(self) -> None:
        async with self._save_lock:
            try:
                await asyncio.to_thread(self._write, self._dump())   # dumped here: the turns may change meanwhile
            except OSError as e:
                log.warning("Saving memory failed | error=%r", str(e))


class MemoryStore:
    def __init__(self, max_turns: int, data_dir: Path):
        self.max_turns = max_turns
        self.dir = Path(data_dir) / "memory"
        self._memories: dict[tuple[int, str], ConversationMemory] = {}

    def get(self, guild_id: int, character_id: str) -> ConversationMemory:
        key = (guild_id, character_id)
        if key not in self._memories:
            self._memories[key] = ConversationMemory(self.max_turns, self.dir / str(guild_id) / f"{character_id}.json")
        return self._memories[key]

    async def clear(self, guild_id: int, character_id: str) -> None:
        mem = self.get(guild_id, character_id)
        mem.clear()
        await mem.save()
