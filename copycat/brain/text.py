"""Text helpers on the LLM -> TTS path: <think> filter, sentence splitter, TTS cleaner."""

from __future__ import annotations

import re

_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF"
    "\U0000FE0F\U0000200D\U00002190-\U000021FF]+"
)
_ACTION_RE = re.compile(r"\*[^*\n]{1,80}\*")
_MD_RE = re.compile(r"(\*\*|__|`{1,3}|^#{1,6}\s+|^\s*[-*•]\s+|^\s*\d+\.\s+)", flags=re.MULTILINE)
_URL_RE = re.compile(r"https?://\S+")
_SPACES_RE = re.compile(r"\s+")
_LEADING_BRACKET_RE = re.compile(r"^\s*\[[^\]\n]{1,40}\]\s*:?\s*")
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_NAME_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\[\]{}<>`\"|]+")
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|\n+")
_ABBREV = frozenset({"mr.", "mrs.", "ms.", "dr.", "prof.", "st.", "vs.", "etc.", "e.g.", "i.e."})


def strip_think(text: str) -> str:
    """Remove complete ``<think>`` blocks from a finished answer."""
    return _THINK_BLOCK_RE.sub("", text).strip()


def safe_name(text: str, limit: int = 32) -> str:
    """Nicknames are user-controlled and end up in prompts: strip anything that could look like syntax."""
    return " ".join(_NAME_CONTROL_RE.sub(" ", text).split())[:limit]


def clean_for_tts(text: str) -> str:
    text = _LEADING_BRACKET_RE.sub("", text)  # a stray "[Name]:" prefix must never be read aloud
    text = _URL_RE.sub("", text)
    text = text.replace("**", "")  # bold is emphasis: only the marks go, before *stage directions* are cut out
    text = _ACTION_RE.sub("", text)
    text = _MD_RE.sub("", text)
    text = _EMOJI_RE.sub("", text)
    text = text.replace("*", "").replace("_", " ").replace("~", "")
    return _SPACES_RE.sub(" ", text).strip()


class ThinkFilter:
    """Removes ``<think>...</think>`` blocks from a token stream."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self._buf = ""
        self._inside = False

    def feed(self, delta: str) -> str:
        self._buf += delta
        out = []
        while True:
            if self._inside:
                idx = self._buf.find(self.CLOSE)
                if idx < 0:
                    self._buf = self._buf[-(len(self.CLOSE) - 1):]
                    break
                self._buf = self._buf[idx + len(self.CLOSE):]
                self._inside = False
            else:
                idx = self._buf.find(self.OPEN)
                if idx >= 0:
                    out.append(self._buf[:idx])
                    self._buf = self._buf[idx + len(self.OPEN):]
                    self._inside = True
                    continue
                keep = self._partial_suffix(self._buf)
                out.append(self._buf[: len(self._buf) - keep])
                self._buf = self._buf[len(self._buf) - keep:]
                break
        return "".join(out)

    def flush(self) -> str:
        rest = "" if self._inside else self._buf
        self._buf = ""
        return rest

    def _partial_suffix(self, s: str) -> int:
        for n in range(min(len(self.OPEN) - 1, len(s)), 0, -1):
            if self.OPEN.startswith(s[-n:]):
                return n
        return 0


class SentenceSplitter:
    """Accumulates streamed text and yields complete sentences.

    Short fragments are merged into the next sentence for natural prosody; the first sentence may be
    short to minimise time-to-first-audio.
    """

    def __init__(self, min_chars: int = 25, first_min_chars: int = 12, max_chars: int = 220):
        self.min_chars, self.first_min_chars, self.max_chars = min_chars, first_min_chars, max_chars
        self._buf = ""
        self._emitted = 0

    def feed(self, delta: str) -> list[str]:
        self._buf += delta
        return self._drain(final=False)

    def flush(self) -> list[str]:
        return self._drain(final=True)

    def _threshold(self) -> int:
        return self.first_min_chars if self._emitted == 0 else self.min_chars

    def _drain(self, final: bool) -> list[str]:
        out: list[str] = []
        while True:
            head, merged = "", False
            for end in _SENTENCE_END.finditer(self._buf):
                text = self._buf[:end.start()].strip()
                if text.lower().rpartition(" ")[2] in _ABBREV:
                    continue             # "Mr. Smith" is not two sentences
                if merged or len(text) >= self._threshold():
                    head = text
                    break
                merged = True            # too short: take the next sentence along
            if not head:
                break
            out.append(head)
            self._emitted += 1
            self._buf = self._buf[end.end():]
        while len(self._buf) > self.max_chars:
            cut = max(self._buf.rfind(",", 0, self.max_chars), self._buf.rfind(" ", 0, self.max_chars))
            if cut <= 0:
                cut = self.max_chars
            out.append(self._buf[:cut].strip())
            self._emitted += 1
            self._buf = self._buf[cut + 1:]
        if final and self._buf.strip():
            out.append(self._buf.strip())
            self._buf = ""
        return [s for s in out if s]
