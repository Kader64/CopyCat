"""Inline action tags: ``[KICK John]`` written by the LLM in the middle of its spoken reply.

The tag stays out of the speech. Its position tells the program when the action should happen: the
playback fires it exactly when the words before the tag have been played.

Grammar: ``[NAME args]``, several arguments separated by ``|``. NAME is written in capitals; a model that
forgets the capitals is forgiven when the name is a known action (``[kick John]``). Unknown capitalised
names are swallowed (so the model can never make the bot read one aloud) and logged; any other bracket
is ordinary text.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass

log = logging.getLogger(__name__)

MAX_TAG_CHARS = 2200      # a message to a channel can be long; anything longer is not a tag
MAX_NAME_CHARS = 16
_UPPER = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_LETTERS = _UPPER | frozenset("abcdefghijklmnopqrstuvwxyz")
_NAME_CHARS = _LETTERS | {"_"}


@dataclass(frozen=True, slots=True)
class ActionTag:
    name: str   # lowercase action key, e.g. "kick"
    args: str   # raw text after the name

    def render(self, limit: int = 80, note: str = "") -> str:
        """Compact form for the memory; ``note`` marks a tag that was not carried out."""
        args = self.args if len(self.args) <= limit else self.args[: limit - 1] + "…"
        body = f"{self.name.upper()} {args}".strip()
        return f"[{body} — {note}]" if note else f"[{body}]"


class TagStreamParser:
    """Splits a streamed answer into text pieces and ``ActionTag`` objects."""

    def __init__(self, allowed: Collection[str]):
        self._allowed = frozenset(allowed)   # lowercase names
        self._buf = ""

    def _is_tag_name(self, raw: str) -> bool:
        return raw.isupper() or raw.lower() in self._allowed

    def feed(self, delta: str) -> list[str | ActionTag]:
        self._buf += delta
        out: list[str | ActionTag] = []
        while self._buf:
            i = self._buf.find("[")
            if i < 0:
                out.append(self._buf)
                self._buf = ""
                break
            if i > 0:
                out.append(self._buf[:i])
                self._buf = self._buf[i:]
            buf = self._buf                      # starts with "["
            if len(buf) < 2:
                break                            # wait: could still become a tag
            if buf[1] not in _LETTERS:
                out.append("[")
                self._buf = buf[1:]
                continue
            j = 1
            while j < len(buf) and buf[j] in _NAME_CHARS and j <= MAX_NAME_CHARS:
                j += 1
            if j == len(buf):
                break                            # the name may still continue
            if j > MAX_NAME_CHARS or buf[j] not in " ]" or not self._is_tag_name(buf[1:j]):
                out.append("[")                  # e.g. "[Nick]" or "[OKAY," - plain text
                self._buf = buf[1:]
                continue
            end = buf.find("]", j)
            if end < 0:
                if len(buf) > MAX_TAG_CHARS:
                    out.append("[")
                    self._buf = buf[1:]
                    continue
                break                            # wait for the closing bracket
            name, args = buf[1:j].lower(), buf[j:end].strip()
            self._buf = buf[end + 1:]
            if name in self._allowed:
                out.append(ActionTag(name, args))
            else:
                log.warning("Unknown action tag dropped | tag=%r", buf[: min(end + 1, 80)])
        return out

    def finish(self) -> list[str]:
        """Text held back at the end of the stream; an unfinished tag is dropped (never run, never spoken)."""
        rest, self._buf = self._buf, ""
        if rest.startswith("[") and len(rest) > 1 and rest[1] in _LETTERS:
            name = "".join(ch for ch in rest[1:MAX_NAME_CHARS + 2].split(" ")[0] if ch in _NAME_CHARS)
            if name and self._is_tag_name(name):
                log.warning("Unterminated action tag dropped, reply cut off? | tag=%r", rest[:80])
                return []
        return [rest] if rest else []
