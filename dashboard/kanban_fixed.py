"""The board's four fixed lanes and the one-time migration to them.

The lane set is Scouting -> Building -> Proving -> Shipped. A board created
before this rule is merged into it once, keeping every card id, its content,
relationships and archive state, and each merged group's first lane id. The
database is backed up beside itself before the merge; a restart is a no-op.
"""

import sqlite3
from datetime import datetime

from . import config, db
from .dates import now_iso

FIXED_LANES = ("Scouting", "Building", "Proving", "Shipped")

# Approved 2026-12-30 mapping from the legacy board lanes to the fixed set.
LEGACY_LANE_MAP = {
    "backlog": "Scouting",
    "to do": "Scouting",
    "in progress": "Building",
    "blocked": "Building",
    "waiting for command": "Proving",
    "done": "Shipped",
}


def _lane_rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM kanban_lane ORDER BY position, id")]


def _fixed_lane_state(conn):
    """True when the board already has exactly the four fixed lanes in order."""
    rows = _lane_rows(conn)
    names = [r["name"] for r in rows]
    positions = [r["position"] for r in rows]
    return names == list(FIXED_LANES) and positions == list(range(len(FIXED_LANES)))


def _target_for_lane(name):
    """Fixed lane a source lane merges into; an unknown lane falls to Scouting."""
    key = " ".join(name.split()).casefold()
    fixed = {lane.casefold(): lane for lane in FIXED_LANES}
    if key in fixed:
        return fixed[key]
    return LEGACY_LANE_MAP.get(key, FIXED_LANES[0])


def _backup_db(conn):
    """Copy the database beside itself before a destructive migration."""
    src = config.DB_PATH
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = src.parent / f"{src.stem}.backup-pre-fixed-lanes-{stamp}.db"
    suffix = 1
    while dest.exists():
        dest = src.parent / f"{src.stem}.backup-pre-fixed-lanes-{stamp}-{suffix}.db"
        suffix += 1
    target = sqlite3.connect(str(dest))
    try:
        conn.backup(target)
    finally:
        target.close()
    return dest


def _apply_fixed_lane_migration(conn):
    """Merge the existing lanes into the fixed set, keeping cards and their ids."""
    rows = _lane_rows(conn)
    stamp = now_iso()
    groups = {name: [] for name in FIXED_LANES}
    for row in rows:
        groups[_target_for_lane(row["name"])].append(row)
    for index, name in enumerate(FIXED_LANES):
        group = groups[name]
        if not group:
            conn.execute(
                "INSERT INTO kanban_lane (name, position, created_at, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (name, index, stamp, stamp),
            )
            continue
        keeper = group[0]
        keeper_id = keeper["id"]
        ordered = []
        for row in group:
            ordered.extend(
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM kanban_card WHERE lane_id = ?"
                    " AND archived_at IS NULL AND parent_id IS NULL ORDER BY position, id",
                    (row["id"],),
                )
            )
        for row in group[1:]:
            conn.execute(
                "UPDATE kanban_card SET lane_id = ? WHERE lane_id = ?",
                (keeper_id, row["id"]),
            )
            conn.execute("DELETE FROM kanban_lane WHERE id = ?", (row["id"],))
        conn.execute(
            "UPDATE kanban_lane SET name = ?, position = ?, updated_at = ? WHERE id = ?",
            (name, index, stamp, keeper_id),
        )
        conn.executemany(
            "UPDATE kanban_card SET position = ? WHERE id = ?",
            [(i, cid) for i, cid in enumerate(ordered)],
        )


def migrate_fixed_lanes():
    """Idempotent move to the four fixed lanes.

    Returns ``None`` when the board is already fixed. Otherwise backs up the
    database, then merges every legacy lane into the fixed set in one
    transaction: card ids, content, relationships and archive state are kept,
    and each group's first lane keeps its id. Safe to call on every startup.
    """
    conn = db.connect()
    try:
        if _fixed_lane_state(conn):
            return None
        backup = _backup_db(conn)
        with conn:
            _apply_fixed_lane_migration(conn)
        return {"backup": str(backup)}
    finally:
        conn.close()
