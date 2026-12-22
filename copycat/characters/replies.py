"""The chat lines every character needs (answers of the text commands) and how they are written.

Each key has a neutral default (used when nothing else exists), a hint for the LLM describing the
situation, and the placeholders a line must keep. To write the lines by hand, lock ``replies.json``
(see ``builder.py``).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ReplyKey:
    default: str
    situation: str
    placeholders: tuple[str, ...] = ()


REPLY_KEYS: dict[str, ReplyKey] = {
    "joined": ReplyKey("I joined **{channel}**.", "you just joined the voice channel {channel} because someone asked", ("channel",)),
    "left": ReplyKey("Leaving the voice channel.", "you are leaving the voice channel because someone asked"),
    "not_in_voice": ReplyKey("Join a voice channel first.", "someone asked you to join them but they are not in any voice channel"),
    "busy": ReplyKey("I'm already in a voice channel on {server}.", "you cannot join because you are already in a voice conversation on another server, called {server}", ("server",)),
    "loading": ReplyKey("I'm still loading. Give me a minute.", "someone asked you to join before you had finished waking up"),
    "cleared": ReplyKey("Memory cleared.", "your memories of past conversations were just wiped"),
    "stopped": ReplyKey("Stopped.", "someone just cut you off in the middle of speaking"),
    "nothing_to_stop": ReplyKey("I wasn't saying anything.", "someone told you to stop, but you were not saying anything"),
    "cloned": ReplyKey("I am now **{name}**.", "you have just taken on a new identity and introduce yourself in one line", ("name",)),
}
