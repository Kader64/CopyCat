"""Runs the actions of one reply, one after another, in the order the character wrote them.

Each action is triggered at its moment of the speech (see ``SpeechStream.cue``). A failure never stops
the actions after it, and nobody is told about it: the character may be acting behind someone's back,
and the failure is only remembered (so it can react later) and logged. ``join`` / ``leave`` are
deferred until everything else is done.

The reply is over when the character has finished *speaking*. Actions that are still waiting then (after
a WAIT, join, leave) are handed to ``BackgroundActions``: the bot listens again at once and the rest runs
on its own, independent of the voice session.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from copycat.brain.prompt import READ_FAILED, READ_IMPOSSIBLE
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
        self._busy = False
        self.cancelled_by: str | None = None   # who cancelled the background run (!stop)

    @property
    def pending(self) -> bool:
        """Something is still queued, running, or waiting for the end of the reply."""
        return self._busy or not self._queue.empty() or bool(self.ctx and self.ctx.deferred)

    def start(self) -> None:
        self._task = asyncio.create_task(self._worker(), name="action-runner")

    def submit(self, tag: ActionTag, segment: ActionSegment) -> None:
        self._queue.put_nowait((tag, segment))

    async def fetch(self, tag: ActionTag, segment: ActionSegment) -> str:
        """An action whose result goes back to the character (reading a channel): run it now, report what came out."""
        label = tag.render(limit=120)
        if self.ctx is None:
            segment.done, segment.failure = True, "nobody to act for"
            return READ_IMPOSSIBLE.format(tag=label)
        prepared = await self.system.prepare_action(tag, self.ctx)
        outcome = prepared if isinstance(prepared, Outcome) else await self.system.run_prepared(prepared)
        self._finish(tag, segment, outcome)
        if outcome.status is Status.OK:
            return outcome.data or outcome.message
        return READ_FAILED.format(reason=_plain(outcome.message) or outcome.status.value)

    async def drain(self) -> None:
        await self._queue.join()

    async def run_deferred(self) -> None:
        """join / leave: after everything else, moving before leaving."""
        if self.ctx is None:
            return
        todo = sorted(self.ctx.deferred, key=lambda item: item[0])
        self.ctx.deferred.clear()
        for _, action in todo:
            try:
                await action()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Deferred action failed")

    def mark_cancelled(self, by: str | None) -> None:
        """Whatever has not happened yet will not happen: remember it as not done."""
        for seg in self.state.segments:
            if isinstance(seg, ActionSegment) and not seg.done:
                seg.done, seg.failure = True, f"cancelled by {by}" if by else "cancelled"

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _worker(self) -> None:
        while True:
            tag, segment = await self._queue.get()
            self._busy = True
            try:
                await self._run(tag, segment)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Action crashed | action=%s", tag.name)
                segment.done, segment.failure = True, "internal error"
            finally:
                self._busy = False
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
            log.info("Action deferred | action=%s args=%r", tag.name, tag.args[:60])
            return
        self._finish(tag, segment, await self.system.run_prepared(prepared))

    async def _run_deferred(self, tag: ActionTag, segment: ActionSegment, prepared) -> None:
        self._finish(tag, segment, await self.system.run_prepared(prepared))

    @staticmethod
    def _finish(tag: ActionTag, segment: ActionSegment, outcome: Outcome) -> None:
        segment.done = True
        if outcome.status is Status.OK:
            log.info("Action ok | action=%s args=%r result=%r", tag.name, tag.args[:60], _plain(outcome.message))
        else:
            segment.failure = _plain(outcome.message) or outcome.status.value
            log.warning("Action not done | action=%s args=%r status=%s reason=%r", tag.name, tag.args[:60], outcome.status.value, segment.failure)


class BackgroundActions:
    """Runners that still have work when the character has finished speaking, per server.

    They do not depend on the voice session (muting and unmuting need no voice connection), so they survive
    ``leave``. ``!stop`` cancels them; closing the bot drops them.
    """

    def __init__(self) -> None:
        self._runs: dict[int, dict[asyncio.Task, ActionRunner]] = {}

    def adopt(self, runner: ActionRunner, guild_id: int, on_done: Callable[[], Awaitable[None]]) -> None:
        task = asyncio.create_task(self._tail(runner, on_done), name="background-actions")
        runs = self._runs.setdefault(guild_id, {})
        runs[task] = runner
        task.add_done_callback(lambda t: runs.pop(t, None))
        log.info("Pending actions continue in the background")

    @staticmethod
    async def _tail(runner: ActionRunner, on_done: Callable[[], Awaitable[None]]) -> None:
        try:
            await runner.drain()
            await runner.run_deferred()
        except asyncio.CancelledError:
            runner.mark_cancelled(runner.cancelled_by)
            raise
        finally:
            await runner.stop()
            try:
                await on_done()
            except Exception:
                log.exception("Updating the memory after background actions failed")

    def cancel(self, guild_id: int, by: str | None = None) -> int:
        """Cancels the pending actions of a server; returns how many runs were cancelled."""
        runs = list(self._runs.get(guild_id, {}).items())
        for task, runner in runs:
            runner.cancelled_by = by
            task.cancel()
        return len(runs)

    async def cancel_all(self) -> int:
        tasks = [t for runs in self._runs.values() for t in runs]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return len(tasks)
