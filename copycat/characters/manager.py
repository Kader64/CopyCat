"""Which character is active. One bot instance = one active character for all servers."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from copycat.characters.builder import CharacterBuilder
from copycat.characters.models import Character
from copycat.config import CharactersConfig

log = logging.getLogger(__name__)


class CharacterManager:
    def __init__(self, cfg: CharactersConfig, data_dir: Path):
        self.cfg = cfg
        self._state_path = Path(data_dir) / "state.json"
        self.characters: dict[str, Character] = {}
        self.failed: dict[str, str] = {}
        self.active: Character | None = None

    async def load(self, builder: CharacterBuilder) -> None:
        self.characters, self.failed = await builder.build_all()
        saved = self._read_state().get("character")
        self.active = next((self.characters[k] for k in (saved, self.cfg.default) if k in self.characters), None)
        if self.active is None and self.characters:
            self.active = next(iter(self.characters.values()))
        if self.active is None:
            log.error("No usable character: the bot cannot talk")
            return
        # A fallback is not remembered: once the preferred character loads, it becomes active again by itself.
        log.info("Active character: %s%s", self.active.name,
                 "" if self.active.id in (saved, self.cfg.default) else " (fallback: the preferred one is unavailable)")

    def find(self, query: str) -> Character | None:
        q = query.strip().strip('"“”\'').strip().lower()
        if not q:
            return None
        return self.characters.get(q) or next((c for c in self.characters.values() if c.name.lower() == q), None)

    def set_active(self, char: Character) -> None:
        self.active = char
        self._write_state(character=char.id)

    def identity_hash(self, guild_id: int) -> str:
        return str((self._read_state().get("identity") or {}).get(str(guild_id), ""))

    def remember_identity(self, guild_id: int, digest: str) -> None:
        identity = dict(self._read_state().get("identity") or {})
        identity[str(guild_id)] = digest
        self._write_state(identity=identity)

    # ------------------------------------------------------------------ state file

    def _read_state(self) -> dict:
        try:
            return json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write_state(self, **changes: object) -> None:
        state = {**self._read_state(), **changes}
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state), encoding="utf-8")
            os.replace(tmp, self._state_path)
        except OSError as e:
            log.warning("Cannot write %s: %s", self._state_path, e)
