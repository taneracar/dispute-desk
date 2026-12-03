"""Pure dispute lifecycle: no I/O, no clock, no database.

`decide()` validates a command against the current state and returns events.
`evolve()` folds one event into (dispute, loan). The database only stores
events plus a projection of the fold, so the projection can always be rebuilt
by replaying the events (see `replay`).

All money is integer cents.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any

from app.calendar import add_business_days

MERCHANT_WINDOW_BUSINESS_DAYS = 10
CONSUMER_WINDOW_BUSINESS_DAYS = 7
MAX_TEXT = 2000


class State(StrEnum):
    AWAITING_MERCHANT = "awaiting_merchant"
    UNDER_REVIEW = "under_review"
    AWAITING_CONSUMER = "awaiting_consumer"
    RESOLVED_CONSUMER = "resolved_consumer"
    RESOLVED_MERCHANT = "resolved_merchant"
    RESOLVED_PARTIAL = "resolved_partial"
    WITHDRAWN = "withdrawn"


OPEN_STATES = frozenset({State.AWAITING_MERCHANT, State.UNDER_REVIEW, State.AWAITING_CONSUMER})
WAITING_STATES = frozenset({State.AWAITING_MERCHANT, State.AWAITING_CONSUMER})


class Reason(StrEnum):
    ITEM_NOT_RECEIVED = "item_not_received"
    NOT_AS_DESCRIBED = "not_as_described"
    RETURNED_NOT_REFUNDED = "returned_not_refunded"
    CHARGED_TWICE = "charged_twice"


class Outcome(StrEnum):
    CONSUMER = "consumer"
    MERCHANT = "merchant"
    PARTIAL = "partial"


class DomainError(Exception):
    """A rejected command. `code` is stable and shown to API clients."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


@dataclass(frozen=True)
class Actor:
    role: str  # agent | merchant | consumer | system
    id: str

    ROLES = ("agent", "merchant", "consumer", "system")

    @classmethod
    def parse(cls, raw: str) -> Actor:
        role, _, ident = raw.partition(":")
        if role not in cls.ROLES or not ident or len(ident) > 64:
            raise DomainError("bad_actor", "actor must look like 'agent:alice' or 'merchant:m_1'")
        return cls(role, ident)

    def __str__(self) -> str:
        return f"{self.role}:{self.id}"


@dataclass(frozen=True)
class Installment:
    seq: int
    due: date
    amount_cents: int
    status: str  # scheduled | paid | on_hold | credited

    def to_json(self) -> dict[str, Any]:
        return {"seq": self.seq, "due": self.due.isoformat(), "amount_cents": self.amount_cents, "status": self.status}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Installment:
        return cls(d["seq"], date.fromisoformat(d["due"]), d["amount_cents"], d["status"])


@dataclass(frozen=True)
class Loan:
    id: str
    merchant_id: str
    consumer_id: str
    installments: tuple[Installment, ...]

    @property
    def outstanding_cents(self) -> int:
        return sum(i.amount_cents for i in self.installments if i.status in ("scheduled", "on_hold"))

    @property
    def disputable_cents(self) -> int:
        return sum(i.amount_cents for i in self.installments if i.status != "credited")


@dataclass(frozen=True)
class Dispute:
    id: str
    loan_id: str
    merchant_id: str
    consumer_id: str
    reason: Reason
    amount_cents: int
    state: State
    version: int
    opened_on: date
    respond_by: date | None
    credited_cents: int = 0
    refund_cents: int = 0

    @property
    def is_open(self) -> bool:
        return self.state in OPEN_STATES


@dataclass(frozen=True)
class Event:
    type: str
    actor: str
    at: datetime
    data: dict[str, Any] = field(default_factory=dict)


# --- who may do what, from which state -------------------------------------------------

ACTIONS: dict[str, tuple[frozenset[str], frozenset[State]]] = {
    "accept": (frozenset({"merchant"}), frozenset({State.AWAITING_MERCHANT})),
    "submit_evidence": (frozenset({"merchant"}), frozenset({State.AWAITING_MERCHANT})),
    "request_info": (frozenset({"agent"}), frozenset({State.UNDER_REVIEW})),
    "respond": (frozenset({"consumer"}), frozenset({State.AWAITING_CONSUMER})),
    "decide": (frozenset({"agent"}), frozenset({State.UNDER_REVIEW})),
    "withdraw": (frozenset({"consumer"}), OPEN_STATES),
    "add_note": (frozenset({"agent"}), frozenset(State)),
}


def can_see(actor: Actor, merchant_id: str, consumer_id: str) -> bool:
    if actor.role in ("agent", "system"):
        return True
    if actor.role == "merchant":
        return actor.id == merchant_id
    return actor.id == consumer_id


