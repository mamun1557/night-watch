"""Hybrid PostgreSQL + asyncio out-of-order resequencing and concurrency coordinator."""

import asyncio
from dataclasses import dataclass, field
import time
from typing import Any

import anyio

from app.schemas.events import EventValidationError, canonical_payload_hash, parse_and_validate_event
from app.services.decide_service import execute_locked_event, probe_session_state

MULTI_WORKER_POLL_INTERVAL_SECONDS = 0.15


@dataclass
class _SessionWaiter:
    """Per-session in-process coordination state backed by PostgreSQL truth."""

    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    exec_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending_seqs: set[int] = field(default_factory=set)
    known_next_seq: int | None = None
    gap_timeout_ms: int = 1500
    gap_start_by_target: dict[int, float] = field(default_factory=dict)


class SessionCoordinator:
    """Coordinates OOO gap waiting and multi-worker DB-serialized event execution."""

    def __init__(self) -> None:
        self._waiters: dict[tuple[int, str], _SessionWaiter] = {}

    def _key(self, session_id: str) -> tuple[int, str]:
        return (id(asyncio.get_running_loop()), session_id)

    def _get_waiter(self, session_id: str) -> _SessionWaiter:
        k = self._key(session_id)
        waiter = self._waiters.get(k)
        if waiter is None:
            waiter = _SessionWaiter()
            self._waiters[k] = waiter
        return waiter

    async def _advance_and_notify(self, session_id: str, new_next_seq: int | None) -> None:
        waiter = self._waiters.get(self._key(session_id))
        if waiter is None:
            return
        async with waiter.condition:
            if new_next_seq is not None:
                if waiter.known_next_seq is None or new_next_seq > waiter.known_next_seq:
                    waiter.known_next_seq = new_next_seq
                stale_targets = [t for t in waiter.gap_start_by_target if t < new_next_seq]
                for t in stale_targets:
                    waiter.gap_start_by_target.pop(t, None)
            waiter.condition.notify_all()

    async def _wait_for_turn(
        self,
        session_id: str,
        seq: int,
        payload: dict[str, Any],
        payload_hash: str,
        initial_next_seq: int,
        gap_timeout_ms: int,
    ) -> tuple[tuple[int, dict[str, Any]] | None, bool]:
        """Wait without holding any DB transaction until seq reaches turn or gap times out."""
        waiter = self._get_waiter(session_id)
        gap_timeout_sec = gap_timeout_ms / 1000.0

        async with waiter.condition:
            if waiter.known_next_seq is None or initial_next_seq > waiter.known_next_seq:
                waiter.known_next_seq = initial_next_seq
            waiter.gap_timeout_ms = gap_timeout_ms
            waiter.pending_seqs.add(seq)
            try:
                while True:
                    now = time.monotonic()
                    cur_next = waiter.known_next_seq or initial_next_seq

                    if seq <= cur_next:
                        return None, False

                    if cur_next not in waiter.gap_start_by_target:
                        waiter.gap_start_by_target[cur_next] = now
                    gap_elapsed = now - waiter.gap_start_by_target[cur_next]

                    if gap_elapsed >= gap_timeout_sec:
                        min_pending = min(waiter.pending_seqs) if waiter.pending_seqs else seq
                        if seq == min_pending:
                            return None, True

                    remaining_gap = max(0.01, gap_timeout_sec - gap_elapsed)
                    wait_slice = min(MULTI_WORKER_POLL_INTERVAL_SECONDS, remaining_gap)

                    got_notified = False
                    try:
                        await asyncio.wait_for(waiter.condition.wait(), timeout=wait_slice)
                        got_notified = True
                    except TimeoutError:
                        got_notified = False

                    if not got_notified:
                        # Only lowest pending waiter probes PostgreSQL for multi-worker progress
                        min_pending = min(waiter.pending_seqs) if waiter.pending_seqs else seq
                        if seq == min_pending:
                            waiter.condition.release()
                            try:
                                db_probe = await anyio.to_thread.run_sync(
                                    probe_session_state, session_id, seq, payload, payload_hash
                                )
                            finally:
                                await waiter.condition.acquire()

                            if db_probe.immediate_response is not None:
                                return db_probe.immediate_response, False
                            if db_probe.next_expected_seq is not None:
                                if (
                                    waiter.known_next_seq is None
                                    or db_probe.next_expected_seq > waiter.known_next_seq
                                ):
                                    waiter.known_next_seq = db_probe.next_expected_seq
                                    stale = [
                                        t for t in waiter.gap_start_by_target if t < db_probe.next_expected_seq
                                    ]
                                    for t in stale:
                                        waiter.gap_start_by_target.pop(t, None)
                                    waiter.condition.notify_all()
            finally:
                waiter.pending_seqs.discard(seq)

    async def handle_request(self, raw_body: bytes) -> tuple[int, dict[str, Any]]:
        """Validate, coordinate OOO resequencing if needed, and execute atomically in PostgreSQL."""
        try:
            payload, ts = parse_and_validate_event(raw_body)
        except EventValidationError as exc:
            return exc.status_code, {"error": exc.error_code}

        payload_hash = canonical_payload_hash(payload)
        session_id: str = payload["session_id"]
        seq: int = payload["seq"]
        event_type: str = payload["type"]
        waiter = self._get_waiter(session_id)

        # SESSION_START executes directly under per-session lock + PostgreSQL advisory lock
        if event_type == "SESSION_START":
            async with waiter.exec_lock:
                status_code, body, next_seq = await anyio.to_thread.run_sync(
                    execute_locked_event, payload, ts, payload_hash, False
                )
            await self._advance_and_notify(session_id, next_seq)
            return status_code, body

        allow_gap_skip = False
        known_next = waiter.known_next_seq
        if known_next is not None and seq == known_next:
            pass
        elif known_next is not None and seq > known_next:
            early_resp, allow_gap_skip = await self._wait_for_turn(
                session_id=session_id,
                seq=seq,
                payload=payload,
                payload_hash=payload_hash,
                initial_next_seq=known_next,
                gap_timeout_ms=waiter.gap_timeout_ms,
            )
            if early_resp is not None:
                return early_resp
        else:
            # Either unknown session in this worker or seq < known_next (duplicate/stale)
            probe = await anyio.to_thread.run_sync(
                probe_session_state, session_id, seq, payload, payload_hash
            )
            if probe.immediate_response is not None:
                return probe.immediate_response

            assert probe.next_expected_seq is not None
            assert probe.gap_timeout_ms is not None
            async with waiter.condition:
                if waiter.known_next_seq is None or probe.next_expected_seq > waiter.known_next_seq:
                    waiter.known_next_seq = probe.next_expected_seq
                waiter.gap_timeout_ms = probe.gap_timeout_ms

            if seq > probe.next_expected_seq:
                early_resp, allow_gap_skip = await self._wait_for_turn(
                    session_id=session_id,
                    seq=seq,
                    payload=payload,
                    payload_hash=payload_hash,
                    initial_next_seq=probe.next_expected_seq,
                    gap_timeout_ms=probe.gap_timeout_ms,
                )
                if early_resp is not None:
                    return early_resp

        # Execute atomically under per-session async lock (bounds DB pool usage) + PostgreSQL FOR UPDATE
        while True:
            async with waiter.exec_lock:
                status_code, body, next_seq = await anyio.to_thread.run_sync(
                    execute_locked_event, payload, ts, payload_hash, allow_gap_skip
                )
            if status_code == 409 and body.get("error") == "GAP_WAIT_REQUIRED" and next_seq is not None:
                early_resp, allow_gap_skip = await self._wait_for_turn(
                    session_id=session_id,
                    seq=seq,
                    payload=payload,
                    payload_hash=payload_hash,
                    initial_next_seq=next_seq,
                    gap_timeout_ms=waiter.gap_timeout_ms,
                )
                if early_resp is not None:
                    return early_resp
                continue

            await self._advance_and_notify(session_id, next_seq)
            return status_code, body


_coordinator = SessionCoordinator()


async def process_decide_async(raw_body: bytes) -> tuple[int, dict[str, Any]]:
    """Async entrypoint for POST /decide."""
    return await _coordinator.handle_request(raw_body)
