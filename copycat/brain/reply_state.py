"""What happened during one reply: the words spoken and the actions run, in order.

It is the source of the memory entry: the bot should remember what it said *and* what it really did,
including actions that failed (silently, nobody is told) and replies that someone interrupted.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from copycat.brain.prompt import INTERRUPTED_NOTE, NOT_DONE_NOTE
from copycat.brain.tags import ActionTag


@dataclass(slots=True)
class ActionSegment:
    tag: ActionTag
    done: bool = False        # carried out (or tried): the outcome is known
    failure: str = ""         # why it did not happen; empty = success

    def render(self) -> str:
        return self.tag.render(note=NOT_DONE_NOTE.format(reason=self.failure) if self.failure else "")


@dataclass(slots=True)
class ReplyState:
    segments: list[str | ActionSegment] = field(default_factory=list)

    def add_text(self, text: str) -> None:
        self.segments.append(text)

    def add_action(self, tag: ActionTag) -> ActionSegment:
        seg = ActionSegment(tag)
        self.segments.append(seg)
        return seg

    def attach(self, segment: ActionSegment) -> None:
        """Adds a segment created elsewhere (a reading whose result arrives later)."""
        self.segments.append(segment)

    @property
    def has_content(self) -> bool:
        return bool(self.segments)

    def text(self) -> str:
        """The reply as remembered: speech with the tags in place (failed ones annotated)."""
        return " ".join(s if isinstance(s, str) else s.render() for s in self.segments).strip()

    def interrupted_text(self, by: str) -> str:
        """An interrupted reply is not remembered; only the actions that already ran and the interruption are."""
        done = [s.render() for s in self.segments if isinstance(s, ActionSegment) and s.done]
        return " ".join([*done, INTERRUPTED_NOTE.format(by=by)])
