"""Enabled commands (or actions), built from ``commands.yaml``."""

from __future__ import annotations

from dataclasses import dataclass

from copycat.commands.handlers import HANDLERS, CommandHandler
from copycat.commands.spec import CommandSpec


@dataclass(frozen=True, slots=True)
class RegisteredCommand:
    spec: CommandSpec
    handler: CommandHandler

    @property
    def name(self) -> str:
        return self.spec.name


class CommandRegistry:
    def __init__(self, commands: list[RegisteredCommand] = ()):
        self._by_name = {c.name: c for c in commands}
        seen: dict[str, str] = {}
        for cmd in commands:
            for token in (cmd.name, *cmd.spec.aliases):
                if token in seen:
                    raise ValueError(f"commands.yaml: {token!r} is used by both {seen[token]!r} and {cmd.name!r}")
                seen[token] = cmd.name

    @classmethod
    def from_specs(cls, specs: dict[str, CommandSpec], section: str) -> CommandRegistry:
        enabled: list[RegisteredCommand] = []
        for name, spec in specs.items():
            handler_cls = HANDLERS.get(spec.handler)
            if handler_cls is None:
                raise ValueError(f"{section}.{name}: unknown handler {spec.handler!r} (available: {sorted(HANDLERS)})")
            try:
                handler = handler_cls(spec.params)  # validated even when disabled, so typos surface early
            except ValueError as e:
                raise ValueError(f"{section}.{name}.params: {e}") from e
            if spec.enabled:
                enabled.append(RegisteredCommand(spec, handler))
        return cls(enabled)

    def get(self, name: str) -> RegisteredCommand | None:
        return self._by_name.get(name)

    def all(self) -> list[RegisteredCommand]:
        return list(self._by_name.values())
