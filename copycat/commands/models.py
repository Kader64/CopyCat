"""Shared value types of the command module."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    import discord
    from discord.ext import commands


class Status(StrEnum):
    """Result category of a command or action."""

    OK = "success"
    DENIED = "denied"
    NOT_FOUND = "not_found"
    FAILED = "failed"


#_ICONS = {Status.OK: "✅", Status.DENIED: "⛔", Status.NOT_FOUND: "🔍", Status.FAILED: "⚠️"}


@dataclass(frozen=True, slots=True)
class Outcome:
    status: Status
    message: str = ""
    embed: discord.Embed | None = None  # rich text-only output (e.g. !stats); voice ignores it
    data: str = ""                      # text handed to the character (e.g. channel history); never shown in chat

    @classmethod
    def ok(cls, message: str = "", embed: discord.Embed | None = None, data: str = "") -> Outcome:
        return cls(Status.OK, message, embed, data)

    @classmethod
    def denied(cls, message: str) -> Outcome:
        return cls(Status.DENIED, message)

    @classmethod
    def not_found(cls, message: str) -> Outcome:
        return cls(Status.NOT_FOUND, message)

    @classmethod
    def failed(cls, message: str) -> Outcome:
        return cls(Status.FAILED, message)

    def render(self) -> str:
        """Text for the Discord chat."""
        # return f"{_ICONS[self.status]} {self.message}".strip()
        return f"{self.message}".strip()


Source = Literal["text", "voice"]


@dataclass(frozen=True, slots=True)
class CommandContext:
    bot: commands.Bot
    guild: discord.Guild
    actor: discord.Member                                  # who gave the command
    source: Source
    voice_channel: discord.abc.Connectable | None = None   # voice channel the bot is in (voice source)
    channel: discord.abc.Messageable | None = None         # text channel of the command (text source)
    # Actions that must wait until the bot has finished speaking (join / leave): (priority, coroutine factory).
    deferred: list[tuple[int, Callable[[], Awaitable[object]]]] = field(default_factory=list)
    scratch: dict[str, float] = field(default_factory=dict)   # per-reply bookkeeping (e.g. total time waited)
