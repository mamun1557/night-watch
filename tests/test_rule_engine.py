"""Comprehensive Phase 4 tests for Night Watch deterministic rule compiler and evaluator."""

import json
from pathlib import Path

import pytest

from app.engine import (
    ALL_EVENT_TYPES,
    ALL_FACT_KEYWORDS,
    BUILTIN_FACT_KEYWORDS,
    EVENT_FIELD_KEYWORDS,
    FEATURE_KEYWORDS,
    RULE_EVENT_TYPES,
    AllCondition,
    AnyCondition,
    CompiledRule,
    CompiledRuleset,
    LeafCondition,
    NotCondition,
    RuleCompilationError,
    RuleOutcome,
    UnresolvedAggregationPolicyError,
    compile_rule_text,
    compile_ruleset,
    eval_condition,
    evaluate_ruleset,
    extract_referenced_facts,
)

NIGHT_0_PATH = Path(__file__).resolve().parents[1] / "competition-docs" / "Night_Watch_Night_0.json"


def test_keyword_table_exact_counts() -> None:
    assert len(RULE_EVENT_TYPES) == 12
    assert len(ALL_EVENT_TYPES) == 15
    assert len(EVENT_FIELD_KEYWORDS) == 36
    assert len(BUILTIN_FACT_KEYWORDS) == 8
    assert len(FEATURE_KEYWORDS) == 49
    assert len(ALL_FACT_KEYWORDS) == 36 + 8 + 49


