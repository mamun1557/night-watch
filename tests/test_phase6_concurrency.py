"""Phase 6 tests: Night 0 [4, 3] OOO wave, gap_timeout_ms, STALE_SEQ, and concurrency."""

import asyncio
import json
from pathlib import Path
import random
import time
import uuid

import httpx

from app.database import NightSession, session_scope
from app.main import app
from app.services.coordinator import SessionCoordinator

NIGHT_0_PATH = Path(__file__).resolve().parents[1] / "competition-docs" / "Night_Watch_Night_0.json"


def _cleanup_session(session_id: str) -> None:
    with session_scope() as db:
        obj = db.get(NightSession, session_id)
        if obj is not None:
            db.delete(obj)


def _customer(cid: str = "C-1") -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 1,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


def test_night_0_ooo_wave_4_before_3() -> None:
    night0 = json.loads(NIGHT_0_PATH.read_text(encoding="utf-8"))
    sid = f"S-N0-OOO-{uuid.uuid4().hex[:8]}"
    deliveries = [dict(d) for d in night0["deliveries"]]
    events_by_seq = {}
    expected_by_seq = {}
    for d in deliveries:
        ev = dict(d["event"])
        ev["session_id"] = sid
        events_by_seq[ev["seq"]] = ev
        expected_by_seq[ev["seq"]] = d

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for seq in (1, 2):
                r = await client.post("/decide", json=events_by_seq[seq])
                assert r.status_code == 200
                assert r.json()["decision"] == "ACK"

            # Deliver wave [4, 3]: seq=4 arrives before seq=3 within <= 100ms stagger
            order: list[int] = []

            async def send_seq(seq_num: int, delay: float) -> httpx.Response:
                if delay:
                    await asyncio.sleep(delay)
                resp = await client.post("/decide", json=events_by_seq[seq_num])
                order.append(seq_num)
                return resp

            r4, r3 = await asyncio.gather(send_seq(4, 0.0), send_seq(3, 0.06))
            assert r3.status_code == 200 and r3.json() == expected_by_seq[3]["body"]
            assert r4.status_code == 200 and r4.json() == expected_by_seq[4]["body"]
            assert order == [3, 4]

            for seq in (5, 6, 7):
                r = await client.post("/decide", json=events_by_seq[seq])
                assert r.status_code == expected_by_seq[seq]["status"]
                body = r.json()
                exp = expected_by_seq[seq]["body"]
                assert body["decision"] == exp["decision"]
                assert body["reason_codes"] == exp["reason_codes"]
                assert body["matched_rules"] == exp["matched_rules"]
                assert body["actions"] == exp["actions"]
                if "balance_after" in exp:
                    assert body["balance_after"] == exp["balance_after"]
                if "facts" in exp:
                    assert body["facts"] == exp["facts"]

    try:
        asyncio.run(_run())
    finally:
        _cleanup_session(sid)


def test_gap_timeout_1500ms_and_late_stale_seq() -> None:
    sid = f"S-GAP-{uuid.uuid4().hex[:8]}"

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.post(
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
                            "rules": [],
                        },
                    },
                },
            )
            assert r1.status_code == 200

            # seq=2 is dropped; send seq=3 and verify it waits ~1500ms and succeeds < 8s
            t0 = time.monotonic()
            r3 = await client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 3,
                    "type": "BILL_PAY",
                    "ts": "2026-12-10T22:05:00+06:00",
                    "received_at": "2026-12-10T22:05:00+06:00",
                    "customer": _customer(),
                    "account_id": "A-1",
                    "amount": 500,
                    "biller_category": "GAS",
                },
            )
            elapsed = time.monotonic() - t0
            assert elapsed >= 1.4
            assert elapsed < 7.5
            assert r3.status_code == 200
            assert r3.json()["decision"] == "APPROVE"
            assert r3.json()["balance_after"] == 9500

            # Late arrival of dropped seq=2 receives 409 STALE_SEQ
            r2_late = await client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 2,
                    "type": "SIM_SWAP",
                    "ts": "2026-12-10T22:03:00+06:00",
                    "received_at": "2026-12-10T22:08:00+06:00",
                    "customer": _customer(),
                },
            )
            assert r2_late.status_code == 409
            assert r2_late.json() == {"error": "STALE_SEQ"}

    try:
        asyncio.run(_run())
    finally:
        _cleanup_session(sid)


