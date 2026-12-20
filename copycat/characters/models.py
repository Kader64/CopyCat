"""``character.yaml`` schema and the loaded ``Character``."""

from __future__ import annotations

import random
import re
import string
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from copycat.characters.replies import REPLY_KEYS

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
DEFAULT_FILLERS = ["Hmm...", "Let me think...", "Mm, one moment..."]
LANGUAGE_NAMES = {"en": "English", "de": "German", "fr": "French", "es": "Spanish", "it": "Italian",
                  "pt": "Portuguese", "ja": "Japanese", "ko": "Korean", "ru": "Russian", "zh": "Chinese"}


class VoiceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference: str = "reference.wav"   # 5-15 s, one speaker, no music
    transcript: str = ""               # the exact words of the clip
    speaker_only: bool = False         # clone from the voice timbre only (no transcript needed, lower fidelity)


class CharacterSpec(BaseModel):
    """Everything you provide for a character. The rest is generated (see ``CharacterBuilder``)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=32)
    description: str = Field(min_length=1, max_length=200)   # shown by !clone list
    language: str = "en"                                     # speech recognition and TTS language
    wake_words: list[str] = Field(default_factory=list)      # default: the name
    persona: str = "persona.md"
    voice: VoiceSpec = Field(default_factory=VoiceSpec)
    avatar: str | None = "avatar.png"                        # optional
    status_text: str | None = None                           # "Listening to ..." (default: “Name”)
    fillers: list[str] = Field(default_factory=lambda: list(DEFAULT_FILLERS))  # [] = none
    replies: dict[str, list[str]] = Field(default_factory=dict)   # your own chat lines, see replies.py

    @field_validator("replies")
    @classmethod
    def _known_keys(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        unknown = sorted(set(v) - set(REPLY_KEYS))
        if unknown:
            raise ValueError(f"unknown reply keys {unknown} (known: {sorted(REPLY_KEYS)})")
        return v


def format_line(template: str, **fmt: object) -> str:
    return template.format(**fmt)


def valid_template(template: str, allowed: tuple[str, ...]) -> bool:
    """A line may only use the placeholders of its key, and must keep the required ones."""
    try:
        used = {f for _, f, _, _ in string.Formatter().parse(template) if f}
    except ValueError:
        return False
    return used <= set(allowed) and set(allowed) <= used


@dataclass(slots=True)
class Character:
    id: str
    spec: CharacterSpec
    dir: Path
    persona: str
    voice_id: str                       # voice name for the TTS server, e.g. "clone:evelynn"
    wake_words: list[str]
    replies: dict[str, list[str]] = field(default_factory=dict)   # your lines, else generated ones
    fillers: list[bytes] = field(default_factory=list)            # decoded audio, ready to play
    avatar: bytes | None = None
    avatar_hash: str = ""
    degraded_voice: bool = False        # cloning fell back to the speaker-only mode

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def language(self) -> str:
        return self.spec.language

    @property
    def language_name(self) -> str:
        return LANGUAGE_NAMES.get(self.language, self.language)

    @property
    def status_text(self) -> str:
        return self.spec.status_text or f"“{self.spec.name}”"

    @property
    def hotwords(self) -> list[str]:
        return list(dict.fromkeys([self.spec.name, *self.wake_words]))

    def reply(self, key: str, **fmt: object) -> str:
        """A chat line for ``key`` (random variant), always filled in, never raising."""
        spec = REPLY_KEYS[key]
        lines = self.replies.get(key) or [spec.default]
        for template in random.sample(lines, len(lines)):
            try:
                return format_line(template, **fmt)
            except (KeyError, IndexError, ValueError):
                continue
        return format_line(spec.default, **fmt)
