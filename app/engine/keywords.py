"""Complete Night Watch Keyword Table (Rule Language §2) and phrase catalogs."""

from typing import Final

# 12 rule-addressable event types from Rule Language §2 (p. 9)
RULE_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "LOGIN",
        "DEVICE_CHANGE",
        "SIM_SWAP",
        "PASSWORD_RESET",
        "BENEFICIARY_ADD",
        "TRANSFER",
        "MFS_CASHOUT",
        "CARD_TXN",
        "BILL_PAY",
        "SALARY_CREDIT",
        "REMITTANCE_IN",
        "ANALYST_VERDICT",
    }
)

ALL_EVENT_TYPES: Final[frozenset[str]] = RULE_EVENT_TYPES | frozenset(
    {"SESSION_START", "SESSION_END", "RULES_UPDATE"}
)

# 36 event.<path> keywords from Rule Language §2 (pp. 10-11)
EVENT_FIELD_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "event.type",
        "event.amount",
        "event.account_id",
        "event.customer.id",
        "event.customer.segment",
        "event.customer.age_band",
        "event.customer.account_age_days",
        "event.customer.last_active_days",
        "event.customer.avg_monthly_out",
        "event.customer.home_geo",
        "event.geo",
        "event.device_id",
        "event.rail",
        "event.memo",
        "event.counterparty.account_id",
        "event.counterparty.bank",
        "event.counterparty.name",
        "event.counterparty.first_seen",
        "event.agent_id",
        "event.card_id",
        "event.merchant.id",
        "event.merchant.category",
        "event.merchant.country",
        "event.entry_mode",
        "event.biller_category",
        "event.source",
        "event.source_country",
        "event.success",
        "event.old_device_id",
        "event.new_device_id",
        "event.method",
        "event.beneficiary.account_id",
        "event.beneficiary.bank",
        "event.beneficiary.name",
        "event.ref_seq",
        "event.verdict",
    }
)

# 8 built-in facts from Rule Language §2 (p. 11)
BUILTIN_FACT_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }
)

# 49 expanded f.* historical features from Rule Language §2 (pp. 11-15)
FAILED_LOGINS_WINDOWS: Final[tuple[int, ...]] = (20, 30, 45, 60)
OUT_COUNT_WINDOWS: Final[tuple[int, ...]] = (10, 15, 20, 25, 30)
OUT_SUM_WINDOWS: Final[tuple[int, ...]] = (15, 30, 60, 90)

FEATURE_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "f.agents_90m",
        "f.bills_20m",
        "f.card_30m",
        "f.card_cnt_5m",
        "f.card_count_10m",
        "f.card_max_120m",
        "f.card_max_30m",
        "f.card_txn_15m",
        "f.cash_count_60m",
        "f.cash_max_45m",
        "f.cashouts_10m",
        "f.cp_senders_30m",
        "f.cust_amt_60m",
        "f.dev_big_60m",
        "f.dev_fail_30m",
        "f.dev_people_60m",
        "f.devices_60m",
        "f.failed_25m",
        *(f"f.failed_logins_{w}m" for w in FAILED_LOGINS_WINDOWS),
        "f.last_memo",
        "f.last_out_memo",
        "f.last_reset_method",
        "f.mins_since_device_change",
        "f.mins_since_fail",
        "f.mins_since_login",
        "f.mins_since_out",
        "f.mins_since_reset",
        "f.mins_since_sim_swap",
        "f.new_device",
        "f.out_cnt_60m",
        *(f"f.out_count_{w}m" for w in OUT_COUNT_WINDOWS),
        "f.out_new_sum_90m",
        "f.out_sum_30m_inc",
        *(f"f.out_sum_{w}m" for w in OUT_SUM_WINDOWS),
        "f.payers_60m",
        "f.senders_15m",
        "f.senders_to_cp_60m",
        "f.small_card_10m",
        "f.tr_max_60m",
    }
)

# Built-in facts + features emitted in response `facts` when read by enabled rules
TRACKED_FACT_KEYWORDS: Final[frozenset[str]] = BUILTIN_FACT_KEYWORDS | FEATURE_KEYWORDS

# Every valid leaf `fact` keyword in the Keyword Table
ALL_FACT_KEYWORDS: Final[frozenset[str]] = EVENT_FIELD_KEYWORDS | TRACKED_FACT_KEYWORDS

# Published enum mappings (Problem Statement §7.4-7.5, Rule Language §1.7)
RAIL_ENUMS: Final[frozenset[str]] = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
ENTRY_MODE_ENUMS: Final[frozenset[str]] = frozenset({"ONLINE", "POS"})
VERDICT_ENUMS: Final[frozenset[str]] = frozenset({"FRAUD", "LEGIT"})
SEGMENT_ENUMS: Final[frozenset[str]] = frozenset(
    {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
)
AGE_BAND_ENUMS: Final[frozenset[str]] = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})

OUTCOME_DECISION_PHRASES: Final[dict[str, str]] = {
    "approve": "APPROVE",
    "hold": "HOLD",
    "decline": "DECLINE",
}

OUTCOME_REASON_PHRASES: Final[tuple[tuple[str, str], ...]] = (
    ("as an account takeover", "ACCOUNT_TAKEOVER"),
    ("as account takeover", "ACCOUNT_TAKEOVER"),
    ("as mule activity", "MULE_ACTIVITY"),
    ("as a social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("as social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("as card testing", "CARD_TESTING"),
    ("as a card testing", "CARD_TESTING"),
    ("as a dormant reactivation", "DORMANT_REACTIVATION"),
    ("as dormant reactivation", "DORMANT_REACTIVATION"),
    ("with no fraud reason", "NONE"),
)

EVENT_TYPE_PLAIN_NAMES: Final[tuple[tuple[str, str], ...]] = (
    ("incoming remittance", "REMITTANCE_IN"),
    ("analyst verdict", "ANALYST_VERDICT"),
    ("beneficiary add", "BENEFICIARY_ADD"),
    ("password reset", "PASSWORD_RESET"),
    ("device change", "DEVICE_CHANGE"),
    ("salary credit", "SALARY_CREDIT"),
    ("card payment", "CARD_TXN"),
    ("bill payment", "BILL_PAY"),
    ("mfs cash-out", "MFS_CASHOUT"),
    ("mfs cash out", "MFS_CASHOUT"),
    ("sim swap", "SIM_SWAP"),
    ("transfer", "TRANSFER"),
    ("login", "LOGIN"),
)
