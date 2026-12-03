"""Synthetic demo data. Every name, id and amount is made up."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Engine, func, insert, select

from app import domain as dm
from app import service
from app.db import installments, loans

LOANS = [
    # id, merchant_id, merchant_name, consumer_id, item, total_cents, paid installments
    ("ln_1001", "m_lumen", "Lumen Bikes", "c_ava", "Commuter e-bike", 184_000, 1),
    ("ln_1002", "m_lumen", "Lumen Bikes", "c_ben", "Bike rack + helmet", 31_996, 2),
    ("ln_1003", "m_northpeak", "Northpeak Outdoor", "c_ava", "4-person tent", 52_999, 0),
    ("ln_1004", "m_northpeak", "Northpeak Outdoor", "c_cruz", "Down jacket", 27_500, 3),
    ("ln_1005", "m_hearth", "Hearth & Oak", "c_ben", "Walnut dining table", 249_900, 1),
]


def split_pay_in_4(total: int) -> list[int]:
    base, extra = divmod(total, 4)
    return [base + (1 if n < extra else 0) for n in range(4)]


def seed(engine: Engine, today: date) -> None:
    with engine.begin() as conn:
        if conn.execute(select(func.count()).select_from(loans)).scalar_one():
            return
        for lid, mid, mname, cid, item, total, paid in LOANS:
            conn.execute(insert(loans).values(id=lid, merchant_id=mid, merchant_name=mname, consumer_id=cid, item=item))
            first_due = today - timedelta(days=14 * paid)
            for n, amount in enumerate(split_pay_in_4(total)):
                conn.execute(
                    insert(installments).values(
                        loan_id=lid,
                        seq=n + 1,
                        due=first_due + timedelta(days=14 * n),
                        amount_cents=amount,
                        status="paid" if n < paid else "scheduled",
                    )
                )

    ava, ben, cruz = dm.Actor("consumer", "c_ava"), dm.Actor("consumer", "c_ben"), dm.Actor("consumer", "c_cruz")
    northpeak = dm.Actor("merchant", "m_northpeak")
    agent = dm.Actor("agent", "sam")

    with engine.begin() as conn:
        service.open_dispute(
            conn,
            "ln_1001",
            ava,
            {
                "reason": "item_not_received",
                "amount_cents": 138_000,
                "description": "Tracking says delivered but the bike never arrived; not in the package room.",
            },
            _dt(today - timedelta(days=12), 16),
        )
        d2 = service.open_dispute(
            conn,
            "ln_1003",
            ava,
            {
                "reason": "not_as_described",
                "amount_cents": 52_999,
                "description": "Listed as 4-person; floor is 1.9 m x 1.6 m, which fits two adults.",
            },
            _dt(today - timedelta(days=6), 18),
        )
        service.act(
            conn,
            d2,
            "submit_evidence",
            northpeak,
            {"text": "Spec sheet attached in the listing states 4-person capacity per EN 5912 sizing."},
            1,
            _dt(today - timedelta(days=4), 17),
        )
        service.open_dispute(
            conn,
            "ln_1002",
            ben,
            {"reason": "charged_twice", "amount_cents": 7_999, "description": "The helmet appears twice on my order."},
            _dt(today - timedelta(days=2), 20),
        )
        d4 = service.open_dispute(
            conn,
            "ln_1004",
            cruz,
            {
                "reason": "returned_not_refunded",
                "amount_cents": 27_500,
                "description": "Returned the jacket in store, have the return slip, still being charged.",
            },
            _dt(today - timedelta(days=9), 19),
        )
        service.act(
            conn,
            d4,
            "submit_evidence",
            northpeak,
            {"text": "No return found under this order number."},
            1,
            _dt(today - timedelta(days=8), 15),
        )
        service.act(
            conn,
            d4,
            "request_info",
            agent,
            {"question": "Please upload the return slip showing store number and date."},
            2,
            _dt(today - timedelta(days=7), 15),
        )
        d5 = service.open_dispute(
            conn,
            "ln_1005",
            ben,
            {
                "reason": "not_as_described",
                "amount_cents": 60_000,
                "description": "Table arrived with a deep scratch across the top.",
            },
            _dt(today - timedelta(days=20), 14),
        )
        service.act(
            conn,
            d5,
            "submit_evidence",
            dm.Actor("merchant", "m_hearth"),
            {"text": "Delivery photos show no scratch; offered a refinish visit."},
            1,
            _dt(today - timedelta(days=18), 10),
        )
        service.act(
            conn,
            d5,
            "decide",
            agent,
            {
                "outcome": "partial",
                "credit_cents": 25_000,
                "note": "Damage visible in customer photo; refinish cost estimate used as credit.",
            },
            2,
            _dt(today - timedelta(days=15), 11),
        )


def _dt(d: date, hour: int) -> datetime:
    return datetime(d.year, d.month, d.day, hour, tzinfo=UTC)