def allowed_actions(dispute: Dispute, actor: Actor) -> list[str]:
    if not can_see(actor, dispute.merchant_id, dispute.consumer_id):
        return []
    return [name for name, (roles, states) in ACTIONS.items() if actor.role in roles and dispute.state in states]


# --- commands -> events ----------------------------------------------------------------


def _text(payload: dict[str, Any], key: str, *, required: bool = True) -> str:
    value = payload.get(key, "")
    if not isinstance(value, str):
        raise DomainError("validation", f"{key} must be a string")
    value = value.strip()
    if required and not value:
        raise DomainError("validation", f"{key} is required")
    if len(value) > MAX_TEXT:
        raise DomainError("validation", f"{key} is longer than {MAX_TEXT} characters")
    return value


def _cents(payload: dict[str, Any], key: str) -> int:
    value = payload.get(key)
    # bool is an int subclass; floats would invite rounding bugs. Only whole cents.
    if not isinstance(value, int) or isinstance(value, bool):
        raise DomainError("validation", f"{key} must be an integer number of cents")
    return value


def open_dispute(loan: Loan, actor: Actor, payload: dict[str, Any], now: datetime) -> Event:
    if actor.role != "consumer" or actor.id != loan.consumer_id:
        # Anyone who cannot see the loan gets the same answer as for a missing loan.
        if not can_see(actor, loan.merchant_id, loan.consumer_id):
            raise DomainError("not_found", "loan not found")
        raise DomainError("forbidden", "only the borrower can open a dispute")
    try:
        reason = Reason(payload.get("reason"))
    except ValueError:
        raise DomainError("validation", f"reason must be one of {[r.value for r in Reason]}") from None
    amount = _cents(payload, "amount_cents")
    if not 0 < amount <= loan.disputable_cents:
        raise DomainError("validation", f"amount_cents must be between 1 and {loan.disputable_cents}")
    description = _text(payload, "description")
    return Event(
        "dispute_opened",
        str(actor),
        now,
        {
            "reason": reason.value,
            "amount_cents": amount,
            "description": description,
            "respond_by": add_business_days(now.date(), MERCHANT_WINDOW_BUSINESS_DAYS).isoformat(),
            # Snapshot of the schedule at open time makes the event stream self-contained.
            "installments_before": [i.to_json() for i in loan.installments],
        },
    )


def decide(dispute: Dispute, actor: Actor, action: str, payload: dict[str, Any], now: datetime) -> list[Event]:
    if not can_see(actor, dispute.merchant_id, dispute.consumer_id):
        raise DomainError("not_found", "dispute not found")
    if action not in ACTIONS:
        raise DomainError("unknown_action", f"unknown action {action!r}")
    roles, states = ACTIONS[action]
    if actor.role not in roles:
        raise DomainError("forbidden", f"{actor.role} cannot {action}")
    if dispute.state not in states:
        raise DomainError("invalid_transition", f"cannot {action} while {dispute.state.value}", state=dispute.state)
    if dispute.state in WAITING_STATES and action in ("accept", "submit_evidence", "respond"):
        assert dispute.respond_by is not None
        if now.date() > dispute.respond_by:
            raise DomainError("deadline_passed", f"the response window closed on {dispute.respond_by.isoformat()}")

    who = str(actor)
    match action:
        case "accept":
            return [_resolved(who, now, Outcome.CONSUMER, dispute.amount_cents, "merchant_accepted")]
        case "submit_evidence":
            return [Event("evidence_submitted", who, now, {"text": _text(payload, "text")})]
        case "request_info":
            due = add_business_days(now.date(), CONSUMER_WINDOW_BUSINESS_DAYS)
            return [
                Event(
                    "info_requested", who, now, {"question": _text(payload, "question"), "respond_by": due.isoformat()}
                )
            ]
        case "respond":
            return [Event("consumer_responded", who, now, {"text": _text(payload, "text")})]
        case "withdraw":
            return [Event("withdrawn", who, now, {"text": _text(payload, "text", required=False)})]
        case "add_note":
            return [Event("note_added", who, now, {"text": _text(payload, "text")})]
        case "decide":
            try:
                outcome = Outcome(payload.get("outcome"))
            except ValueError:
                raise DomainError("validation", "outcome must be consumer, merchant or partial") from None
            note = _text(payload, "note")
            if outcome is Outcome.CONSUMER:
                credit = dispute.amount_cents
            elif outcome is Outcome.MERCHANT:
                credit = 0
            else:
                credit = _cents(payload, "credit_cents")
                if not 0 < credit < dispute.amount_cents:
                    raise DomainError(
                        "validation", f"a partial credit must be between 1 and {dispute.amount_cents - 1}"
                    )
            return [_resolved(who, now, outcome, credit, "agent_decision", note)]
    raise AssertionError(action)  # pragma: no cover


