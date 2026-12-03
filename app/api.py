"""HTTP layer. Identity comes from an `X-Actor` header - a stand-in for real auth."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import Body, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Connection, Engine, insert, select
from sqlalchemy.exc import IntegrityError

from app import domain as dm
from app import service
from app.db import idempotency_keys

STATUS = {
    "bad_actor": 401,
    "not_found": 404,
    "forbidden": 403,
    "unknown_action": 404,
    "validation": 422,
    "invalid_transition": 409,
    "deadline_passed": 409,
    "version_conflict": 409,
    "active_dispute_exists": 409,
    "idempotency_key_reused": 422,
}

Clock = Callable[[], datetime]


def system_clock() -> datetime:
    return datetime.now(UTC)


def create_app(engine: Engine, clock: Clock = system_clock) -> FastAPI:
    app = FastAPI(title="dispute-desk", version="0.1.0")

    @app.exception_handler(dm.DomainError)
    async def _domain_error(_req: Request, exc: dm.DomainError) -> JSONResponse:
        extra = {k: (v.value if hasattr(v, "value") else v) for k, v in exc.extra.items()}
        return JSONResponse({"error": exc.code, "message": exc.message, **extra}, status_code=STATUS.get(exc.code, 400))

    def actor_of(raw: str | None) -> dm.Actor:
        if not raw:
            raise dm.DomainError("bad_actor", "X-Actor header is required")
        actor = dm.Actor.parse(raw)
        if actor.role == "system":
            raise dm.DomainError("forbidden", "system actor is internal")
        return actor

    def idempotent(
        actor: dm.Actor, key: str | None, request_id: str, body: dict[str, Any], run: Callable[[Connection], Any]
    ) -> JSONResponse:
        """Run `run` once per (actor, key). A replay returns the stored response.

        The key row is written in the same transaction as the change, so a crash
        cannot leave a change without its key or a key without its change.
        """
        if key is not None and not 1 <= len(key) <= 128:
            raise dm.DomainError("validation", "Idempotency-Key must be 1-128 characters")
        digest = hashlib.sha256(json.dumps([request_id, body], sort_keys=True).encode()).hexdigest()
        for _attempt in range(2):
            try:
                with engine.begin() as conn:
                    if key is not None:
                        prior = (
                            conn.execute(
                                select(idempotency_keys).where(
                                    idempotency_keys.c.actor == str(actor), idempotency_keys.c.key == key
                                )
                            )
                            .mappings()
                            .first()
                        )
                        if prior is not None:
                            if prior["request_hash"] != digest:
                                raise dm.DomainError(
                                    "idempotency_key_reused", "this Idempotency-Key was used for a different request"
                                )
                            return JSONResponse(
                                prior["body"], status_code=prior["status_code"], headers={"Idempotent-Replayed": "true"}
                            )
                    status, payload = run(conn)
                    if key is not None:
                        conn.execute(
                            insert(idempotency_keys).values(
                                actor=str(actor),
                                key=key,
                                request_hash=digest,
                                status_code=status,
                                body=payload,
                                created_at=clock(),
                            )
                        )
                    return JSONResponse(payload, status_code=status)
            except IntegrityError:
                # Two requests with the same key raced; the loser rolls back and replays the winner.
                if key is None:
                    raise
        raise dm.DomainError("version_conflict", "concurrent request with the same Idempotency-Key")

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/loans")
    def get_loans(x_actor: str | None = Header(None)) -> list[dict[str, Any]]:
        actor = actor_of(x_actor)
        with engine.connect() as conn:
            return service.visible_loans(conn, actor)

    @app.get("/api/disputes")
    def get_disputes(state: str | None = None, x_actor: str | None = Header(None)) -> list[dict[str, Any]]:
        actor = actor_of(x_actor)
        if state not in (None, "open", *[s.value for s in dm.State]):
            raise dm.DomainError("validation", "unknown state filter")
        with engine.connect() as conn:
            return service.list_disputes(conn, actor, state, clock().date())

    @app.get("/api/disputes/{dispute_id}")
    def get_dispute(dispute_id: str, x_actor: str | None = Header(None)) -> dict[str, Any]:
        actor = actor_of(x_actor)
        with engine.connect() as conn:
            return service.dispute_detail(conn, dispute_id, actor, clock().date())

    @app.post("/api/loans/{loan_id}/disputes", status_code=201)
    def post_dispute(
        loan_id: str,
        body: dict[str, Any] = Body(...),
        x_actor: str | None = Header(None),
        idempotency_key: str | None = Header(None),
    ) -> JSONResponse:
        actor = actor_of(x_actor)

        def run(conn: Connection) -> tuple[int, dict[str, Any]]:
            new_id = service.open_dispute(conn, loan_id, actor, body, clock())
            return 201, service.dispute_detail(conn, new_id, actor, clock().date())

        return idempotent(actor, idempotency_key, f"open:{loan_id}", body, run)

    @app.post("/api/disputes/{dispute_id}/actions/{action}")
    def post_action(
        dispute_id: str,
        action: str,
        body: dict[str, Any] = Body(...),
        x_actor: str | None = Header(None),
        idempotency_key: str | None = Header(None),
    ) -> JSONResponse:
        actor = actor_of(x_actor)
        version = body.get("expected_version")
        if not isinstance(version, int) or isinstance(version, bool):
            raise dm.DomainError("validation", "expected_version (integer) is required")
        payload = {k: v for k, v in body.items() if k != "expected_version"}

        def run(conn: Connection) -> tuple[int, dict[str, Any]]:
            service.act(conn, dispute_id, action, actor, payload, version, clock())
            return 200, service.dispute_detail(conn, dispute_id, actor, clock().date())

        return idempotent(actor, idempotency_key, f"{dispute_id}:{action}", body, run)

    @app.post("/api/system/sweep")
    def post_sweep(x_actor: str | None = Header(None)) -> dict[str, Any]:
        # In production this is a scheduled job; exposed to agents here for the demo.
        actor = actor_of(x_actor)
        if actor.role != "agent":
            raise dm.DomainError("forbidden", "only agents can run the sweep")
        with engine.begin() as conn:
            return {"resolved": service.sweep(conn, clock())}

    return app
