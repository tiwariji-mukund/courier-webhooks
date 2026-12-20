# Courier

A reliable webhook delivery service in Python: at-least-once delivery with retries and a dead-letter queue.

**Status:** milestone 1 of 3 (API and data model). The delivery worker comes in milestone 2.

## What works today

`POST /v1/events` stores an event and queues one delivery per matching active subscription, in one Postgres transaction. It takes an `Idempotency-Key` header:

| Request | Result |
| --- | --- |
| New key | `202`, a new event id |
| Same key, same body | `202`, the same event id, header `Idempotent-Replayed: true` |
| Same key, different body | `422`, code `idempotency_key_reused` |
| 20 identical requests at once | One event, one set of deliveries |

## Quick start

Step-by-step setup on Windows, including tests, is in [RUNNING.md](RUNNING.md).

```bash
docker compose up --build
curl -i -X POST localhost:8080/v1/events \
  -H 'Idempotency-Key: order-42' -H 'Content-Type: application/json' \
  -d '{"event_type": "invoice.paid", "payload": {"invoice_id": "inv_1"}}'
```

Send the same `curl` again and the id stays the same.

## Data model

| Table | Holds |
| --- | --- |
| `subscriptions` | Target URL, signing secret, event types, `active` or `paused` |
| `events` | Event type, JSON payload, `Idempotency-Key` (unique), request hash |
| `deliveries` | One row per event and subscription: status, attempt count, next attempt time, lease |
| `delivery_attempts` | Every HTTP try: status code or error, duration |

Constraints in the database, not the service, keep one event per key and one delivery per event per subscription. Partial indexes serve the worker's `SKIP LOCKED` claim query. See `src/courier/models.py` and `migrations/versions/0001_initial_schema.py`.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
alembic upgrade head
alembic check            # models and migrations agree
COURIER_DATABASE_URL=postgresql+psycopg://courier:courier@localhost:5432/courier_test pytest
```

Tests run against a real Postgres, because the guarantees live in its constraints.

## Layout

```
src/courier/
  api/events.py   publish endpoint
  models.py       the four tables
  ids.py          UUIDv7 ids
  db.py, config.py, schemas.py, main.py
migrations/       Alembic
tests/            pytest, against Postgres
```
