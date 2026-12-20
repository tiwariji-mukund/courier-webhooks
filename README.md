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

`GET /healthz` reports that the process is up. It does not touch the database.

## Requirements

- Python 3.12 or newer
- Git
- Docker with Compose, for Postgres

## Get the code

```bash
git clone https://github.com/tiwariji-mukund/courier-webhooks.git courier
cd courier
```

## Run it

### Option A: everything in Docker (quickest)

```bash
docker compose up --build
```

This starts Postgres, runs the migration and serves the API on port 8080. Stop it with `Ctrl+C`. Add `-d` to run it in the background, and use `docker compose down` to stop it.

### Option B: the API on your machine, Postgres in Docker (best for coding)

Create and activate a virtual environment:

```bash
python -m venv .venv
source .venv/bin/activate         # on Windows: .venv\Scripts\activate
```

Your prompt now starts with `(.venv)`. Activate it in every new terminal before running the commands below, and run `deactivate` to leave it. If `python` isn't found, try `python3`.

Install the project, then copy `.env.example` to `.env`. That file holds the database address the app and Alembic read.

```bash
pip install -e ".[dev]"
```

Start Postgres, create the tables and start the API:

```bash
docker compose up -d postgres     # Postgres only, in the background
alembic upgrade head              # create the tables
uvicorn courier.main:app --reload --port 8080
```

`--reload` restarts the server whenever you save a file.

If port 5432 is already taken by a local Postgres, stop that service, or change the left side of `"5432:5432"` in `docker-compose.yml` to `"5433:5432"` and use port 5433 in `.env`.

## Try the publish endpoint

Open http://localhost:8080/docs for the interactive API page, or send a request:

```bash
curl -i -X POST localhost:8080/v1/events \
  -H 'Idempotency-Key: order-42' -H 'Content-Type: application/json' \
  -d '{"event_type": "invoice.paid", "payload": {"invoice_id": "inv_1"}}'
```

You get status 202 and an event id. Send the same request again: the id stays the same, and the response has the header `Idempotent-Replayed: true`. Change the payload but keep the key, and you get 422.

The response shows `deliveries: 0` until a subscription matches the event type. There is no subscriptions endpoint yet, so add a row to the `subscriptions` table by hand.

## Run the tests

The tests run against a real Postgres, because the guarantees live in its constraints. They use their own database, `courier_test`, and empty its tables before each test, so they never touch your data.

With Postgres running, create the test database once (it fails harmlessly if it already exists):

```bash
docker compose exec postgres createdb -U courier courier_test
```

Then, with the virtual environment active, run the tests:

```bash
pytest
```

All 7 tests should pass. `tests/conftest.py` points the suite at `courier_test` and migrates it to the latest version. If `COURIER_DATABASE_URL` is set in your shell, the tests use that database instead and empty its tables, so unset it first unless it points at a test database.

To run one test, include the `[selector]` suffix in its id:

```bash
pytest "tests/test_publish.py::test_same_key_twice_returns_the_same_event[selector]"
```

## Look at the database

```bash
docker compose exec postgres psql -U courier -d courier
```

Inside, try `\dt` to list the tables, `\d deliveries` to see a table's columns and indexes, and `select * from events;`. Type `\q` to leave.

## Other useful commands

| Task | Command |
| --- | --- |
| Check the models match the migrations | `alembic check` |
| Undo the migration | `alembic downgrade base` |
| Stop Postgres | `docker compose down` |
| Wipe the database and start fresh | `docker compose down -v` |
| Leave the virtual environment | `deactivate` |

## Data model

| Table | Holds |
| --- | --- |
| `subscriptions` | Target URL, signing secret, event types, `active` or `paused` |
| `events` | Event type, JSON payload, `Idempotency-Key` (unique), request hash |
| `deliveries` | One row per event and subscription: status, attempt count, next attempt time, lease |
| `delivery_attempts` | Every HTTP try: status code or error, duration |

Constraints in the database, not the service, keep one event per key and one delivery per event per subscription. Partial indexes serve the worker's `SKIP LOCKED` claim query. See `src/courier/models.py` and `migrations/versions/0001_initial_schema.py`.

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
