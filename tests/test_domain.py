from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app import domain as dm

T0 = datetime(2026, 12, 3, 17, tzinfo=UTC)  # Thursday
CONSUMER = dm.Actor("consumer", "c_1")
MERCHANT = dm.Actor("merchant", "m_1")
AGENT = dm.Actor("agent", "sam")


def make_loan(amounts=(2500, 2500, 2500, 2500), paid=1) -> dm.Loan:
    insts = tuple(
        dm.Installment(n + 1, date(2026, 12, 3) + timedelta(days=14 * n), a, "paid" if n < paid else "scheduled")
        for n, a in enumerate(amounts)
    )
    return dm.Loan("ln_1", "m_1", "c_1", insts)


def opened(amount=7500, loan=None, at=T0):
    loan = loan or make_loan()
    ev = dm.open_dispute(
        loan, CONSUMER, {"reason": "item_not_received", "amount_cents": amount, "description": "x"}, at
    )
    d, loan2 = dm.evolve(None, loan, ev, "dsp_1")
    return d, loan2, [ev]


def run(d, loan, events, actor, action, payload=None, at=T0):
    new_events = dm.decide(d, actor, action, payload or {}, at)
    for ev in new_events:
        d, loan = dm.evolve(d, loan, ev)
    return d, loan, events + new_events


# --- opening ---------------------------------------------------------------------------


def test_opening_holds_every_unpaid_installment_and_sets_a_10_business_day_window():
    d, loan, _ = opened()
    assert d.state is dm.State.AWAITING_MERCHANT
    assert d.respond_by == date(2026, 12, 17)
    assert [i.status for i in loan.installments] == ["paid", "on_hold", "on_hold", "on_hold"]


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"reason": "bogus", "amount_cents": 100, "description": "x"}, "validation"),
        ({"reason": "charged_twice", "amount_cents": 0, "description": "x"}, "validation"),
        ({"reason": "charged_twice", "amount_cents": 10_001, "description": "x"}, "validation"),
        ({"reason": "charged_twice", "amount_cents": 99.5, "description": "x"}, "validation"),
        ({"reason": "charged_twice", "amount_cents": True, "description": "x"}, "validation"),
        ({"reason": "charged_twice", "amount_cents": 100, "description": "   "}, "validation"),
        ({"reason": "charged_twice", "amount_cents": 100, "description": "x" * 2001}, "validation"),
    ],
)
def test_open_validation(payload, code):
    with pytest.raises(dm.DomainError) as e:
        dm.open_dispute(make_loan(), CONSUMER, payload, T0)
    assert e.value.code == code


def test_only_the_borrower_opens_and_strangers_see_not_found():
    payload = {"reason": "charged_twice", "amount_cents": 100, "description": "x"}
    with pytest.raises(dm.DomainError) as e:
        dm.open_dispute(make_loan(), MERCHANT, payload, T0)
    assert e.value.code == "forbidden"
    with pytest.raises(dm.DomainError) as e:
        dm.open_dispute(make_loan(), dm.Actor("consumer", "c_other"), payload, T0)
    assert e.value.code == "not_found"


# --- transition table ------------------------------------------------------------------

PAYLOADS = {
    "accept": {},
    "submit_evidence": {"text": "proof"},
    "request_info": {"question": "receipt?"},
    "respond": {"text": "here"},
    "decide": {"outcome": "merchant", "note": "n"},
    "withdraw": {},
    "add_note": {"text": "n"},
}
ACTOR_FOR = {"merchant": MERCHANT, "consumer": CONSUMER, "agent": AGENT}


def reach(state: dm.State):
    d, loan, evs = opened()
    path = {
        dm.State.AWAITING_MERCHANT: [],
        dm.State.UNDER_REVIEW: [(MERCHANT, "submit_evidence")],
        dm.State.AWAITING_CONSUMER: [(MERCHANT, "submit_evidence"), (AGENT, "request_info")],
        dm.State.RESOLVED_CONSUMER: [(MERCHANT, "accept")],
        dm.State.RESOLVED_MERCHANT: [(MERCHANT, "submit_evidence"), (AGENT, "decide")],
        dm.State.WITHDRAWN: [(CONSUMER, "withdraw")],
    }[state]
    for actor, action in path:
        d, loan, evs = run(d, loan, evs, actor, action, PAYLOADS[action])
    assert d.state is state
    return d, loan, evs


