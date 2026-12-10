"""Built-in fact and historical f.* feature computation backed by PostgreSQL."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import ConfirmedFraudPayee, EventRecord
from app.engine.keywords import (
    EVENT_FIELD_KEYWORDS,
    FAILED_LOGINS_WINDOWS,
    OUT_COUNT_WINDOWS,
    OUT_SUM_WINDOWS,
)
from app.schemas.events import DHAKA_TZ, MONEY_OUT_TYPES

OUTGOING_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


@dataclass(frozen=True, slots=True)
class WindowFeatureSpec:
    """Declarative specification for a windowed historical f.* feature."""

    key_name: str  # account_id | customer_id | card_id | device_id | counterparty_account_id
    event_types: frozenset[str]
    window_minutes: int
    agg: str  # count | sum_amount | max_amount | distinct_field
    include_current: bool
    empty_default: int | None
    distinct_field: str | None = None
    min_amount: int | None = None
    max_amount: int | None = None
    require_success: bool | None = None
    require_new_counterparty: bool = False


def _build_window_specs() -> dict[str, WindowFeatureSpec]:
    specs: dict[str, WindowFeatureSpec] = {
        "f.agents_90m": WindowFeatureSpec(
            key_name="account_id",
            event_types=frozenset({"MFS_CASHOUT"}),
            window_minutes=90,
            agg="distinct_field",
            distinct_field="agent_id",
            include_current=True,
            empty_default=0,
        ),
        "f.bills_20m": WindowFeatureSpec(
            key_name="account_id",
            event_types=frozenset({"BILL_PAY"}),
            window_minutes=20,
            agg="count",
            include_current=False,
            empty_default=0,
        ),
        "f.card_30m": WindowFeatureSpec(
            key_name="card_id",
            event_types=frozenset({"CARD_TXN"}),
            window_minutes=30,
            agg="count",
            include_current=False,
            empty_default=0,
        ),
        "f.card_cnt_5m": WindowFeatureSpec(
            key_name="card_id",
            event_types=frozenset({"CARD_TXN"}),
            window_minutes=5,
            agg="count",
            include_current=False,
            empty_default=0,
        ),
        "f.card_count_10m": WindowFeatureSpec(
            key_name="card_id",
            event_types=frozenset({"CARD_TXN"}),
            window_minutes=10,
            agg="count",
            include_current=False,
            empty_default=0,
        ),
        "f.card_max_120m": WindowFeatureSpec(
            key_name="card_id",
            event_types=frozenset({"CARD_TXN"}),
            window_minutes=120,
            agg="max_amount",
            include_current=True,
            empty_default=None,
        ),
        "f.card_max_30m": WindowFeatureSpec(
            key_name="card_id",
            event_types=frozenset({"CARD_TXN"}),
            window_minutes=30,
            agg="max_amount",
            include_current=False,
            empty_default=None,
        ),
        "f.card_txn_15m": WindowFeatureSpec(
            key_name="card_id",
            event_types=frozenset({"CARD_TXN"}),
            window_minutes=15,
            agg="count",
            include_current=False,
            empty_default=0,
        ),
        "f.cash_count_60m": WindowFeatureSpec(
            key_name="customer_id",
            event_types=frozenset({"MFS_CASHOUT"}),
            window_minutes=60,
            agg="count",
            include_current=False,
            empty_default=0,
        ),
        "f.cash_max_45m": WindowFeatureSpec(
            key_name="account_id",
            event_types=frozenset({"MFS_CASHOUT"}),
            window_minutes=45,
            agg="max_amount",
            include_current=False,
            empty_default=None,
        ),
        "f.cashouts_10m": WindowFeatureSpec(
            key_name="account_id",
            event_types=frozenset({"MFS_CASHOUT"}),
            window_minutes=10,
            agg="count",
            include_current=False,
            empty_default=0,
        ),
        "f.cp_senders_30m": WindowFeatureSpec(
            key_name="counterparty_account_id",
            event_types=frozenset({"TRANSFER"}),
            window_minutes=30,
            agg="distinct_field",
            distinct_field="account_id",
            include_current=True,
            empty_default=0,
        ),
        "f.cust_amt_60m": WindowFeatureSpec(
            key_name="customer_id",
            event_types=frozenset({"TRANSFER", "LOGIN"}),
            window_minutes=60,
            agg="sum_amount",
            include_current=False,
            empty_default=0,
        ),
        "f.dev_big_60m": WindowFeatureSpec(
            key_name="device_id",
            event_types=frozenset({"TRANSFER", "MFS_CASHOUT"}),
            window_minutes=60,
            agg="count",
            min_amount=10000,
            include_current=False,
            empty_default=0,
        ),
        "f.dev_fail_30m": WindowFeatureSpec(
            key_name="device_id",
            event_types=frozenset({"LOGIN"}),
            window_minutes=30,
            agg="count",
            require_success=False,
            include_current=False,
            empty_default=0,
        ),
        "f.dev_people_60m": WindowFeatureSpec(
            key_name="device_id",
            event_types=frozenset({"LOGIN", "TRANSFER"}),
            window_minutes=60,
            agg="distinct_field",
            distinct_field="customer.id",
            include_current=False,
            empty_default=0,
        ),
        "f.devices_60m": WindowFeatureSpec(
            key_name="customer_id",
            event_types=frozenset({"LOGIN"}),
            window_minutes=60,
            agg="distinct_field",
            distinct_field="device_id",
            include_current=False,
            empty_default=0,
        ),
        "f.failed_25m": WindowFeatureSpec(
            key_name="customer_id",
            event_types=frozenset({"LOGIN"}),
            window_minutes=25,
            agg="count",
            require_success=False,
            include_current=False,
            empty_default=0,
        ),
        "f.out_cnt_60m": WindowFeatureSpec(
            key_name="account_id",
            event_types=OUTGOING_TYPES,
            window_minutes=60,
            agg="count",
            include_current=False,
            empty_default=0,
        ),
        "f.out_new_sum_90m": WindowFeatureSpec(
            key_name="account_id",
            event_types=frozenset({"TRANSFER"}),
            window_minutes=90,
            agg="sum_amount",
            require_new_counterparty=True,
            include_current=False,
            empty_default=0,
        ),
        "f.out_sum_30m_inc": WindowFeatureSpec(
            key_name="account_id",
            event_types=OUTGOING_TYPES,
            window_minutes=30,
            agg="sum_amount",
            include_current=True,
            empty_default=0,
        ),
        "f.payers_60m": WindowFeatureSpec(
            key_name="counterparty_account_id",
            event_types=frozenset({"TRANSFER"}),
            window_minutes=60,
            agg="distinct_field",
            distinct_field="account_id",
            include_current=False,
            empty_default=0,
        ),
        "f.senders_15m": WindowFeatureSpec(
            key_name="counterparty_account_id",
            event_types=frozenset({"TRANSFER"}),
            window_minutes=15,
            agg="distinct_field",
            distinct_field="account_id",
            include_current=True,
            empty_default=0,
        ),
        "f.senders_to_cp_60m": WindowFeatureSpec(
            key_name="counterparty_account_id",
            event_types=frozenset({"TRANSFER"}),
            window_minutes=60,
            agg="distinct_field",
            distinct_field="account_id",
            include_current=True,
            empty_default=0,
        ),
        "f.small_card_10m": WindowFeatureSpec(
            key_name="card_id",
            event_types=frozenset({"CARD_TXN"}),
            window_minutes=10,
            agg="count",
            max_amount=100,
            include_current=False,
            empty_default=0,
        ),
        "f.tr_max_60m": WindowFeatureSpec(
            key_name="account_id",
            event_types=frozenset({"TRANSFER"}),
            window_minutes=60,
            agg="max_amount",
            include_current=False,
            empty_default=None,
        ),
    }

    for w in FAILED_LOGINS_WINDOWS:
        specs[f"f.failed_logins_{w}m"] = WindowFeatureSpec(
            key_name="customer_id",
            event_types=frozenset({"LOGIN"}),
            window_minutes=w,
            agg="count",
            require_success=False,
            include_current=False,
            empty_default=0,
        )

    for w in OUT_COUNT_WINDOWS:
        specs[f"f.out_count_{w}m"] = WindowFeatureSpec(
            key_name="account_id",
            event_types=OUTGOING_TYPES,
            window_minutes=w,
            agg="count",
            include_current=False,
            empty_default=0,
        )

    for w in OUT_SUM_WINDOWS:
        specs[f"f.out_sum_{w}m"] = WindowFeatureSpec(
            key_name="account_id",
            event_types=OUTGOING_TYPES,
            window_minutes=w,
            agg="sum_amount",
            include_current=False,
            empty_default=0,
        )

    return specs


WINDOW_FEATURE_SPECS: dict[str, WindowFeatureSpec] = _build_window_specs()

LATEST_FEATURE_NAMES: frozenset[str] = frozenset(
    {
        "f.last_memo",
        "f.last_out_memo",
        "f.last_reset_method",
        "f.new_device",
        "f.mins_since_device_change",
        "f.mins_since_fail",
        "f.mins_since_login",
        "f.mins_since_out",
        "f.mins_since_reset",
        "f.mins_since_sim_swap",
    }
)


def _get_nested(payload: dict[str, Any], dotted: str) -> Any:
    cur: Any = payload
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _typed_distinct_key(value: Any) -> tuple[str, Any] | None:
    """Distinguish values of different JSON types (e.g., bool vs int vs str)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, str):
        return ("str", value)
    return (type(value).__name__, repr(value))


