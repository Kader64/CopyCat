"""Handlers that shape the flow of a reply instead of acting on the server."""

from __future__ import annotations

import asyncio
import re

from copycat.commands.handlers import Arg, CommandHandler, HandlerCall, register_handler
from copycat.commands.models import Outcome


@register_handler
class WaitHandler(CommandHandler):
    """Holds back the actions after it (the speech goes on). Capped per wait and in total per reply."""

    name = "wait"
    arguments = (Arg("seconds", "text", "How many seconds to wait before the next action"),)

    async def run(self, call: HandlerCall) -> Outcome:
        cap = call.ctx.bot.settings.commands.max_wait_s  # type: ignore[attr-defined]
        scratch = call.ctx.scratch
        left = cap - scratch.get("waited", 0.0)
        if left <= 0:
            return Outcome.failed(f"I may wait at most {cap:g}s per reply.")
        match = re.search(r"\d+(?:[.,]\d+)?", call.args["seconds"])
        if not match:
            return Outcome.failed("I did not get how long to wait.")
        seconds = max(0.1, min(float(match.group().replace(",", ".")), left))
        scratch["waited"] = scratch.get("waited", 0.0) + seconds
        await asyncio.sleep(seconds)
        return Outcome.ok(f"Waited {seconds:g}s.")