REACHABLE = [s for s in dm.State if s is not dm.State.RESOLVED_PARTIAL]


@pytest.mark.parametrize("state", REACHABLE)
@pytest.mark.parametrize("action", list(dm.ACTIONS))
@pytest.mark.parametrize("role", ["merchant", "consumer", "agent"])
def test_every_role_action_state_combination_follows_the_table(state, action, role):
    d, _, _ = reach(state)
    roles, states = dm.ACTIONS[action]
    actor = ACTOR_FOR[role]
    if role in roles and state in states:
        assert dm.decide(d, actor, action, PAYLOADS[action], T0)
        assert action in dm.allowed_actions(d, actor)
    else:
        with pytest.raises(dm.DomainError) as e:
            dm.decide(d, actor, action, PAYLOADS[action], T0)
        assert e.value.code == ("forbidden" if role not in roles else "invalid_transition")
        assert action not in dm.allowed_actions(d, actor)


def test_other_merchant_cannot_see_or_act():
    d, _, _ = opened()
    other = dm.Actor("merchant", "m_2")
    assert dm.allowed_actions(d, other) == []
    with pytest.raises(dm.DomainError) as e:
        dm.decide(d, other, "accept", {}, T0)
    assert e.value.code == "not_found"


def test_unknown_action():
    d, _, _ = opened()
    with pytest.raises(dm.DomainError) as e:
        dm.decide(d, AGENT, "refund_everything", {}, T0)
    assert e.value.code == "unknown_action"


# --- deadlines -------------------------------------------------------------------------


def test_merchant_can_answer_on_the_last_day_but_not_after():
    d, _, _ = opened()
    last_day = datetime(2026, 12, 17, 23, 59, tzinfo=UTC)
    assert dm.decide(d, MERCHANT, "accept", {}, last_day)
    with pytest.raises(dm.DomainError) as e:
        dm.decide(d, MERCHANT, "accept", {}, last_day + timedelta(minutes=1))
    assert e.value.code == "deadline_passed"


def test_expire_resolves_for_consumer_when_merchant_is_silent():
    d, loan, _ = opened()
    assert dm.expire(d, datetime(2026, 12, 17, 23, tzinfo=UTC)) == []
    [ev] = dm.expire(d, datetime(2026, 12, 18, 0, 1, tzinfo=UTC))
    assert ev.data == {"outcome": "consumer", "credit_cents": 7500, "cause": "merchant_no_response", "note": ""}


def test_expire_resolves_for_merchant_when_consumer_is_silent():
    d, loan, _ = reach(dm.State.AWAITING_CONSUMER)
    [ev] = dm.expire(d, T0 + timedelta(days=30))
    assert ev.data["outcome"] == "merchant"
    assert ev.data["cause"] == "consumer_no_response"


def test_expire_ignores_states_nobody_is_waiting_in():
    for state in (dm.State.UNDER_REVIEW, dm.State.WITHDRAWN, dm.State.RESOLVED_CONSUMER):
        d, _, _ = reach(state)
        assert dm.expire(d, T0 + timedelta(days=365)) == []


# --- money -----------------------------------------------------------------------------


def test_full_consumer_win_credits_the_tail_first():
    d, loan, evs = opened(amount=4000)
    d, loan, _ = run(d, loan, evs, MERCHANT, "accept")
    assert [(i.amount_cents, i.status) for i in loan.installments] == [
        (2500, "paid"),
        (2500, "scheduled"),
        (1000, "scheduled"),
        (0, "credited"),
    ]
    assert (d.credited_cents, d.refund_cents) == (4000, 0)


def test_credit_larger_than_what_is_unpaid_is_refunded():
    # 3 of 4 paid; disputing the full 10_000 leaves only 2_500 to credit.
    d, loan, evs = opened(amount=10_000, loan=make_loan(paid=3))
    d, loan, _ = run(d, loan, evs, MERCHANT, "accept")
    assert (d.credited_cents, d.refund_cents) == (2500, 7500)
    assert loan.outstanding_cents == 0


