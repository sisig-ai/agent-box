"""The Ops Board UI exposes fixed lanes and keeps card movement.

Lanes are Scouting, Building, Proving, Shipped. The board has no add, rename,
reorder or delete-lane controls, while drag/drop, the modal lane select, bulk
move and archiving stay available.
"""

from pathlib import Path

BOARD = Path("frontend/src/components/views/kanban-view.tsx").read_text()
MODAL = Path("frontend/src/components/views/kanban/card-modal.tsx").read_text()
API = Path("frontend/src/lib/api.ts").read_text()


def test_board_has_no_lane_mutation_controls():
    for gone in (
        "+ lane",
        "Add a lane",
        "Delete empty lane",
        "kb-lane-del",
        "kb-lane-rename",
        "onRenameLane",
        "onDeleteLane",
        "addLane",
        "patchLane",
        "deleteLane",
        "renameOpen",
    ):
        assert gone not in BOARD, gone
    for gone in ("addLane", "patchLane", "deleteLane"):
        assert gone not in API, gone


def test_board_keeps_card_movement_and_archive():
    assert "opsboardApi.patchCard(id, { status: String(laneId), position })" in BOARD
    assert "onDragStart" in BOARD and "onDrop" in BOARD
    assert "Archive Shipped" in BOARD
    assert "Move to Shipped" in BOARD
    assert "archiveDone" in BOARD
    assert "moveLane" in BOARD
    assert "void patch({ status: e.target.value })" in MODAL
    assert "{lanes.map((lane) => <option" in MODAL


def test_board_archived_cards_render_in_shipped():
    assert "shippedLane" in BOARD
    assert "card.archived_at && shippedLane ? shippedLane.id : card.lane_id" in BOARD


def test_board_has_no_old_lane_names():
    for gone in ('"Done"', '"done"', '"Waiting for Command"', '"waiting for command"'):
        assert gone not in BOARD, gone
    for gone in ("Backlog", "To Do", "In Progress", "Waiting for Command"):
        assert gone not in BOARD, gone
