"""Facade of the command system: text commands, actions of the character, and the people directory.

Definitions come from ``config/commands.yaml``, spoken names of people from ``config/people.yaml``.
``CopyCat`` owns one ``CommandSystem``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from copycat.brain.tags import ActionTag
from copycat.commands import text_commands
from copycat.commands.actions_prompt import build_actions_block
from copycat.commands.executor import CommandExecutor, Prepared
from copycat.commands.models import CommandContext, Outcome
from copycat.commands.people import PeopleDirectory
from copycat.commands.registry import CommandRegistry
from copycat.commands.resolver import MemberResolver
from copycat.commands.runner import BackgroundActions
from copycat.commands.spec import CommandsFile, load_commands_file
from copycat.config import CommandsConfig

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from typing import Any

    import discord
    from discord.ext import commands

log = logging.getLogger(__name__)


class CommandSystem:
    def __init__(self, cfg: CommandsConfig):
        self.cfg = cfg
        self.file: CommandsFile = load_commands_file(cfg.commands_file)
        self.people = PeopleDirectory.load(cfg.people_file)
        self.resolver = MemberResolver(self.people)
        self.commands = CommandRegistry.from_specs(self.file.commands, "commands")
        self.actions = CommandRegistry.from_specs(self.file.actions, "actions") if cfg.actions_enabled else CommandRegistry()
        self.command_executor = CommandExecutor(self.commands, self.resolver, cfg.protected_user_ids)
        self.action_executor = CommandExecutor(self.actions, self.resolver, cfg.protected_user_ids,
                                               enforce_speaker=cfg.enforce_speaker_permissions)
        self.background = BackgroundActions()   # actions that carry on after the character stopped speaking
        self.bot: commands.Bot | None = None

    @property
    def action_names(self) -> frozenset[str]:
        return frozenset(c.name for c in self.actions.all())

    @property
    def data_action_names(self) -> frozenset[str]:
        """Actions whose result goes back to the character (it continues its reply afterwards)."""
        return frozenset(c.name for c in self.actions.all() if c.handler.returns_data)

    async def start(self, bot: commands.Bot) -> None:
        self.bot = bot
        names = text_commands.install(bot, self)
        log.info("Commands ready: text=%s, actions=%s, people entries: %d",
                 names, sorted(self.action_names) or "off", len(self.people))

    # ------------------------------------------------------------------ contexts

    def voice_context(self, member: discord.Member | None, channel: discord.abc.Connectable | None) -> CommandContext | None:
        if member is None:
            return None
        return CommandContext(self.bot, member.guild, member, "voice", voice_channel=channel)

    def text_context(self, ctx: commands.Context) -> CommandContext:
        return CommandContext(self.bot, ctx.guild, ctx.author, "text", channel=ctx.channel)

    # ------------------------------------------------------------------ text commands

    async def execute_command(self, name: str, ctx: CommandContext, raw: Mapping[str, Any]) -> Outcome:
        return await self.command_executor.execute(name, ctx, raw)

    # ------------------------------------------------------------------ actions of the character

    async def actions_prompt(self, ctx: CommandContext) -> str | None:
        return await build_actions_block(self, ctx)

    async def prepare_action(self, tag: ActionTag, ctx: CommandContext) -> Prepared | Outcome:
        """Everything that can refuse an action, without running it."""
        cmd = self.actions.get(tag.name)
        if cmd is None:
            return Outcome.failed(f"unknown action {tag.name}")
        names = [a.name for a in cmd.handler.arguments]
        parts = [p.strip() for p in tag.args.split("|", max(len(names) - 1, 0))] if names and tag.args.strip() else []
        return await self.action_executor.prepare(tag.name, ctx, dict(zip(names, parts, strict=False)))

    async def run_prepared(self, prepared: Prepared) -> Outcome:
        return await self.action_executor.run(prepared)

    # ------------------------------------------------------------------ diagnostics

    def report_unresolved(self, guilds: Iterable[discord.Guild]) -> None:
        for entry in self.people.unresolved(guilds):
            log.warning("people.yaml: %r (aliases %s) matches nobody on the servers I am in", entry.user, entry.aliases)