def _resolved(actor: str, now: datetime, outcome: Outcome, credit: int, cause: str, note: str = "") -> Event:
    return Event(
        "resolved", actor, now, {"outcome": outcome.value, "credit_cents": credit, "cause": cause, "note": note}
    )


def expire(dispute: Dispute, now: datetime) -> list[Event]:
    """System sweep: a party that let its window close loses the dispute."""
    if dispute.state not in WAITING_STATES or dispute.respond_by is None or now.date() <= dispute.respond_by:
        return []
    if dispute.state is State.AWAITING_MERCHANT:
        return [_resolved("system:sweeper", now, Outcome.CONSUMER, dispute.amount_cents, "merchant_no_response")]
    return [_resolved("system:sweeper", now, Outcome.MERCHANT, 0, "consumer_no_response")]


# --- events -> state ---------------------------------------------------------------------


def apply_credit(installments: Iterable[Installment], credit: int) -> tuple[tuple[Installment, ...], int]:
    """Reduce held installments, last one first. Whatever is left is refunded.

    Paying down the tail keeps the next due amounts unchanged for the borrower.
    """
    items = sorted(installments, key=lambda i: i.seq)
    remaining = credit
    for idx in range(len(items) - 1, -1, -1):
        inst = items[idx]
        if remaining == 0:
            break
        if inst.status != "on_hold":
            continue
        take = min(inst.amount_cents, remaining)
        remaining -= take
        left = inst.amount_cents - take
        items[idx] = replace(inst, amount_cents=left, status="on_hold" if left else "credited")
    return tuple(items), remaining


def resume(installments: Iterable[Installment], paused_days: int) -> tuple[Installment, ...]:
    """Release holds; each held due date moves out by the length of the pause."""
    shift = timedelta(days=paused_days)
    return tuple(
        replace(i, status="scheduled", due=i.due + shift) if i.status == "on_hold" else i
        for i in sorted(installments, key=lambda i: i.seq)
    )


def evolve(dispute: Dispute | None, loan: Loan, event: Event, dispute_id: str = "") -> tuple[Dispute, Loan]:
    d = event.data
    if event.type == "dispute_opened":
        if dispute is not None:
            raise ValueError("dispute already opened")
        held = tuple(replace(i, status="on_hold") if i.status == "scheduled" else i for i in loan.installments)
        new = Dispute(
            id=dispute_id,
            loan_id=loan.id,
            merchant_id=loan.merchant_id,
            consumer_id=loan.consumer_id,
            reason=Reason(d["reason"]),
            amount_cents=d["amount_cents"],
            state=State.AWAITING_MERCHANT,
            version=1,
            opened_on=event.at.date(),
            respond_by=date.fromisoformat(d["respond_by"]),
        )
        return new, replace(loan, installments=held)

    if dispute is None:
        raise ValueError(f"{event.type} before dispute_opened")
    bumped = replace(dispute, version=dispute.version + 1)
    paused = (event.at.date() - dispute.opened_on).days

    match event.type:
        case "evidence_submitted" | "consumer_responded":
            return replace(bumped, state=State.UNDER_REVIEW, respond_by=None), loan
        case "info_requested":
            return replace(bumped, state=State.AWAITING_CONSUMER, respond_by=date.fromisoformat(d["respond_by"])), loan
        case "note_added":
            return bumped, loan
        case "withdrawn":
            return replace(bumped, state=State.WITHDRAWN, respond_by=None), replace(
                loan, installments=resume(loan.installments, paused)
            )
        case "resolved":
            credited, refund = apply_credit(loan.installments, d["credit_cents"])
            state = {
                Outcome.CONSUMER: State.RESOLVED_CONSUMER,
                Outcome.MERCHANT: State.RESOLVED_MERCHANT,
                Outcome.PARTIAL: State.RESOLVED_PARTIAL,
            }[Outcome(d["outcome"])]
            new = replace(
                bumped, state=state, respond_by=None, credited_cents=d["credit_cents"] - refund, refund_cents=refund
            )
            return new, replace(loan, installments=resume(credited, paused))
    raise ValueError(f"unknown event type {event.type!r}")


def replay(loan: Loan, events: Iterable[Event], dispute_id: str) -> tuple[Dispute, Loan]:
    """Rebuild a dispute and its loan schedule from the event stream alone."""
    events = list(events)
    if not events or events[0].type != "dispute_opened":
        raise ValueError("stream must start with dispute_opened")
    start = tuple(Installment.from_json(i) for i in events[0].data["installments_before"])
    dispute: Dispute | None = None
    loan = replace(loan, installments=start)
    for ev in events:
        dispute, loan = evolve(dispute, loan, ev, dispute_id)
    assert dispute is not None
    return dispute, loan