def extract_event_keys(payload: dict[str, Any]) -> dict[str, str | None]:
    """Extract join keys for indexing and feature lookup from an event payload."""
    customer = payload.get("customer")
    customer_id = customer.get("id") if isinstance(customer, dict) else None
    counterparty = payload.get("counterparty")
    cp_id = counterparty.get("account_id") if isinstance(counterparty, dict) else None
    return {
        "account_id": payload.get("account_id") if isinstance(payload.get("account_id"), str) else None,
        "customer_id": customer_id if isinstance(customer_id, str) else None,
        "card_id": payload.get("card_id") if isinstance(payload.get("card_id"), str) else None,
        "device_id": payload.get("device_id") if isinstance(payload.get("device_id"), str) else None,
        "counterparty_account_id": cp_id if isinstance(cp_id, str) else None,
    }


def build_event_field_lookup(payload: dict[str, Any]) -> dict[str, Any]:
    """Build lookup dictionary for all event.* keywords present in the current event."""
    result: dict[str, Any] = {}
    for kw in EVENT_FIELD_KEYWORDS:
        path = kw.removeprefix("event.")
        val = _get_nested(payload, path)
        if val is not None:
            result[kw] = val
    return result


def _row_matches_spec(
    row_type: str,
    row_payload: dict[str, Any],
    row_amount: int | None,
    spec: WindowFeatureSpec,
) -> bool:
    if row_type not in spec.event_types:
        return False
    if spec.require_success is not None:
        if row_payload.get("success") is not spec.require_success:
            return False
    if spec.min_amount is not None:
        if row_amount is None or row_amount < spec.min_amount:
            return False
    if spec.max_amount is not None:
        if row_amount is None or row_amount > spec.max_amount:
            return False
    if spec.require_new_counterparty:
        cp = row_payload.get("counterparty")
        if not isinstance(cp, dict) or cp.get("first_seen") is not None:
            return False
    return True


