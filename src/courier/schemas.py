import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class PublishRequest(BaseModel):
    event_type: str = Field(min_length=1, max_length=200, examples=["invoice.paid"])
    payload: dict[str, Any] = Field(examples=[{"invoice_id": "inv_123", "amount": 4999}])


class PublishResponse(BaseModel):
    id: uuid.UUID
    event_type: str
    created_at: datetime
    # Subscriptions this event fanned out to when it was first published.
    deliveries: int
