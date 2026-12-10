"""Schema, constraint, CRUD, and session isolation tests for Night Watch database models."""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.database import (
    Account,
    Base,
    ConfirmedFraudPayee,
    EventRecord,
    Hold,
    HoldHourUsage,
    NightSession,
    Ruleset,
    WholeTakaNumeric,
    get_engine,
    session_scope,
)

DHAKA_TZ = timezone(timedelta(hours=6))


def _has_configured_database() -> bool:
    url = get_settings().sqlalchemy_database_url
    return bool(url and "CHANGE_ME" not in url)


requires_live_db = pytest.mark.skipif(
    not _has_configured_database(),
    reason="DATABASE_URL is not configured for live Supabase PostgreSQL testing.",
)


def test_metadata_defines_all_seven_tables_and_composite_keys() -> None:
    expected_pks = {
        "sessions": ("session_id",),
        "accounts": ("session_id", "account_id"),
        "rulesets": ("session_id", "effective_seq"),
        "events": ("session_id", "seq"),
        "holds": ("session_id", "seq"),
        "hold_hour_usage": ("session_id", "hour_bucket_start"),
        "confirmed_fraud_payees": ("session_id", "counterparty_account_id"),
    }
    assert set(expected_pks).issubset(Base.metadata.tables.keys())

    for table_name, pk_cols in expected_pks.items():
        table = Base.metadata.tables[table_name]
        actual_pk = tuple(col.name for col in table.primary_key.columns)
        assert actual_pk == pk_cols


def test_monetary_and_jsonb_column_types() -> None:
    accounts = Base.metadata.tables["accounts"]
    events = Base.metadata.tables["events"]
    holds = Base.metadata.tables["holds"]
    rulesets = Base.metadata.tables["rulesets"]

    assert isinstance(accounts.c.opening_balance.type, WholeTakaNumeric)
    assert isinstance(accounts.c.available_balance.type, WholeTakaNumeric)
    assert isinstance(events.c.amount.type, WholeTakaNumeric)
    assert isinstance(holds.c.amount.type, WholeTakaNumeric)

    assert isinstance(rulesets.c.compiled_rules_json.type, JSONB)
    assert isinstance(events.c.payload_json.type, JSONB)
    assert isinstance(events.c.response_json.type, JSONB)

    numeric_type = WholeTakaNumeric()
    large_taka = 10**22
    assert numeric_type.process_bind_param(large_taka, None) == large_taka
    assert numeric_type.process_result_value(large_taka, None) == large_taka
    with pytest.raises(TypeError):
        numeric_type.process_bind_param(True, None)


@requires_live_db
def test_supabase_connectivity_and_tables_exist() -> None:
    engine = get_engine()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar_one() == 1
        table_names = set(inspect(conn).get_table_names())
        assert {
            "sessions",
            "accounts",
            "rulesets",
            "events",
            "holds",
            "hold_hour_usage",
            "confirmed_fraud_payees",
        }.issubset(table_names)


