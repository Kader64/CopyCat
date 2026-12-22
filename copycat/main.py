"""CopyCat entry point: ``python -m copycat.main``."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys

from copycat.config import Settings
from copycat.logs import setup_logging

log = logging.getLogger("copycat")

async def run(settings: Settings) -> None:
    from copycat.bot import CopyCat  # heavy imports after logging is configured

    bot = CopyCat(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    runner = asyncio.create_task(bot.start(settings.discord.token.get_secret_value()))
    waiter = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait({runner, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if runner in done:
            runner.result()
    finally:
        waiter.cancel()
        await bot.close()
        if not runner.done():
            runner.cancel()
        await asyncio.gather(runner, waiter, return_exceptions=True)


def main() -> int:
    setup_logging("INFO")
    try:
        settings = Settings.load()
    except ValueError as e:
        log.error("Configuration invalid | error=%r", str(e))
        return 2
    setup_logging(settings.logging.level)
    try:
        settings.validate_for_run()
    except ValueError as e:
        log.error("Configuration incomplete, set it in .env | error=%r", str(e))
        return 2
    try:
        asyncio.run(run(settings))
    except Exception:
        log.exception("Fatal error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
