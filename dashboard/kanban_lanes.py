"""Kanban lane rules: the board's four lanes are fixed and immutable.

The lanes (Scouting -> Building -> Proving -> Shipped) cannot be added to,
renamed, reordered, or deleted through any interface. Cards still move freely
between them (``kanban.update_card``) and a lane's cards can still be archived
(``kanban.archive_lane``); only the lane set itself is frozen.
"""

from .kanban import KanbanError
from .kanban_fixed import FIXED_LANES


def _fixed_lanes_error():
    return KanbanError(
        "board lanes are fixed ("
        + ", ".join(FIXED_LANES)
        + "); lanes cannot be added, renamed, reordered, or deleted",
        403,
    )


def create_lane(name, position=None):
    raise _fixed_lanes_error()


def update_lane(ref, name=None, position=None):
    raise _fixed_lanes_error()


def delete_lane(ref, force=False, target=None):
    raise _fixed_lanes_error()
