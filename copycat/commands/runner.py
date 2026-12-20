"""Runs the actions of one reply, one after another, in the order the character wrote them.

Each action is triggered at its moment of the speech (see ``SpeechStream.cue``). A failure never stops
the actions after it, and nobody is told about it: the character may be acting behind someone's back,
and the failure is only remembered (so it can react later) and logged. ``join`` / ``leave`` are
deferred until the reply is over.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import TYPE_CHECKING

from copycat.brain.reply_state import ActionSegment, ReplyState
from copycat.brain.tags import ActionTag
from copycat.commands.handlers.bot_control import PRIORITY_JOIN, PRIORITY_LEAVE
from copycat.commands.models import CommandContext, Outcome, Status

if TYPE_CHECKING:
    from copycat.commands.system import CommandSystem

log = logging.getLogger(__name__)


def _plain(text: str) -> str:
    return " ".join(text.replace("*", "").split())[:100]


class ActionRunner:
    def __init__(self, system: CommandSystem, ctx: CommandContext | None, state: ReplyState):
        self.system, self.ctx, self.state = system, ctx, state
        self._queue: asyncio.Queue[tuple[ActionTag, ActionSegment]] = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._worker(), name="action-runner")

    def submit(self, tag: ActionTag, segment: ActionSegment) -> None:
        self._queue.put_nowait((tag, segment))

    async def fetch(self, tag: ActionTag, segment: ActionSegment) -> str:
        """An action whose result goes back to the character (reading a channel): run it now, report what came out."""
        label = tag.render(limit=120)
        if self.ctx is None:
            segment.done, segment.failure = True, "nobody to act for"
            return f"{label} could not be done. Carry on in your own words."
        prepared = await self.system.prepare_action(tag, self.ctx)
        outcome = prepared if isinstance(prepared, Outcome) else await self.system.run_prepared(prepared)
        self._finish(tag, segment, outcome)
        if outcome.status is Status.OK:
            return outcome.data or outcome.message
        return f"It failed: {_plain(outcome.message) or outcome.status.value}. Carry on in your own words."

    async def drain(self) -> None:
        await self._queue.join()

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _worker(self) -> None:
        while True:
            tag, segment = await self._queue.get()
            try:
                await self._run(tag, segment)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Action %s crashed", tag.name)
                segment.done, segment.failure = True, "internal error"
            finally:
                self._queue.task_done()

    async def _run(self, tag: ActionTag, segment: ActionSegment) -> None:
        if self.ctx is None:
            segment.done, segment.failure = True, "nobody to act for"
            return
        prepared = await self.system.prepare_action(tag, self.ctx)
        if isinstance(prepared, Outcome):
            self._finish(tag, segment, prepared)
            return
        if prepared.cmd.spec.defer:
            priority = PRIORITY_LEAVE if prepared.cmd.handler.name == "bot_leave" else PRIORITY_JOIN
            self.ctx.deferred.append((priority, functools.partial(self._run_deferred, tag, segment, prepared)))
            segment.done = True
            log.info("Action %s %r: deferred until the reply is over", tag.name, tag.args[:60])
            return
        self._finish(tag, segment, await self.system.run_prepared(prepared))

    async def _run_deferred(self, tag: ActionTag, segment: ActionSegment, prepared) -> None:
        self._finish(tag, segment, await self.system.run_prepared(prepared))

    @staticmethod
    def _finish(tag: ActionTag, segment: ActionSegment, outcome: Outcome) -> None:
        segment.done = True
        if outcome.status is Status.OK:
            log.info("Action %s %r: ok (%s)", tag.name, tag.args[:60], _plain(outcome.message))
        else:
            segment.failure = _plain(outcome.message) or outcome.status.value
            log.warning("Action %s %r: %s (%s)", tag.name, tag.args[:60], outcome.status.value, segment.failure)
