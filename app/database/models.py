"""SQLAlchemy 2.x ORM models for Night Watch (PostgreSQL / Supabase)."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.database.connection import Base


class WholeTakaNumeric(TypeDecorator[int]):
    """Exact arbitrary-precision whole-number integer mapped to PostgreSQL NUMERIC(38, 0)."""

    impl = Numeric(38, 0)
    cache_ok = True

    def process_bind_param(self, value: int | Decimal | None, dialect: Any) -> int | Decimal | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise TypeError("Boolean cannot be stored as WholeTakaNumeric")
        return int(value)

    def process_result_value(self, value: int | Decimal | None, dialect: Any) -> int | None:
        if value is None:
            return None
        return int(value)


class NightSession(Base):
    """Isolated simulated banking night session."""

    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("hold_capacity_per_hour >= 0", name="ck_sessions_hold_capacity_nonneg"),
        CheckConstraint("gap_timeout_ms >= 0", name="ck_sessions_gap_timeout_nonneg"),
        CheckConstraint("next_expected_seq >= 1", name="ck_sessions_next_seq_pos"),
        CheckConstraint("night_end >= night_start", name="ck_sessions_night_window"),
    )

    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    night_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    night_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    hold_capacity_per_hour: Mapped[int] = mapped_column(Integer, nullable=False)
    gap_timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    next_expected_seq: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    accounts: Mapped[list["Account"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    rulesets: Mapped[list["Ruleset"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    events: Mapped[list["EventRecord"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    holds: Mapped[list["Hold"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    hold_hour_usages: Mapped[list["HoldHourUsage"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    confirmed_fraud_payees: Mapped[list["ConfirmedFraudPayee"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )


class Account(Base):
    """Customer bank account scoped to a single session."""

    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("session_id", "customer_id", name="uq_accounts_session_customer"),
        CheckConstraint("opening_balance >= 0", name="ck_accounts_opening_balance_nonneg"),
        CheckConstraint("available_balance >= 0", name="ck_accounts_available_balance_nonneg"),
    )

    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[str] = mapped_column(Text, primary_key=True)
    customer_id: Mapped[str] = mapped_column(Text, nullable=False)
    opening_balance: Mapped[int] = mapped_column(WholeTakaNumeric(), nullable=False)
    available_balance: Mapped[int] = mapped_column(WholeTakaNumeric(), nullable=False)
    is_frozen: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    session: Mapped[NightSession] = relationship(back_populates="accounts")


class Ruleset(Base):
    """Compiled ruleset snapshot effective from effective_seq within a session."""

    __tablename__ = "rulesets"
    __table_args__ = (
        CheckConstraint("effective_seq >= 1", name="ck_rulesets_effective_seq_pos"),
        CheckConstraint(
            "default_decision IN ('APPROVE', 'HOLD', 'DECLINE')",
            name="ck_rulesets_default_decision",
        ),
    )

    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    effective_seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[str] = mapped_column(Text, nullable=False)
    default_decision: Mapped[str] = mapped_column(Text, nullable=False)
    default_reason: Mapped[str] = mapped_column(Text, nullable=False)
    compiled_rules_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    compilation_failed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    session: Mapped[NightSession] = relationship(back_populates="rulesets")


class EventRecord(Base):
    """Ordered, validated event history and idempotent response store."""

    __tablename__ = "events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id", "account_id"],
            ["accounts.session_id", "accounts.account_id"],
            name="fk_events_session_account",
            ondelete="CASCADE",
        ),
        CheckConstraint("seq >= 1", name="ck_events_seq_pos"),
        CheckConstraint("amount IS NULL OR amount > 0", name="ck_events_amount_pos"),
        CheckConstraint("response_status IN (200, 422)", name="ck_events_response_status"),
        Index("ix_events_session_customer_ts", "session_id", "customer_id", "ts"),
        Index("ix_events_session_account_ts", "session_id", "account_id", "ts"),
        Index("ix_events_session_card_ts", "session_id", "card_id", "ts"),
        Index("ix_events_session_device_ts", "session_id", "device_id", "ts"),
        Index("ix_events_session_cp_ts", "session_id", "counterparty_account_id", "ts"),
    )

    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    account_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    card_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    device_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    counterparty_account_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount: Mapped[int | None] = mapped_column(WholeTakaNumeric(), nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)
    decision: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    session: Mapped[NightSession] = relationship(back_populates="events")


class Hold(Base):
    """Reserved fund hold created by a HOLD decision and resolved via ANALYST_VERDICT."""

    __tablename__ = "holds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id", "seq"],
            ["events.session_id", "events.seq"],
            name="fk_holds_session_event",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["session_id", "account_id"],
            ["accounts.session_id", "accounts.account_id"],
            name="fk_holds_session_account",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["session_id", "receiver_account_id"],
            ["accounts.session_id", "accounts.account_id"],
            name="fk_holds_session_receiver_account",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["session_id", "resolved_by_seq"],
            ["events.session_id", "events.seq"],
            name="fk_holds_session_resolved_event",
            ondelete="SET NULL",
        ),
        CheckConstraint("seq >= 1", name="ck_holds_seq_pos"),
        CheckConstraint("amount > 0", name="ck_holds_amount_pos"),
        CheckConstraint(
            "status IN ('OPEN', 'RELEASED', 'CAPTURED')",
            name="ck_holds_status",
        ),
        CheckConstraint(
            "resolved_by_seq IS NULL OR resolved_by_seq > seq",
            name="ck_holds_resolved_seq_after",
        ),
        Index("ix_holds_session_account_status", "session_id", "account_id", "status"),
    )

    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(Text, nullable=False)
    receiver_account_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount: Mapped[int] = mapped_column(WholeTakaNumeric(), nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="OPEN", server_default=text("'OPEN'")
    )
    resolved_by_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    session: Mapped[NightSession] = relationship(back_populates="holds")


class HoldHourUsage(Base):
    """Per-session Dhaka clock hour counter for final HOLD capacity tracking."""

    __tablename__ = "hold_hour_usage"
    __table_args__ = (
        CheckConstraint("used_count >= 0", name="ck_hold_hour_usage_nonneg"),
    )

    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    hour_bucket_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    used_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    session: Mapped[NightSession] = relationship(back_populates="hold_hour_usages")


class ConfirmedFraudPayee(Base):
    """Payees confirmed as fraudsters via ANALYST_VERDICT=FRAUD on a TRANSFER."""

    __tablename__ = "confirmed_fraud_payees"
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id", "confirmed_at_seq"],
            ["events.session_id", "events.seq"],
            name="fk_confirmed_fraud_session_event",
            ondelete="CASCADE",
        ),
        CheckConstraint("confirmed_at_seq >= 1", name="ck_confirmed_fraud_seq_pos"),
    )

    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    counterparty_account_id: Mapped[str] = mapped_column(Text, primary_key=True)
    confirmed_at_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    session: Mapped[NightSession] = relationship(back_populates="confirmed_fraud_payees")