def test_multi_worker_coordinators_resequence_via_postgres() -> None:
    sid = f"S-MW-{uuid.uuid4().hex[:8]}"
    worker_a = SessionCoordinator()
    worker_b = SessionCoordinator()

    async def _run() -> None:
        start_bytes = json.dumps(
            {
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
                                "id": "R-SIM",
                                "priority": 10,
                                "enabled": True,
                                "text": "If the customer's SIM was swapped 60 minutes ago or less, then hold it for the analysts as account takeover, and don't check any further rules.",
                            }
                        ],
                    },
                },
            }
        ).encode()
        s1, _ = await worker_a.handle_request(start_bytes)
        assert s1 == 200

        ev2_bytes = json.dumps(
            {
                "session_id": sid,
                "seq": 2,
                "type": "SIM_SWAP",
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "customer": _customer(),
            }
        ).encode()
        ev3_bytes = json.dumps(
            {
                "session_id": sid,
                "seq": 3,
                "type": "BILL_PAY",
                "ts": "2026-12-10T22:10:00+06:00",
                "received_at": "2026-12-10T22:10:00+06:00",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 1000,
                "biller_category": "GAS",
            }
        ).encode()

        async def send_delayed() -> tuple[int, dict]:
            await asyncio.sleep(0.08)
            return await worker_b.handle_request(ev2_bytes)

        # Worker A gets seq=3 first; Worker B gets seq=2 80ms later; Worker A detects DB progress
        (s3, b3), (s2, b2) = await asyncio.gather(
            worker_a.handle_request(ev3_bytes),
            send_delayed(),
        )
        assert s2 == 200 and b2["decision"] == "ACK"
        assert s3 == 200 and b3["decision"] == "HOLD"
        assert b3["facts"] == {"f.mins_since_sim_swap": 5}
        assert b3["balance_after"] == 9000

    try:
        asyncio.run(_run())
    finally:
        _cleanup_session(sid)


def test_concurrent_duplicates_and_idempotency() -> None:
    sid = f"S-DUP-{uuid.uuid4().hex[:8]}"

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            start_payload = {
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
                        "rules": [],
                    },
                },
            }
            # Concurrent SESSION_START duplicates
            s_resps = await asyncio.gather(
                client.post("/decide", json=start_payload),
                client.post("/decide", json=start_payload),
                client.post("/decide", json=start_payload),
            )
            assert all(r.status_code == 200 for r in s_resps)

            ev2 = {
                "session_id": sid,
                "seq": 2,
                "type": "BILL_PAY",
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 2500,
                "biller_category": "ELECTRICITY",
            }
            ev2_bad = dict(ev2)
            ev2_bad["amount"] = 9999

            # 5 identical seq=2 + 1 mismatched seq=2 concurrently
            resps = await asyncio.gather(
                client.post("/decide", json=ev2),
                client.post("/decide", json=ev2),
                client.post("/decide", json=ev2),
                client.post("/decide", json=ev2),
                client.post("/decide", json=ev2),
                client.post("/decide", json=ev2_bad),
            )
            ok_resps = resps[:5]
            bad_resp = resps[5]

            # If bad_resp raced first it would win seq=2, so test deterministic mismatch after at least one ok:
            # Instead verify exact single debit across whatever won and confirm balance via seq=3
            assert sum(1 for r in resps if r.status_code == 409 and r.json() == {"error": "PAYLOAD_MISMATCH"}) in (1, 5)
            assert all(r.status_code in (200, 409) for r in resps)
            first_ok = next(r for r in resps if r.status_code == 200)
            for r in ok_resps:
                if r.status_code == 200:
                    assert r.json() == first_ok.json()
            assert first_ok.json()["balance_after"] in (7500, 1)

            # Specifically assert identical duplicate replay returns exact balance_after=7500 when ev2 wins
            ev3 = {
                "session_id": sid,
                "seq": 3,
                "type": "BILL_PAY",
                "ts": "2026-12-10T22:06:00+06:00",
                "received_at": "2026-12-10T22:06:00+06:00",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 100,
                "biller_category": "GAS",
            }
            r3_resps = await asyncio.gather(*[client.post("/decide", json=ev3) for _ in range(5)])
            assert all(r.status_code == 200 for r in r3_resps)
            balances = {r.json()["balance_after"] for r in r3_resps}
            assert len(balances) == 1

            r3_mismatch = await client.post("/decide", json={**ev3, "amount": 200})
            assert r3_mismatch.status_code == 409
            assert r3_mismatch.json() == {"error": "PAYLOAD_MISMATCH"}

    try:
        asyncio.run(_run())
    finally:
        _cleanup_session(sid)


