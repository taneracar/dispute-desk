"""Local entry point: `uvicorn app.main:app`. Uses SQLite unless DATABASE_URL is set."""

from __future__ import annotations

import os
from datetime import UTC, datetime

from app.api import create_app
from app.db import create_schema, make_engine
from app.seed import seed

engine = make_engine(os.environ.get("DATABASE_URL", "sqlite:///./dispute-desk.db"))
create_schema(engine)
if os.environ.get("SEED", "1") == "1":
    seed(engine, datetime.now(UTC).date())
app = create_app(engine)
