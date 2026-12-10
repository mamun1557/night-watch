"""Financial ledger operations: balances, holds, capacity, freezes, and verdicts."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import (
    Account,
    ConfirmedFraudPayee,
    EventRecord,
    Hold,
    HoldHourUsage,
    NightSession,
)
from app.schemas.events import DHAKA_TZ


def dhaka_hour_bucket(ts: datetime) -> datetime:
    """Return the Dhaka (UTC+06:00) clock hour start timestamp for ts."""
    local = ts.astimezone(DHAKA_TZ)
    return local.replace(minute=0, second=0, microsecond=0)


def lock_accounts(
    db: Session,
    session_id: str,
    account_ids: list[str],
) -> dict[str, Account]:
    """Lock accounts in deterministic account_id order to prevent deadlocks."""
    unique_ids = sorted(set(account_ids))
    if not unique_ids:
        return {}
    rows = db.scalars(
        select(Account)
        .where(
            Account.session_id == session_id,
            Account.account_id.in_(unique_ids),
        )
        .order_by(Account.account_id.asc())
        .with_for_update()
    ).all()
    return {row.account_id: row for row in rows}


def credit_money_in(
    db: Session,
    session_id: str,
    account_id: str,
    amount: int,
) -> int:
    """Credit incoming funds (even into a frozen account) and return balance_after."""
    locked = lock_accounts(db, session_id, [account_id])
    acct = locked[account_id]
    acct.available_balance = int(acct.available_balance) + amount
    return int(acct.available_balance)


def apply_money_out_outcome(
    db: Session,
    night_session: NightSession,
    sender: Account,
    receiver: Account | None,
    seq: int,
    current_ts: datetime,
    amount: int,
    decision: str,
    reason_codes: list[str],
    freeze_requested: bool,
) -> tuple[str, list[str], list[dict[str, str]], int]:
    """Apply steps 5-7 of Problem Statement §10.2 for a money-out event."""
    final_decision = decision
    final_reasons = list(reason_codes)

    # Step 5: Hold capacity check
    if final_decision == "HOLD":
        bucket = dhaka_hour_bucket(current_ts)
        usage = db.scalar(
            select(HoldHourUsage)
            .where(
                HoldHourUsage.session_id == night_session.session_id,
                HoldHourUsage.hour_bucket_start == bucket,
            )
            .with_for_update()
        )
        used = usage.used_count if usage is not None else 0
        if used >= night_session.hold_capacity_per_hour:
            final_decision = "APPROVE"
            final_reasons = ["HOLD_CAPACITY_EXCEEDED"]
        else:
            if usage is None:
                db.add(
                    HoldHourUsage(
                        session_id=night_session.session_id,
                        hour_bucket_start=bucket,
                        used_count=1,
                    )
                )
            else:
                usage.used_count = used + 1

    # Step 6: Freeze check
    actions: list[dict[str, str]] = []
    if final_decision == "DECLINE" and freeze_requested:
        sender.is_frozen = True
        actions.append({"type": "FREEZE", "account_id": sender.account_id})

    # Step 7: Apply money effect
    if final_decision == "APPROVE":
        sender.available_balance = int(sender.available_balance) - amount
        if receiver is not None:
            receiver.available_balance = int(receiver.available_balance) + amount
    elif final_decision == "HOLD":
        sender.available_balance = int(sender.available_balance) - amount
        # Note: EventRecord must be flushed before Hold FK insert by caller
    # DECLINE: balance unchanged

    return final_decision, final_reasons, actions, int(sender.available_balance)


def create_hold_record(
    db: Session,
    session_id: str,
    seq: int,
    account_id: str,
    receiver_account_id: str | None,
    amount: int,
) -> None:
    """Persist an OPEN Hold row after EventRecord has been flushed."""
    db.add(
        Hold(
            session_id=session_id,
            seq=seq,
            account_id=account_id,
            receiver_account_id=receiver_account_id,
            amount=amount,
            status="OPEN",
        )
    )


def apply_analyst_verdict(
    db: Session,
    session_id: str,
    verdict_seq: int,
    verdict_ts: datetime,
    ref_seq: int,
    verdict: str,
) -> None:
    """Apply ANALYST_VERDICT side effects per Problem Statement §10.4 (EventRecord must already be flushed)."""
    target_event = db.get(EventRecord, (session_id, ref_seq))
    if target_event is None:
        return

    # FRAUD verdict on a TRANSFER always confirms the payee as a fraudster
    if verdict == "FRAUD" and target_event.event_type == "TRANSFER":
        cp_id = target_event.counterparty_account_id
        if cp_id and db.get(ConfirmedFraudPayee, (session_id, cp_id)) is None:
            db.add(
                ConfirmedFraudPayee(
                    session_id=session_id,
                    counterparty_account_id=cp_id,
                    confirmed_at_seq=verdict_seq,
                )
            )

    hold = db.get(Hold, (session_id, ref_seq))
    if hold is None or hold.status != "OPEN":
        return

    acct_ids = [hold.account_id]
    if verdict == "LEGIT" and hold.receiver_account_id:
        acct_ids.append(hold.receiver_account_id)
    locked = lock_accounts(db, session_id, acct_ids)

    if verdict == "FRAUD":
        sender = locked[hold.account_id]
        sender.available_balance = int(sender.available_balance) + int(hold.amount)
        hold.status = "RELEASED"
    elif verdict == "LEGIT":
        if hold.receiver_account_id:
            receiver = locked[hold.receiver_account_id]
            receiver.available_balance = int(receiver.available_balance) + int(hold.amount)
        hold.status = "CAPTURED"

    hold.resolved_by_seq = verdict_seq
    hold.resolved_at = verdict_ts
