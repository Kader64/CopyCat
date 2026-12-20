"""Channels the bot created itself. Only these may be renamed, deleted or cleaned by the bot.

Persisted in ``data/owned_channels.json`` so the bot still owns them after a restart.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import discord

log = logging.getLogger(__name__)


class OwnedChannels:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._by_guild: dict[str, set[int]] = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._by_guild = {str(g): {int(c) for c in ids} for g, ids in raw.items()}
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def ids(self, guild_id: int) -> frozenset[int]:
        return frozenset(self._by_guild.get(str(guild_id), ()))

    def count(self, guild_id: int) -> int:
        return len(self._by_guild.get(str(guild_id), ()))

    def is_owned(self, channel: discord.abc.GuildChannel) -> bool:
        return channel.id in self._by_guild.get(str(channel.guild.id), ())

    def add(self, channel: discord.abc.GuildChannel) -> None:
        self._by_guild.setdefault(str(channel.guild.id), set()).add(channel.id)
        self._save()

    def discard(self, channel: discord.abc.GuildChannel) -> None:
        ids = self._by_guild.get(str(channel.guild.id), set())
        if channel.id in ids:
            ids.discard(channel.id)
            self._save()

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({g: sorted(ids) for g, ids in self._by_guild.items()}), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Cannot persist the list of created channels: %s", e)
