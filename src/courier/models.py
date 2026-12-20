"""Courier's four tables.

subscriptions      who wants which event types, and where to POST them
events             what was published; holds the Idempotency-Key, so a retried
                   publish finds the original row instead of creating a second
deliveries         one row per (event, subscription): the worker's queue
delivery_attempts  append-only log of every HTTP try, for the attempts API

Invariants the database enforces, not the service:
- one event per Idempotency-Key                 UNIQUE events.idempotency_key
- one delivery per event per subscription       UNIQUE (event_id, subscription_id)
- status values come from a fixed set           CHECK constraints
- a leased delivery has a lease expiry          CHECK on deliveries
- attempt numbers are unique per delivery       UNIQUE (delivery_id, attempt_number)

Rows are never soft-deleted. A subscription is paused, not removed, because
its deliveries and attempts are history the attempts API still shows; hence
ON DELETE RESTRICT on every foreign key.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from courier.ids import uuid7

# Stable constraint names, so Alembic autogenerate and later migrations agree.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'paused')", name="status_valid"),
        CheckConstraint("url ~ '^https?://'", name="url_is_http"),
        CheckConstraint("cardinality(event_types) > 0", name="event_types_not_empty"),
        # Publish fans out with "event_types @> ARRAY[:type]" on active rows.
        Index(
            "ix_subscriptions_event_types_active",
            "event_types",
            postgresql_using="gin",
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid7)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    # Shared secret for the HMAC-SHA256 signature header (milestone 2).
    secret: Mapped[str] = mapped_column(Text, nullable=False)
    event_types: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="active")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("idempotency_key"),
        CheckConstraint("length(idempotency_key) BETWEEN 1 AND 255", name="idempotency_key_length"),
        CheckConstraint("length(event_type) BETWEEN 1 AND 200", name="event_type_length"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid7)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    # sha256 of the canonical request body. Same key with a different body is
    # a client bug, and the API refuses it instead of returning the old event.
    request_hash: Mapped[str] = mapped_column(Text, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created_at()


class Delivery(Base):
    __tablename__ = "deliveries"
    __table_args__ = (
        UniqueConstraint("event_id", "subscription_id"),
        CheckConstraint(
            "status IN ('pending', 'in_flight', 'succeeded', 'dead')", name="status_valid"
        ),
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
        CheckConstraint(
            "(status = 'in_flight') = (lease_expires_at IS NOT NULL)", name="lease_matches_status"
        ),
        # The worker's claim query (milestone 2):
        #   WHERE status = 'pending' AND next_attempt_at <= now()
        #   ORDER BY next_attempt_at FOR UPDATE SKIP LOCKED LIMIT n
        Index(
            "ix_deliveries_due",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
        # Reclaiming rows whose worker died mid-delivery.
        Index(
            "ix_deliveries_lease_expired",
            "lease_expires_at",
            postgresql_where=text("status = 'in_flight'"),
        ),
        # FK child side; event_id is already covered by the unique constraint.
        Index("ix_deliveries_subscription_id", "subscription_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid7)
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="RESTRICT"), nullable=False
    )
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("subscriptions.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime] = _created_at()
    # Set while a worker holds the row; NULL in every other state.
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()


class DeliveryAttempt(Base):
    __tablename__ = "delivery_attempts"
    __table_args__ = (
        UniqueConstraint("delivery_id", "attempt_number"),
        CheckConstraint("attempt_number >= 1", name="attempt_number_positive"),
        CheckConstraint("response_status BETWEEN 100 AND 599", name="response_status_valid"),
        CheckConstraint("duration_ms >= 0", name="duration_non_negative"),
        # Each try ends with an HTTP status or a transport error, never neither.
        CheckConstraint(
            "response_status IS NOT NULL OR error IS NOT NULL", name="has_outcome"
        ),
    )

    # Internal only, never exposed, so a sequence is fine.
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    delivery_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("deliveries.id", ondelete="RESTRICT"), nullable=False
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    # NULL when the request never got a response (timeout, refused, DNS).
    response_status: Mapped[int | None] = mapped_column(Integer)
    # NULL when a response came back; holds the transport error otherwise.
    error: Mapped[str | None] = mapped_column(Text)
