"""Characters: persona, voice, wake words, chat lines and avatar, kept in ``characters/<id>/``.

``CharacterBuilder`` turns the basic files into a ready ``Character`` (the loading pipeline),
``CharacterManager`` knows which one is active.
"""

from copycat.characters.manager import CharacterManager
from copycat.characters.models import Character

__all__ = ["Character", "CharacterManager"]