def _eval_window_feature(
    spec: WindowFeatureSpec,
    current_key: str | None,
    current_type: str,
    current_payload: dict[str, Any],
    current_ts: datetime,
    history_rows: Sequence[EventRecord],
) -> int | None:
    if current_key is None:
        return None

    window_start = current_ts - timedelta(minutes=spec.window_minutes)
    qualifying_rows: list[tuple[dict[str, Any], int | None]] = []

    for row in history_rows:
        row_key = getattr(row, spec.key_name)
        if row_key != current_key:
            continue
        if not (window_start <= row.ts <= current_ts):
            continue
        row_amount = int(row.amount) if row.amount is not None else None
        if _row_matches_spec(row.event_type, row.payload_json, row_amount, spec):
            qualifying_rows.append((row.payload_json, row_amount))

    if spec.include_current:
        cur_amount = (
            current_payload.get("amount")
            if isinstance(current_payload.get("amount"), int)
            and not isinstance(current_payload.get("amount"), bool)
            else None
        )
        if _row_matches_spec(current_type, current_payload, cur_amount, spec):
            qualifying_rows.append((current_payload, cur_amount))

    if spec.agg == "count":
        return len(qualifying_rows)

    if spec.agg == "sum_amount":
        total = 0
        for _, amt in qualifying_rows:
            if amt is not None:
                total += amt
        return total

    if spec.agg == "max_amount":
        amounts = [amt for _, amt in qualifying_rows if amt is not None]
        return max(amounts) if amounts else spec.empty_default

    if spec.agg == "distinct_field":
        assert spec.distinct_field is not None
        distinct: set[tuple[str, Any]] = set()
        for p, _ in qualifying_rows:
            val = _get_nested(p, spec.distinct_field)
            tkey = _typed_distinct_key(val)
            if tkey is not None:
                distinct.add(tkey)
        return len(distinct)

    return spec.empty_default


