"""Event processing service with PostgreSQL advisory/row locking and idempotency."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.database.connection import session_scope
from app.database.models import Account, EventRecord, NightSession, Ruleset
from app.engine.ast import (
    AllCondition,
    AnyCondition,
    CompiledRule,
    CompiledRuleset,
    Condition,
    LeafCondition,
    NotCondition,
    RuleCompilationError,
    RuleOutcome,
)
from app.engine.compiler import compile_ruleset
from app.engine.evaluator import evaluate_ruleset, extract_referenced_facts
from app.engine.features import (
    build_event_field_lookup,
    compute_tracked_facts,
    extract_event_keys,
)
from app.ledger.service import (
    apply_analyst_verdict,
    apply_money_out_outcome,
    create_hold_record,
    credit_money_in,
    lock_accounts,
)
from app.schemas.events import (
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    MONEY_TYPES,
    EventValidationError,
    canonical_payload_hash,
    parse_and_validate_event,
    parse_dhaka_timestamp,
)

ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


@dataclass(frozen=True, slots=True)
class SessionProbeResult:
    """Result of a non-locking session/event probe before OOO waiting."""

    immediate_response: tuple[int, dict[str, Any]] | None = None
    next_expected_seq: int | None = None
    gap_timeout_ms: int | None = None


def _cond_from_dict(data: dict[str, Any]) -> Condition:
    if "all" in data:
        return AllCondition(tuple(_cond_from_dict(c) for c in data["all"]))
    if "any" in data:
        return AnyCondition(tuple(_cond_from_dict(c) for c in data["any"]))
    if "not" in data:
        return NotCondition(_cond_from_dict(data["not"]))
    return LeafCondition(fact=data["fact"], op=data["op"], value=data.get("value"))


def _serialize_rules_for_db(compiled: CompiledRuleset) -> list[dict[str, Any]]:
    return [
        {
            "id": rule.id,
            "priority": rule.priority,
            "enabled": rule.enabled,
            "when": rule.when.to_dict(),
            "then": rule.then.to_dict(),
            "stop": rule.stop,
        }
        for rule in compiled.rules
    ]


def _deserialize_ruleset(row: Ruleset) -> CompiledRuleset:
    rules: list[CompiledRule] = []
    for item in row.compiled_rules_json:
        then_obj = item["then"]
        rules.append(
            CompiledRule(
                id=item["id"],
                priority=int(item["priority"]),
                enabled=bool(item["enabled"]),
                when=_cond_from_dict(item["when"]),
                then=RuleOutcome(
                    decision=then_obj["decision"],
                    reason=then_obj["reason"],
                    freeze=bool(then_obj.get("freeze", False)),
                ),
                stop=bool(item["stop"]),
            )
        )
    return CompiledRuleset(
        version=row.version,
        default_decision=row.default_decision,  # type: ignore[arg-type]
        default_reason=row.default_reason,  # type: ignore[arg-type]
        rules=tuple(rules),
    )


def _store_event_record(
    db: Session,
    session_id: str,
    seq: int,
    event_type: str,
    ts: datetime,
    payload: dict[str, Any],
    payload_hash: str,
    decision: str | None,
    response_status: int,
    response_json: dict[str, Any],
) -> None:
    keys = extract_event_keys(payload)
    raw_amount = payload.get("amount")
    amount = (
        int(raw_amount)
        if isinstance(raw_amount, int) and not isinstance(raw_amount, bool)
        else None
    )
    db.add(
        EventRecord(
            session_id=session_id,
            seq=seq,
            event_type=event_type,
            ts=ts,
            account_id=keys["account_id"] if event_type in MONEY_TYPES else None,
            customer_id=keys["customer_id"],
            card_id=keys["card_id"],
            device_id=keys["device_id"],
            counterparty_account_id=keys["counterparty_account_id"],
            amount=amount,
            payload_json=payload,
            payload_hash=payload_hash,
            decision=decision,
            response_status=response_status,
            response_json=response_json,
        )
    )


def _load_active_ruleset(db: Session, session_id: str) -> CompiledRuleset:
    valid_row = db.scalar(
        select(Ruleset)
        .where(
            Ruleset.session_id == session_id,
            Ruleset.compilation_failed.is_(False),
        )
        .order_by(Ruleset.effective_seq.desc())
        .limit(1)
    )
    if valid_row is not None:
        return _deserialize_ruleset(valid_row)

    first_row = db.scalar(
        select(Ruleset)
        .where(Ruleset.session_id == session_id)
        .order_by(Ruleset.effective_seq.asc())
        .limit(1)
    )
    assert first_row is not None
    return CompiledRuleset(
        version=first_row.version,
        default_decision=first_row.default_decision,  # type: ignore[arg-type]
        default_reason=first_row.default_reason,  # type: ignore[arg-type]
        rules=(),
    )


def _format_fact_val(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    return str(value)


def _build_explanation(
    decision: str,
    matched_rules: list[str],
    reason_codes: list[str],
    facts: dict[str, Any],
) -> str:
    rule_part = ", ".join(matched_rules) if matched_rules else "default/pipeline"
    reason_part = ", ".join(reason_codes)
    if facts:
        fact_items = ", ".join(f"{k}={_format_fact_val(v)}" for k, v in facts.items())
        return f"{decision} by {rule_part} ({reason_part}); facts: {fact_items}."
    return f"{decision} by {rule_part} ({reason_part})."


def _check_money_accounts_exist(db: Session, session_id: str, payload: dict[str, Any]) -> bool:
    event_type = payload["type"]
    if event_type not in MONEY_TYPES:
        return True
    needed = [payload["account_id"]]
    if event_type == "TRANSFER" and payload.get("rail") == "INTERNAL":
        needed.append(payload["counterparty"]["account_id"])
    unique_needed = set(needed)
    found = db.scalars(
        select(Account.account_id).where(
            Account.session_id == session_id,
            Account.account_id.in_(unique_needed),
        )
    ).all()
    return len(set(found)) == len(unique_needed)


def probe_session_state(
    session_id: str,
    seq: int,
    payload: dict[str, Any],
    payload_hash: str,
) -> SessionProbeResult:
    """Short-lived read probe checking session, duplicates, accounts, and watermark."""
    with session_scope() as db:
        row = db.execute(
            select(NightSession, EventRecord)
            .outerjoin(
                EventRecord,
                (EventRecord.session_id == NightSession.session_id) & (EventRecord.seq == seq),
            )
            .where(NightSession.session_id == session_id)
        ).first()

        if row is None:
            return SessionProbeResult(immediate_response=(400, {"error": "UNKNOWN_SESSION"}))

        night_session, existing_event = row
        if existing_event is not None:
            if existing_event.payload_hash == payload_hash:
                return SessionProbeResult(
                    immediate_response=(existing_event.response_status, existing_event.response_json),
                    next_expected_seq=night_session.next_expected_seq,
                    gap_timeout_ms=night_session.gap_timeout_ms,
                )
            return SessionProbeResult(
                immediate_response=(409, {"error": "PAYLOAD_MISMATCH"}),
                next_expected_seq=night_session.next_expected_seq,
                gap_timeout_ms=night_session.gap_timeout_ms,
            )

        if not _check_money_accounts_exist(db, session_id, payload):
            return SessionProbeResult(
                immediate_response=(400, {"error": "UNKNOWN_ACCOUNT"}),
                next_expected_seq=night_session.next_expected_seq,
                gap_timeout_ms=night_session.gap_timeout_ms,
            )

        if seq < night_session.next_expected_seq:
            return SessionProbeResult(
                immediate_response=(409, {"error": "STALE_SEQ"}),
                next_expected_seq=night_session.next_expected_seq,
                gap_timeout_ms=night_session.gap_timeout_ms,
            )

        return SessionProbeResult(
            next_expected_seq=night_session.next_expected_seq,
            gap_timeout_ms=night_session.gap_timeout_ms,
        )


def _handle_session_start(
    db: Session,
    payload: dict[str, Any],
    ts: datetime,
    payload_hash: str,
) -> tuple[int, dict[str, Any], int | None]:
    session_id = payload["session_id"]
    seq = payload["seq"]

    # Transaction-scoped PostgreSQL advisory lock prevents concurrent SESSION_START PK races
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:sid, 0))"), {"sid": session_id})

    existing_session = db.scalar(
        select(NightSession).where(NightSession.session_id == session_id).with_for_update()
    )
    if existing_session is not None:
        existing_event = db.get(EventRecord, (session_id, seq))
        if existing_event is not None:
            if existing_event.payload_hash == payload_hash:
                return (
                    existing_event.response_status,
                    existing_event.response_json,
                    existing_session.next_expected_seq,
                )
            return 409, {"error": "PAYLOAD_MISMATCH"}, existing_session.next_expected_seq
        return 409, {"error": "STALE_SEQ"}, existing_session.next_expected_seq

    if seq != 1:
        return 400, {"error": "INVALID_FIELD"}, None

    config = payload["config"]
    night_start = parse_dhaka_timestamp(config["night_start"])
    night_end = parse_dhaka_timestamp(config["night_end"])

    night_session = NightSession(
        session_id=session_id,
        night_start=night_start,
        night_end=night_end,
        hold_capacity_per_hour=config["hold_capacity_per_hour"],
        gap_timeout_ms=config["gap_timeout_ms"],
        next_expected_seq=2,
    )
    db.add(night_session)

    for acct in config["accounts"]:
        bal = int(acct["balance"])
        db.add(
            Account(
                session_id=session_id,
                account_id=acct["account_id"],
                customer_id=acct["customer_id"],
                opening_balance=bal,
                available_balance=bal,
                is_frozen=False,
            )
        )

    rules_block = config["rules"]
    try:
        compiled = compile_ruleset(rules_block)
        db.add(
            Ruleset(
                session_id=session_id,
                effective_seq=1,
                version=compiled.version,
                default_decision=compiled.default_decision,
                default_reason=compiled.default_reason,
                compiled_rules_json=_serialize_rules_for_db(compiled),
                compilation_failed=False,
            )
        )
        status_code, body = 200, dict(ACK_BODY)
        decision: str | None = "ACK"
    except RuleCompilationError:
        db.add(
            Ruleset(
                session_id=session_id,
                effective_seq=1,
                version=str(rules_block["version"]),
                default_decision=str(rules_block["default"]["decision"]),
                default_reason=str(rules_block["default"]["reason"]),
                compiled_rules_json=[],
                compilation_failed=True,
            )
        )
        status_code, body = 422, {"error": "COMPILATION_FAILED"}
        decision = None

    db.flush()
    _store_event_record(
        db=db,
        session_id=session_id,
        seq=seq,
        event_type="SESSION_START",
        ts=ts,
        payload=payload,
        payload_hash=payload_hash,
        decision=decision,
        response_status=status_code,
        response_json=body,
    )
    return status_code, body, 2


def process_event_in_session(
    db: Session,
    payload: dict[str, Any],
    ts: datetime,
    payload_hash: str,
    allow_gap_skip: bool = True,
) -> tuple[int, dict[str, Any], int | None]:
    """Process one validated event under PostgreSQL row lock; returns (status, body, next_seq)."""
    event_type = payload["type"]
    if event_type == "SESSION_START":
        return _handle_session_start(db, payload, ts, payload_hash)

    session_id = payload["session_id"]
    seq = payload["seq"]

    night_session = db.scalar(
        select(NightSession).where(NightSession.session_id == session_id).with_for_update()
    )
    if night_session is None:
        return 400, {"error": "UNKNOWN_SESSION"}, None

    # Re-query EventRecord AFTER acquiring NightSession FOR UPDATE so READ COMMITTED sees newly committed rows
    if seq < night_session.next_expected_seq:
        existing_event = db.get(EventRecord, (session_id, seq))
        if existing_event is not None:
            if existing_event.payload_hash == payload_hash:
                return (
                    existing_event.response_status,
                    existing_event.response_json,
                    night_session.next_expected_seq,
                )
            return 409, {"error": "PAYLOAD_MISMATCH"}, night_session.next_expected_seq
        return 409, {"error": "STALE_SEQ"}, night_session.next_expected_seq

    # Validate & lock accounts before advancing seq watermark (400s do not consume seq)
    is_internal_transfer = event_type == "TRANSFER" and payload.get("rail") == "INTERNAL"
    locked_accounts: dict[str, Account] = {}
    receiver_id: str | None = None
    if event_type in MONEY_TYPES:
        account_id = payload["account_id"]
        lock_ids = [account_id]
        if is_internal_transfer:
            receiver_id = payload["counterparty"]["account_id"]
            lock_ids.append(receiver_id)
        locked_accounts = lock_accounts(db, session_id, lock_ids)
        if account_id not in locked_accounts:
            return 400, {"error": "UNKNOWN_ACCOUNT"}, night_session.next_expected_seq
        if receiver_id is not None and receiver_id not in locked_accounts:
            return 400, {"error": "UNKNOWN_ACCOUNT"}, night_session.next_expected_seq

    if seq > night_session.next_expected_seq and not allow_gap_skip:
        return 409, {"error": "GAP_WAIT_REQUIRED"}, night_session.next_expected_seq

    night_session.next_expected_seq = seq + 1

    if event_type == "RULES_UPDATE":
        rules_block = payload["rules"]
        try:
            compiled = compile_ruleset(rules_block)
            db.add(
                Ruleset(
                    session_id=session_id,
                    effective_seq=seq,
                    version=compiled.version,
                    default_decision=compiled.default_decision,
                    default_reason=compiled.default_reason,
                    compiled_rules_json=_serialize_rules_for_db(compiled),
                    compilation_failed=False,
                )
            )
            status_code, body, decision = 200, dict(ACK_BODY), "ACK"
        except RuleCompilationError:
            db.add(
                Ruleset(
                    session_id=session_id,
                    effective_seq=seq,
                    version=str(rules_block["version"]),
                    default_decision=str(rules_block["default"]["decision"]),
                    default_reason=str(rules_block["default"]["reason"]),
                    compiled_rules_json=[],
                    compilation_failed=True,
                )
            )
            status_code, body, decision = 422, {"error": "COMPILATION_FAILED"}, None

        _store_event_record(
            db, session_id, seq, event_type, ts, payload, payload_hash, decision, status_code, body
        )
        return status_code, body, seq + 1

    if event_type == "ANALYST_VERDICT":
        body = dict(ACK_BODY)
        _store_event_record(
            db, session_id, seq, event_type, ts, payload, payload_hash, "ACK", 200, body
        )
        db.flush()
        apply_analyst_verdict(
            db=db,
            session_id=session_id,
            verdict_seq=seq,
            verdict_ts=ts,
            ref_seq=int(payload["ref_seq"]),
            verdict=str(payload["verdict"]),
        )
        return 200, body, seq + 1

    if event_type not in MONEY_TYPES:
        body = dict(ACK_BODY)
        _store_event_record(
            db, session_id, seq, event_type, ts, payload, payload_hash, "ACK", 200, body
        )
        return 200, body, seq + 1

    # Step 1: Money coming in (Problem Statement §10.2)
    amount = int(payload["amount"])
    account_id = payload["account_id"]
    if event_type in MONEY_IN_TYPES:
        acct = locked_accounts[account_id]
        acct.available_balance = int(acct.available_balance) + amount
        balance_after = int(acct.available_balance)
        body = {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": balance_after,
            "explanation": f"APPROVE {event_type} credit of {amount} Taka; balance_after={balance_after}.",
        }
        _store_event_record(
            db, session_id, seq, event_type, ts, payload, payload_hash, "APPROVE", 200, body
        )
        return 200, body, seq + 1

    # Money-out pipeline (Steps 2-7)
    assert event_type in MONEY_OUT_TYPES
    sender = locked_accounts[account_id]
    receiver = (
        locked_accounts[receiver_id]
        if receiver_id is not None and receiver_id != account_id
        else None
    )

    # Step 2: Frozen account
    if sender.is_frozen:
        balance_after = int(sender.available_balance)
        body = {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": balance_after,
            "explanation": "DECLINE because account is frozen (ACCOUNT_FROZEN).",
        }
        _store_event_record(
            db, session_id, seq, event_type, ts, payload, payload_hash, "DECLINE", 200, body
        )
        return 200, body, seq + 1

    # Step 3: Insufficient funds
    balance_before = int(sender.available_balance)
    if balance_before < amount:
        body = {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": balance_before,
            "explanation": "DECLINE due to insufficient available balance (INSUFFICIENT_FUNDS).",
        }
        _store_event_record(
            db, session_id, seq, event_type, ts, payload, payload_hash, "DECLINE", 200, body
        )
        return 200, body, seq + 1

    # Step 4: Rule engine
    ruleset = _load_active_ruleset(db, session_id)
    referenced_facts = extract_referenced_facts(ruleset)
    tracked_facts = compute_tracked_facts(
        db=db,
        session_id=session_id,
        payload=payload,
        current_ts=ts,
        available_balance_before=balance_before,
        requested_facts=referenced_facts,
    )
    eval_lookup = {**build_event_field_lookup(payload), **tracked_facts}
    eval_res = evaluate_ruleset(ruleset, eval_lookup)

    matched_rules_list = list(eval_res.matched_rules)
    reason_codes_list = list(eval_res.reason_codes)

    # Steps 5-7: Hold capacity, Freeze, Apply money effect
    final_decision, final_reasons, actions, balance_after = apply_money_out_outcome(
        db=db,
        night_session=night_session,
        sender=sender,
        receiver=receiver,
        seq=seq,
        current_ts=ts,
        amount=amount,
        decision=eval_res.decision,
        reason_codes=reason_codes_list,
        freeze_requested=eval_res.freeze,
    )

    body = {
        "decision": final_decision,
        "reason_codes": final_reasons,
        "matched_rules": matched_rules_list,
        "actions": actions,
        "balance_after": balance_after,
        "facts": tracked_facts,
        "explanation": _build_explanation(
            decision=final_decision,
            matched_rules=matched_rules_list,
            reason_codes=final_reasons,
            facts=tracked_facts,
        ),
    }

    _store_event_record(
        db, session_id, seq, event_type, ts, payload, payload_hash, final_decision, 200, body
    )
    if final_decision == "HOLD":
        db.flush()
        create_hold_record(
            db=db,
            session_id=session_id,
            seq=seq,
            account_id=account_id,
            receiver_account_id=receiver_id,
            amount=amount,
        )

    return 200, body, seq + 1


def execute_locked_event(
    payload: dict[str, Any],
    ts: datetime,
    payload_hash: str,
    allow_gap_skip: bool,
) -> tuple[int, dict[str, Any], int | None]:
    """Run one atomic PostgreSQL transaction for a validated event."""
    with session_scope() as db:
        return process_event_in_session(
            db=db,
            payload=payload,
            ts=ts,
            payload_hash=payload_hash,
            allow_gap_skip=allow_gap_skip,
        )


def handle_decide_request(raw_body: bytes) -> tuple[int, dict[str, Any]]:
    """Synchronous entrypoint for one POST /decide request."""
    try:
        payload, ts = parse_and_validate_event(raw_body)
    except EventValidationError as exc:
        return exc.status_code, {"error": exc.error_code}

    payload_hash = canonical_payload_hash(payload)
    status_code, body, _ = execute_locked_event(payload, ts, payload_hash, allow_gap_skip=True)
    return status_code, body
