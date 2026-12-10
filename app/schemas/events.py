"""Strict event schemas, validation, and canonical payload hashing for POST /decide."""

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
from typing import Any

from app.engine.keywords import (
    AGE_BAND_ENUMS,
    ALL_EVENT_TYPES,
    ENTRY_MODE_ENUMS,
    RAIL_ENUMS,
    SEGMENT_ENUMS,
    VERDICT_ENUMS,
)

DHAKA_TZ = timezone(timedelta(hours=6))
_TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\+06:00$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
_RULE_REASONS = frozenset(
    {
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
        "NONE",
    }
)

MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

# Required fields per event type beyond the 5-field envelope
_REQUIRED_EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SESSION_START": ("config",),
    "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"),
}


class EventValidationError(Exception):
    """Structured API error matching Problem Statement §8.4."""

    def __init__(self, status_code: int, error_code: str) -> None:
        super().__init__(error_code)
        self.status_code = status_code
        self.error_code = error_code


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str)


def _require_present(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise EventValidationError(400, "MISSING_FIELD")
    return obj[key]


def _require_str(obj: dict[str, Any], key: str, allow_empty: bool = False) -> str:
    val = _require_present(obj, key)
    if not isinstance(val, str):
        raise EventValidationError(400, "INVALID_FIELD")
    if not allow_empty and not val:
        raise EventValidationError(400, "INVALID_FIELD")
    return val


def _require_int(obj: dict[str, Any], key: str, min_value: int | None = None) -> int:
    val = _require_present(obj, key)
    if not _is_strict_int(val):
        raise EventValidationError(400, "INVALID_FIELD")
    if min_value is not None and val < min_value:
        raise EventValidationError(400, "INVALID_FIELD")
    return val


def _require_bool(obj: dict[str, Any], key: str) -> bool:
    val = _require_present(obj, key)
    if not isinstance(val, bool):
        raise EventValidationError(400, "INVALID_FIELD")
    return val


def _require_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    val = _require_present(obj, key)
    if not isinstance(val, dict):
        raise EventValidationError(400, "INVALID_FIELD")
    return val


def parse_dhaka_timestamp(value: Any) -> datetime:
    """Parse strict YYYY-MM-DDTHH:MM:SS+06:00 timestamp."""
    if not isinstance(value, str):
        raise EventValidationError(400, "INVALID_FIELD")
    match = _TS_RE.match(value)
    if not match:
        raise EventValidationError(400, "INVALID_FIELD")
    year, month, day, hour, minute, second = (int(g) for g in match.groups())
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=DHAKA_TZ)
    except ValueError as exc:
        raise EventValidationError(400, "INVALID_FIELD") from exc


def parse_optional_date(value: Any) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise EventValidationError(400, "INVALID_FIELD")
    match = _DATE_RE.match(value)
    if not match:
        raise EventValidationError(400, "INVALID_FIELD")
    year, month, day = (int(g) for g in match.groups())
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise EventValidationError(400, "INVALID_FIELD") from exc


def _validate_customer(customer: dict[str, Any]) -> None:
    _require_str(customer, "id")
    segment = _require_str(customer, "segment")
    if segment not in SEGMENT_ENUMS:
        raise EventValidationError(400, "INVALID_FIELD")
    age_band = _require_str(customer, "age_band")
    if age_band not in AGE_BAND_ENUMS:
        raise EventValidationError(400, "INVALID_FIELD")
    _require_int(customer, "account_age_days", min_value=0)
    _require_int(customer, "last_active_days", min_value=0)
    _require_int(customer, "avg_monthly_out", min_value=0)
    _require_str(customer, "home_geo")


def _validate_counterparty(cp: dict[str, Any]) -> None:
    _require_str(cp, "account_id")
    _require_str(cp, "bank")
    _require_str(cp, "name")
    if "first_seen" not in cp:
        raise EventValidationError(400, "MISSING_FIELD")
    parse_optional_date(cp["first_seen"])


def _validate_beneficiary(ben: dict[str, Any]) -> None:
    _require_str(ben, "account_id")
    _require_str(ben, "bank")
    _require_str(ben, "name")


def _validate_merchant(merchant: dict[str, Any]) -> None:
    _require_str(merchant, "id")
    _require_str(merchant, "category")
    _require_str(merchant, "country")


def _validate_rules_block(rules: dict[str, Any]) -> None:
    _require_str(rules, "version")
    default = _require_dict(rules, "default")
    default_decision = _require_str(default, "decision")
    if default_decision not in _DECISIONS:
        raise EventValidationError(400, "INVALID_FIELD")
    default_reason = _require_str(default, "reason")
    if default_reason not in _RULE_REASONS:
        raise EventValidationError(400, "INVALID_FIELD")
    rules_list = _require_present(rules, "rules")
    if not isinstance(rules_list, list):
        raise EventValidationError(400, "INVALID_FIELD")
    for item in rules_list:
        if not isinstance(item, dict):
            raise EventValidationError(400, "INVALID_FIELD")
        _require_str(item, "id")
        _require_int(item, "priority")
        _require_bool(item, "enabled")
        _require_str(item, "text")


