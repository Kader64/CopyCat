"""Pipeline of one accepted voice request, after STT and the wake word:

    system prompt (persona + what the speaker may ask for) -> Replier (ONE streamed LLM call)
        speech  -> TTS -> playback
        [TAGS]  -> ActionRunner, triggered at their moment of the speech, one after another

Everything runs while the session is deaf (half-duplex), so an action can never be triggered by the
bot's own voice. The result is remembered: what was said, which actions ran and which did not.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from copycat.brain.llm import ChatMessage
from copycat.brain.memory import ConversationMemory
from copycat.brain.prompt import build_system_prompt
from copycat.brain.replier import Replier, ReplyRequest, ReplyResult, SpeechStream
from copycat.brain.reply_state import ReplyState
from copycat.commands.models import CommandContext
from copycat.commands.runner import ActionRunner

if TYPE_CHECKING:
    from copycat.characters.models import Character
    from copycat.commands import CommandSystem

log = logging.getLogger(__name__)


class VoiceRequestPipeline:
    def __init__(self, replier: Replier, commands: CommandSystem):
        self.replier, self.commands = replier, commands

    async def run(
        self,
        req: ReplyRequest,
        character: Character,
        memory: ConversationMemory,
        open_stream: Callable[[], Awaitable[SpeechStream]],
        state: ReplyState,
    ) -> ReplyResult:
        ctx = req.context if isinstance(req.context, CommandContext) else None
        actions_block = await self.commands.actions_prompt(ctx) if ctx else None
        system = build_system_prompt(character, actions_block)
        log.debug("System prompt built | chars=%d\n%s", len(system), system)
        cfg = self.commands.cfg
        req.break_s = memory.break_before(req.at)
        user_msg = req.message()
        runner = ActionRunner(self.commands, ctx, state)
        runner.start()
        handed_over = False
        try:
            result = await self.replier.reply(
                req, system, character.voice_id, memory.history(), open_stream, runner, state,
                allowed_actions=self.commands.action_names if actions_block else (),
                max_actions=cfg.max_actions_per_reply, data_actions=self.commands.data_action_names,
                max_reads=cfg.history_reads_per_reply,
            )
            if result.ok:
                remembered = state.text()
                memory.add_turn(user_msg, ChatMessage.from_assistant(remembered))

                async def corrected() -> None:
                    """Late actions may have failed or been cancelled: what is remembered must match what happened."""
                    text = state.text()
                    if text != remembered and memory.update_assistant(user_msg, ChatMessage.from_assistant(text)):
                        await memory.save()

                if ctx is not None and runner.pending:
                    # The character has finished speaking. Listening resumes now; the rest (after a WAIT, join, leave)
                    # carries on in the background.
                    self.commands.background.adopt(runner, ctx.guild.id, corrected)
                    handed_over = True
        finally:
            if not handed_over:
                await runner.stop()
        return result
