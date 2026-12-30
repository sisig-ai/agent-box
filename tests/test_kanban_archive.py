"""Kanban archiving: migration, archive-done, per-card archive, visibility."""

import sqlite3

import pytest

from dashboard import kanban

FIXED = ["Scouting", "Building", "Proving", "Shipped"]


def add(client, title, status="Scouting", **extra):
    r = client.post("/api/opsboard/cards", json={"title": title, "status": status, **extra})
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def visible(client, **params):
    return client.get("/api/opsboard", query_string=params).get_json()["cards"]


def test_migration_adds_archived_at_without_data_loss(env):
    """A database created before archiving existed gains the column and keeps its cards."""
    conn = sqlite3.connect(env.data / "briefs.db")
    conn.executescript(
        """
        CREATE TABLE kanban_lane (id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE, position INTEGER NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE kanban_card (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            owner TEXT, lane_id INTEGER NOT NULL REFERENCES kanban_lane(id),
            position INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO kanban_lane VALUES (1, 'Backlog', 0, 't', 't'), (2, 'Done', 1, 't', 't');
        INSERT INTO kanban_card VALUES (7, 'old card', 'Kyle Bot', 2, 0, 't', 't');
        """
    )
    conn.commit()
    conn.close()

    from dashboard import create_app

    client = create_app().test_client()
    create_app()  # a second startup is a no-op
    cards = visible(client)
    assert [(c["id"], c["title"], c["owner"], c["status"]) for c in cards] == [
        (7, "old card", "Kyle Bot", "Shipped")
    ]
    assert cards[0]["archived_at"] is None
    assert [lane["name"] for lane in client.get("/api/opsboard").get_json()["lanes"]] == FIXED


def test_archive_done_hides_shipped_cards(client):
    keep = add(client, "still working", "Building")
    d1 = add(client, "shipped 1", "Shipped")
    d2 = add(client, "shipped 2", "Shipped")
    r = client.post("/api/opsboard/archive-done")
    assert r.status_code == 200
    body = r.get_json()
    assert body["archived"] == 2 and body["ids"] == [d1["id"], d2["id"]]
    assert [c["id"] for c in visible(client)] == [keep["id"]]
    assert [c["id"] for c in client.get("/api/opsboard/cards").get_json()] == [keep["id"]]
    every = visible(client, include_archived="1")
    archived = [c for c in every if c["archived_at"]]
    assert {c["id"] for c in archived} == {d1["id"], d2["id"]}
    listed = client.get("/api/opsboard/archived").get_json()
    assert {c["id"] for c in listed} == {d1["id"], d2["id"]}
    lanes = {lane["name"]: lane for lane in client.get("/api/opsboard").get_json()["lanes"]}
    assert lanes["Shipped"]["card_count"] == 0 and lanes["Shipped"]["archived_count"] == 2
    # nothing left: a second call archives nothing
    again = client.post("/api/opsboard/archive-done").get_json()
    assert again["archived"] == 0 and again["ids"] == []


def test_archive_done_matches_lane_case_insensitively(client):
    add(client, "x", "shipped")
    assert client.post("/api/opsboard/archive-done").get_json()["archived"] == 1


def test_archive_unknown_lane_is_404(client):
    with pytest.raises(kanban.KanbanError) as exc:
        kanban.archive_lane("Nope")
    assert exc.value.status == 404


def test_patch_archive_and_unarchive_keeps_positions_contiguous(client):
    a, b, c = (add(client, n, "Scouting") for n in "abc")
    r = client.patch(f"/api/opsboard/cards/{b['id']}", json={"archived": True})
    assert r.status_code == 200 and r.get_json()["archived_at"]
    scouting = visible(client, status="scouting")
    assert [(x["title"], x["position"]) for x in scouting] == [("a", 0), ("c", 1)]
    # archived cards stay readable by id and editable
    got = client.get(f"/api/opsboard/cards/{b['id']}").get_json()
    assert got["archived_at"] and got["title"] == "b"
    client.patch(f"/api/opsboard/cards/{b['id']}", json={"title": "b2"})
    assert visible(client, status="scouting")[1]["title"] == "c"
    # unarchive appends to the bottom of its lane
    r = client.patch(f"/api/opsboard/cards/{b['id']}", json={"archived": False})
    assert r.get_json()["archived_at"] is None
    scouting = visible(client, status="scouting")
    assert [(x["title"], x["position"]) for x in scouting] == [("a", 0), ("c", 1), ("b2", 2)]
    # unarchive into a lane at a position
    client.patch(f"/api/opsboard/cards/{a['id']}", json={"archived": True})
    client.patch(
        f"/api/opsboard/cards/{a['id']}",
        json={"archived": False, "status": "shipped", "position": 0},
    )
    assert [x["title"] for x in visible(client, status="shipped")] == ["a"]
    assert [(x["title"], x["position"]) for x in visible(client, status="scouting")] == [
        ("c", 0),
        ("b2", 1),
    ]
    assert c["id"]


def test_new_cards_ignore_archived_positions(client):
    add(client, "old", "Shipped")
    client.post("/api/opsboard/archive-done")
    fresh = add(client, "new", "Shipped")
    assert fresh["position"] == 0


def test_archived_must_be_boolean(client):
    card = add(client, "x")
    assert (
        client.patch(f"/api/opsboard/cards/{card['id']}", json={"archived": "yes"}).status_code
        == 400
    )
    assert (
        client.patch(f"/api/opsboard/cards/{card['id']}", json={"archived": 1}).status_code == 400
    )


def test_archived_filters_combine(client):
    add(client, "mine", "Shipped", owner="Zack Bot")
    add(client, "theirs", "Shipped", owner="Kyle Bot")
    client.post("/api/opsboard/archive-done")
    mine = client.get("/api/opsboard/archived", query_string={"owner": "zack bot"}).get_json()
    assert [c["title"] for c in mine] == ["mine"]
    assert visible(client, include_archived="1", owner="kyle bot")[0]["title"] == "theirs"
    assert visible(client, include_archived="0") == []


def test_lane_delete_is_rejected_even_with_only_archived_cards(client):
    add(client, "r", "Proving")
    card = visible(client, status="proving")[0]
    client.patch(f"/api/opsboard/cards/{card['id']}", json={"archived": True})
    assert client.delete("/api/opsboard/lanes/proving").status_code == 403
    moved = client.delete("/api/opsboard/lanes/proving", query_string={"target": "shipped"})
    assert moved.status_code == 403
    still = client.get(f"/api/opsboard/cards/{card['id']}").get_json()
    assert still["status"] == "Proving" and still["archived_at"]
