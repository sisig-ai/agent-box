"""Fixed Kanban lanes: fresh seeding, legacy migration, idempotence, rollback."""

import shutil
import sqlite3

from dashboard import kanban_fixed

FIXED = ["Scouting", "Building", "Proving", "Shipped"]

LEGACY_SCHEMA = """
CREATE TABLE kanban_lane (id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE, position INTEGER NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE kanban_card (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
    owner TEXT, lane_id INTEGER NOT NULL REFERENCES kanban_lane(id),
    position INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    archived_at TEXT, body TEXT NOT NULL DEFAULT '', opname TEXT, parent_id INTEGER);
"""


def seed_legacy(path):
    """Write a legacy board with the six pre-migration lanes and sample cards."""
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_SCHEMA)
    conn.executemany(
        "INSERT INTO kanban_lane (id, name, position, created_at, updated_at)"
        " VALUES (?, ?, ?, 't', 't')",
        [
            (1, "Backlog", 0),
            (2, "To Do", 1),
            (3, "In Progress", 2),
            (7, "Blocked", 3),
            (6, "Waiting for Command", 4),
            (4, "Done", 5),
        ],
    )
    cards = [
        # id, title, owner, lane_id, position, archived_at, body, opname, parent_id
        (10, "b1", "bot", 1, 0, None, "body b1", "Op X", None),
        (11, "b2", "bot", 1, 1, None, "", None, None),
        (12, "b3", "bot", 1, 2, "2026-01-01T00:00:00+08:00", "", None, None),
        (20, "t1", "bot", 2, 0, None, "", None, None),
        (30, "ip1", "bot", 3, 0, None, "", None, None),
        (40, "bl1", "bot", 7, 0, None, "", None, None),
        (50, "w1", "bot", 6, 0, None, "", None, None),
        (51, "w2", "bot", 6, 1, None, "", None, None),
        (52, "w3", "bot", 6, 2, "2026-02-02T00:00:00+08:00", "", None, None),
        (60, "d1", "bot", 4, 0, None, "", None, None),
        (61, "d2", "bot", 4, 1, "2026-03-03T00:00:00+08:00", "", None, None),
        (70, "sub", "bot", 1, 0, None, "", "Op X", 10),
    ]
    conn.executemany(
        "INSERT INTO kanban_card (id, title, owner, lane_id, position, created_at,"
        " updated_at, archived_at, body, opname, parent_id)"
        " VALUES (?, ?, ?, ?, ?, 't', 't', ?, ?, ?, ?)",
        cards,
    )
    conn.commit()
    conn.close()


def fresh_client():
    from dashboard import create_app

    return create_app().test_client()


def test_fresh_board_seeds_fixed_lanes(client):
    lanes = client.get("/api/opsboard/lanes").get_json()
    assert [(lane["name"], lane["position"]) for lane in lanes] == [
        (name, index) for index, name in enumerate(FIXED)
    ]


def test_fresh_card_defaults_to_scouting(client):
    card = client.post("/api/opsboard/cards", json={"title": "x"}).get_json()
    assert card["status"] == "Scouting"


def test_legacy_board_migrates_preserving_everything(env):
    seed_legacy(env.data / "briefs.db")
    client = fresh_client()
    lanes = client.get("/api/opsboard/lanes").get_json()
    assert [lane["name"] for lane in lanes] == FIXED
    # Lane ids are preserved for the keeper of each merged group.
    assert {lane["name"]: lane["id"] for lane in lanes} == {
        "Scouting": 1,
        "Building": 3,
        "Proving": 6,
        "Shipped": 4,
    }
    board = client.get("/api/opsboard").get_json()
    active = [(c["id"], c["status"], c["position"]) for c in board["cards"]]
    assert active == [
        (10, "Scouting", 0),
        (11, "Scouting", 1),
        (20, "Scouting", 2),
        (30, "Building", 0),
        (40, "Building", 1),
        (50, "Proving", 0),
        (51, "Proving", 1),
        (60, "Shipped", 0),
    ]
    # Card content, ids, relationships and archive state are intact.
    b1 = client.get("/api/opsboard/cards/10").get_json()
    assert b1["title"] == "b1" and b1["body"] == "body b1" and b1["opname"] == "Op X"
    assert b1["owner"] == "bot"
    sub = client.get("/api/opsboard/cards/70").get_json()
    assert sub["parent_id"] == 10 and sub["lane_id"] == 1
    archived = {c["id"]: c for c in client.get("/api/opsboard/archived").get_json()}
    assert set(archived) == {12, 52, 61}
    assert archived[12]["status"] == "Scouting"
    assert archived[52]["status"] == "Proving"
    assert archived[61]["status"] == "Shipped"
    assert archived[12]["archived_at"] == "2026-01-01T00:00:00+08:00"
    backups = sorted(env.data.glob("briefs.backup-pre-fixed-lanes-*.db"))
    assert len(backups) == 1


def test_migration_is_idempotent_across_restarts(env):
    seed_legacy(env.data / "briefs.db")
    first = fresh_client()
    lanes_after_first = first.get("/api/opsboard/lanes").get_json()
    cards_after_first = first.get(
        "/api/opsboard", query_string={"include_archived": "1"}
    ).get_json()
    second = fresh_client()  # a restart re-runs init_db
    assert second.get("/api/opsboard/lanes").get_json() == lanes_after_first
    assert (
        second.get("/api/opsboard", query_string={"include_archived": "1"}).get_json()
        == cards_after_first
    )
    assert kanban_fixed.migrate_fixed_lanes() is None
    assert len(list(env.data.glob("briefs.backup-pre-fixed-lanes-*.db"))) == 1


def test_backup_restores_the_pre_migration_board(env):
    seed_legacy(env.data / "briefs.db")
    fresh_client()
    backup = next(env.data.glob("briefs.backup-pre-fixed-lanes-*.db"))
    restored = env.data / "restored.db"
    shutil.copyfile(backup, restored)
    conn = sqlite3.connect(restored)
    try:
        lanes = conn.execute("SELECT name FROM kanban_lane ORDER BY position, id").fetchall()
        cards = conn.execute(
            "SELECT id, lane_id, position, archived_at FROM kanban_card ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    assert [row[0] for row in lanes] == [
        "Backlog",
        "To Do",
        "In Progress",
        "Blocked",
        "Waiting for Command",
        "Done",
    ]
    assert len(cards) == 12
    assert [row for row in cards if row[0] == 12][0][3] == "2026-01-01T00:00:00+08:00"


def test_unknown_lane_falls_into_scouting(env):
    conn = sqlite3.connect(env.data / "briefs.db")
    conn.executescript(LEGACY_SCHEMA)
    conn.execute(
        "INSERT INTO kanban_lane (id, name, position, created_at, updated_at)"
        " VALUES (1, 'Custom Lane', 0, 't', 't')"
    )
    conn.execute(
        "INSERT INTO kanban_card (id, title, owner, lane_id, position, created_at,"
        " updated_at) VALUES (1, 'c', 'bot', 1, 0, 't', 't')"
    )
    conn.commit()
    conn.close()
    client = fresh_client()
    assert [lane["name"] for lane in client.get("/api/opsboard/lanes").get_json()] == FIXED
    card = client.get("/api/opsboard/cards/1").get_json()
    assert card["status"] == "Scouting"
