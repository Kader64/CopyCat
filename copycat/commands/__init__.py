"""Text commands and the actions a character performs while talking.

Entry point: ``CommandSystem``. Definitions live in ``config/commands.yaml``, spoken names in ``config/people.yaml``.
"""

from copycat.commands.system import CommandSystem

__all__ = ["CommandSystem"]
