import asyncio
import uuid

from sqlalchemy import func, select

from courier.models import Delivery, Event, Subscription

BODY = {"event_type": "invoice.paid", "payload": {"invoice_id": "inv_123", "amount": 4999}}


def key() -> str:
    return str(uuid.uuid4())


async def count(session_factory, model) -> int:
    async with session_factory() as s:
        return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def add_subscription(session_factory, event_types, status="active") -> None:
    async with session_factory() as s, s.begin():
        s.add(
            Subscription(
                url="https://example.test/hook", secret="s3cret", event_types=event_types, status=status
            )
        )


async def test_publish_returns_202_and_an_event_id(client, session_factory):
    r = await client.post("/v1/events", json=BODY, headers={"Idempotency-Key": key()})

    assert r.status_code == 202
    assert uuid.UUID(r.json()["id"]).version == 7
    assert "Idempotent-Replayed" not in r.headers
    assert await count(session_factory, Event) == 1


async def test_same_key_twice_returns_the_same_event(client, session_factory):
    k = key()
    first = await client.post("/v1/events", json=BODY, headers={"Idempotency-Key": k})
    second = await client.post("/v1/events", json=BODY, headers={"Idempotency-Key": k})

    assert first.status_code == second.status_code == 202
    assert second.json() == first.json()
    assert second.headers["Idempotent-Replayed"] == "true"
    assert await count(session_factory, Event) == 1


async def test_payload_key_order_does_not_count_as_a_new_body(client):
    k = key()
    reordered = {"payload": {"amount": 4999, "invoice_id": "inv_123"}, "event_type": "invoice.paid"}
    first = await client.post("/v1/events", json=BODY, headers={"Idempotency-Key": k})
    second = await client.post("/v1/events", json=reordered, headers={"Idempotency-Key": k})

    assert second.status_code == 202
    assert second.json()["id"] == first.json()["id"]


async def test_same_key_with_a_different_body_is_refused(client, session_factory):
    k = key()
    await client.post("/v1/events", json=BODY, headers={"Idempotency-Key": k})
    changed = {**BODY, "payload": {"invoice_id": "inv_999"}}
    r = await client.post("/v1/events", json=changed, headers={"Idempotency-Key": k})

    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "idempotency_key_reused"
    assert await count(session_factory, Event) == 1


async def test_missing_idempotency_key_is_refused(client, session_factory):
    r = await client.post("/v1/events", json=BODY)

    assert r.status_code == 422
    assert await count(session_factory, Event) == 0


async def test_fans_out_only_to_active_matching_subscriptions(client, session_factory):
    await add_subscription(session_factory, ["invoice.paid", "invoice.voided"])
    await add_subscription(session_factory, ["invoice.paid"], status="paused")
    await add_subscription(session_factory, ["user.created"])

    k = key()
    r = await client.post("/v1/events", json=BODY, headers={"Idempotency-Key": k})
    assert r.json()["deliveries"] == 1

    replay = await client.post("/v1/events", json=BODY, headers={"Idempotency-Key": k})
    assert replay.json()["deliveries"] == 1
    assert await count(session_factory, Delivery) == 1


async def test_concurrent_requests_with_one_key_create_one_event(client, session_factory):
    await add_subscription(session_factory, ["invoice.paid"])
    k = key()

    responses = await asyncio.gather(
        *[client.post("/v1/events", json=BODY, headers={"Idempotency-Key": k}) for _ in range(20)]
    )

    assert {r.status_code for r in responses} == {202}
    assert len({r.json()["id"] for r in responses}) == 1
    assert await count(session_factory, Event) == 1
    assert await count(session_factory, Delivery) == 1
