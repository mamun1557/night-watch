"""Phase 5 end-to-end tests for POST /decide, historical features, ledger, and Night 0."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest

from app.database import NightSession, session_scope
from app.engine.ast import UnresolvedAggregationPolicyError
from app.engine.features import compute_tracked_facts
from app.main import app

NIGHT_0_PATH = Path(__file__).resolve().parents[1] / "competition-docs" / "Night_Watch_Night_0.json"
DHAKA_TZ = timezone(timedelta(hours=6))

client = TestClient(app)


def _cleanup_session(session_id: str) -> None:
    with session_scope() as db:
        obj = db.get(NightSession, session_id)
        if obj is not None:
            db.delete(obj)


def _base_customer(cid: str = "C-1", avg_out: int = 10000, home_geo: str = "Dhaka") -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 1,
        "avg_monthly_out": avg_out,
        "home_geo": home_geo,
    }


def test_night_0_end_to_end_via_post_decide() -> None:
    night0 = json.loads(NIGHT_0_PATH.read_text(encoding="utf-8"))
    sid = f"S-N0-{uuid.uuid4().hex[:8]}"

    try:
        for delivery in night0["deliveries"]:
            event = dict(delivery["event"])
            event["session_id"] = sid
            resp = client.post("/decide", json=event)
            assert resp.status_code == delivery["status"]

            actual = resp.json()
            expected = delivery["body"]
            assert actual["decision"] == expected["decision"]
            assert actual["reason_codes"] == expected["reason_codes"]
            assert actual["matched_rules"] == expected["matched_rules"]
            assert actual["actions"] == expected["actions"]
            if "balance_after" in expected:
                assert actual["balance_after"] == expected["balance_after"]
            if "facts" in expected:
                assert actual["facts"] == expected["facts"]
            if "explanation" in expected:
                assert isinstance(actual.get("explanation"), str) and actual["explanation"]
    finally:
        _cleanup_session(sid)


def test_validation_errors_and_idempotency_via_post_decide() -> None:
    sid = f"S-VAL-{uuid.uuid4().hex[:8]}"

    try:
        # 400 MALFORMED_JSON
        r_mal = client.post("/decide", content=b"{bad json", headers={"Content-Type": "application/json"})
        assert r_mal.status_code == 400
        assert r_mal.json() == {"error": "MALFORMED_JSON"}

        r_arr = client.post("/decide", json=[1, 2, 3])
        assert r_arr.status_code == 400
        assert r_arr.json() == {"error": "MALFORMED_JSON"}

        # 400 UNKNOWN_SESSION
        r_unk_sess = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "type": "SESSION_END",
                "ts": "2026-12-10T22:30:00+06:00",
                "received_at": "2026-12-10T22:30:00+06:00",
            },
        )
        assert r_unk_sess.status_code == 400
        assert r_unk_sess.json() == {"error": "UNKNOWN_SESSION"}

        # Valid SESSION_START
        start_evt = {
            "session_id": sid,
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
            "extra_unlisted_field": "ignored",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 1,
                "gap_timeout_ms": 1500,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
                ],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [],
                },
            },
        }
        assert client.post("/decide", json=start_evt).status_code == 200

        # 400 MISSING_FIELD & INVALID_FIELD do not consume seq=2
        r_miss = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "type": "TRANSFER",
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "customer": _base_customer(),
                "account_id": "A-1",
                "amount": 500,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Foo"},  # missing first_seen key!
            },
        )
        assert r_miss.status_code == 400
        assert r_miss.json() == {"error": "MISSING_FIELD"}

        r_unk_acct = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "type": "TRANSFER",
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "customer": _base_customer(),
                "account_id": "A-1",
                "amount": 500,
                "rail": "INTERNAL",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "A-999", "bank": "Byte City", "name": "Missing", "first_seen": None},
            },
        )
        assert r_unk_acct.status_code == 400
        assert r_unk_acct.json() == {"error": "UNKNOWN_ACCOUNT"}

        # Now valid seq=2 succeeds
        valid_seq2 = {
            "session_id": sid,
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:00+06:00",
            "customer": _base_customer(),
            "account_id": "A-1",
            "amount": 1000,
            "rail": "INTERNAL",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "A-2", "bank": "Byte City", "name": "C2", "first_seen": None},
        }
        r2 = client.post("/decide", json=valid_seq2)
        assert r2.status_code == 200
        assert r2.json()["decision"] == "APPROVE"
        assert r2.json()["balance_after"] == 9000

        # Duplicate seq=2 returns exact same response even after RULES_UPDATE
        r_upd_422 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 3,
                "type": "RULES_UPDATE",
                "ts": "2026-12-10T22:06:00+06:00",
                "received_at": "2026-12-10T22:06:00+06:00",
                "rules": {
                    "version": "R-BAD",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [{"id": "BAD", "priority": 1, "enabled": True, "text": "gibberish"}],
                },
            },
        )
        assert r_upd_422.status_code == 422
        assert r_upd_422.json() == {"error": "COMPILATION_FAILED"}

        # Duplicate of 422 seq=3 replays 422
        assert client.post("/decide", json={
            "session_id": sid,
            "seq": 3,
            "type": "RULES_UPDATE",
            "ts": "2026-12-10T22:06:00+06:00",
            "received_at": "2026-12-10T22:06:00+06:00",
            "rules": {
                "version": "R-BAD",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{"id": "BAD", "priority": 1, "enabled": True, "text": "gibberish"}],
            },
        }).status_code == 422

        # Duplicate seq=2 replay
        r2_dup = client.post("/decide", json=valid_seq2)
        assert r2_dup.status_code == 200
        assert r2_dup.json() == r2.json()

        # 409 PAYLOAD_MISMATCH on seq=2
        bad_seq2 = dict(valid_seq2)
        bad_seq2["amount"] = 2000
        r_mismatch = client.post("/decide", json=bad_seq2)
        assert r_mismatch.status_code == 409
        assert r_mismatch.json() == {"error": "PAYLOAD_MISMATCH"}

        # 409 STALE_SEQ
        r_end = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 5,
                "type": "SESSION_END",
                "ts": "2026-12-10T22:10:00+06:00",
                "received_at": "2026-12-10T22:10:00+06:00",
            },
        )
        assert r_end.status_code == 200
        r_stale = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 4,
                "type": "SIM_SWAP",
                "ts": "2026-12-10T22:08:00+06:00",
                "received_at": "2026-12-10T22:08:00+06:00",
                "customer": _base_customer(),
            },
        )
        assert r_stale.status_code == 409
        assert r_stale.json() == {"error": "STALE_SEQ"}
    finally:
        _cleanup_session(sid)


def test_ledger_holds_capacity_freeze_verdicts_and_money_in() -> None:
    sid = f"S-LED-{uuid.uuid4().hex[:8]}"

    try:
        # hold_capacity_per_hour = 1; R-HOLD holds amounts >= 1000, R-FREEZE declines & freezes amounts >= 5000
        assert (
            client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": "2026-12-10T22:00:00+06:00",
                    "received_at": "2026-12-10T22:00:00+06:00",
                    "config": {
                        "night_start": "2026-12-10T22:00:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 1,
                        "gap_timeout_ms": 1500,
                        "accounts": [
                            {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                            {"account_id": "A-2", "customer_id": "C-2", "balance": 1000},
                        ],
                        "rules": {
                            "version": "R-1",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [
                                {
                                    "id": "R-FREEZE",
                                    "priority": 10,
                                    "enabled": True,
                                    "text": "If the amount is 5000 Taka or more, then decline it as mule activity, freeze the account, and don't check any further rules.",
                                },
                                {
                                    "id": "R-HOLD",
                                    "priority": 20,
                                    "enabled": True,
                                    "text": "If the amount is 1000 Taka or more, then hold it for the analysts as account takeover, and don't check any further rules.",
                                },
                            ],
                        },
                    },
                },
            ).status_code
            == 200
        )

        # seq=2: INTERNAL TRANSFER 2000 -> HOLD (balance 10000 -> 8000; A-2 still 1000!)
        r2 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "type": "TRANSFER",
                "ts": "2026-12-10T22:10:00+06:00",
                "received_at": "2026-12-10T22:10:00+06:00",
                "customer": _base_customer("C-1"),
                "account_id": "A-1",
                "amount": 2000,
                "rail": "INTERNAL",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "A-2", "bank": "Byte City", "name": "C2", "first_seen": None},
            },
        )
        assert r2.status_code == 200
        assert r2.json()["decision"] == "HOLD"
        assert r2.json()["balance_after"] == 8000

        # seq=3: Second HOLD in hour 22 exceeds capacity=1 -> APPROVE + HOLD_CAPACITY_EXCEEDED + matched_rules kept
        r3 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 3,
                "type": "BILL_PAY",
                "ts": "2026-12-10T22:15:00+06:00",
                "received_at": "2026-12-10T22:15:00+06:00",
                "customer": _base_customer("C-1"),
                "account_id": "A-1",
                "amount": 1500,
                "biller_category": "ELECTRICITY",
            },
        )
        assert r3.status_code == 200
        assert r3.json()["decision"] == "APPROVE"
        assert r3.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r3.json()["matched_rules"] == ["R-HOLD"]
        assert r3.json()["balance_after"] == 6500

        # seq=4: ANALYST_VERDICT LEGIT on seq=2 -> captures hold & credits A-2 (1000 -> 3000); capacity NOT restored!
        r4 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 4,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:20:00+06:00",
                "received_at": "2026-12-10T22:20:00+06:00",
                "ref_seq": 2,
                "verdict": "LEGIT",
            },
        )
        assert r4.status_code == 200
        assert r4.json()["decision"] == "ACK"

        # seq=5: Verify A-2 now has 3000 via TRANSFER 2500 in hour 23 (fresh hour capacity!) -> HOLD -> 500
        r5 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 5,
                "type": "TRANSFER",
                "ts": "2026-12-10T23:05:00+06:00",
                "received_at": "2026-12-10T23:05:00+06:00",
                "customer": _base_customer("C-2"),
                "account_id": "A-2",
                "amount": 2500,
                "rail": "NPSB",
                "device_id": "D-2",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-999", "bank": "City", "name": "Fraudster", "first_seen": None},
            },
        )
        assert r5.status_code == 200
        assert r5.json()["decision"] == "HOLD"
        assert r5.json()["balance_after"] == 500

        # seq=6: ANALYST_VERDICT FRAUD on seq=5 -> releases 2500 back to A-2 (3000) AND marks X-999 confirmed_fraud
        r6 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 6,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T23:06:00+06:00",
                "received_at": "2026-12-10T23:06:00+06:00",
                "ref_seq": 5,
                "verdict": "FRAUD",
            },
        )
        assert r6.status_code == 200

        # seq=7: INSUFFICIENT_FUNDS on A-2 (3000 < 3500)
        r7 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 7,
                "type": "BILL_PAY",
                "ts": "2026-12-10T23:07:00+06:00",
                "received_at": "2026-12-10T23:07:00+06:00",
                "customer": _base_customer("C-2"),
                "account_id": "A-2",
                "amount": 3500,
                "biller_category": "GAS",
            },
        )
        assert r7.status_code == 200
        assert r7.json()["decision"] == "DECLINE"
        assert r7.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert r7.json()["balance_after"] == 3000

        # seq=8: DECLINE + FREEZE on A-1 (amount 5000 <= 6500)
        r8 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 8,
                "type": "BILL_PAY",
                "ts": "2026-12-10T23:08:00+06:00",
                "received_at": "2026-12-10T23:08:00+06:00",
                "customer": _base_customer("C-1"),
                "account_id": "A-1",
                "amount": 5000,
                "biller_category": "WATER",
            },
        )
        assert r8.status_code == 200
        assert r8.json()["decision"] == "DECLINE"
        assert r8.json()["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert r8.json()["balance_after"] == 6500

        # seq=9: Frozen A-1 declined at Step 2 with ACCOUNT_FROZEN
        r9 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 9,
                "type": "BILL_PAY",
                "ts": "2026-12-10T23:09:00+06:00",
                "received_at": "2026-12-10T23:09:00+06:00",
                "customer": _base_customer("C-1"),
                "account_id": "A-1",
                "amount": 100,
                "biller_category": "GAS",
            },
        )
        assert r9.status_code == 200
        assert r9.json()["decision"] == "DECLINE"
        assert r9.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert r9.json()["matched_rules"] == []

        # seq=10: SALARY_CREDIT still credits frozen A-1 (6500 -> 11500)
        r10 = client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 10,
                "type": "SALARY_CREDIT",
                "ts": "2026-12-10T23:10:00+06:00",
                "received_at": "2026-12-10T23:10:00+06:00",
                "customer": _base_customer("C-1"),
                "account_id": "A-1",
                "amount": 5000,
                "source": "ACME Corp",
            },
        )
        assert r10.status_code == 200
        assert r10.json()["decision"] == "APPROVE"
        assert r10.json()["balance_after"] == 11500
    finally:
        _cleanup_session(sid)


def test_historical_features_inclusive_windows_and_builtin_facts() -> None:
    sid = f"S-FEAT-{uuid.uuid4().hex[:8]}"

    try:
        assert (
            client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": "2026-12-10T22:00:00+06:00",
                    "received_at": "2026-12-10T22:00:00+06:00",
                    "config": {
                        "night_start": "2026-12-10T22:00:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 5,
                        "gap_timeout_ms": 1500,
                        "accounts": [
                            {"account_id": "A-1", "customer_id": "C-1", "balance": 50000},
                            {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
                        ],
                        "rules": {
                            "version": "R-1",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [],
                        },
                    },
                },
            ).status_code
            == 200
        )

        # seq=2: BENEFICIARY_ADD for X-1 at 22:05:00
        assert (
            client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 2,
                    "type": "BENEFICIARY_ADD",
                    "ts": "2026-12-10T22:05:00+06:00",
                    "received_at": "2026-12-10T22:05:00+06:00",
                    "customer": _base_customer("C-1"),
                    "beneficiary": {"account_id": "X-1", "bank": "EBL", "name": "Payee 1"},
                },
            ).status_code
            == 200
        )

        # seq=3: TRANSFER by A-1 to X-1 at 22:10:00 (exact 30m boundary later at 22:40:00)
        assert (
            client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 3,
                    "type": "TRANSFER",
                    "ts": "2026-12-10T22:10:00+06:00",
                    "received_at": "2026-12-10T22:10:00+06:00",
                    "customer": _base_customer("C-1"),
                    "account_id": "A-1",
                    "amount": 1000,
                    "rail": "NPSB",
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee 1", "first_seen": None},
                    "memo": "first memo",
                },
            ).status_code
            == 200
        )

        # seq=4: MFS_CASHOUT by A-2 at 22:20:00 (different account) and TRANSFER by A-2 to X-1
        assert (
            client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 4,
                    "type": "TRANSFER",
                    "ts": "2026-12-10T22:20:00+06:00",
                    "received_at": "2026-12-10T22:20:00+06:00",
                    "customer": _base_customer("C-2"),
                    "account_id": "A-2",
                    "amount": 2000,
                    "rail": "NPSB",
                    "device_id": "D-2",
                    "geo": "Sylhet",
                    "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee 1", "first_seen": "2026-12-01"},
                },
            ).status_code
            == 200
        )

        # Evaluate tracked facts directly at 22:40:00 for A-1 TRANSFER 3000 to X-1
        cur_payload = {
            "session_id": sid,
            "seq": 5,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:40:00+06:00",
            "received_at": "2026-12-10T22:40:00+06:00",
            "customer": _base_customer("C-1", avg_out=0, home_geo="Dhaka"),
            "account_id": "A-1",
            "amount": 3000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Rajshahi",
            "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee 1", "first_seen": "2026-12-01"},
        }
        cur_ts = datetime(2026, 12, 10, 22, 40, 0, tzinfo=DHAKA_TZ)
        with session_scope() as db:
            facts = compute_tracked_facts(
                db=db,
                session_id=sid,
                payload=cur_payload,
                current_ts=cur_ts,
                available_balance_before=49000,
                requested_facts=[
                    "account.balance",
                    "txn.hour",
                    "txn.geo_is_home",
                    "txn.amount_pct_of_monthly_avg",
                    "counterparty.first_seen_days",
                    "counterparty.mins_since_beneficiary_add",
                    "f.out_sum_30m",
                    "f.out_sum_30m_inc",
                    "f.payers_60m",
                    "f.senders_to_cp_60m",
                    "f.last_memo",
                    "f.card_max_30m",
                ],
            )
        assert facts["account.balance"] == 49000
        assert facts["txn.hour"] == 22
        assert facts["txn.geo_is_home"] is False
        assert facts["txn.amount_pct_of_monthly_avg"] == 300000  # 3000 * 100 // max(1, 0)
        assert facts["counterparty.first_seen_days"] == 9
        assert facts["counterparty.mins_since_beneficiary_add"] == 35
        assert facts["f.out_sum_30m"] == 1000  # inclusive boundary [22:10:00, 22:40:00]
        assert facts["f.out_sum_30m_inc"] == 4000  # 1000 + 3000 current
        assert facts["f.payers_60m"] == 2  # A-1 and A-2 (excludes current A-1 already counted)
        assert facts["f.senders_to_cp_60m"] == 2  # A-1 and A-2 (includes current A-1)
        assert facts["f.last_memo"] == "first memo"
        assert facts["f.card_max_30m"] is None  # no card_id on TRANSFER -> missing
    finally:
        _cleanup_session(sid)


def test_unresolved_multi_rule_policy_preserved_end_to_end() -> None:
    sid = f"S-UNR-{uuid.uuid4().hex[:8]}"

    try:
        assert (
            client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": "2026-12-10T22:00:00+06:00",
                    "received_at": "2026-12-10T22:00:00+06:00",
                    "config": {
                        "night_start": "2026-12-10T22:00:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 5,
                        "gap_timeout_ms": 1500,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                        "rules": {
                            "version": "R-1",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [
                                {
                                    "id": "R-1",
                                    "priority": 10,
                                    "enabled": True,
                                    "text": "If the amount is 100 Taka or more, then hold it for the analysts as account takeover, and keep checking the rest.",
                                },
                                {
                                    "id": "R-2",
                                    "priority": 20,
                                    "enabled": True,
                                    "text": "If the amount is 200 Taka or more, then decline it as mule activity, and don't check any further rules.",
                                },
                            ],
                        },
                    },
                },
            ).status_code
            == 200
        )

        with pytest.raises(UnresolvedAggregationPolicyError):
            client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 2,
                    "type": "BILL_PAY",
                    "ts": "2026-12-10T22:05:00+06:00",
                    "received_at": "2026-12-10T22:05:00+06:00",
                    "customer": _base_customer("C-1"),
                    "account_id": "A-1",
                    "amount": 500,
                    "biller_category": "ELECTRICITY",
                },
            )
    finally:
        _cleanup_session(sid)
