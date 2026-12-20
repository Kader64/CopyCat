"""``config/commands.yaml``: every command and action, and who may use it.

``commands``  text commands (``!name``). Independent of the character.
``actions``   what the character can do by itself while talking; the LLM triggers them with inline
              tags (``[KICK John]``). The character decides *whether* to act, the permissions below
              decide whether the person who asked is *allowed* to ask.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Self

import discord
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

_IDENT = re.compile(r"^[a-z][a-z0-9_]{0,15}$")


def permission_label(flag: str) -> str:
    return flag.replace("_", " ").title()


class CommandSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = ""                        # filled from the YAML key
    enabled: bool = True
    handler: str                          # built-in handler, see commands/handlers
    params: dict[str, Any] = Field(default_factory=dict)
    description: str
    aliases: list[str] = Field(default_factory=list)       # commands only
    owner_only: bool = False              # only the bot owner may use it
    permissions: list[str] = Field(default_factory=list)   # Discord permissions the speaker must have ([] = anyone)
    cooldown_s: float = Field(0.0, ge=0)  # per speaker
    defer: bool = False                   # actions only: run after the character has finished speaking
    examples: list[str] = Field(default_factory=list)      # actions only: sample tag lines shown to the LLM

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if v and not _IDENT.match(v):
            raise ValueError(f"{v!r}: use lowercase letters, digits and underscores (max 16, start with a letter)")
        return v

    @field_validator("aliases")
    @classmethod
    def _aliases(cls, v: list[str]) -> list[str]:
        bad = [a for a in v if not _IDENT.match(a)]
        if bad:
            raise ValueError(f"invalid aliases {bad}: use lowercase letters, digits and underscores")
        return v

    @field_validator("permissions")
    @classmethod
    def _permissions(cls, v: list[str]) -> list[str]:
        unknown = [p for p in v if p not in discord.Permissions.VALID_FLAGS]
        if unknown:
            raise ValueError(f"unknown Discord permissions {unknown}")
        return v


class CommandsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    commands: dict[str, CommandSpec] = Field(default_factory=dict)
    actions: dict[str, CommandSpec] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _sections(self) -> Self:
        for name, spec in self.commands.items():
            if spec.defer or spec.examples:
                raise ValueError(f"commands.{name}: 'defer' and 'examples' belong to actions")
        for name, spec in self.actions.items():
            if spec.aliases:
                raise ValueError(f"actions.{name}: actions have no aliases")
        return self


def load_commands_file(path: Path) -> CommandsFile:
    if not path.is_file():
        raise ValueError(f"Commands file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for section in ("commands", "actions"):
            for key, value in (raw.get(section) or {}).items():
                if isinstance(value, dict):
                    value["name"] = key
        return CommandsFile.model_validate(raw)
    except (yaml.YAMLError, ValidationError, AttributeError) as e:
        raise ValueError(f"Invalid commands file {path}:\n{e}") from e
