"""One log format for the whole process (our modules and the libraries).

    2026-12-22 14:03:11.482 INFO    brain.llm: Model check ok | model=qwen/qwen4-35b-a3b latency_ms=412 thinking=no
    <date> <time>.<ms>      <level> <module>:  <Event> | key=value key=value

Rules for new messages: a short event in plain words, then `` | `` and ``key=value`` pairs. Free text
(names, errors, what was said) uses ``%r``. Durations carry their unit in the key (``_ms``, ``_s``).
Extra lines of one entry (tracebacks, prompts) are indented, so a new entry always starts with a date.
"""

from __future__ import annotations

import logging
import sys

_QUIET = ("discord", "discord.ext.voice_recv", "httpx", "httpx2", "httpcore", "faster_whisper",
          "huggingface_hub", "hf_xet", "urllib3", "filelock")


class _Formatter(logging.Formatter):
    default_msec_format = "%s.%03d"

    def format(self, record: logging.LogRecord) -> str:
        record.module_path = record.name.removeprefix("copycat.")
        return super().format(record).replace("\n", "\n    ")


def setup_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_Formatter("%(asctime)s %(levelname)-7s %(module_path)s: %(message)s"))
    logging.basicConfig(level=level, handlers=[handler], force=True)
    logging.captureWarnings(True)
    for name in _QUIET:
        logging.getLogger(name).setLevel(logging.WARNING)
