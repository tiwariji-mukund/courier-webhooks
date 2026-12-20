# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Courier is a webhook delivery service (FastAPI + async SQLAlchemy + Postgres) aiming for at-least-once delivery with retries and a dead-letter queue. Status: milestone 1 of 3 is done (publish API and data model). Milestone 2 is the delivery worker, which does not exist yet. The schema for it already does.

## Commands

The dev machine is Windows/PowerShell; `RUNNING.md` has the full Windows walkthrough.

```powershell
pip install -e ".[dev]"
Copy-Item .env.example .env          # COURIER_DATABASE_URL for the app and Alembic
docker compose up -d postgres        # Postgres only; `docker compose up --build` runs everything on :8080
alembic upgrade head
uvicorn courier.main:app --reload --port 8080
alembic check                        # models and migrations agree
```

Tests run against a real Postgres database `courier_test` (create once: `docker compose exec postgres createdb -U courier courier_test`). `tests/conftest.py` defaults `COURIER_DATABASE_URL` to it, migrates to head once per session, and truncates all tables before each test.

```powershell
pytest
pytest "tests/test_publish.py::test_same_key_twice_returns_the_same_event[selector]"
```

Test IDs carry a `[selector]` suffix: the `pytest_asyncio_loop_factories` hook in conftest forces a SelectorEventLoop, because psycopg async refuses Windows' default ProactorEventLoop. Keep that hook.

No linter or formatter is configured.

## Architecture

- **Correctness lives in Postgres constraints, not in Python.** `src/courier/models.py` documents the invariants (unique idempotency key, one delivery per event+subscription, CHECK-constrained status sets, lease/status consistency). Prefer adding a constraint over app-level checks, which is also why tests use real Postgres, not mocks or SQLite.
- **Publish = transactional outbox.** `POST /v1/events` (`api/events.py`) inserts the event with `INSERT ... ON CONFLICT DO NOTHING` on `idempotency_key`, then inserts one `deliveries` row per active subscription whose `event_types` contains the type, all in one transaction. It makes no HTTP calls; delivering is the worker's job.
- **Idempotency semantics:** same key + same body hash (sha256 of sorted-key JSON) replays the original with `Idempotent-Replayed: true`; same key + different body is 422 `idempotency_key_reused`. Concurrent duplicates are resolved by the unique index, not locks in code.
- **Worker design is pre-baked into the schema.** Partial indexes `ix_deliveries_due` (claim via `status='pending' AND next_attempt_at <= now() ... FOR UPDATE SKIP LOCKED`) and `ix_deliveries_lease_expired` (reclaim rows from dead workers), `lease_expires_at` set only while `in_flight`, `subscriptions.secret` for HMAC-SHA256 signing, and append-only `delivery_attempts` for every HTTP try.
- **Nothing is deleted.** Subscriptions are paused, never removed; every FK is `ON DELETE RESTRICT`.
- **IDs are UUIDv7** (`courier.ids.uuid7`), so they sort by creation time. `delivery_attempts` alone uses a bigint identity, since it's never exposed.
- **Config:** `pydantic-settings` with prefix `COURIER_`, read from `.env`. `migrations/env.py` takes its URL from the same settings, so app and Alembic always target the same database. Schema changes need a new Alembic migration in `migrations/versions/`, and must keep `alembic check` clean (the constraint naming convention in `models.py` keeps names stable).
