"""Compiled AST structures and error types for the Night Watch rule engine."""

from dataclasses import dataclass
from typing import Any, Literal, Union

Decision = Literal["APPROVE", "HOLD", "DECLINE"]
ReasonCode = Literal[
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
]
Operator = Literal[
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains_any",
    "is_missing",
]


class RuleCompilationError(Exception):
    """Raised when an English rule text cannot be compiled deterministically."""


class UnresolvedAggregationPolicyError(RuntimeError):
    """Raised when >1 rule matches and no explicit multi-rule policy is supplied."""


@dataclass(frozen=True, slots=True)
class LeafCondition:
    """Leaf comparison node comparing a fact keyword against a literal value."""

    fact: str
    op: Operator
    value: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {"fact": self.fact, "op": self.op, "value": self.value}


@dataclass(frozen=True, slots=True)
class AllCondition:
    """Logical conjunction over child conditions (empty is True)."""

    all: tuple["Condition", ...]

    def to_dict(self) -> dict[str, Any]:
        return {"all": [child.to_dict() for child in self.all]}


@dataclass(frozen=True, slots=True)
class AnyCondition:
    """Logical disjunction over child conditions (empty is False)."""

    any: tuple["Condition", ...]

    def to_dict(self) -> dict[str, Any]:
        return {"any": [child.to_dict() for child in self.any]}


@dataclass(frozen=True, slots=True)
class NotCondition:
    """Logical negation of a single child condition."""

    not_: "Condition"

    def to_dict(self) -> dict[str, Any]:
        return {"not": self.not_.to_dict()}


Condition = Union[LeafCondition, AllCondition, AnyCondition, NotCondition]


@dataclass(frozen=True, slots=True)
class RuleOutcome:
    """Compiled rule outcome action."""

    decision: Decision
    reason: ReasonCode
    freeze: bool = False

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "decision": self.decision,
            "reason": self.reason,
        }
        if self.freeze:
            data["freeze"] = True
        return data


@dataclass(frozen=True, slots=True)
class CompiledRule:
    """Single compiled fraud rule."""

    id: str
    priority: int
    enabled: bool
    when: Condition
    then: RuleOutcome
    stop: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "when": self.when.to_dict(),
            "then": self.then.to_dict(),
            "stop": self.stop,
        }


@dataclass(frozen=True, slots=True)
class CompiledRuleset:
    """Complete compiled ruleset snapshot."""

    version: str
    default_decision: Decision
    default_reason: ReasonCode
    rules: tuple[CompiledRule, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "default": {
                "decision": self.default_decision,
                "reason": self.default_reason,
            },
            "rules": [rule.to_dict() for rule in self.rules],
        }