def _whole_minutes_since(earlier_ts: datetime, current_ts: datetime) -> int:
    return int((current_ts - earlier_ts).total_seconds() // 60)


def _eval_latest_feature(
    name: str,
    current_keys: dict[str, str | None],
    current_ts: datetime,
    history_desc: Sequence[EventRecord],
) -> Any:
    if name == "f.last_memo":
        acct = current_keys["account_id"]
        if acct is None:
            return None
        for row in history_desc:
            if row.event_type == "TRANSFER" and row.account_id == acct:
                memo = row.payload_json.get("memo")
                return memo if isinstance(memo, str) else None
        return None

    if name == "f.last_out_memo":
        acct = current_keys["account_id"]
        if acct is None:
            return None
        for row in history_desc:
            if row.event_type in {"TRANSFER", "MFS_CASHOUT"} and row.account_id == acct:
                memo = row.payload_json.get("memo")
                return memo if isinstance(memo, str) else None
        return None

    if name == "f.last_reset_method":
        cust = current_keys["customer_id"]
        if cust is None:
            return None
        for row in history_desc:
            if row.event_type == "PASSWORD_RESET" and row.customer_id == cust:
                method = row.payload_json.get("method")
                return method if isinstance(method, str) else None
        return None

    if name == "f.new_device":
        cust = current_keys["customer_id"]
        if cust is None:
            return None
        for row in history_desc:
            if row.event_type == "DEVICE_CHANGE" and row.customer_id == cust:
                new_dev = row.payload_json.get("new_device_id")
                return new_dev if isinstance(new_dev, str) else None
        return None

    if name == "f.mins_since_device_change":
        cust = current_keys["customer_id"]
        if cust is None:
            return None
        for row in history_desc:
            if row.event_type == "DEVICE_CHANGE" and row.customer_id == cust:
                return _whole_minutes_since(row.ts, current_ts)
        return None

    if name == "f.mins_since_fail":
        cust = current_keys["customer_id"]
        if cust is None:
            return None
        for row in history_desc:
            if row.event_type == "LOGIN" and row.customer_id == cust and row.payload_json.get("success") is False:
                return _whole_minutes_since(row.ts, current_ts)
        return None

    if name == "f.mins_since_login":
        cust = current_keys["customer_id"]
        if cust is None:
            return None
        for row in history_desc:
            if row.event_type == "LOGIN" and row.customer_id == cust and row.payload_json.get("success") is True:
                return _whole_minutes_since(row.ts, current_ts)
        return None

    if name == "f.mins_since_out":
        acct = current_keys["account_id"]
        if acct is None:
            return None
        for row in history_desc:
            if row.event_type in OUTGOING_TYPES and row.account_id == acct:
                return _whole_minutes_since(row.ts, current_ts)
        return None

    if name == "f.mins_since_reset":
        cust = current_keys["customer_id"]
        if cust is None:
            return None
        for row in history_desc:
            if row.event_type == "PASSWORD_RESET" and row.customer_id == cust:
                return _whole_minutes_since(row.ts, current_ts)
        return None

    if name == "f.mins_since_sim_swap":
        cust = current_keys["customer_id"]
        if cust is None:
            return None
        for row in history_desc:
            if row.event_type == "SIM_SWAP" and row.customer_id == cust:
                return _whole_minutes_since(row.ts, current_ts)
        return None

    return None


def compute_tracked_facts(
    db: Session,
    session_id: str,
    payload: dict[str, Any],
    current_ts: datetime,
    available_balance_before: int,
    requested_facts: Iterable[str],
) -> dict[str, Any]:
    """Compute every requested built-in fact and f.* feature from PostgreSQL history."""
    requested = tuple(requested_facts)
    if not requested:
        return {}

    event_type = payload["type"]
    current_seq = payload["seq"]
    current_keys = extract_event_keys(payload)
    ts_dhaka = current_ts.astimezone(DHAKA_TZ)
    is_money_out = event_type in MONEY_OUT_TYPES
    is_transfer = event_type == "TRANSFER"

    need_confirmed_fraud = "counterparty.confirmed_fraud" in requested and is_transfer
    need_ben_add = "counterparty.mins_since_beneficiary_add" in requested and is_transfer
    need_latest = any(f in LATEST_FEATURE_NAMES for f in requested)
    window_specs_needed = [WINDOW_FEATURE_SPECS[f] for f in requested if f in WINDOW_FEATURE_SPECS]

    confirmed_fraud: bool | None = None
    if need_confirmed_fraud:
        cp_id = current_keys["counterparty_account_id"]
        if cp_id is not None:
            confirmed_row = db.get(ConfirmedFraudPayee, (session_id, cp_id))
            confirmed_fraud = confirmed_row is not None
        else:
            confirmed_fraud = False

    history_desc: list[EventRecord] = []
    if need_ben_add or need_latest or window_specs_needed:
        stmt = (
            select(EventRecord)
            .where(
                EventRecord.session_id == session_id,
                EventRecord.seq < current_seq,
                EventRecord.response_status == 200,
            )
            .order_by(EventRecord.seq.desc())
        )
        if not (need_ben_add or need_latest):
            max_window = max(spec.window_minutes for spec in window_specs_needed)
            stmt = stmt.where(EventRecord.ts >= current_ts - timedelta(minutes=max_window))
        history_desc = list(db.scalars(stmt).all())

    facts: dict[str, Any] = {}
    for name in requested:
        if name == "account.balance":
            facts[name] = available_balance_before if is_money_out else None
        elif name == "txn.hour":
            facts[name] = ts_dhaka.hour if is_money_out else None
        elif name == "txn.geo_is_home":
            if is_money_out and isinstance(payload.get("geo"), str):
                home_geo = _get_nested(payload, "customer.home_geo")
                facts[name] = payload.get("geo") == home_geo
            else:
                facts[name] = None
        elif name == "txn.amount_pct_of_monthly_avg":
            if is_money_out:
                amt = int(payload["amount"])
                avg_out = int(payload["customer"]["avg_monthly_out"])
                facts[name] = (amt * 100) // max(1, avg_out)
            else:
                facts[name] = None
        elif name == "counterparty.is_new":
            if is_transfer:
                facts[name] = payload["counterparty"]["first_seen"] is None
            else:
                facts[name] = None
        elif name == "counterparty.first_seen_days":
            if is_transfer and payload["counterparty"]["first_seen"] is not None:
                fs_date = date.fromisoformat(payload["counterparty"]["first_seen"])
                facts[name] = (ts_dhaka.date() - fs_date).days
            else:
                facts[name] = None
        elif name == "counterparty.confirmed_fraud":
            facts[name] = confirmed_fraud if is_transfer else None
        elif name == "counterparty.mins_since_beneficiary_add":
            if is_transfer and current_keys["customer_id"] and current_keys["counterparty_account_id"]:
                found_mins: int | None = None
                for row in history_desc:
                    if (
                        row.event_type == "BENEFICIARY_ADD"
                        and row.customer_id == current_keys["customer_id"]
                        and _get_nested(row.payload_json, "beneficiary.account_id")
                        == current_keys["counterparty_account_id"]
                    ):
                        found_mins = _whole_minutes_since(row.ts, current_ts)
                        break
                facts[name] = found_mins
            else:
                facts[name] = None
        elif name in LATEST_FEATURE_NAMES:
            facts[name] = _eval_latest_feature(name, current_keys, current_ts, history_desc)
        elif name in WINDOW_FEATURE_SPECS:
            spec = WINDOW_FEATURE_SPECS[name]
            facts[name] = _eval_window_feature(
                spec=spec,
                current_key=current_keys[spec.key_name],
                current_type=event_type,
                current_payload=payload,
                current_ts=current_ts,
                history_rows=history_desc,
            )
        else:
            facts[name] = None

    return facts