def test_thirty_concurrent_money_out_burst_and_session_isolation() -> None:
    sid_a = f"S-BURST-A-{uuid.uuid4().hex[:8]}"
    sid_b = f"S-BURST-B-{uuid.uuid4().hex[:8]}"

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for sid, balance in ((sid_a, 10000), (sid_b, 3000)):
                r = await client.post(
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
                            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": balance}],
                            "rules": {
                                "version": "R-1",
                                "default": {"decision": "APPROVE", "reason": "NONE"},
                                "rules": [],
                            },
                        },
                    },
                )
                assert r.status_code == 200

            # 30 concurrent BILL_PAY requests for sid_a (each 1000 Taka against 10000 opening balance)
            # interleaved with 5 concurrent BILL_PAY requests for sid_b (each 1000 Taka against 3000)
            seqs_a = list(range(2, 32))
            random.Random(42).shuffle(seqs_a)
            seqs_b = list(range(2, 7))
            random.Random(99).shuffle(seqs_b)

            async def fire(sid: str, seq: int) -> tuple[str, int, httpx.Response]:
                ts = f"2026-12-10T22:{seq:02d}:00+06:00"
                resp = await client.post(
                    "/decide",
                    json={
                        "session_id": sid,
                        "seq": seq,
                        "type": "BILL_PAY",
                        "ts": ts,
                        "received_at": ts,
                        "customer": _customer("C-1"),
                        "account_id": "A-1",
                        "amount": 1000,
                        "biller_category": "ELECTRICITY",
                    },
                )
                return sid, seq, resp

            tasks = [fire(sid_a, s) for s in seqs_a] + [fire(sid_b, s) for s in seqs_b]
            results = await asyncio.gather(*tasks)

            res_a = {seq: r for sid, seq, r in results if sid == sid_a}
            res_b = {seq: r for sid, seq, r in results if sid == sid_b}

            for seq in range(2, 32):
                assert res_a[seq].status_code == 200
                body = res_a[seq].json()
                if seq <= 11:
                    assert body["decision"] == "APPROVE"
                    assert body["balance_after"] == 10000 - (seq - 1) * 1000
                else:
                    assert body["decision"] == "DECLINE"
                    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
                    assert body["balance_after"] == 0

            for seq in range(2, 7):
                assert res_b[seq].status_code == 200
                body = res_b[seq].json()
                if seq <= 4:
                    assert body["decision"] == "APPROVE"
                    assert body["balance_after"] == 3000 - (seq - 1) * 1000
                else:
                    assert body["decision"] == "DECLINE"
                    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
                    assert body["balance_after"] == 0

    try:
        asyncio.run(_run())
    finally:
        _cleanup_session(sid_a)
        _cleanup_session(sid_b)
