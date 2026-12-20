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

from copycat.brain.memory import ConversationMemory
from copycat.brain.prompt import build_system_prompt
from copycat.brain.reply_state import ReplyState
from copycat.brain.replier import Replier, ReplyRequest, ReplyResult, SpeechStream
from copycat.brain.llm import ChatMessage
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
        on_first_audio: Callable[[], None] | None = None,
    ) -> ReplyResult:
        ctx = req.context if isinstance(req.context, CommandContext) else None
        actions_block = await self.commands.actions_prompt(ctx) if ctx else None
        system = build_system_prompt(character, actions_block)
        cfg = self.commands.cfg
        runner = ActionRunner(self.commands, ctx, state)
        runner.start()
        try:
            result = await self.replier.reply(
                req, system, character.voice_id, memory.history(), open_stream, runner, state,
                allowed_actions=self.commands.action_names if actions_block else (), on_first_audio=on_first_audio,
                max_actions=cfg.max_actions_per_reply, data_actions=self.commands.data_action_names,
                max_reads=cfg.history_reads_per_reply,
            )
            await runner.drain()
        finally:
            await runner.stop()
        if result.ok:
            memory.add_turn(req.message(), ChatMessage.from_assistant(state.text()))
        return result
