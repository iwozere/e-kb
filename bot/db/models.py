import datetime as dt
import uuid
from decimal import Decimal

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(sa.BigInteger, primary_key=True)  # Telegram user_id
    username: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    first_name: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=True)
    is_active: Mapped[bool] = mapped_column(sa.Boolean, server_default="true", nullable=False)

    entries: Mapped[list[Entry]] = relationship(back_populates="user")
    profile: Mapped[UserProfile | None] = relationship(back_populates="user")


# Kept for backwards compatibility — not used in v2 (no billing)
class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("users.id"), nullable=False)
    status: Mapped[str] = mapped_column(sa.Text, nullable=False)
    stripe_customer_id: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    stripe_sub_id: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    valid_until: Mapped[dt.datetime | None] = mapped_column(sa.TIMESTAMP(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=True)


class UserProfile(Base):
    """Writing style and identity profile for /ask and /draft context."""

    __tablename__ = "user_profiles"

    user_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("users.id"), primary_key=True)
    about: Mapped[str | None] = mapped_column(sa.Text, nullable=True)         # who you are
    style_prompt: Mapped[str | None] = mapped_column(sa.Text, nullable=True)  # your writing style
    updated_at: Mapped[dt.datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=True,
    )

    user: Mapped[User] = relationship(back_populates="profile")


class Entry(Base):
    __tablename__ = "entries"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("users.id"), nullable=False)
    text: Mapped[str] = mapped_column(sa.Text, nullable=False)
    entry_type: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="note")
    # 'note' | 'book' | 'health' | 'sport' | 'daily_summary' | 'weekly_summary'
    source: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="text")
    # 'text' | 'voice' | 'system'
    title: Mapped[str | None] = mapped_column(sa.Text, nullable=True)          # auto-generated 5-word label
    duration_s: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)  # voice duration in seconds
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1536), nullable=True)
    chroma_synced: Mapped[bool] = mapped_column(sa.Boolean, server_default="true", nullable=True)  # legacy compat field
    created_at: Mapped[dt.datetime] = mapped_column(sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=True)

    user: Mapped[User] = relationship(back_populates="entries")
    book: Mapped[Book | None] = relationship(back_populates="entry")
    health_metric: Mapped[HealthMetric | None] = relationship(back_populates="entry")
    sport_log: Mapped[SportLog | None] = relationship(back_populates="entry")


class Book(Base):
    __tablename__ = "books"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("users.id"), nullable=False)
    entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("entries.id", ondelete="CASCADE"),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(sa.Text, nullable=False)
    author: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    status: Mapped[str] = mapped_column(sa.Text, server_default="reading", nullable=True)  # reading | finished | abandoned
    rating: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)          # 1–10
    notes: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    date_finished: Mapped[dt.date | None] = mapped_column(sa.Date, nullable=True)

    entry: Mapped[Entry | None] = relationship(back_populates="book")


class HealthMetric(Base):
    __tablename__ = "health_metrics"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("users.id"), nullable=False)
    entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("entries.id", ondelete="CASCADE"),
        nullable=True,
    )
    date: Mapped[dt.date] = mapped_column(sa.Date, nullable=False, server_default=sa.func.current_date())
    metric_type: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # weight | sleep | blood_pressure | glucose | custom
    value: Mapped[Decimal | None] = mapped_column(sa.Numeric, nullable=True)
    unit: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(sa.Text, nullable=True)

    entry: Mapped[Entry | None] = relationship(back_populates="health_metric")


class SportLog(Base):
    __tablename__ = "sport_logs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("users.id"), nullable=False)
    entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("entries.id", ondelete="CASCADE"),
        nullable=True,
    )
    date: Mapped[dt.date] = mapped_column(sa.Date, nullable=False, server_default=sa.func.current_date())
    activity: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # run | gym | swim | bike | yoga | custom
    duration_min: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    intensity: Mapped[str | None] = mapped_column(sa.Text, nullable=True)  # low | medium | high
    distance_km: Mapped[Decimal | None] = mapped_column(sa.Numeric, nullable=True)
    notes: Mapped[str | None] = mapped_column(sa.Text, nullable=True)

    entry: Mapped[Entry | None] = relationship(back_populates="sport_log")


class EmailExample(Base):
    """Past email input/reply pairs used for /draft style matching."""

    __tablename__ = "email_examples"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("users.id"), nullable=False)
    incoming: Mapped[str] = mapped_column(sa.Text, nullable=False)
    outgoing: Mapped[str] = mapped_column(sa.Text, nullable=False)
    context: Mapped[str | None] = mapped_column(sa.Text, nullable=True)  # work | personal | formal
    created_at: Mapped[dt.datetime] = mapped_column(sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=True)