def _validate_config(config: dict[str, Any]) -> None:
    night_start = parse_dhaka_timestamp(_require_present(config, "night_start"))
    night_end = parse_dhaka_timestamp(_require_present(config, "night_end"))
    if night_end < night_start:
        raise EventValidationError(400, "INVALID_FIELD")
    _require_int(config, "hold_capacity_per_hour", min_value=0)
    _require_int(config, "gap_timeout_ms", min_value=0)
    accounts = _require_present(config, "accounts")
    if not isinstance(accounts, list):
        raise EventValidationError(400, "INVALID_FIELD")
    for acct in accounts:
        if not isinstance(acct, dict):
            raise EventValidationError(400, "INVALID_FIELD")
        _require_str(acct, "account_id")
        _require_str(acct, "customer_id")
        _require_int(acct, "balance", min_value=0)
    _validate_rules_block(_require_dict(config, "rules"))


def parse_and_validate_event(raw_body: bytes) -> tuple[dict[str, Any], datetime]:
    """Parse raw JSON body and validate strictly per Problem Statement §7 & §8.4."""
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EventValidationError(400, "MALFORMED_JSON") from exc

    if not isinstance(payload, dict):
        raise EventValidationError(400, "MALFORMED_JSON")

    # 1. Envelope presence checks
    for env_key in ("session_id", "seq", "type", "ts", "received_at"):
        _require_present(payload, env_key)

    event_type = payload["type"]
    if not isinstance(event_type, str):
        raise EventValidationError(400, "INVALID_FIELD")
    if event_type not in ALL_EVENT_TYPES:
        raise EventValidationError(400, "UNKNOWN_TYPE")

    _require_str(payload, "session_id")
    _require_int(payload, "seq", min_value=1)
    ts = parse_dhaka_timestamp(payload["ts"])
    received_at = parse_dhaka_timestamp(payload["received_at"])
    if received_at < ts:
        raise EventValidationError(400, "INVALID_FIELD")

    # 2. Type-specific required field presence checks
    for field in _REQUIRED_EVENT_FIELDS[event_type]:
        _require_present(payload, field)

    # 3. Type-specific field type & domain validation
    if event_type == "SESSION_START":
        _validate_config(_require_dict(payload, "config"))
        return payload, ts

    if event_type == "SESSION_END":
        return payload, ts

    if event_type == "RULES_UPDATE":
        _validate_rules_block(_require_dict(payload, "rules"))
        return payload, ts

    if event_type == "ANALYST_VERDICT":
        _require_int(payload, "ref_seq", min_value=1)
        verdict = _require_str(payload, "verdict")
        if verdict not in VERDICT_ENUMS:
            raise EventValidationError(400, "INVALID_FIELD")
        return payload, ts

    # Remaining events all require customer block
    _validate_customer(_require_dict(payload, "customer"))

    if event_type == "SIM_SWAP":
        return payload, ts

    if event_type == "LOGIN":
        _require_str(payload, "device_id")
        _require_str(payload, "geo")
        _require_bool(payload, "success")
        return payload, ts

    if event_type == "DEVICE_CHANGE":
        _require_str(payload, "old_device_id")
        _require_str(payload, "new_device_id")
        return payload, ts

    if event_type == "PASSWORD_RESET":
        _require_str(payload, "device_id")
        _require_str(payload, "method")
        return payload, ts

    if event_type == "BENEFICIARY_ADD":
        _validate_beneficiary(_require_dict(payload, "beneficiary"))
        return payload, ts

    # Money events (require account_id and positive integer amount)
    _require_str(payload, "account_id")
    _require_int(payload, "amount", min_value=1)

    if event_type == "SALARY_CREDIT":
        _require_str(payload, "source")
        return payload, ts

    if event_type == "REMITTANCE_IN":
        _require_str(payload, "source_country")
        return payload, ts

    if event_type == "TRANSFER":
        rail = _require_str(payload, "rail")
        if rail not in RAIL_ENUMS:
            raise EventValidationError(400, "INVALID_FIELD")
        _require_str(payload, "device_id")
        _require_str(payload, "geo")
        _validate_counterparty(_require_dict(payload, "counterparty"))
        if "memo" in payload and payload["memo"] is not None and not isinstance(payload["memo"], str):
            raise EventValidationError(400, "INVALID_FIELD")
        return payload, ts

    if event_type == "MFS_CASHOUT":
        _require_str(payload, "agent_id")
        _require_str(payload, "geo")
        if "memo" in payload and payload["memo"] is not None and not isinstance(payload["memo"], str):
            raise EventValidationError(400, "INVALID_FIELD")
        return payload, ts

    if event_type == "CARD_TXN":
        _require_str(payload, "card_id")
        _validate_merchant(_require_dict(payload, "merchant"))
        entry_mode = _require_str(payload, "entry_mode")
        if entry_mode not in ENTRY_MODE_ENUMS:
            raise EventValidationError(400, "INVALID_FIELD")
        return payload, ts

    if event_type == "BILL_PAY":
        _require_str(payload, "biller_category")
        return payload, ts

    raise EventValidationError(400, "UNKNOWN_TYPE")


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    """Compute SHA-256 of canonical typed JSON so key order is normalized but types are strict."""

    def _tag_types(obj: Any) -> Any:
        if obj is None:
            return None
        if isinstance(obj, bool):
            return {"__t": "b", "v": obj}
        if isinstance(obj, int):
            return {"__t": "i", "v": obj}
        if isinstance(obj, float):
            return {"__t": "f", "v": repr(obj)}
        if isinstance(obj, str):
            return obj
        if isinstance(obj, list):
            return [_tag_types(x) for x in obj]
        if isinstance(obj, dict):
            return {k: _tag_types(v) for k, v in sorted(obj.items())}
        return obj

    encoded = json.dumps(_tag_types(payload), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
