"""Persistence around the pure domain: load, decide, fold, write - in one transaction."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Connection, and_, insert, select, update
from sqlalchemy.exc import IntegrityError

from app import domain as dm
from app.calendar import business_days_between
from app.db import dispute_events, disputes, installments, loans


@dataclass(frozen=True)
class LoanRow:
    loan: dm.Loan
    merchant_name: str
    item: str


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def load_loan(conn: Connection, loan_id: str) -> LoanRow | None:
    row = conn.execute(select(loans).where(loans.c.id == loan_id)).mappings().first()
    if row is None:
        return None
    rows = conn.execute(
        select(installments).where(installments.c.loan_id == loan_id).order_by(installments.c.seq)
    ).mappings()
    insts = tuple(dm.Installment(r["seq"], r["due"], r["amount_cents"], r["status"]) for r in rows)
    return LoanRow(dm.Loan(row["id"], row["merchant_id"], row["consumer_id"], insts), row["merchant_name"], row["item"])


def _dispute_from_row(r: Any) -> dm.Dispute:
    return dm.Dispute(
        id=r["id"],
        loan_id=r["loan_id"],
        merchant_id=r["merchant_id"],
        consumer_id=r["consumer_id"],
        reason=dm.Reason(r["reason"]),
        amount_cents=r["amount_cents"],
        state=dm.State(r["state"]),
        version=r["version"],
        opened_on=r["opened_on"],
        respond_by=r["respond_by"],
        credited_cents=r["credited_cents"],
        refund_cents=r["refund_cents"],
    )


def load_dispute(conn: Connection, dispute_id: str) -> tuple[dm.Dispute, str] | None:
    r = conn.execute(select(disputes).where(disputes.c.id == dispute_id)).mappings().first()
    return (_dispute_from_row(r), r["description"]) if r else None


def load_events(conn: Connection, dispute_id: str) -> list[dm.Event]:
    rows = conn.execute(
        select(dispute_events).where(dispute_events.c.dispute_id == dispute_id).order_by(dispute_events.c.seq)
    ).mappings()
    return [dm.Event(r["type"], r["actor"], _utc(r["at"]), r["data"]) for r in rows]


def _write_installments(conn: Connection, before: dm.Loan, after: dm.Loan) -> None:
    old = {i.seq: i for i in before.installments}
    for inst in after.installments:
        if old.get(inst.seq) != inst:
            conn.execute(
                update(installments)
                .where(and_(installments.c.loan_id == after.id, installments.c.seq == inst.seq))
                .values(due=inst.due, amount_cents=inst.amount_cents, status=inst.status)
            )


def _insert_events(conn: Connection, dispute_id: str, first_seq: int, events: list[dm.Event]) -> None:
    try:
        conn.execute(
            insert(dispute_events),
            [
                {
                    "dispute_id": dispute_id,
                    "seq": first_seq + n,
                    "type": e.type,
                    "actor": e.actor,
                    "at": e.at,
                    "data": e.data,
                }
                for n, e in enumerate(events)
            ],
        )
    except IntegrityError:
        raise dm.DomainError("version_conflict", "someone else changed this dispute; reload and retry") from None


def open_dispute(conn: Connection, loan_id: str, actor: dm.Actor, payload: dict[str, Any], now: datetime) -> str:
    row = load_loan(conn, loan_id)
    if row is None:
        raise dm.DomainError("not_found", "loan not found")
    event = dm.open_dispute(row.loan, actor, payload, now)
    dispute_id = "dsp_" + secrets.token_hex(5)
    dispute, loan_after = dm.evolve(None, row.loan, event, dispute_id)
    try:
        with conn.begin_nested():
            conn.execute(
                insert(disputes).values(
                    id=dispute.id,
                    loan_id=dispute.loan_id,
                    active_loan_id=dispute.loan_id,
                    merchant_id=dispute.merchant_id,
                    consumer_id=dispute.consumer_id,
                    reason=dispute.reason.value,
                    description=event.data["description"],
                    amount_cents=dispute.amount_cents,
                    state=dispute.state.value,
                    version=dispute.version,
                    opened_on=dispute.opened_on,
                    respond_by=dispute.respond_by,
                    credited_cents=0,
                    refund_cents=0,
                )
            )
    except IntegrityError:
        raise dm.DomainError("active_dispute_exists", "this loan already has an open dispute") from None
    _insert_events(conn, dispute.id, 1, [event])
    _write_installments(conn, row.loan, loan_after)
    return dispute.id


def _commit(conn: Connection, current: dm.Dispute, loan: dm.Loan, events: list[dm.Event]) -> dm.Dispute:
    new, loan_after = current, loan
    for ev in events:
        new, loan_after = dm.evolve(new, loan_after, ev)
    _insert_events(conn, current.id, current.version + 1, events)
    result = conn.execute(
        update(disputes)
        .where(and_(disputes.c.id == current.id, disputes.c.version == current.version))
        .values(
            state=new.state.value,
            version=new.version,
            respond_by=new.respond_by,
            credited_cents=new.credited_cents,
            refund_cents=new.refund_cents,
            active_loan_id=new.loan_id if new.is_open else None,
        )
    )
    if result.rowcount != 1:
        raise dm.DomainError("version_conflict", "someone else changed this dispute; reload and retry")
    _write_installments(conn, loan, loan_after)
    return new


def act(
    conn: Connection,
    dispute_id: str,
    action: str,
    actor: dm.Actor,
    payload: dict[str, Any],
    expected_version: int,
    now: datetime,
) -> dm.Dispute:
    found = load_dispute(conn, dispute_id)
    if found is None or not dm.can_see(actor, found[0].merchant_id, found[0].consumer_id):
        raise dm.DomainError("not_found", "dispute not found")
    current = found[0]
    if current.version != expected_version:
        raise dm.DomainError(
            "version_conflict", "someone else changed this dispute; reload and retry", current_version=current.version
        )
    events = dm.decide(current, actor, action, payload, now)
    loan_row = load_loan(conn, current.loan_id)
    assert loan_row is not None
    return _commit(conn, current, loan_row.loan, events)


def sweep(conn: Connection, now: datetime) -> list[str]:
    """Resolve every dispute whose waiting party let the window close."""
    rows = conn.execute(
        select(disputes).where(
            and_(
                disputes.c.state.in_([s.value for s in dm.WAITING_STATES]),
                disputes.c.respond_by < now.date(),
            )
        )
    ).mappings()
    resolved = []
    for r in list(rows):
        current = _dispute_from_row(r)
        events = dm.expire(current, now)
        if not events:
            continue
        loan_row = load_loan(conn, current.loan_id)
        assert loan_row is not None
        try:
            with conn.begin_nested():
                _commit(conn, current, loan_row.loan, events)
        except dm.DomainError:
            continue  # a person acted on it meanwhile; their action wins
        resolved.append(current.id)
    return resolved


# --- read models -----------------------------------------------------------------------


def dispute_summary(d: dm.Dispute, today: date) -> dict[str, Any]:
    return {
        "id": d.id,
        "loan_id": d.loan_id,
        "merchant_id": d.merchant_id,
        "consumer_id": d.consumer_id,
        "reason": d.reason.value,
        "amount_cents": d.amount_cents,
        "state": d.state.value,
        "version": d.version,
        "opened_on": d.opened_on.isoformat(),
        "respond_by": d.respond_by.isoformat() if d.respond_by else None,
        "business_days_left": business_days_between(today, d.respond_by) if d.respond_by else None,
        "credited_cents": d.credited_cents,
        "refund_cents": d.refund_cents,
    }


def list_disputes(conn: Connection, actor: dm.Actor, state: str | None, today: date) -> list[dict[str, Any]]:
    q = select(disputes)
    if actor.role == "merchant":
        q = q.where(disputes.c.merchant_id == actor.id)
    elif actor.role == "consumer":
        q = q.where(disputes.c.consumer_id == actor.id)
    if state == "open":
        q = q.where(disputes.c.state.in_([s.value for s in dm.OPEN_STATES]))
    elif state:
        q = q.where(disputes.c.state == state)
    items = [dispute_summary(_dispute_from_row(r), today) for r in conn.execute(q).mappings()]
    # Most urgent first: open cases by deadline, then cases nobody is waiting on, then closed.
    items.sort(
        key=lambda x: (
            x["state"] not in {s.value for s in dm.OPEN_STATES},
            x["respond_by"] is None,
            x["respond_by"] or "",
            x["id"],
        )
    )
    return items


def dispute_detail(conn: Connection, dispute_id: str, actor: dm.Actor, today: date) -> dict[str, Any]:
    found = load_dispute(conn, dispute_id)
    if found is None or not dm.can_see(actor, found[0].merchant_id, found[0].consumer_id):
        raise dm.DomainError("not_found", "dispute not found")
    d, description = found
    loan_row = load_loan(conn, d.loan_id)
    assert loan_row is not None
    events = load_events(conn, d.id)
    return {
        **dispute_summary(d, today),
        "description": description,
        "merchant_name": loan_row.merchant_name,
        "item": loan_row.item,
        "loan": {
            "id": loan_row.loan.id,
            "outstanding_cents": loan_row.loan.outstanding_cents,
            "installments": [i.to_json() for i in loan_row.loan.installments],
        },
        "events": [
            {
                "seq": n + 1,
                "type": e.type,
                "actor": e.actor,
                "at": e.at.isoformat(),
                "data": {k: v for k, v in e.data.items() if k != "installments_before"},
            }
            for n, e in enumerate(events)
        ],
        "allowed_actions": dm.allowed_actions(d, actor),
    }


def visible_loans(conn: Connection, actor: dm.Actor) -> list[dict[str, Any]]:
    q = select(loans)
    if actor.role == "merchant":
        q = q.where(loans.c.merchant_id == actor.id)
    elif actor.role == "consumer":
        q = q.where(loans.c.consumer_id == actor.id)
    out = []
    for r in conn.execute(q.order_by(loans.c.id)).mappings():
        row = load_loan(conn, r["id"])
        assert row is not None
        out.append(
            {
                "id": r["id"],
                "merchant_name": r["merchant_name"],
                "item": r["item"],
                "outstanding_cents": row.loan.outstanding_cents,
                "disputable_cents": row.loan.disputable_cents,
                "installments": [i.to_json() for i in row.loan.installments],
            }
        )
    return out
