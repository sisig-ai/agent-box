"""Bulk lane move: POST /api/opsboard/move-lane moves cards between fixed lanes."""


def add(client, title, status="Scouting", **extra):
    r = client.post("/api/opsboard/cards", json={"title": title, "status": status, **extra})
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def visible(client, **params):
    return client.get("/api/opsboard", query_string=params).get_json()["cards"]


def move(client, from_name, to_name):
    return client.post("/api/opsboard/move-lane", json={"from": from_name, "to": to_name})


def test_move_lane_appends_cards_to_shipped_in_order(client):
    old = add(client, "already done", "Shipped")
    a, b, c = (add(client, title, "Proving") for title in ("first", "second", "third"))

    r = move(client, "Proving", "Shipped")
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["moved"] == 3
    assert body["ids"] == [a["id"], b["id"], c["id"]]
    assert body["from"] == "Proving" and body["to"] == "Shipped"

    done = visible(client, status="Shipped")
    assert [card["title"] for card in done] == ["already done", "first", "second", "third"]
    assert all(card["archived_at"] is None for card in done)
    assert visible(client, status="Proving") == []
    assert old["id"] == done[0]["id"]


def test_move_lane_matches_names_case_insensitively(client):
    add(client, "x", "Proving")
    r = move(client, "proving", "shipped")
    assert r.status_code == 200 and r.get_json()["moved"] == 1


def test_move_lane_rejects_unknown_source(client):
    r = move(client, "Nowhere", "Shipped")
    assert r.status_code == 404
    assert "no lane named" in r.get_json()["error"]


def test_move_lane_rejects_unknown_target(client):
    r = move(client, "Proving", "Nowhere")
    assert r.status_code == 404
    assert "no lane named" in r.get_json()["error"]


def test_move_lane_rejects_same_lane(client):
    add(client, "x", "Proving")
    r = move(client, "Proving", "Proving")
    assert r.status_code == 400
    assert [card["title"] for card in visible(client, status="Proving")] == ["x"]


def test_move_lane_skips_archived_source_cards(client):
    lanes = {lane["name"]: lane["id"] for lane in client.get("/api/opsboard/lanes").get_json()}
    keep = add(client, "live", "Proving")
    gone = add(client, "archived", "Proving")
    client.patch(f"/api/opsboard/cards/{gone['id']}", json={"archived": True})

    body = move(client, "Proving", "Shipped").get_json()
    assert body["moved"] == 1 and body["ids"] == [keep["id"]]
    assert [card["id"] for card in visible(client, status="Shipped")] == [keep["id"]]
    archived = next(c for c in visible(client, include_archived="1") if c["id"] == gone["id"])
    assert archived["lane_id"] == lanes["Proving"]


def test_move_lane_leaves_other_lanes_untouched(client):
    moving = add(client, "moving", "Proving")
    other = add(client, "elsewhere", "Building")
    body = move(client, "Proving", "Shipped").get_json()
    assert body["ids"] == [moving["id"]]
    assert [card["id"] for card in visible(client, status="Building")] == [other["id"]]