def test_night_0_r1_and_r2_exact_ast_and_seq6_evaluation() -> None:
    night0 = json.loads(NIGHT_0_PATH.read_text(encoding="utf-8"))
    r1_raw = night0["deliveries"][0]["event"]["config"]["rules"]
    r2_raw = night0["deliveries"][4]["event"]["rules"]

    expected_r_ato_02 = {
        "id": "R-ATO-02",
        "when": {
            "all": [
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
                {
                    "any": [
                        {"fact": "event.amount", "op": "gte", "value": 50000},
                        {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                    ]
                },
            ]
        },
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "stop": True,
    }
    expected_r_ato_03 = {
        "id": "R-ATO-03",
        "when": {
            "all": [
                {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            ]
        },
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"},
        "stop": False,
    }

    compiled_r1 = compile_ruleset(r1_raw)
    assert compiled_r1.to_dict()["rules"] == [expected_r_ato_02]

    compiled_r2 = compile_ruleset(r2_raw)
    assert compiled_r2.to_dict()["rules"] == [expected_r_ato_02, expected_r_ato_03]

    # Evaluate R-2 against Night 0 seq=6 facts + event.amount
    seq6_facts = {
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "event.amount": 15000,
        "f.out_count_10m": 0,
        "f.failed_logins_45m": 2,
    }
    result = evaluate_ruleset(compiled_r2, seq6_facts)
    assert result.decision == "HOLD"
    assert result.reason_codes == ("ACCOUNT_TAKEOVER",)
    assert result.matched_rules == ("R-ATO-03",)
    assert result.freeze is False
    # event.amount must NOT be in referenced_facts; all 4 tracked facts from enabled rules MUST be
    assert set(result.referenced_facts) == {
        "f.mins_since_sim_swap",
        "counterparty.is_new",
        "f.out_count_10m",
        "f.failed_logins_45m",
    }


def test_section_1_7_phrase_variants_compile_accurately() -> None:
    # Boundaries & outcome-first + two-sentence stop
    r_bounds = compile_rule_text(
        "R-BND",
        10,
        True,
        (
            "Hold it for the analysts as card testing when all of these: "
            "the amount is more than 100 Taka, the amount is less than 5000 Taka, "
            "the customer's age band is aged 60 or more, and the customer is in segment elderly customers. "
            "Once that matches, keep checking the rest."
        ),
    )
    assert r_bounds.then == RuleOutcome(decision="HOLD", reason="CARD_TESTING", freeze=False)
    assert r_bounds.stop is False
    assert r_bounds.when == AllCondition(
        (
            LeafCondition("event.amount", "gt", 100),
            LeafCondition("event.amount", "lt", 5000),
            LeafCondition("event.customer.age_band", "eq", "60+"),
            LeafCondition("event.customer.segment", "eq", "ELDERLY"),
        )
    )

    # Not + both/and + is_missing + single-element is none of these + contains_any with Bangla
    r_complex = compile_rule_text(
        "R-CMP",
        20,
        True,
        (
            'If it is not the case that both the memo is missing or null and the payee\'s bank is something other than "Pubali Bank", '
            'and either the merchant\'s country is none of these: "BD" or the memo contains any of these, ignoring case: "টাকা", "Cash", '
            "then approve it with no fraud reason, and keep checking the rest."
        ),
    )
    assert r_complex.then == RuleOutcome(decision="APPROVE", reason="NONE", freeze=False)
    assert r_complex.stop is False
    assert r_complex.when == AllCondition(
        (
            NotCondition(
                AllCondition(
                    (
                        LeafCondition("event.memo", "is_missing", None),
                        LeafCondition("event.counterparty.bank", "neq", "Pubali Bank"),
                    )
                )
            ),
            AnyCondition(
                (
                    LeafCondition("event.merchant.country", "not_in", ["BD"]),
                    LeafCondition("event.memo", "contains_any", ["টাকা", "Cash"]),
                )
            ),
        )
    )

    # Empty lists and empty condition groups
    r_empty_all = compile_rule_text(
        "R-EMPTY-ALL",
        30,
        True,
        "If all of an empty list of conditions are met, which is always true, then approve it with no fraud reason, and don't check any further rules.",
    )
    assert r_empty_all.when == AllCondition(())
    assert r_empty_all.stop is True

    r_empty_in = compile_rule_text(
        "R-EMPTY-IN",
        40,
        True,
        "If the transfer rail is one of an empty list of values, which is never true, then decline it as mule activity, and don't check any further rules.",
    )
    assert r_empty_in.when == LeafCondition("event.rail", "in", [])

    # Typed mismatch literal ("the number 1", 'the string "7000"')
    r_typed = compile_rule_text(
        "R-TYPE",
        50,
        True,
        'If both whether the payee is new equals the number 1 and the amount equals the string "7000", then decline it as card testing, and don\'t check any further rules.',
    )
    assert r_typed.when == AllCondition(
        (
            LeafCondition("counterparty.is_new", "eq", 1),
            LeafCondition("event.amount", "eq", "7000"),
        )
    )

    # Undefined keyword / undefined window MUST NOT fail compilation
    r_unknown = compile_rule_text(
        "R-UNK",
        60,
        True,
        "If the customer's risk score is at least 80, then decline it as mule activity, and don't check any further rules.",
    )
    assert isinstance(r_unknown.when, LeafCondition)
    assert r_unknown.when.fact.startswith("unknown.")
    assert eval_condition(r_unknown.when, {}) is False

    # List containing ', or' + inclusive vs exclusive 30m/60m features + sent by RTGS
    r_list_and_inc = compile_rule_text(
        "R-INC",
        70,
        True,
        (
            'If both the transfer rail is one of: "NPSB", "BEFTN", or "RTGS" and '
            "the sum of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this event (including this event) is 100000 Taka or more, "
            "then decline it as mule activity, and don't check any further rules."
        ),
    )
    assert r_list_and_inc.when == AllCondition(
        (
            LeafCondition("event.rail", "in", ["NPSB", "BEFTN", "RTGS"]),
            LeafCondition("f.out_sum_30m_inc", "gte", 100000),
        )
    )

    r_rtgs_payers = compile_rule_text(
        "R-MULE",
        80,
        True,
        (
            "If sent by RTGS and the number of different sending accounts among the earlier transfers to the same payee account in the 60 minutes before this event is at least 3, "
            "then hold it for the analysts as mule activity, and keep checking the rest."
        ),
    )
    assert r_rtgs_payers.when == AllCondition(
        (
            LeafCondition("event.rail", "eq", "RTGS"),
            LeafCondition("f.payers_60m", "gte", 3),
        )
    )


def test_empty_rule_text_raises_compilation_error() -> None:
    with pytest.raises(RuleCompilationError):
        compile_rule_text("R-BAD", 1, True, "not a valid rule sentence")


def test_operator_and_strict_type_matrix() -> None:
    # bool vs int strictness (Rule Language §1.4)
    assert eval_condition(LeafCondition("counterparty.is_new", "eq", 1), {"counterparty.is_new": True}) is False
    assert eval_condition(LeafCondition("counterparty.is_new", "neq", 1), {"counterparty.is_new": True}) is False
    assert eval_condition(LeafCondition("event.amount", "eq", True), {"event.amount": 1}) is False
    assert eval_condition(LeafCondition("event.amount", "gte", True), {"event.amount": 1}) is False
    assert eval_condition(LeafCondition("counterparty.is_new", "gte", 0), {"counterparty.is_new": True}) is False
    assert eval_condition(LeafCondition("counterparty.is_new", "in", [1, "true"]), {"counterparty.is_new": True}) is False
    assert eval_condition(LeafCondition("counterparty.is_new", "not_in", [1, "true"]), {"counterparty.is_new": True}) is True
    assert eval_condition(LeafCondition("counterparty.is_new", "in", [True, 1]), {"counterparty.is_new": True}) is True

    # >32-bit integers
    big = 10**16
    assert eval_condition(LeafCondition("event.amount", "gt", big - 1), {"event.amount": big}) is True
    assert eval_condition(LeafCondition("event.amount", "lte", big), {"event.amount": big}) is True

    # Exact string comparison (case-sensitive, no trimming)
    assert eval_condition(LeafCondition("event.memo", "eq", "Cash"), {"event.memo": "cash"}) is False
    assert eval_condition(LeafCondition("event.memo", "eq", "Cash"), {"event.memo": " Cash "}) is False
    assert eval_condition(LeafCondition("event.memo", "neq", "Cash"), {"event.memo": "cash"}) is True

    # Empty in / not_in arrays
    assert eval_condition(LeafCondition("event.rail", "in", []), {"event.rail": "NPSB"}) is False
    assert eval_condition(LeafCondition("event.rail", "not_in", []), {"event.rail": "NPSB"}) is True


def test_unicode_nfc_and_bangla_contains_any() -> None:
    # Decomposed NFD vs precomposed NFC ("café" = cafe + combining acute vs precomposed)
    nfd_text = "Urgent caf\u0065\u0301 payment \u099f\u09be\u0995\u09be"
    nfc_needle = "CAF\u00c9"
    assert eval_condition(
        LeafCondition("event.memo", "contains_any", [nfc_needle]),
        {"event.memo": nfd_text},
    ) is True

    # Bangla substring match
    assert eval_condition(
        LeafCondition("event.memo", "contains_any", ["টাকা"]),
        {"event.memo": "বিকাশ টাকা পাঠাও"},
    ) is True

    # Empty-string element matches any present string, empty list is False, non-string is False
    assert eval_condition(LeafCondition("event.memo", "contains_any", [""]), {"event.memo": ""}) is True
    assert eval_condition(LeafCondition("event.memo", "contains_any", []), {"event.memo": "abc"}) is False
    assert eval_condition(LeafCondition("event.amount", "contains_any", ["10"]), {"event.amount": 100}) is False


def test_missing_fact_semantics_and_not_inversion() -> None:
    # Absent, None, and unknown fact all count as missing
    for cond in [
        LeafCondition("event.memo", "eq", "x"),
        LeafCondition("event.memo", "neq", "x"),
        LeafCondition("event.memo", "in", ["x"]),
        LeafCondition("event.memo", "not_in", ["x"]),
        LeafCondition("event.memo", "not_in", []),
        LeafCondition("event.memo", "contains_any", [""]),
        LeafCondition("account.balance", "lt", 100),
    ]:
        assert eval_condition(cond, {}) is False
        assert eval_condition(cond, {"event.memo": None, "account.balance": None}) is False
        assert eval_condition(NotCondition(cond), {}) is True

    # Unknown keyword counts as missing even if present in input dict
    assert eval_condition(LeafCondition("unknown.risk_score", "gte", 50), {"unknown.risk_score": 99}) is False
    assert eval_condition(LeafCondition("unknown.risk_score", "is_missing", None), {"unknown.risk_score": 99}) is True

    # Empty string "" is PRESENT, not missing
    assert eval_condition(LeafCondition("event.memo", "is_missing", None), {"event.memo": ""}) is False
    assert eval_condition(LeafCondition("event.memo", "is_missing", None), {"event.memo": None}) is True
    assert eval_condition(LeafCondition("event.memo", "is_missing", None), {}) is True


def test_empty_all_and_empty_any_logic() -> None:
    assert eval_condition(AllCondition(()), {}) is True
    assert eval_condition(AnyCondition(()), {}) is False
    assert eval_condition(NotCondition(AllCondition(())), {}) is False
    assert eval_condition(NotCondition(AnyCondition(())), {}) is True


def test_priority_tie_break_disabled_rules_stop_and_default_fallback() -> None:
    rules = (
        CompiledRule(
            id="R-B",
            priority=10,
            enabled=True,
            when=LeafCondition("account.balance", "gte", 100),
            then=RuleOutcome("HOLD", "MULE_ACTIVITY"),
            stop=True,
        ),
        CompiledRule(
            id="R-A",
            priority=10,
            enabled=True,
            when=LeafCondition("txn.hour", "gte", 0),
            then=RuleOutcome("DECLINE", "ACCOUNT_TAKEOVER", freeze=True),
            stop=True,
        ),
        CompiledRule(
            id="R-DISABLED",
            priority=1,
            enabled=False,
            when=LeafCondition("f.card_cnt_5m", "gte", 1),
            then=RuleOutcome("DECLINE", "CARD_TESTING"),
            stop=True,
        ),
        CompiledRule(
            id="R-AFTER-STOP",
            priority=20,
            enabled=True,
            when=AllCondition(
                (
                    LeafCondition("f.out_count_10m", "gte", 1),
                    LeafCondition("event.amount", "gt", 10),
                )
            ),
            then=RuleOutcome("HOLD", "CARD_TESTING"),
            stop=False,
        ),
    )
    ruleset = CompiledRuleset(
        version="R-TEST",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=rules,
    )

    # Disabled rule's f.card_cnt_5m excluded; event.amount excluded; R-AFTER-STOP's f.out_count_10m INCLUDED
    assert extract_referenced_facts(ruleset) == ("txn.hour", "account.balance", "f.out_count_10m")

    # Tie on priority=10 breaks by id ("R-A" < "R-B"), and stop=True prevents R-B/R-AFTER-STOP
    res = evaluate_ruleset(
        ruleset,
        {"txn.hour": 23, "account.balance": 500, "f.out_count_10m": 3, "event.amount": 200},
    )
    assert res.decision == "DECLINE"
    assert res.reason_codes == ("ACCOUNT_TAKEOVER",)
    assert res.matched_rules == ("R-A",)
    assert res.freeze is True
    assert res.referenced_facts == ("txn.hour", "account.balance", "f.out_count_10m")

    # Default fallback when no enabled rule matches
    res_default = evaluate_ruleset(
        ruleset,
        {"txn.hour": -1, "account.balance": 50, "f.out_count_10m": 0, "event.amount": 5},
    )
    assert res_default.decision == "APPROVE"
    assert res_default.reason_codes == ("NONE",)
    assert res_default.matched_rules == ()
    assert res_default.freeze is False


def test_multiple_matching_rules_raise_unresolved_policy_error_by_default() -> None:
    ruleset = CompiledRuleset(
        version="R-MULTI",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=(
            CompiledRule(
                id="R-1",
                priority=10,
                enabled=True,
                when=LeafCondition("txn.hour", "gte", 0),
                then=RuleOutcome("HOLD", "ACCOUNT_TAKEOVER"),
                stop=False,
            ),
            CompiledRule(
                id="R-2",
                priority=20,
                enabled=True,
                when=LeafCondition("account.balance", "gte", 0),
                then=RuleOutcome("DECLINE", "MULE_ACTIVITY", freeze=True),
                stop=False,
            ),
        ),
    )

    with pytest.raises(UnresolvedAggregationPolicyError):
        evaluate_ruleset(ruleset, {"txn.hour": 10, "account.balance": 100})

    # Verify isolated custom policy hook works when explicitly injected
    class _ExplicitTestPolicy:
        def aggregate(self, matched):  # type: ignore[no-untyped-def]
            return ("DECLINE", tuple(r.then.reason for r in matched), True)

    custom_res = evaluate_ruleset(
        ruleset,
        {"txn.hour": 10, "account.balance": 100},
        aggregation_policy=_ExplicitTestPolicy(),
    )
    assert custom_res.decision == "DECLINE"
    assert custom_res.reason_codes == ("ACCOUNT_TAKEOVER", "MULE_ACTIVITY")
    assert custom_res.matched_rules == ("R-1", "R-2")
    assert custom_res.freeze is True
