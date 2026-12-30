"""Kanban API: fixed lanes, card lifecycle, ordering, validation."""

FIXED = ["Scouting", "Building", "Proving", "Shipped"]


def lane_names(client):
    return [lane["name"] for lane in client.get("/api/opsboard").get_json()["lanes"]]


def add(client, title, **extra):
    r = client.post("/api/opsboard/cards", json={"title": title, **extra})
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def titles(client, status):
    cards = client.get("/api/opsboard", query_string={"status": status}).get_json()["cards"]
    return [c["title"] for c in cards]


def test_default_lanes_and_empty_board(client):
    body = client.get("/api/opsboard").get_json()
    assert [lane["name"] for lane in body["lanes"]] == FIXED
    assert [lane["position"] for lane in body["lanes"]] == [0, 1, 2, 3]
    assert body["cards"] == []


def test_create_defaults_to_first_lane(client):
    card = add(client, "  write docs  ")
    assert card["title"] == "write docs"
    assert card["status"] == "Scouting"
    assert card["owner"] is None
    assert card["position"] == 0
    assert card["created_at"] and card["updated_at"]


def test_status_is_case_insensitive(client):
    card = add(client, "x", status="building", owner="hermes")
    assert card["status"] == "Building"
    assert card["owner"] == "hermes"


def test_get_patch_delete_card(client):
    card = add(client, "t")
    assert client.get(f"/api/opsboard/cards/{card['id']}").get_json()["title"] == "t"
    r = client.patch(f"/api/opsboard/cards/{card['id']}", json={"title": "t2", "owner": "kix"})
    assert r.status_code == 200
    assert r.get_json()["title"] == "t2" and r.get_json()["owner"] == "kix"
    r = client.patch(f"/api/opsboard/cards/{card['id']}", json={"owner": None})
    assert r.get_json()["owner"] is None
    assert client.delete(f"/api/opsboard/cards/{card['id']}").status_code == 200
    assert client.get(f"/api/opsboard/cards/{card['id']}").status_code == 404


def test_move_between_lanes_and_reorder(client):
    a, b, c = (add(client, n) for n in "abc")
    assert titles(client, "scouting") == ["a", "b", "c"]
    client.patch(f"/api/opsboard/cards/{c['id']}", json={"position": 0})
    assert titles(client, "scouting") == ["c", "a", "b"]
    moved = client.patch(f"/api/opsboard/cards/{a['id']}", json={"status": "SHIPPED"}).get_json()
    assert moved["status"] == "Shipped" and moved["position"] == 0
    assert titles(client, "scouting") == ["c", "b"]
    client.patch(f"/api/opsboard/cards/{b['id']}", json={"status": "shipped", "position": 0})
    assert titles(client, "shipped") == ["b", "a"]
    positions = [x["position"] for x in client.get("/api/opsboard").get_json()["cards"]]
    assert positions == [0, 0, 1]


def test_filters(client):
    add(client, "a", owner="Hermes")
    add(client, "b", owner="kix", status="Building")
    add(client, "c")
    by_owner = client.get("/api/opsboard", query_string={"owner": "hermes"}).get_json()
    assert [c["title"] for c in by_owner["cards"]] == ["a"]
    assert len(by_owner["lanes"]) == 4
    assert titles(client, "building") == ["b"]
    assert client.get("/api/opsboard", query_string={"status": "nope"}).status_code == 400


def test_validation_errors(client):
    assert client.post("/api/opsboard/cards", json={"title": "  "}).status_code == 400
    assert client.post("/api/opsboard/cards", json={}).status_code == 400
    assert client.post("/api/opsboard/cards", data="x").status_code == 400
    r = client.post("/api/opsboard/cards", json={"title": "x", "status": "Nowhere"})
    assert r.status_code == 400 and "lanes are" in r.get_json()["error"]
    assert client.post("/api/opsboard/cards", json={"title": "x", "bogus": 1}).status_code == 400
    card = add(client, "x")
    url = f"/api/opsboard/cards/{card['id']}"
    assert client.patch(url, json={"position": -1}).status_code == 400
    assert client.patch(url, json={"position": "1"}).status_code == 400
    assert client.patch(url, json={}).status_code == 400
    assert client.patch("/api/opsboard/cards/999", json={"title": "y"}).status_code == 404
    assert client.get("/api/opsboard/cards/abc").status_code == 404


def test_lane_mutations_are_rejected(client):
    assert client.post("/api/opsboard/lanes", json={"name": "Review"}).status_code == 403
    assert client.post("/api/opsboard/lanes", json={"name": "Scouting"}).status_code == 403
    assert client.patch("/api/opsboard/lanes/scouting", json={"name": "QA"}).status_code == 403
    assert client.patch("/api/opsboard/lanes/scouting", json={"position": 3}).status_code == 403
    assert client.delete("/api/opsboard/lanes/scouting").status_code == 403
    forced = client.delete("/api/opsboard/lanes/scouting", query_string={"force": "1"})
    assert forced.status_code == 403
    assert lane_names(client) == FIXED
    positions = [lane["position"] for lane in client.get("/api/opsboard").get_json()["lanes"]]
    assert positions == [0, 1, 2, 3]
    # cards still move freely across the fixed lanes
    card = add(client, "x")
    moved = client.patch(f"/api/opsboard/cards/{card['id']}", json={"status": "Proving"})
    assert moved.status_code == 200 and moved.get_json()["status"] == "Proving"


def test_delete_populated_lane_is_rejected_and_keeps_cards(client):
    a = add(client, "a", status="Building")
    b = add(client, "b", status="Building")
    r = client.delete("/api/opsboard/lanes/Building")
    assert r.status_code == 403
    kept = client.get("/api/opsboard/cards", query_string={"status": "Building"}).get_json()
    assert [c["id"] for c in kept] == [a["id"], b["id"]]
    assert lane_names(client) == FIXED


def test_rename_lane_is_rejected_and_keeps_cards(client):
    card = add(client, "a", status="Shipped")
    r = client.patch("/api/opsboard/lanes/shipped", json={"name": "Done"})
    assert r.status_code == 403
    assert client.get(f"/api/opsboard/cards/{card['id']}").get_json()["status"] == "Shipped"
    assert lane_names(client) == FIXED


def test_kanban_tab_and_docs_served(client):
    # The UI is a Next.js static export served from frontend/out; the board
    # view is #/kanban. The canonical API prefix stays documented in llm.txt.
    assert b"/api/opsboard" in client.get("/llm.txt").data
