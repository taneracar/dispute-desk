from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import domain as dm
from app import service
from app.db import dispute_events, installments

C1 = {"X-Actor": "consumer:c_1"}
M1 = {"X-Actor": "merchant:m_1"}
M2 = {"X-Actor": "merchant:m_2"}
AG = {"X-Actor": "agent:sam"}
OPEN = {"reason": "item_not_received", "amount_cents": 5000, "description": "never arrived"}


def open_case(client, body=OPEN, headers=C1, loan="ln_1"):
    r = client.post(f"/api/loans/{loan}/disputes", json=body, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def act(client, case, action, headers, **payload):
    return client.post(
        f"/api/disputes/{case['id']}/actions/{action}",
        json={"expected_version": case["version"], **payload},
        headers=headers,
    )


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_requests_need_an_actor(client):
    assert client.get("/api/disputes").status_code == 401
    assert client.get("/api/disputes", headers={"X-Actor": "root"}).status_code == 401
    assert client.get("/api/disputes", headers={"X-Actor": "system:x"}).status_code == 403


def test_full_flow_evidence_info_response_decision(client, clock):
    case = open_case(client)
    assert case["state"] == "awaiting_merchant"
    assert case["respond_by"] == "2026-12-17"
    assert case["business_days_left"] == 10
    assert [i["status"] for i in case["loan"]["installments"]] == ["paid", "on_hold", "on_hold", "on_hold"]
    assert case["allowed_actions"] == ["withdraw"]

    merchant_view = client.get(f"/api/disputes/{case['id']}", headers=M1).json()
    assert merchant_view["allowed_actions"] == ["accept", "submit_evidence"]
    case = act(client, merchant_view, "submit_evidence", M1, text="signed delivery receipt").json()
    assert case["state"] == "under_review"

    clock.advance(days=1)
    case = act(client, case, "request_info", AG, question="photo of the mailbox?").json()
    assert case["state"] == "awaiting_consumer"
    case = act(client, case, "respond", C1, text="attached").json()
    case = act(client, case, "decide", AG, outcome="partial", credit_cents=2000, note="split the difference").json()

    assert case["state"] == "resolved_partial"
    assert (case["credited_cents"], case["refund_cents"]) == (2000, 0)
    assert [i["amount_cents"] for i in case["loan"]["installments"]] == [2500, 2500, 2500, 500]
    assert [e["type"] for e in case["events"]] == [
        "dispute_opened",
        "evidence_submitted",
        "info_requested",
        "consumer_responded",
        "resolved",
    ]
    assert "installments_before" not in case["events"][0]["data"]
    assert case["allowed_actions"] == ["add_note"]


def test_merchants_only_see_their_own_cases(client):
    case = open_case(client)
    assert client.get(f"/api/disputes/{case['id']}", headers=M2).status_code == 404
    assert act(client, case, "accept", M2).status_code == 404
    assert client.get("/api/disputes", headers=M2).json() == []
    assert [d["id"] for d in client.get("/api/disputes", headers=M1).json()] == [case["id"]]


def test_consumer_cannot_open_on_someone_elses_loan(client):
    r = client.post("/api/loans/ln_2/disputes", json=OPEN, headers=C1)
    assert r.status_code == 404
    assert client.post("/api/loans/nope/disputes", json=OPEN, headers=C1).status_code == 404
    assert client.post("/api/loans/ln_1/disputes", json=OPEN, headers=M1).status_code == 403


def test_wrong_role_and_wrong_state(client):
    case = open_case(client)
    r = act(client, case, "decide", C1, outcome="consumer", note="me")
    assert (r.status_code, r.json()["error"]) == (403, "forbidden")
    r = act(client, case, "decide", AG, outcome="consumer", note="early")
    assert (r.status_code, r.json()["error"], r.json()["state"]) == (409, "invalid_transition", "awaiting_merchant")
    assert act(client, case, "teleport", AG).status_code == 404


def test_one_open_dispute_per_loan_until_it_closes(client):
    case = open_case(client)
    r = client.post("/api/loans/ln_1/disputes", json=OPEN, headers=C1)
    assert (r.status_code, r.json()["error"]) == (409, "active_dispute_exists")
    act(client, case, "withdraw", C1)
    open_case(client)  # allowed again once the first one ended


def test_stale_version_is_rejected_and_nothing_is_written(client, engine):
    case = open_case(client)
    act(client, case, "add_note", AG, text="first look")
    r = act(client, case, "add_note", AG, text="written from a stale tab")
    assert r.status_code == 409
    assert r.json() == {
        "error": "version_conflict",
        "message": "someone else changed this dispute; reload and retry",
        "current_version": 2,
    }
    with engine.connect() as conn:
        assert len(service.load_events(conn, case["id"])) == 2


def test_expected_version_is_required(client):
    case = open_case(client)
    r = client.post(f"/api/disputes/{case['id']}/actions/withdraw", json={}, headers=C1)
    assert r.status_code == 422
    r = client.post(f"/api/disputes/{case['id']}/actions/withdraw", json={"expected_version": "1"}, headers=C1)
    assert r.status_code == 422


def test_idempotent_open_returns_the_same_case(client, engine):
    h = {**C1, "Idempotency-Key": "open-123"}
    first = client.post("/api/loans/ln_1/disputes", json=OPEN, headers=h)
    again = client.post("/api/loans/ln_1/disputes", json=OPEN, headers=h)
    assert first.status_code == again.status_code == 201
    assert again.json()["id"] == first.json()["id"]
    assert again.headers["Idempotent-Replayed"] == "true"
    other = client.post("/api/loans/ln_1/disputes", json={**OPEN, "amount_cents": 1}, headers=h)
    assert (other.status_code, other.json()["error"]) == (422, "idempotency_key_reused")


def test_idempotent_action_replays_instead_of_failing_on_version(client):
    case = open_case(client)
    h = {**AG, "Idempotency-Key": "note-1"}
    body = {"expected_version": 1, "text": "hello"}
    first = client.post(f"/api/disputes/{case['id']}/actions/add_note", json=body, headers=h)
    again = client.post(f"/api/disputes/{case['id']}/actions/add_note", json=body, headers=h)
    assert first.status_code == again.status_code == 200
    assert again.json() == first.json()
    assert len(again.json()["events"]) == 2


def test_idempotency_keys_are_scoped_per_actor(client):
    case = open_case(client)
    h1 = {**AG, "Idempotency-Key": "k"}
    h2 = {"X-Actor": "agent:kim", "Idempotency-Key": "k"}
    client.post(f"/api/disputes/{case['id']}/actions/add_note", json={"expected_version": 1, "text": "a"}, headers=h1)
    r = client.post(
        f"/api/disputes/{case['id']}/actions/add_note", json={"expected_version": 2, "text": "b"}, headers=h2
    )
    assert r.status_code == 200
    assert len(r.json()["events"]) == 3


def test_failed_requests_do_not_burn_the_key(client):
    case = open_case(client)
    h = {**AG, "Idempotency-Key": "retry-me"}
    bad = client.post(
        f"/api/disputes/{case['id']}/actions/add_note", json={"expected_version": 9, "text": "x"}, headers=h
    )
    assert bad.status_code == 409
    ok = client.post(
        f"/api/disputes/{case['id']}/actions/add_note", json={"expected_version": 9, "text": "x"}, headers=h
    )
    assert ok.status_code == 409  # same request, still stale, still not stored
    good = client.post(
        f"/api/disputes/{case['id']}/actions/add_note", json={"expected_version": 1, "text": "x"}, headers=h
    )
    assert good.status_code == 200


def test_sweep_resolves_silent_merchant_for_consumer(client, clock, engine):
    case = open_case(client)
    assert client.post("/api/system/sweep", headers=AG).json() == {"resolved": []}
    assert client.post("/api/system/sweep", headers=M1).status_code == 403

    clock.now = datetime(2026, 12, 17, 23, 59, tzinfo=UTC)
    assert client.post("/api/system/sweep", headers=AG).json() == {"resolved": []}
    clock.now += timedelta(minutes=2)
    assert act(client, case, "accept", M1).json()["error"] == "deadline_passed"
    assert client.post("/api/system/sweep", headers=AG).json() == {"resolved": [case["id"]]}

    view = client.get(f"/api/disputes/{case['id']}", headers=C1).json()
    assert view["state"] == "resolved_consumer"
    assert view["events"][-1]["actor"] == "system:sweeper"
    assert view["events"][-1]["data"]["cause"] == "merchant_no_response"
    assert view["credited_cents"] == 5000
    assert client.post("/api/system/sweep", headers=AG).json() == {"resolved": []}


def test_list_orders_by_urgency_and_filters(client, clock):
    a = open_case(client)
    clock.advance(days=1)
    b = open_case(client, headers={"X-Actor": "consumer:c_2"}, loan="ln_2")
    act(client, a, "withdraw", C1)
    ids = [d["id"] for d in client.get("/api/disputes", headers=AG).json()]
    assert ids == [b["id"], a["id"]]  # closed cases sink
    assert [d["id"] for d in client.get("/api/disputes?state=open", headers=AG).json()] == [b["id"]]
    assert [d["id"] for d in client.get("/api/disputes?state=withdrawn", headers=AG).json()] == [a["id"]]
    assert client.get("/api/disputes?state=nonsense", headers=AG).status_code == 422


def test_database_projection_equals_replay_of_stored_events(client, engine, clock):
    case = open_case(client, body={**OPEN, "amount_cents": 7000})
    clock.advance(days=3)
    case = act(client, case, "submit_evidence", M1, text="proof").json()
    clock.advance(days=4)
    case = act(client, case, "decide", AG, outcome="consumer", note="carrier lost it").json()
    with engine.connect() as conn:
        dispute, _ = service.load_dispute(conn, case["id"])
        loan = service.load_loan(conn, "ln_1").loan
        events = service.load_events(conn, case["id"])
        seqs = conn.execute(select(dispute_events.c.seq).where(dispute_events.c.dispute_id == case["id"])).scalars()
        assert sorted(seqs) == [1, 2, 3]
        held = conn.execute(select(installments.c.status).where(installments.c.status == "on_hold")).scalars().all()
        assert held == []
    assert dm.replay(loan, events, case["id"]) == (dispute, loan)


def test_concurrent_writer_loses_on_event_sequence(client, engine, clock):
    """Simulate a second writer that read the same version: the PK on (dispute_id, seq) rejects it."""
    case = open_case(client)
    with engine.connect() as conn:
        stale, _ = service.load_dispute(conn, case["id"])
    act(client, case, "add_note", AG, text="winner")
    try:
        with engine.begin() as conn:
            loan = service.load_loan(conn, "ln_1").loan
            events = dm.decide(stale, dm.Actor("agent", "kim"), "add_note", {"text": "loser"}, clock())
            service._commit(conn, stale, loan, events)
        raise AssertionError("stale commit should fail")
    except dm.DomainError as e:
        assert e.code == "version_conflict"
    with engine.connect() as conn:
        assert [e.data.get("text") for e in service.load_events(conn, case["id"])][1:] == ["winner"]


def test_loans_are_scoped(client):
    assert [x["id"] for x in client.get("/api/loans", headers=C1).json()] == ["ln_1"]
    assert [x["id"] for x in client.get("/api/loans", headers=AG).json()] == ["ln_1", "ln_2"]
    assert client.get("/api/loans", headers=M2).json()[0]["disputable_cents"] == 10_000
