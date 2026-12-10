"""Deterministic rule evaluator and isolated multi-rule aggregation interface."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
import unicodedata

from app.engine.ast import (
    AllCondition,
    AnyCondition,
    CompiledRule,
    CompiledRuleset,
    Condition,
    Decision,
    LeafCondition,
    NotCondition,
    ReasonCode,
    UnresolvedAggregationPolicyError,
)
from app.engine.keywords import ALL_FACT_KEYWORDS, TRACKED_FACT_KEYWORDS


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    """Deterministic output of evaluating a CompiledRuleset against an event's facts."""

    decision: Decision
    reason_codes: tuple[ReasonCode, ...]
    matched_rules: tuple[str, ...]
    freeze: bool
    referenced_facts: tuple[str, ...]


class RuleAggregationPolicy(Protocol):
    """Strategy interface for resolving >1 matched rules (UNRESOLVED in spec)."""

    def aggregate(
        self, matched: Sequence[CompiledRule]
    ) -> tuple[Decision, tuple[ReasonCode, ...], bool]:
        """Return (final_decision, reason_codes, freeze) for 2+ matched rules."""


class UnresolvedAggregationPolicy:
    """Default policy refusing to invent decision precedence or reason_codes aggregation."""

    def aggregate(
        self, matched: Sequence[CompiledRule]
    ) -> tuple[Decision, tuple[ReasonCode, ...], bool]:
        matched_ids = ", ".join(rule.id for rule in matched)
        raise UnresolvedAggregationPolicyError(
            "Multiple rules matched with stop=false "
            f"([{matched_ids}]), and multi-rule decision precedence / reason_codes "
            "aggregation is UNRESOLVED in docs/OPEN_QUESTIONS.md (#1)."
        )


def _is_strict_int(value: Any) -> bool:
    """Return True iff value is an integer and NOT a boolean."""
    return isinstance(value, int) and not isinstance(value, bool)


def _json_type_tag(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, str):
        return "str"
    return None


def _typed_eq(left: Any, right: Any) -> bool:
    """Strict JSON equality: bool never equals int; strings are exact."""
    left_tag = _json_type_tag(left)
    right_tag = _json_type_tag(right)
    if left_tag is None or left_tag != right_tag:
        return False
    return left == right


def _nfc_lower(value: str) -> str:
    return unicodedata.normalize("NFC", value).lower()


def _collect_condition_facts(cond: Condition, out: list[str], seen: set[str]) -> None:
    if isinstance(cond, LeafCondition):
        if cond.fact in TRACKED_FACT_KEYWORDS and cond.fact not in seen:
            seen.add(cond.fact)
            out.append(cond.fact)
        return
    if isinstance(cond, AllCondition):
        for child in cond.all:
            _collect_condition_facts(child, out, seen)
        return
    if isinstance(cond, AnyCondition):
        for child in cond.any:
            _collect_condition_facts(child, out, seen)
        return
    if isinstance(cond, NotCondition):
        _collect_condition_facts(cond.not_, out, seen)


def extract_referenced_facts(ruleset: CompiledRuleset) -> tuple[str, ...]:
    """Return all built-in facts and f.* features read by ANY enabled rule in ruleset."""
    ordered: list[str] = []
    seen: set[str] = set()
    for rule in sorted_enabled_rules(ruleset):
        _collect_condition_facts(rule.when, ordered, seen)
    return tuple(ordered)


def sorted_enabled_rules(ruleset: CompiledRuleset) -> tuple[CompiledRule, ...]:
    """Return enabled rules ordered by (priority, id) ascending."""
    return tuple(
        sorted(
            (rule for rule in ruleset.rules if rule.enabled),
            key=lambda r: (r.priority, r.id),
        )
    )


def eval_condition(condition: Condition, fact_lookup: Mapping[str, Any]) -> bool:
    """Evaluate a Condition AST node under strict two-valued Rule Language §1.3-1.4 semantics."""
    if isinstance(condition, AllCondition):
        return all(eval_condition(child, fact_lookup) for child in condition.all)
    if isinstance(condition, AnyCondition):
        return any(eval_condition(child, fact_lookup) for child in condition.any)
    if isinstance(condition, NotCondition):
        return not eval_condition(condition.not_, fact_lookup)

    # LeafCondition
    fact_name = condition.fact
    op = condition.op
    target = condition.value

    is_known = fact_name in ALL_FACT_KEYWORDS
    fact_val = fact_lookup.get(fact_name) if is_known else None

    if op == "is_missing":
        return (not is_known) or (fact_val is None)

    # For all operators except is_missing, missing/null/unknown fact -> False (incl. neq, not_in)
    if not is_known or fact_val is None:
        return False

    if op == "eq":
        return _typed_eq(fact_val, target)

    if op == "neq":
        fact_tag = _json_type_tag(fact_val)
        target_tag = _json_type_tag(target)
        if fact_tag is None or fact_tag != target_tag:
            return False
        return fact_val != target

    if op in {"gt", "gte", "lt", "lte"}:
        if not (_is_strict_int(fact_val) and _is_strict_int(target)):
            return False
        if op == "gt":
            return fact_val > target
        if op == "gte":
            return fact_val >= target
        if op == "lt":
            return fact_val < target
        return fact_val <= target

    if op == "in":
        if not isinstance(target, list):
            return False
        return any(_typed_eq(fact_val, item) for item in target)

    if op == "not_in":
        if not isinstance(target, list):
            return False
        return not any(_typed_eq(fact_val, item) for item in target)

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(target, list):
            return False
        norm_fact = _nfc_lower(fact_val)
        return any(
            isinstance(item, str) and _nfc_lower(item) in norm_fact
            for item in target
        )

    return False


def evaluate_ruleset(
    ruleset: CompiledRuleset,
    fact_lookup: Mapping[str, Any],
    aggregation_policy: RuleAggregationPolicy | None = None,
) -> EvaluationResult:
    """Evaluate a CompiledRuleset deterministically against provided fact values."""
    referenced = extract_referenced_facts(ruleset)
    matched: list[CompiledRule] = []

    for rule in sorted_enabled_rules(ruleset):
        if eval_condition(rule.when, fact_lookup):
            matched.append(rule)
            if rule.stop:
                break

    if not matched:
        return EvaluationResult(
            decision=ruleset.default_decision,
            reason_codes=(ruleset.default_reason,),
            matched_rules=(),
            freeze=False,
            referenced_facts=referenced,
        )

    if len(matched) == 1:
        only = matched[0]
        return EvaluationResult(
            decision=only.then.decision,
            reason_codes=(only.then.reason,),
            matched_rules=(only.id,),
            freeze=(only.then.decision == "DECLINE" and only.then.freeze),
            referenced_facts=referenced,
        )

    policy = aggregation_policy or UnresolvedAggregationPolicy()
    decision, reason_codes, freeze = policy.aggregate(matched)
    return EvaluationResult(
        decision=decision,
        reason_codes=reason_codes,
        matched_rules=tuple(rule.id for rule in matched),
        freeze=freeze,
        referenced_facts=referenced,
    )
