"""Maps a spoken or typed name to a Discord member.

Speech recognition mangles names, so matching is fuzzy: aliases from ``people.yaml`` win over
display names, whole names over single words of a name ("xX_John_Xx" still answers to "John").
Ambiguous matches are reported instead of guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import chain
from typing import TYPE_CHECKING, Literal

from copycat.commands.people import PeopleDirectory
from copycat.speech.wake import normalize

if TYPE_CHECKING:
    import discord

    from copycat.commands.models import CommandContext

Scope = Literal["voice", "guild"]

_WORD = re.compile(r"[^\W_]+")
_MENTION = re.compile(r"^(?:<@!?(\d{15,25})>|(\d{15,25}))$")
_W_ALIAS, _W_NAME, _W_WORD = 1.0, 0.98, 0.95
_AMBIGUITY_MARGIN = 0.04
_MIN_FUZZY_LEN = 3


def canonical(text: str) -> str:
    """Lowercase, accent-free, punctuation turned into single spaces."""
    return " ".join(_WORD.findall(normalize(text)))


@dataclass(frozen=True, slots=True)
class Resolution:
    member: discord.Member | None = None
    ambiguous: tuple[discord.Member, ...] = ()


@dataclass(frozen=True, slots=True)
class ChannelResolution:
    channel: discord.abc.GuildChannel | None = None
    ambiguous: tuple[discord.abc.GuildChannel, ...] = ()


_CHANNEL_MENTION = re.compile(r"^(?:<#(\d{15,25})>|(\d{15,25}))$")


class MemberResolver:
    def __init__(self, people: PeopleDirectory, fuzzy_threshold: float = 0.8):
        self.people, self.threshold = people, fuzzy_threshold

    # ------------------------------------------------------------------ pools

    @staticmethod
    def pool(ctx: CommandContext, scope: Scope) -> list[discord.Member]:
        """Members the speaker may refer to.

        ``voice`` scope: voice source -> the bot's channel; text source -> any voice channel.
        ``guild`` scope: everybody in the server.
        """
        if scope == "guild":
            return list(ctx.guild.members)
        if ctx.source == "voice":
            return list(getattr(ctx.voice_channel, "members", ()))
        return list(chain.from_iterable(c.members for c in (*ctx.guild.voice_channels, *ctx.guild.stage_channels)))

    # ------------------------------------------------------------------ matching

    def resolve(self, query: str, ctx: CommandContext, scope: Scope) -> Resolution:
        query = query.strip().lstrip("@").strip()
        pool = self.pool(ctx, scope)
        if direct := _MENTION.match(query):
            wanted = int(direct.group(1) or direct.group(2))
            return Resolution(next((m for m in pool if m.id == wanted), None))
        needle = canonical(query)
        if not needle:
            return Resolution()
        scored = sorted(
            ((self._score(needle, m), m) for m in pool), key=lambda pair: pair[0], reverse=True
        )
        scored = [(s, m) for s, m in scored if s >= self.threshold * _W_WORD]
        if not scored:
            return Resolution()
        best, member = scored[0]
        exact_alias = best >= _W_ALIAS  # you wrote this alias down yourself: it beats anybody's nickname
        close = tuple(m for s, m in scored[1:] if best - s < _AMBIGUITY_MARGIN and not (exact_alias and s < best))
        return Resolution(None, (member, *close)) if close else Resolution(member)

    def _score(self, needle: str, member: discord.Member) -> float:
        best = 0.0
        for alias in self.people.aliases_for(member):
            best = max(best, self._similarity(needle, canonical(alias)) * _W_ALIAS)
        for name in {n for n in (member.display_name, member.global_name, member.name) if n}:
            full = canonical(name)
            best = max(best, self._similarity(needle, full) * _W_NAME)
            for word in full.split():
                best = max(best, self._similarity(needle, word) * _W_WORD)
        return best

    def _similarity(self, a: str, b: str) -> float:
        if a == b:
            return 1.0
        if len(a) < _MIN_FUZZY_LEN or not b:
            return 0.0
        matcher = SequenceMatcher(None, a, b)
        if matcher.real_quick_ratio() < self.threshold or matcher.quick_ratio() < self.threshold:
            return 0.0
        ratio = matcher.ratio()
        return ratio if ratio >= self.threshold else 0.0

    # ------------------------------------------------------------------ channels

    def resolve_channel(
        self, query: str, guild: discord.Guild,
        kind: Literal["channel", "voice_channel", "category", "owned_channel"], owned_ids: frozenset[int] = frozenset(),
    ) -> ChannelResolution:
        """``channel``: a text channel (the chat of a voice channel is the fallback); ``voice_channel``: voice or
        stage; ``category``; ``owned_channel``: only channels the bot created itself (of any type)."""
        query = query.strip().lstrip("#").strip()
        voice = [*guild.voice_channels, *guild.stage_channels]
        if kind == "voice_channel":
            pools = [voice]
        elif kind == "category":
            pools = [guild.categories]
        elif kind == "owned_channel":
            pools = [[c for c in guild.channels if c.id in owned_ids]]
        else:
            pools = [guild.text_channels, voice]
        if direct := _CHANNEL_MENTION.match(query):
            wanted = int(direct.group(1) or direct.group(2))
            return ChannelResolution(next((c for pool in pools for c in pool if c.id == wanted), None))
        needle = canonical(query)
        if not needle:
            return ChannelResolution()
        for pool in pools:  # text channels first: a text and a voice channel may share a name
            exact = [c for c in pool if canonical(c.name) == needle]
            if len(exact) == 1:
                return ChannelResolution(exact[0])
            if exact:
                return ChannelResolution(None, tuple(exact))
            scored = sorted(((self._similarity(needle, canonical(c.name)), c) for c in pool), key=lambda p: p[0], reverse=True)
            scored = [(s, c) for s, c in scored if s >= self.threshold]
            if scored:
                close = tuple(c for s, c in scored[1:] if scored[0][0] - s < _AMBIGUITY_MARGIN)
                return ChannelResolution(None, (scored[0][1], *close)) if close else ChannelResolution(scored[0][1])
        return ChannelResolution()
