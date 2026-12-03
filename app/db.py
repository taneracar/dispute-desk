"""Tables. Works on SQLite (local, tests) and Postgres (CI matrix)."""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    create_engine,
    event,
)

metadata = MetaData()

loans = Table(
    "loans",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("merchant_id", String(64), nullable=False),
    Column("merchant_name", String(200), nullable=False),
    Column("consumer_id", String(64), nullable=False),
    Column("item", String(200), nullable=False),
)

installments = Table(
    "installments",
    metadata,
    Column("loan_id", String(32), ForeignKey("loans.id"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("due", Date, nullable=False),
    Column("amount_cents", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    PrimaryKeyConstraint("loan_id", "seq"),
    CheckConstraint("amount_cents >= 0", name="installment_amount_nonneg"),
    CheckConstraint("status IN ('scheduled','paid','on_hold','credited')", name="installment_status"),
)

disputes = Table(
    "disputes",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("loan_id", String(32), ForeignKey("loans.id"), nullable=False, index=True),
    # Set to loan_id while the dispute is open, NULL once it ends. A plain UNIQUE
    # on it means "one open dispute per loan" on both SQLite and Postgres.
    Column("active_loan_id", String(32), unique=True),
    Column("merchant_id", String(64), nullable=False, index=True),
    Column("consumer_id", String(64), nullable=False, index=True),
    Column("reason", String(32), nullable=False),
    Column("description", Text, nullable=False),
    Column("amount_cents", Integer, nullable=False),
    Column("state", String(24), nullable=False, index=True),
    Column("version", Integer, nullable=False),
    Column("opened_on", Date, nullable=False),
    Column("respond_by", Date),
    Column("credited_cents", Integer, nullable=False, default=0),
    Column("refund_cents", Integer, nullable=False, default=0),
    CheckConstraint("amount_cents > 0", name="dispute_amount_pos"),
)

dispute_events = Table(
    "dispute_events",
    metadata,
    Column("dispute_id", String(32), ForeignKey("disputes.id"), nullable=False),
    # seq == the dispute version the event produced; the PK rejects a second writer.
    Column("seq", Integer, nullable=False),
    Column("type", String(32), nullable=False),
    Column("actor", String(80), nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("data", JSON, nullable=False),
    PrimaryKeyConstraint("dispute_id", "seq"),
)

idempotency_keys = Table(
    "idempotency_keys",
    metadata,
    Column("actor", String(80), nullable=False),
    Column("key", String(128), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("status_code", Integer, nullable=False),
    Column("body", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("actor", "key"),
)


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

        return engine
    return create_engine(url, pool_pre_ping=True)


def create_schema(engine: Engine) -> None:
    metadata.create_all(engine)


def drop_schema(engine: Engine) -> None:
    metadata.drop_all(engine)
