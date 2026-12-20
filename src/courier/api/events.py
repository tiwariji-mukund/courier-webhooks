"""POST /v1/events: publish an event, at most once per Idempotency-Key.

What happens if a client sends the same publish twice?

- Same key, same body: the second call finds the first event and returns it
  (same id, same delivery count) with `Idempotent-Replayed: true`. Nothing new
  is written, so no subscriber gets the event twice because of a client retry.
- Same key, different body: 422. The client reused a key by mistake, and
  returning the old event would hide that bug. (This follows the IETF
  Idempotency-Key header draft.)
- Two identical requests at the same moment: both try the INSERT. The unique
  index on idempotency_key makes the second wait for the first to commit, then
  its ON CONFLICT DO NOTHING inserts nothing and it reads the first event.

The event row and its delivery rows commit in one transaction (the outbox
write), so a crash can never leave an event that nobody will deliver. No HTTP
call happens here; the worker (milestone 2) does the delivering.
"""

import hashlib
import json
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from courier.db import get_session
from courier.ids import uuid7
from courier.models import Delivery, Event, Subscription
from courier.schemas import PublishRequest, PublishResponse

router = APIRouter(prefix="/v1", tags=["events"])

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]


def request_hash(body: PublishRequest) -> str:
    """sha256 of the body with sorted keys, so key order doesn't count as a change."""
    canonical = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@router.post("/events", status_code=status.HTTP_202_ACCEPTED, response_model=PublishResponse)
async def publish_event(
    body: PublishRequest,
    response: Response,
    idempotency_key: IdempotencyKey,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PublishResponse:
    digest = request_hash(body)

    async with session.begin():
        inserted = (
            await session.execute(
                pg_insert(Event)
                .values(
                    id=uuid7(),
                    idempotency_key=idempotency_key,
                    request_hash=digest,
                    event_type=body.event_type,
                    payload=body.payload,
                )
                .on_conflict_do_nothing(index_elements=[Event.idempotency_key])
                .returning(Event.id, Event.created_at)
            )
        ).first()

        if inserted is not None:
            deliveries = await _fan_out(session, inserted.id, body.event_type)
            return PublishResponse(
                id=inserted.id,
                event_type=body.event_type,
                created_at=inserted.created_at,
                deliveries=deliveries,
            )

        # The key was seen before: replay the original result.
        existing = (
            await session.execute(select(Event).where(Event.idempotency_key == idempotency_key))
        ).scalar_one()
        if existing.request_hash != digest:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "request_id": str(uuid7()),
                    "code": "idempotency_key_reused",
                    "message": "This Idempotency-Key was already used with a different body.",
                },
            )
        deliveries = (
            await session.execute(
                select(func.count()).select_from(Delivery).where(Delivery.event_id == existing.id)
            )
        ).scalar_one()

    response.headers["Idempotent-Replayed"] = "true"
    return PublishResponse(
        id=existing.id,
        event_type=existing.event_type,
        created_at=existing.created_at,
        deliveries=deliveries,
    )


async def _fan_out(session: AsyncSession, event_id: uuid.UUID, event_type: str) -> int:
    """Queue one delivery per active subscription to this event type."""
    subscription_ids = (
        (
            await session.execute(
                select(Subscription.id).where(
                    Subscription.status == "active",
                    # @> can use the GIN index; "= ANY(event_types)" cannot.
                    Subscription.event_types.contains([event_type]),
                )
            )
        )
        .scalars()
        .all()
    )
    if subscription_ids:
        await session.execute(
            pg_insert(Delivery).values(
                [
                    {"id": uuid7(), "event_id": event_id, "subscription_id": sid}
                    for sid in subscription_ids
                ]
            )
        )
    return len(subscription_ids)