@requires_live_db
def test_crud_and_session_isolation() -> None:
    s1 = f"TEST-S1-{uuid.uuid4().hex[:8]}"
    s2 = f"TEST-S2-{uuid.uuid4().hex[:8]}"
    t0 = datetime(2026, 12, 10, 22, 30, 0, tzinfo=DHAKA_TZ)
    t1 = datetime(2026, 12, 10, 23, 20, 0, tzinfo=DHAKA_TZ)
    t2 = datetime(2026, 12, 10, 23, 25, 0, tzinfo=DHAKA_TZ)
    hour_bucket = datetime(2026, 12, 10, 23, 0, 0, tzinfo=DHAKA_TZ)
    large_balance = 9_999_999_999_999  # exceeds 32-bit int

    try:
        with session_scope() as db:
            for sid, bal in [(s1, large_balance), (s2, 50000)]:
                db.add(
                    NightSession(
                        session_id=sid,
                        night_start=t0,
                        night_end=t0 + timedelta(hours=6),
                        hold_capacity_per_hour=5,
                        gap_timeout_ms=1500,
                        next_expected_seq=1,
                    )
                )
                db.add(
                    Account(
                        session_id=sid,
                        account_id="A-113",
                        customer_id="C-113",
                        opening_balance=bal,
                        available_balance=bal,
                        is_frozen=False,
                    )
                )
                db.add(
                    Ruleset(
                        session_id=sid,
                        effective_seq=1,
                        version="R-1",
                        default_decision="APPROVE",
                        default_reason="NONE",
                        compiled_rules_json=[{"id": "R-1", "when": {"all": []}, "stop": True}],
                        compilation_failed=False,
                    )
                )

            db.add(
                EventRecord(
                    session_id=s1,
                    seq=1,
                    event_type="TRANSFER",
                    ts=t1,
                    account_id="A-113",
                    customer_id="C-113",
                    counterparty_account_id="X-771",
                    amount=15000,
                    payload_json={"session_id": s1, "seq": 1, "amount": 15000},
                    payload_hash="hash-s1-1",
                    decision="HOLD",
                    response_status=200,
                    response_json={"decision": "HOLD", "balance_after": large_balance - 15000},
                )
            )
            db.add(
                EventRecord(
                    session_id=s1,
                    seq=2,
                    event_type="ANALYST_VERDICT",
                    ts=t2,
                    payload_json={"session_id": s1, "seq": 2, "ref_seq": 1, "verdict": "FRAUD"},
                    payload_hash="hash-s1-2",
                    decision="ACK",
                    response_status=200,
                    response_json={"decision": "ACK"},
                )
            )
            db.flush()

            db.add(
                Hold(
                    session_id=s1,
                    seq=1,
                    account_id="A-113",
                    amount=15000,
                    status="OPEN",
                )
            )
            db.add(HoldHourUsage(session_id=s1, hour_bucket_start=hour_bucket, used_count=1))
            db.add(
                ConfirmedFraudPayee(
                    session_id=s1,
                    counterparty_account_id="X-771",
                    confirmed_at_seq=2,
                )
            )

        with session_scope() as db:
            # Update hold resolution in s1 and verify s2 remains untouched.
            hold = db.get(Hold, (s1, 1))
            assert hold is not None
            hold.status = "RELEASED"
            hold.resolved_by_seq = 2
            hold.resolved_at = t2

            s2_acct = db.get(Account, (s2, "A-113"))
            assert s2_acct is not None
            assert s2_acct.available_balance == 50000
            assert db.get(ConfirmedFraudPayee, (s2, "X-771")) is None
            assert db.get(HoldHourUsage, (s2, hour_bucket)) is None

            # Delete s1 and confirm s2 survives intact.
            s1_obj = db.get(NightSession, s1)
            assert s1_obj is not None
            db.delete(s1_obj)

        with session_scope() as db:
            assert db.get(NightSession, s1) is None
            assert db.get(Account, (s1, "A-113")) is None
            assert db.get(NightSession, s2) is not None
            assert db.get(Account, (s2, "A-113")) is not None
            s2_events = db.scalars(
                select(EventRecord).where(EventRecord.session_id == s2)
            ).all()
            assert s2_events == []
    finally:
        with session_scope() as db:
            for sid in (s1, s2):
                obj = db.get(NightSession, sid)
                if obj is not None:
                    db.delete(obj)


@requires_live_db
def test_schema_constraints_enforced_by_postgres() -> None:
    sid = f"TEST-CK-{uuid.uuid4().hex[:8]}"
    other_sid = f"TEST-CK-OTHER-{uuid.uuid4().hex[:8]}"
    t0 = datetime(2026, 12, 10, 22, 30, 0, tzinfo=DHAKA_TZ)

    try:
        with session_scope() as db:
            db.add(
                NightSession(
                    session_id=sid,
                    night_start=t0,
                    night_end=t0 + timedelta(hours=4),
                    hold_capacity_per_hour=5,
                    gap_timeout_ms=1500,
                )
            )
            db.add(
                NightSession(
                    session_id=other_sid,
                    night_start=t0,
                    night_end=t0 + timedelta(hours=4),
                    hold_capacity_per_hour=5,
                    gap_timeout_ms=1500,
                )
            )
            db.add(
                Account(
                    session_id=sid,
                    account_id="A-1",
                    customer_id="C-1",
                    opening_balance=1000,
                    available_balance=1000,
                )
            )

        # Negative balance rejected by check constraint.
        with pytest.raises(IntegrityError):
            with session_scope() as db:
                db.add(
                    Account(
                        session_id=sid,
                        account_id="A-2",
                        customer_id="C-2",
                        opening_balance=1000,
                        available_balance=-1,
                    )
                )

        # Duplicate customer_id inside same session rejected by unique constraint.
        with pytest.raises(IntegrityError):
            with session_scope() as db:
                db.add(
                    Account(
                        session_id=sid,
                        account_id="A-3",
                        customer_id="C-1",
                        opening_balance=1000,
                        available_balance=1000,
                    )
                )

        # Cross-session account FK mismatch rejected (other_sid cannot reference sid's A-1).
        with pytest.raises(IntegrityError):
            with session_scope() as db:
                db.add(
                    EventRecord(
                        session_id=other_sid,
                        seq=1,
                        event_type="TRANSFER",
                        ts=t0,
                        account_id="A-1",
                        amount=100,
                        payload_json={"seq": 1},
                        payload_hash="h1",
                        decision="APPROVE",
                        response_status=200,
                        response_json={"decision": "APPROVE"},
                    )
                )
    finally:
        with session_scope() as db:
            for s in (sid, other_sid):
                obj = db.get(NightSession, s)
                if obj is not None:
                    db.delete(obj)
