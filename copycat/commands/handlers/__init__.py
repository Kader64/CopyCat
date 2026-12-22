"""Command handlers: the code behind the ``handler:`` key of a ``commands.yaml`` entry.

``commands.yaml`` picks a handler per command or action and parametrises it. Something that no handler
covers needs one small class with ``@register_handler`` in one of the modules below; variants of
existing behaviour (unmute, mute + deafen, ...) need no Python at all.

Handlers are neutral: they return facts (``Outcome``). Anything in the character's voice comes from
``Character.reply`` (text commands) or from the LLM itself (actions).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict

from copycat.characters.replies import REPLY_KEYS
from copycat.commands.models import CommandContext, Outcome
from copycat.commands.resolver import Scope


@dataclass(frozen=True, slots=True)
class Arg:
    name: str
    # channel: a text channel; owned_channel: a channel the bot created itself (any type)
    kind: Literal["member", "text", "channel", "voice_channel", "category", "owned_channel"]
    description: str
    scope: Scope = "guild"   # members only, see MemberResolver.pool
    required: bool = True
    keywords: tuple[str, ...] = ()   # lowercase words passed on as they are instead of being looked up


@dataclass(frozen=True, slots=True)
class HandlerCall:
    ctx: CommandContext
    args: dict[str, Any]  # member args are discord.Member (or a keyword), text args are str; optional ones may be absent


def say(call: HandlerCall, key: str, **fmt: object) -> str:
    """A chat line of the active character (see ``characters/replies.py``).

    While the characters are still loading (or none could be loaded) there is no active character yet:
    the neutral default line is used then."""
    active = call.ctx.bot.characters.active  # type: ignore[attr-defined]
    if active is not None:
        return active.reply(key, **fmt)
    try:
        return REPLY_KEYS[key].default.format(**fmt)
    except (KeyError, IndexError, ValueError):
        return REPLY_KEYS[key].default


class HandlerParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CommandHandler(ABC):
    name: ClassVar[str]
    arguments: ClassVar[tuple[Arg, ...]] = ()
    # Where the speaker's/bot's permissions are checked: the target's voice channel or the whole server.
    permission_scope: ClassVar[Literal["voice_channel", "guild"]] = "guild"
    # True: the handler's result (Outcome.data) is handed back to the character, which then continues its reply.
    returns_data: ClassVar[bool] = False

    class Params(HandlerParams):
        pass

    def __init__(self, params: dict[str, Any]):
        self.params = self.Params.model_validate(params)

    def speaker_access_problem(self, ctx: CommandContext, args: dict[str, Any]) -> str | None:
        """Gate 2 only: why the speaker could not do this themselves (e.g. no access to the channel), if so."""
        return None

    @abstractmethod
    async def run(self, call: HandlerCall) -> Outcome: ...


HANDLERS: dict[str, type[CommandHandler]] = {}


def register_handler(cls: type[CommandHandler]) -> type[CommandHandler]:
    HANDLERS[cls.name] = cls
    return cls


# Importing the modules registers their handlers.
from copycat.commands.handlers import bot_control, channels, flow, members, recording  # noqa: E402,F401
