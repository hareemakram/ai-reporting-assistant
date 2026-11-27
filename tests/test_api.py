import json


def test_health_and_index(client):
    h = client.get("/api/health").json()
    assert h["status"] == "ok" and h["mode"] == "mock" and h["data_range"] == ["2024-11", "2026-10"]
    page = client.get("/")
    assert page.status_code == 200 and "Pulse" in page.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/vendor/chart.umd.min.js").status_code == 200


def test_dashboard(client):
    d = client.get("/api/dashboard").json()
    assert d["latest_month"] == "2026-10" and len(d["tiles"]) == 8
    revenue = d["tiles"][0]
    assert revenue["key"] == "revenue" and len(revenue["spark"]) == 12 and revenue["spark"][-1] == revenue["value"]
    assert len(d["charts"]["revenue_by_region"]["series"]) == 5
    assert len(d["charts"]["regions_latest"]) == 5


def test_suggestions_and_schema(client):
    assert len(client.get("/api/suggestions").json()) >= 6
    names = {t["name"] for t in client.get("/api/schema").json()}
    assert {"monthly_kpis", "sales", "orders", "customers"} <= names


def test_streaming_chat_and_history(client):
    with client.stream("POST", "/api/chat", json={"question": "Revenue by region this year"}) as r:
        assert r.headers["content-type"].startswith("application/x-ndjson")
        events = [json.loads(line) for line in r.iter_lines() if line]
    assert events[0]["type"] == "conversation"
    final = events[-1]
    assert final["type"] == "final" and final["turn"]["id"]
    conv_id = events[0]["id"]

    # Follow-up goes into the same conversation.
    r = client.post("/api/chat/sync", json={"question": "How has revenue trended over the last 12 months?",
                                            "conversation_id": conv_id})
    assert r.status_code == 200 and r.json()["conversation_id"] == conv_id

    convs = client.get("/api/conversations").json()
    assert convs[0]["id"] == conv_id and convs[0]["turn_count"] == 2
    detail = client.get(f"/api/conversations/{conv_id}").json()
    assert [t["question"] for t in detail["turns"]][0] == "Revenue by region this year"

    turn_id = detail["turns"][0]["id"]
    assert client.post(f"/api/turns/{turn_id}/feedback", json={"rating": 1}).json() == {"ok": True}
    assert client.get(f"/api/conversations/{conv_id}").json()["turns"][0]["feedback"] == 1

    assert client.delete(f"/api/conversations/{conv_id}").json() == {"deleted": True}
    assert client.get(f"/api/conversations/{conv_id}").status_code == 404


def test_csv_export(client):
    turn = client.post("/api/chat/sync", json={"question": "Revenue by region this year"}).json()["turn"]
    r = client.get(f"/api/results/{turn['result']['result_id']}.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    lines = r.text.strip().splitlines()
    assert lines[0].startswith("region,revenue") and len(lines) == 6
    assert client.get("/api/results/doesnotexist.csv").status_code == 404


def test_sql_endpoint(client):
    ok = client.post("/api/sql", json={"sql": "SELECT month, SUM(revenue) AS revenue FROM monthly_kpis GROUP BY month"})
    assert ok.status_code == 200 and ok.json()["chart"]["type"] == "line"
    bad = client.post("/api/sql", json={"sql": "DROP TABLE orders"})
    assert bad.status_code == 400 and "read-only" in bad.json()["detail"]


def test_validation(client):
    assert client.post("/api/chat/sync", json={"question": ""}).status_code == 422
    assert client.post("/api/turns/nope/feedback", json={"rating": 1}).status_code == 404
