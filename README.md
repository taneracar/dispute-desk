# dispute-desk

A purchase-dispute desk for a buy-now-pay-later lender. A customer reports a problem with a
purchase they are paying off in installments; the merchant answers or accepts; an agent reviews
and decides. While the case is open the customer's remaining payments are on hold, and the
decision either credits the loan (and refunds anything already paid) or resumes the payments.

- **API:** Python, FastAPI, SQLAlchemy 2 (SQLite locally, Postgres 17 in CI)
- **UI:** React 19 + TypeScript + Vite: queue, case detail, payment schedule, timeline, actions
- **Tests:** 181 pytest (incl. Hypothesis property tests) + 30 Vitest; CI runs both

All data is synthetic. This is my own simplified model of a dispute flow, not any company's
actual process.

## The lifecycle

```
customer opens ──► awaiting_merchant ──accept──────────────────────► resolved_consumer
                     │   (10 business days; silence = customer wins)
                     └─submit_evidence──► under_review ──decide──► resolved_consumer
                                            ▲      │                  resolved_merchant
                                   respond  │      │ request_info     resolved_partial
                                            │      ▼
                                       awaiting_consumer
                                   (7 business days; silence = merchant wins)

withdraw (customer) from any open state ──► withdrawn       add_note (agent) in any state
```

Who may do what is one table, `ACTIONS` in [`app/domain.py`](app/domain.py). The API returns
`allowed_actions` for the current viewer, and the UI renders only those buttons, so the browser
never has its own copy of the rules.

## Design decisions

- **Pure domain, thin persistence.** `decide(state, command) -> events` and
  `evolve(state, event) -> state` have no I/O and no clock. The database stores the events plus a
  projection (the `disputes` row and the installment rows). A test replays the stored events and
  checks the result equals the projection, on both SQLite and Postgres.
- **Events carry what they need.** `dispute_opened` stores the payment schedule as it was at open
  time and the computed deadline, so a replay does not depend on today's holiday table or on later
  edits.
- **Money is integer cents end to end.** Credits pay down the *last* held installment first, so the
  next payment the customer sees does not change. Credit beyond what is still unpaid becomes a refund.
  A Hypothesis property test checks over random schedules and outcomes that every credited cent
  lands exactly once (`credited + refunded == credit`), paid installments never change, and nothing is
  left on hold. The UI parses "20.29" into 2029 with string math, not `20.29 * 100`.
- **Paused time is given back.** When payments resume, each held due date moves out by the number of
  days the case was open. Paid installments never move.
- **Business-day deadlines.** Windows skip weekends and US federal holidays with the observed-day rule
  (July 4 2026 is a Saturday, so Friday July 3 is off; New Year's Day 2028 is a Saturday, so Dec 31
  2027 is off). The deadline day itself is still open; the sweep acts the day after.
- **Lazy plus swept deadlines.** After the window closes, a late merchant or customer action is
  rejected (`deadline_passed`) even before the sweep runs. The sweep (`POST /api/system/sweep`)
  then resolves the case for the other party. If someone acts on a case at the same moment, the sweep
  skips it.
- **Two layers against lost updates.** Every action sends `expected_version`; a stale one gets
  `409 version_conflict` with the current version, and the UI reloads the case and says so. Underneath,
  events have primary key `(dispute_id, seq)`, so two writers that both read version *n* cannot both
  write event *n+1*.
- **One open dispute per loan, enforced by the database.** `active_loan_id` is set to the loan id
  while the case is open and to NULL when it ends. A plain UNIQUE constraint on it works the same on
  SQLite and Postgres (no partial index needed).
- **Idempotency keys.** `Idempotency-Key` is scoped per actor and stored in the same transaction as
  the change. Retrying the same request returns the stored response (`Idempotent-Replayed: true`).
  Reusing a key for a different body is a 422. Rejected requests are not stored, so a corrected retry
  is not blocked. The UI keeps one key per intent and reuses it after a network failure.
- **Visibility.** Merchants and customers only see their own cases; for anything else they get a
  404, not a 403, so ids cannot be probed.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/uvicorn app.main:app --port 8191      # seeds demo data into ./dispute-desk.db
```

```bash
cd web && npm install && npm run dev             # http://localhost:5191, proxies /api to :8191
```

Pick who you are with "Viewing as": an agent, one of two merchants, or one of two customers.

## How it was tested

```bash
.venv/bin/pytest -q                              # 181 tests, SQLite
TEST_DATABASE_URL=postgresql+psycopg://... .venv/bin/pytest -q   # same suite on Postgres
cd web && npm test && npm run typecheck && npm run build
```

- `tests/test_domain.py`: every (role × action × state) combination against the table (126 cases),
  deadlines, credit allocation, payment resumption, a 300-example property test with replay.
- `tests/test_calendar.py`: the 2026 holiday list, observed-day edge cases, windows across
  Thanksgiving and Christmas.
- `tests/test_api.py`: the full flow over HTTP, visibility, wrong role / wrong state, stale versions
  (nothing is written), a simulated second writer losing on the event key, idempotent replays,
  one-open-dispute-per-loan, the sweep, queue ordering, and projection == replay.
- `web/src/*.test.tsx`: the action panel (only allowed actions, cents, conflict reload, key reuse on
  network failure, fresh key after a rejection), formatting, and the app against an in-memory API.
- Locally the whole pytest suite also passed against Postgres running in-process through PGlite;
  CI runs it against a real `postgres:17` service container on Python 3.12 and 3.14.
- Mutation check: 9 deliberate bugs (credit order, deadline guard, merchant visibility, holiday
  observance, idempotency hash check, open-dispute lock release, due-date shift, float cents parsing
  in the UI, key reset after rejection) were each caught by the tests, then reverted.

## Limits

- **No real authentication.** The `X-Actor` header (and the "Viewing as" picker) stands in for it.
- **The UI was not checked in a browser for this commit.** It is covered by jsdom tests and builds;
  the API was exercised through FastAPI's test client, not a live server.
- Deadlines use the UTC calendar date, not the merchant's or customer's time zone.
- Evidence is text only: no file uploads, no notifications to the parties.
- No card-network chargeback rules, no reopening or appeals of a decided case, single currency (USD).
- The sweep is an HTTP endpoint for the demo; in production it would be a scheduled job.
- Holidays are computed for US federal rules only.