def test_partial_decision_validates_credit():
    d, loan, evs = reach(dm.State.UNDER_REVIEW)
    for credit in (0, 7500, -1, "100"):
        with pytest.raises(dm.DomainError):
            dm.decide(d, AGENT, "decide", {"outcome": "partial", "credit_cents": credit, "note": "n"}, T0)
    d, loan, _ = run(d, loan, evs, AGENT, "decide", {"outcome": "partial", "credit_cents": 1234, "note": "n"})
    assert d.state is dm.State.RESOLVED_PARTIAL
    assert d.credited_cents == 1234


def test_decision_requires_a_note():
    d, _, _ = reach(dm.State.UNDER_REVIEW)
    with pytest.raises(dm.DomainError):
        dm.decide(d, AGENT, "decide", {"outcome": "merchant"}, T0)


def test_merchant_win_resumes_payments_shifted_by_the_pause():
    d, loan, evs = opened()
    d, loan, evs = run(d, loan, evs, MERCHANT, "submit_evidence", {"text": "p"}, at=T0 + timedelta(days=2))
    d, loan, _ = run(d, loan, evs, AGENT, "decide", {"outcome": "merchant", "note": "n"}, at=T0 + timedelta(days=9))
    before = make_loan().installments
    assert [i.status for i in loan.installments] == ["paid", "scheduled", "scheduled", "scheduled"]
    assert loan.installments[0].due == before[0].due  # paid ones never move
    assert [i.due - b.due for i, b in zip(loan.installments[1:], before[1:], strict=True)] == [timedelta(days=9)] * 3
    assert sum(i.amount_cents for i in loan.installments) == 10_000


@settings(max_examples=300, deadline=None)
@given(
    amounts=st.lists(st.integers(min_value=1, max_value=500_000), min_size=1, max_size=12),
    paid=st.integers(min_value=0, max_value=12),
    data=st.data(),
)
def test_credit_conservation_property(amounts, paid, data):
    loan = make_loan(tuple(amounts), paid=min(paid, len(amounts)))
    amount = data.draw(st.integers(min_value=1, max_value=loan.disputable_cents))
    d, loan_open, evs = opened(amount=amount, loan=loan)
    outcome = data.draw(st.sampled_from(["consumer", "merchant", "partial"]))
    d, l2, evs = run(d, loan_open, evs, MERCHANT, "submit_evidence", {"text": "p"})
    payload = {"outcome": outcome, "note": "n"}
    if outcome == "partial":
        if amount < 2:
            return
        payload["credit_cents"] = data.draw(st.integers(min_value=1, max_value=amount - 1))
    d, l3, evs = run(d, l2, evs, AGENT, "decide", payload)
    credit = {"consumer": amount, "merchant": 0}.get(outcome, payload.get("credit_cents"))

    # every cent of the credit lands somewhere, exactly once
    assert d.credited_cents + d.refund_cents == credit
    assert loan.outstanding_cents - l3.outstanding_cents == d.credited_cents
    # paid installments are untouched; nothing is left on hold; nothing goes negative
    for before, after in zip(loan.installments, l3.installments, strict=True):
        if before.status == "paid":
            assert after == before
        assert after.status != "on_hold"
        assert after.amount_cents >= 0
        assert (after.amount_cents == 0) == (after.status == "credited") or before.status == "paid"
    # replaying the stream reproduces the same projection
    assert dm.replay(make_loan(), evs, "dsp_1") == (d, l3)


def test_replay_rejects_a_stream_without_its_opening_event():
    _, _, evs = reach(dm.State.UNDER_REVIEW)
    with pytest.raises(ValueError):
        dm.replay(make_loan(), evs[1:], "dsp_1")


def test_version_counts_events():
    d, _, evs = reach(dm.State.AWAITING_CONSUMER)
    assert d.version == len(evs) == 3


def test_actor_parse():
    assert dm.Actor.parse("merchant:m_1") == MERCHANT
    for bad in ("", "boss:x", "agent:", "agent", "agent:" + "x" * 65):
        with pytest.raises(dm.DomainError):
            dm.Actor.parse(bad)


def test_withdraw_releases_holds():
    d, loan, evs = opened()
    d, loan, _ = run(d, loan, evs, CONSUMER, "withdraw", at=T0 + timedelta(days=1))
    assert d.state is dm.State.WITHDRAWN
    assert [i.status for i in loan.installments] == ["paid", "scheduled", "scheduled", "scheduled"]
    assert d.credited_cents == 0
