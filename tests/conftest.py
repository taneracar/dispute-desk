from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from app.api import create_app
from app.db import create_schema, drop_schema, installments, loans, make_engine

# Thursday 2026-12-03, 17:00 UTC.
START = datetime(2026, 12, 3, 17, tzinfo=UTC)


class FakeClock:
    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


@pytest.fixture
def engine(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'test.db'}"
    eng = make_engine(url)
    drop_schema(eng)
    create_schema(eng)
    yield eng
    drop_schema(eng)
    eng.dispose()


def add_loan(engine, loan_id="ln_1", merchant="m_1", consumer="c_1", amounts=(2500, 2500, 2500, 2500), paid=1):
    first = START.date()
    with engine.begin() as conn:
        conn.execute(
            insert(loans).values(
                id=loan_id, merchant_id=merchant, merchant_name="Shop", consumer_id=consumer, item="Thing"
            )
        )
        for n, amount in enumerate(amounts):
            conn.execute(
                insert(installments).values(
                    loan_id=loan_id,
                    seq=n + 1,
                    due=first + timedelta(days=14 * n),
                    amount_cents=amount,
                    status="paid" if n < paid else "scheduled",
                )
            )


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(engine, clock):
    add_loan(engine)
    add_loan(engine, "ln_2", merchant="m_2", consumer="c_2")
    return TestClient(create_app(engine, clock))
