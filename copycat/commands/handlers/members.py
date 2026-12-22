"""Handlers that act on or for other people: voice state, moving, direct messages and channel messages."""

from __future__ import annotations

import string
from typing import Self

import discord
from pydantic import Field, field_validator, model_validator

from copycat.commands.handlers import (
    Arg,
    CommandHandler,
    HandlerCall,
    HandlerParams,
    register_handler,
)
from copycat.commands.models import CommandContext, Outcome

_NO_MENTIONS = discord.AllowedMentions.none()


def _reason(ctx: CommandContext) -> str:
    return f"CopyCat: requested by {ctx.actor} ({ctx.source})"


@register_handler
class VoiceStateHandler(CommandHandler):
    """Server mute / deafen / disconnect of a member who is in a voice channel."""

    name = "voice_state"
    arguments = (Arg("target", "member", "The member to affect"),)
    permission_scope = "voice_channel"

    class Params(HandlerParams):
        mute: bool | None = None
        deafen: bool | None = None
        disconnect: bool = False

        @model_validator(mode="after")
        def _consistent(self) -> Self:
            changes_state = self.mute is not None or self.deafen is not None
            if self.disconnect and changes_state:
                raise ValueError("'disconnect' cannot be combined with 'mute' or 'deafen'")
            if not self.disconnect and not changes_state:
                raise ValueError("set at least one of 'mute', 'deafen' or 'disconnect'")
            return self

    async def run(self, call: HandlerCall) -> Outcome:
        member: discord.Member = call.args["target"]
        if member.voice is None or member.voice.channel is None:
            return Outcome.not_found(f"**{member.display_name}** is not in a voice channel.")
        p = self.params
        try:
            if p.disconnect:
                await member.move_to(None, reason=_reason(call.ctx))
            else:
                changes = {k: v for k, v in (("mute", p.mute), ("deafen", p.deafen)) if v is not None}
                await member.edit(reason=_reason(call.ctx), **changes)
        except discord.Forbidden:
            return Outcome.failed(f"Discord refused to change **{member.display_name}** (permissions or role order).")
        except discord.HTTPException as e:
            return Outcome.failed(f"Discord error while changing **{member.display_name}**: {e.text or e.status}")
        return Outcome.ok(f"Done for **{member.display_name}**.")


@register_handler
class MoveMemberHandler(CommandHandler):
    name = "move_member"
    arguments = (
        Arg("target", "member", "The member to move"),
        Arg("channel", "voice_channel", "The voice channel to move them to"),
    )
    permission_scope = "voice_channel"

    async def run(self, call: HandlerCall) -> Outcome:
        member: discord.Member = call.args["target"]
        channel = call.args["channel"]
        if member.voice is None or member.voice.channel is None:
            return Outcome.not_found(f"**{member.display_name}** is not in a voice channel.")
        if member.voice.channel == channel:
            return Outcome.ok(f"**{member.display_name}** is already in **{channel.name}**.")
        # Whatever the gates say: nobody is moved into a channel they cannot see or join.
        perms = channel.permissions_for(member)
        if not (perms.view_channel and perms.connect):
            return Outcome.failed(f"**{member.display_name}** cannot see or join **{channel.name}**.")
        try:
            await member.move_to(channel, reason=_reason(call.ctx))
        except discord.Forbidden:
            return Outcome.failed(f"Discord refused to move **{member.display_name}** (permissions).")
        except discord.HTTPException as e:
            return Outcome.failed(f"Discord error while moving **{member.display_name}**: {e.text or e.status}")
        return Outcome.ok(f"Moved **{member.display_name}** to **{channel.name}**.")


@register_handler
class SendDmHandler(CommandHandler):
    """Private message with text chosen by the character."""

    name = "send_dm"
    arguments = (
        Arg("target", "member", "The member to message", scope="guild"),
        Arg("text", "text", "What the message says"),
    )

    class Params(HandlerParams):
        template: str = "{text}"          # may also use {sender} (who asked) and {bot} (the character's name)
        max_length: int = Field(500, ge=1, le=1900)

        @field_validator("template")
        @classmethod
        def _fields(cls, v: str) -> str:
            used = {f for _, f, _, _ in string.Formatter().parse(v) if f}
            if not used <= {"sender", "bot", "text"} or "text" not in used:
                raise ValueError("template must use {text} and may use {sender} and {bot}, nothing else")
            return v

    async def run(self, call: HandlerCall) -> Outcome:
        member: discord.Member = call.args["target"]
        text = discord.utils.escape_mentions(call.args["text"].strip())[: self.params.max_length]
        if member.bot:
            return Outcome.failed("Bots cannot be messaged.")
        if not text:
            return Outcome.failed("The message is empty.")
        bot_name = call.ctx.bot.characters.active.name  # type: ignore[attr-defined]
        body = self.params.template.format(sender=call.ctx.actor.display_name, bot=bot_name, text=text)
        try:
            await member.send(body, allowed_mentions=_NO_MENTIONS)
        except discord.Forbidden:
            return Outcome.failed(f"**{member.display_name}** does not accept direct messages.")
        except discord.HTTPException as e:
            return Outcome.failed(f"Could not send the message: {e.text or e.status}")
        return Outcome.ok(f"Message sent to **{member.display_name}**.")


@register_handler
class SendMessageHandler(CommandHandler):
    """A message in a text channel, written by the character."""

    name = "send_message"
    arguments = (
        Arg("channel", "channel", "The text channel to post in"),
        Arg("text", "text", "What to post"),
    )

    class Params(HandlerParams):
        max_length: int = Field(1800, ge=1, le=1990)

    def speaker_access_problem(self, ctx: CommandContext, args: dict) -> str | None:
        perms = args["channel"].permissions_for(ctx.actor)
        if not (perms.view_channel and perms.send_messages):
            return f"{ctx.actor.display_name} cannot write in #{args['channel'].name}."
        return None

    async def run(self, call: HandlerCall) -> Outcome:
        channel = call.args["channel"]
        text = discord.utils.escape_mentions(call.args["text"].strip())[: self.params.max_length]
        if not text:
            return Outcome.failed("The message is empty.")
        try:
            await channel.send(text, allowed_mentions=_NO_MENTIONS)
        except discord.Forbidden:
            return Outcome.failed(f"I cannot write in **#{channel.name}**.")
        except discord.HTTPException as e:
            return Outcome.failed(f"Could not post the message: {e.text or e.status}")
        return Outcome.ok(f"Posted in **#{channel.name}**.")
