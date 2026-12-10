"""Deterministic English-to-AST compiler following Night Watch Rule Language §1.7 & §2."""

import re
from typing import Any

from app.engine.ast import (
    AllCondition,
    AnyCondition,
    CompiledRule,
    CompiledRuleset,
    Condition,
    Decision,
    LeafCondition,
    NotCondition,
    Operator,
    ReasonCode,
    RuleCompilationError,
    RuleOutcome,
)
from app.engine.keywords import (
    AGE_BAND_ENUMS,
    ALL_FACT_KEYWORDS,
    ENTRY_MODE_ENUMS,
    EVENT_TYPE_PLAIN_NAMES,
    FAILED_LOGINS_WINDOWS,
    OUT_COUNT_WINDOWS,
    OUT_SUM_WINDOWS,
    OUTCOME_REASON_PHRASES,
    RAIL_ENUMS,
    SEGMENT_ENUMS,
    VERDICT_ENUMS,
)

_QUOTE_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
_INT_TOKEN_RE = re.compile(r"^-?\d+$")

_SPOKEN_COUNTS: dict[str, int] = {
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

# Pre-compile regexes for top-level rule splitting
_STOP_TRUE_RE = re.compile(
    r"(?:,\s*and\s+|\.\s*(?:once|when)\s+that\s+matches,\s*|\.\s*|,\s*)?(?:don't|do\s+not)\s+check\s+any\s+further\s+rules\.?\s*$",
    re.IGNORECASE,
)
_STOP_FALSE_RE = re.compile(
    r"(?:,\s*and\s+|\.\s*(?:once|when)\s+that\s+matches,\s*|\.\s*|,\s*)?keep\s+checking\s+the\s+rest\.?\s*$",
    re.IGNORECASE,
)


def _mask_quotes(text: str) -> tuple[str, dict[str, str]]:
    """Replace double-quoted strings with __Q{n}__ placeholders, preserving exact contents."""
    quotes: dict[str, str] = {}

    def _repl(match: re.Match[str]) -> str:
        token = f"__Q{len(quotes)}__"
        raw = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
        quotes[token] = raw
        return token

    return _QUOTE_RE.sub(_repl, text), quotes


def _unmask(text: str, quotes: dict[str, str]) -> str:
    for token, raw in quotes.items():
        text = text.replace(token, f'"{raw}"')
    return text


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _parse_outcome_clause(clause: str) -> RuleOutcome:
    """Parse decision, reason code, and freeze flag from an outcome clause."""
    lower = _normalize_ws(clause).lower()

    decision: Decision | None = None
    if re.search(r"\bdecline\b", lower):
        decision = "DECLINE"
    elif re.search(r"\bhold\b", lower):
        decision = "HOLD"
    elif re.search(r"\bapprove\b", lower):
        decision = "APPROVE"
    if decision is None:
        raise RuleCompilationError(f"Could not determine outcome decision in: {clause!r}")

    reason: ReasonCode | None = None
    for phrase, code in OUTCOME_REASON_PHRASES:
        if phrase in lower:
            reason = code  # type: ignore[assignment]
            break
    if reason is None:
        raise RuleCompilationError(f"Could not determine outcome reason in: {clause!r}")

    freeze = "freeze the account" in lower
    if freeze and decision != "DECLINE":
        raise RuleCompilationError("Freeze action is only allowed on DECLINE rules")

    return RuleOutcome(decision=decision, reason=reason, freeze=freeze)


def _split_rule_text(masked: str) -> tuple[str, RuleOutcome, bool]:
    """Split masked rule English text into (condition_text, RuleOutcome, stop_flag)."""
    text = _normalize_ws(masked)

    stop: bool | None = None
    if _STOP_TRUE_RE.search(text):
        stop = True
        text = _STOP_TRUE_RE.sub("", text).strip()
    elif _STOP_FALSE_RE.search(text):
        stop = False
        text = _STOP_FALSE_RE.sub("", text).strip()
    else:
        raise RuleCompilationError("Missing required stop phrase in rule text")

    text = text.rstrip(" .")

    # Form A: Condition first ("If <cond>, then <outcome>" or "If <cond>, <decision> ...")
    if re.match(r"^(?:if|when)\s+", text, re.IGNORECASE):
        body = re.sub(r"^(?:if|when)\s+", "", text, count=1, flags=re.IGNORECASE).strip()
        # Look for outcome marker from the right (outside parentheses)
        depth = 0
        split_idx: int | None = None
        outcome_start: int | None = None
        i = 0
        while i < len(body):
            ch = body[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif depth == 0 and ch in ",.":
                rest = body[i + 1 :].lstrip()
                m = re.match(
                    r"^(?:then\s+)?((?:approve|hold|decline)\b.*)",
                    rest,
                    re.IGNORECASE,
                )
                if m:
                    # Ensure this actually parses as a complete outcome clause
                    candidate = m.group(1)
                    if any(p in candidate.lower() for p, _ in OUTCOME_REASON_PHRASES):
                        split_idx = i
                        outcome_start = len(body) - len(m.group(1))
            i += 1

        if split_idx is None or outcome_start is None:
            raise RuleCompilationError(f"Could not separate condition and outcome in: {text!r}")

        cond_text = body[:split_idx].strip()
        outcome_text = body[outcome_start:].strip()
        return cond_text, _parse_outcome_clause(outcome_text), stop

    # Form B: Outcome first ("Decline it as ... when <cond>" or "Hold it ... if <cond>")
    if re.match(r"^(?:approve|hold|decline)\b", text, re.IGNORECASE):
        m = re.search(r"\b(when|if)\b", text, re.IGNORECASE)
        if not m:
            raise RuleCompilationError(f"Could not find 'when'/'if' in outcome-first rule: {text!r}")
        outcome_text = text[: m.start()].strip().rstrip(",")
        cond_text = text[m.end() :].strip()
        return cond_text, _parse_outcome_clause(outcome_text), stop

    raise RuleCompilationError(f"Unrecognized rule sentence structure: {text!r}")


def _strip_outer_parens(text: str) -> str:
    text = text.strip()
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        matched = True
        for idx, ch in enumerate(text):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(text) - 1:
                    matched = False
                    break
        if matched and depth == 0:
            text = text[1:-1].strip()
        else:
            break
    return text


def _is_operator_or_keyword(text: str, pos: int) -> bool:
    """Return True if 'or' at pos is part of 'or more', 'or less', 'or null', etc."""
    after = text[pos + 2 :].lstrip().lower()
    return bool(re.match(r"^(?:more|less|null)\b", after))


def _split_top_level_connectors(text: str, connector: str) -> list[str]:
    """Split text on top-level ', and ' / ' and ' or ', or ' / ' or ', respecting parens & both/either."""
    parts: list[str] = []
    paren_depth = 0
    wrapper_stack: list[str] = []
    last_split = 0
    n = len(text)
    i = 0

    while i < n:
        ch = text[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            i += 1
            continue

        if paren_depth == 0:
            rest = text[i:]
            # Check opening wrappers 'both ' / 'either ' at word boundaries
            if i == 0 or not text[i - 1].isalnum():
                if re.match(r"^both\b", rest, re.IGNORECASE):
                    wrapper_stack.append("both")
                    i += 4
                    continue
                if re.match(r"^either\b", rest, re.IGNORECASE):
                    wrapper_stack.append("either")
                    i += 6
                    continue

            # Check closing connector inside an active wrapper stack
            if wrapper_stack:
                top = wrapper_stack[-1]
                if top == "both" and (i == 0 or not text[i - 1].isalnum()):
                    if re.match(r"^and\b", rest, re.IGNORECASE):
                        wrapper_stack.pop()
                        i += 3
                        continue
                if top == "either" and (i == 0 or not text[i - 1].isalnum()):
                    if re.match(r"^or\b", rest, re.IGNORECASE) and not _is_operator_or_keyword(text, i):
                        wrapper_stack.pop()
                        i += 2
                        continue

            # Top-level split only when wrapper_stack is empty
            if not wrapper_stack:
                if re.match(r"^(?:is\s+(?:one|none)\s+of|contains\s+any\s+of\s+these)", rest, re.IGNORECASE):
                    # Skip past list literal items so ', or <literal>' inside a list is not treated as boolean OR
                    pass
                if connector == "and":
                    m = re.match(r"^(?:,\s*and|and)\b", rest, re.IGNORECASE)
                    if m and (i == 0 or text[i - 1].isspace() or ch == ","):
                        parts.append(text[last_split:i].strip().rstrip(","))
                        i += m.end()
                        last_split = i
                        continue
                elif connector == "or":
                    m = re.match(r"^(?:,\s*or|or)\b", rest, re.IGNORECASE)
                    if m and (i == 0 or text[i - 1].isspace() or ch == ","):
                        or_pos = i + m.group(0).lower().rfind("or")
                        if not _is_operator_or_keyword(text, or_pos):
                            # Check whether we are inside a list literal ('is one of ...' / 'contains any of these: ...')
                            seg_before = text[last_split:i].lower()
                            in_literal_list = bool(
                                re.search(
                                    r"\b(?:is\s+(?:one|none)\s+of|contains\s+any\s+of\s+these)\b",
                                    seg_before,
                                )
                            )
                            after_or = text[i + m.end() :].lstrip()
                            looks_like_literal_item = bool(
                                re.match(r"^(?:__Q\d+__|-?\d+\b|true\b|false\b|null\b)", after_or, re.IGNORECASE)
                            )
                            if not (in_literal_list and looks_like_literal_item):
                                parts.append(text[last_split:i].strip().rstrip(","))
                                i += m.end()
                                last_split = i
                                continue
        i += 1

    tail = text[last_split:].strip().rstrip(",")
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


def _split_colon_list_items(body: str, final_conj: str) -> list[str]:
    """Split items inside 'all of these: ...' or 'any one of these: ...'."""
    items: list[str] = []
    paren_depth = 0
    wrapper_stack: list[str] = []
    in_op_list = False
    last_split = 0
    n = len(body)
    i = 0

    while i < n:
        ch = body[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            i += 1
            continue

        if paren_depth == 0:
            rest = body[i:]
            if re.match(r"^(?:is\s+(?:one|none)\s+of|contains\s+any\s+of\s+these)", rest, re.IGNORECASE):
                in_op_list = True

            if i == 0 or not body[i - 1].isalnum():
                if re.match(r"^both\b", rest, re.IGNORECASE):
                    wrapper_stack.append("both")
                    i += 4
                    continue
                if re.match(r"^either\b", rest, re.IGNORECASE):
                    wrapper_stack.append("either")
                    i += 6
                    continue
                if wrapper_stack:
                    top = wrapper_stack[-1]
                    if top == "both" and re.match(r"^and\b", rest, re.IGNORECASE):
                        wrapper_stack.pop()
                        i += 3
                        continue
                    if (
                        top == "either"
                        and re.match(r"^or\b", rest, re.IGNORECASE)
                        and not _is_operator_or_keyword(body, i)
                    ):
                        wrapper_stack.pop()
                        i += 2
                        continue

            if not wrapper_stack:
                if in_op_list:
                    # Inside an 'is one of: "A", "B"' value list, stop when a new clause starts
                    m_op_end = re.match(rf"^,\s*{final_conj}\b", rest, re.IGNORECASE)
                    if m_op_end:
                        in_op_list = False
                        items.append(body[last_split:i].strip())
                        i += m_op_end.end()
                        last_split = i
                        continue
                else:
                    m_sep = re.match(rf"^(?:,\s*{final_conj}\b|;\s*{final_conj}\b|,\s*|;\s*)", rest, re.IGNORECASE)
                    if m_sep:
                        # Avoid splitting inside 'ignoring case:'
                        before = body[last_split:i].lower()
                        if before.endswith("these") and rest.lower().startswith(", ignoring case"):
                            i += 1
                            continue
                        items.append(body[last_split:i].strip())
                        i += m_sep.end()
                        last_split = i
                        continue
                    if (i == 0 or body[i - 1].isspace()) and re.match(rf"^{final_conj}\b", rest, re.IGNORECASE):
                        if final_conj == "or" and _is_operator_or_keyword(body, i):
                            i += 2
                            continue
                        items.append(body[last_split:i].strip())
                        i += len(final_conj)
                        last_split = i
                        continue
        i += 1

    tail = body[last_split:].strip()
    if tail:
        items.append(tail)
    return [item.strip().rstrip(",;") for item in items if item.strip()]


def _unwrap_binary_wrapper(text: str, opener: str, splitter: str) -> tuple[str, str] | None:
    """If text is strictly '<opener> <left> <splitter> <right>', return (left, right)."""
    m_open = re.match(rf"^{opener}\s+", text, re.IGNORECASE)
    if not m_open:
        return None
    inner = text[m_open.end() :]
    paren_depth = 0
    stack: list[str] = [opener]
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
        elif paren_depth == 0 and (i == 0 or not inner[i - 1].isalnum()):
            rest = inner[i:]
            if re.match(r"^both\b", rest, re.IGNORECASE):
                stack.append("both")
                i += 4
                continue
            if re.match(r"^either\b", rest, re.IGNORECASE):
                stack.append("either")
                i += 6
                continue
            if stack[-1] == "both" and re.match(r"^and\b", rest, re.IGNORECASE):
                stack.pop()
                if not stack:
                    left = inner[:i].strip().rstrip(",")
                    right = inner[i + 3 :].strip()
                    if splitter == "and":
                        return left, right
                    return None
                i += 3
                continue
            if (
                stack[-1] == "either"
                and re.match(r"^or\b", rest, re.IGNORECASE)
                and not _is_operator_or_keyword(inner, i)
            ):
                stack.pop()
                if not stack:
                    left = inner[:i].strip().rstrip(",")
                    right = inner[i + 2 :].strip()
                    if splitter == "or":
                        return left, right
                    return None
                i += 2
                continue
        i += 1
    return None


def _parse_condition(text: str, quotes: dict[str, str]) -> Condition:
    """Recursively parse an English condition phrase into a Condition AST."""
    cleaned = _strip_outer_parens(_normalize_ws(text).rstrip("."))
    cleaned = re.sub(
        r"^(?:on\s+top\s+of\s+(?:both\s+of\s+those|all\s+of\s+those|that)\s*,?\s*)+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    lower = cleaned.lower()

    # Empty-group literals (§1.7, p. 7)
    if lower.startswith("all of an empty list of conditions"):
        return AllCondition(())
    if re.match(r"^(?:any(?:\s+one)?\s+of\s+an\s+empty\s+list\s+of\s+conditions|one\s+of\s+an\s+empty\s+list\s+of\s+conditions)", lower):
        return AnyCondition(())

    # Negation wrapping a colon-list group ("it is not the case that all of these: ...")
    m_not_group = re.match(
        r"^(?:it\s+is|it's)\s+not\s+the\s+case\s+that\s+((?:all\s+of\s+these|any(?:\s+one)?\s+of\s+these|(?:\d+|two|three|four|five|six|seven|eight|nine|ten)\s+things).*)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_not_group:
        return NotCondition(_parse_condition(m_not_group.group(1), quotes))

    # Colon-introduced group headers
    m_all_hdr = re.match(
        r"^(?:all\s+of\s+these(?:\s+conditions)?|all\s+of\s+the\s+following(?:\s+conditions)?|(?:\d+|two|three|four|five|six|seven|eight|nine|ten)\s+things(?:\s+come\s+together|\s+are\s+true)?)\s*:\s*(.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_all_hdr:
        items = _split_colon_list_items(m_all_hdr.group(1), "and")
        if not items:
            return AllCondition(())
        return AllCondition(tuple(_parse_condition(item, quotes) for item in items))

    m_any_hdr = re.match(
        r"^(?:any(?:\s+one)?\s+of\s+these(?:\s+conditions)?|any(?:\s+one)?\s+of\s+the\s+following(?:\s+conditions)?|at\s+least\s+one\s+of\s+these(?:\s+conditions)?)\s*:\s*(.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_any_hdr:
        items = _split_colon_list_items(m_any_hdr.group(1), "or")
        if not items:
            return AnyCondition(())
        return AnyCondition(tuple(_parse_condition(item, quotes) for item in items))

    # Top-level AND / OR chains (respecting nested wrappers)
    and_parts = _split_top_level_connectors(cleaned, "and")
    if len(and_parts) > 1:
        return AllCondition(tuple(_parse_condition(p, quotes) for p in and_parts))

    or_parts = _split_top_level_connectors(cleaned, "or")
    if len(or_parts) > 1:
        return AnyCondition(tuple(_parse_condition(p, quotes) for p in or_parts))

    # Explicit 'both ... and ...' / 'either ... or ...'
    both_pair = _unwrap_binary_wrapper(cleaned, "both", "and")
    if both_pair is not None:
        return AllCondition(
            (_parse_condition(both_pair[0], quotes), _parse_condition(both_pair[1], quotes))
        )

    either_pair = _unwrap_binary_wrapper(cleaned, "either", "or")
    if either_pair is not None:
        return AnyCondition(
            (_parse_condition(either_pair[0], quotes), _parse_condition(either_pair[1], quotes))
        )

    # Negation: "it is not the case that ..."
    m_not = re.match(r"^(?:it\s+is|it's)\s+not\s+the\s+case\s+that\s+(.+)$", cleaned, re.IGNORECASE)
    if m_not:
        return NotCondition(_parse_condition(m_not.group(1), quotes))

    # Leaf predicate
    return _parse_leaf(cleaned, quotes)


def _parse_single_value(raw: str, quotes: dict[str, str], target_fact: str | None = None) -> Any:
    """Parse a JSON literal value from English text (strict types)."""
    text = _normalize_ws(raw).rstrip(".,;")

    # Strip trailing units after numbers
    m_typed_num = re.match(r"^the\s+number\s+(-?\d+)$", text, re.IGNORECASE)
    if m_typed_num:
        return int(m_typed_num.group(1))

    m_typed_str = re.match(r"^the\s+string\s+(__Q\d+__)$", text, re.IGNORECASE)
    if m_typed_str:
        return quotes[m_typed_str.group(1)]

    if text in quotes:
        return quotes[text]

    lower = text.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower == "null":
        return None

    m_num_unit = re.match(
        r"^(-?\d+)(?:\s+(?:taka|minutes?|days?|times?|hours?|%|percent))?$",
        text,
        re.IGNORECASE,
    )
    if m_num_unit:
        return int(m_num_unit.group(1))

    # Published enum phrases (Rule Language §1.7)
    upper = text.upper()
    if upper in RAIL_ENUMS | ENTRY_MODE_ENUMS | VERDICT_ENUMS | SEGMENT_ENUMS | AGE_BAND_ENUMS:
        return upper

    if lower in {"elderly", "elderly customers", "elderly customer"}:
        return "ELDERLY"
    if lower in {"student", "students", "student customers"}:
        return "STUDENT"
    if lower in {"salaried", "salaried customers"}:
        return "SALARIED"
    if lower in {"business", "business customers"}:
        return "BUSINESS"
    if lower in {"expat family", "expat families", "expat_family"}:
        return "EXPAT_FAMILY"
    if lower in {"general", "general customers"}:
        return "GENERAL"
    if lower in {"aged 60 or more", "60 or more", "60+"}:
        return "60+"
    for band in AGE_BAND_ENUMS:
        if band in lower:
            return band

    if target_fact == "event.type" or "type" in (target_fact or ""):
        for plain, code in EVENT_TYPE_PLAIN_NAMES:
            if plain in lower:
                return code

    # Fallback: check if plain event type name
    for plain, code in EVENT_TYPE_PLAIN_NAMES:
        if lower == plain or lower == f"a {plain}" or lower == f"an {plain}":
            return code

    # Unquoted enum fallback
    for enum_val in RAIL_ENUMS | ENTRY_MODE_ENUMS | VERDICT_ENUMS:
        if enum_val.lower() in lower.split():
            return enum_val

    raise RuleCompilationError(f"Could not parse literal value: {_unmask(text, quotes)!r}")


def _parse_value_list(raw: str, quotes: dict[str, str], target_fact: str | None = None) -> list[Any]:
    """Parse an ordered list of values from 'A, B, or C' / '\"A\", \"B\"' / 'empty list'."""
    text = _normalize_ws(raw).lstrip(":").strip().rstrip(".")
    if "empty list" in text.lower():
        return []

    # Split items on commas and optional ', or ' / ' or '
    chunks = re.split(r"\s*,\s*(?:or\s+|and\s+)?|\s+or\s+", text)
    return [_parse_single_value(chunk, quotes, target_fact) for chunk in chunks if chunk.strip()]


def _extract_window_minutes(text: str) -> int | None:
    m = re.search(r"\b(?:in|during|over)\s+the\s+(\d+)\s+minutes?\s+before\s+this", text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    m2 = re.search(r"\b(\d+)\s+minutes?\s+(?:ago|before\s+this)", text, re.IGNORECASE)
    if m2:
        return int(m2.group(1))
    return None


def _resolve_subject_to_fact(subject: str, full_clause: str = "") -> str:
    """Resolve an English subject phrase to a Keyword Table fact or unknown.<slug>."""
    s = _normalize_ws(subject).lower()
    full_l = _normalize_ws(full_clause).lower()
    combined = f"{s} {full_l}".strip()

    # Check explicit window-based features first
    window = _extract_window_minutes(combined)

    # 1. Outgoing payment features (Rule Language §1.7: always names all four kinds)
    is_outgoing_phrase = (
        "outgoing payment" in combined
        or (
            "transfer" in combined
            and "cash-out" in combined
            and "card payment" in combined
            and "bill payment" in combined
        )
    )
    if is_outgoing_phrase:
        if any(w in combined for w in ("latest", "last", "minutes ago", "since")) and "number of" not in combined and "sum" not in combined and "total" not in combined:
            return "f.mins_since_out"
        if any(w in combined for w in ("sum", "total amount", "total value")):
            if window == 30 and ("including this" in combined or "current event also counts" in combined or "including the current" in combined):
                return "f.out_sum_30m_inc"
            if window in OUT_SUM_WINDOWS and "including" not in combined:
                return f"f.out_sum_{window}m"
            return f"unknown.out_sum_{window or 'x'}m"
        # Count of outgoing payments
        if window == 60:
            return "f.out_cnt_60m"
        if window in OUT_COUNT_WINDOWS:
            return f"f.out_count_{window}m"
        return f"unknown.out_count_{window or 'x'}m"

    # 2. Failed logins of same customer vs device
    if "failed" in combined and ("log in" in combined or "login" in combined):
        if any(w in combined for w in ("latest", "last", "minutes ago", "since")) and "number of" not in combined and "times" not in combined:
            return "f.mins_since_fail"
        if "same device" in combined:
            return "f.dev_fail_30m" if window == 30 else f"unknown.dev_fail_{window or 'x'}m"
        if window == 25:
            return "f.failed_25m"
        if window in FAILED_LOGINS_WINDOWS:
            return f"f.failed_logins_{window}m"
        return f"unknown.failed_logins_{window or 'x'}m"

    # 3. Successful login minutes-since
    if ("successful login" in combined or ("login" in combined and "succeeded" in combined)) and any(
        w in combined for w in ("latest", "last", "minutes ago", "since")
    ):
        return "f.mins_since_login"

    # 4. SIM swap / password reset / device change / beneficiary add minutes-since & latest fields
    if "sim swap" in combined or "sim was swapped" in combined or "sim card was replaced" in combined:
        if any(w in combined for w in ("minutes ago", "since", "latest", "was")):
            return "f.mins_since_sim_swap"
    if "password reset" in combined or "reset their password" in combined:
        if "method" in combined:
            return "f.last_reset_method"
        return "f.mins_since_reset"
    if "device change" in combined or "changed device" in combined:
        if "new device" in combined or "device after" in combined:
            return "f.new_device"
        return "f.mins_since_device_change"
    if "added" in combined and "beneficiary" in combined:
        return "counterparty.mins_since_beneficiary_add"

    # 5. Latest memos
    if "last" in combined or "latest" in combined:
        if "memo" in combined:
            if "cash-out" in combined or "outgoing" in combined:
                return "f.last_out_memo"
            return "f.last_memo"

    # 6. MFS cash-out features
    if "cash-out" in combined or "cash out" in combined:
        if "different" in combined and "agent" in combined:
            return "f.agents_90m" if window == 90 else f"unknown.agents_{window or 'x'}m"
        if any(w in combined for w in ("largest", "maximum", "max")):
            return "f.cash_max_45m" if window == 45 else f"unknown.cash_max_{window or 'x'}m"
        if "same customer" in combined:
            return "f.cash_count_60m" if window == 60 else f"unknown.cash_count_{window or 'x'}m"
        if "same account" in combined:
            return "f.cashouts_10m" if window == 10 else f"unknown.cashouts_{window or 'x'}m"

    # 7. Bill pay features
    if "bill payment" in combined and "number of" in combined:
        return "f.bills_20m" if window == 20 else f"unknown.bills_{window or 'x'}m"

    # 8. Card features
    if "card payment" in combined and ("same card" in combined or window is not None):
        if any(w in combined for w in ("largest", "maximum", "max")):
            if window == 120:
                return "f.card_max_120m"
            if window == 30:
                return "f.card_max_30m"
            return f"unknown.card_max_{window or 'x'}m"
        if ("at most 100" in combined or "100 or less" in combined or "small" in combined) and window == 10:
            return "f.small_card_10m"
        if window == 5:
            return "f.card_cnt_5m"
        if window == 10:
            return "f.card_count_10m"
        if window == 15:
            return "f.card_txn_15m"
        if window == 30:
            return "f.card_30m"

    # 9. Device features
    if "same device" in combined:
        if "different" in combined and "customer" in combined:
            return "f.dev_people_60m" if window == 60 else f"unknown.dev_people_{window or 'x'}m"
        if ("10000" in combined or "at least 10000" in combined) and ("transfer" in combined or "cash-out" in combined):
            return "f.dev_big_60m" if window == 60 else f"unknown.dev_big_{window or 'x'}m"
    if "different" in combined and "device" in combined and "same customer" in combined:
        return "f.devices_60m" if window == 60 else f"unknown.devices_{window or 'x'}m"

    # 10. Counterparty / payee sender features
    if ("different" in combined and ("sending account" in combined or "sender" in combined or "payer" in combined or "account" in combined)) and (
        "same payee" in combined or "payee account" in combined
    ):
        incl = "including this" in combined or "current event also counts" in combined or "also counts" in combined
        if window == 15 and incl:
            return "f.senders_15m"
        if window == 30 and incl:
            return "f.cp_senders_30m"
        if window == 60:
            return "f.senders_to_cp_60m" if incl else "f.payers_60m"
        return f"unknown.cp_senders_{window or 'x'}m"

    # 11. Customer transfer+login amount / new-payee sum / max transfer
    if "transfers or logins" in combined or "transfers and logins" in combined:
        return "f.cust_amt_60m" if window == 60 else f"unknown.cust_amt_{window or 'x'}m"
    if "never paid before" in combined and ("sum" in combined or "total" in combined):
        return "f.out_new_sum_90m" if window == 90 else f"unknown.out_new_sum_{window or 'x'}m"
    if "transfer" in combined and any(w in combined for w in ("largest", "maximum", "max")):
        return "f.tr_max_60m" if window == 60 else f"unknown.tr_max_{window or 'x'}m"

    # 12. Built-in facts (8 keywords)
    if "never paid before" in s or "payee is new" in s or "whether the payee is new" in s:
        return "counterparty.is_new"
    if "confirmed" in s and "fraud" in s:
        return "counterparty.confirmed_fraud"
    if "days ago" in s and ("first paid" in s or "payee" in s):
        return "counterparty.first_seen_days"
    if "available balance" in s or "account balance" in s or "could still spend" in s:
        return "account.balance"
    if "hour" in s and ("dhaka" in s or "event" in s or "transaction" in s or s == "the hour"):
        return "txn.hour"
    if "home city" in s or "home district" in s or "home_geo" in s or "usual city" in s:
        if "customer" in s and ("usual" in s or "home geo" in s or "home city" in s) and "whether" not in s and "matches" not in s and "same as" not in s:
            return "event.customer.home_geo"
        return "txn.geo_is_home"
    if "monthly" in s and ("percent" in s or "%" in s or "share" in s or "ratio" in s):
        return "txn.amount_pct_of_monthly_avg"

    # 13. Event fields (event.<path>)
    exact_event_map: tuple[tuple[tuple[str, ...], str], ...] = (
        (("event type", "kind of event"), "event.type"),
        (("the amount", "transaction amount", "payment amount", "transfer amount"), "event.amount"),
        (("the account id", "customer's account id", "account_id"), "event.account_id"),
        (("customer's segment", "customer segment"), "event.customer.segment"),
        (("customer's age band", "age band", "customer's age"), "event.customer.age_band"),
        (("account age", "days since the account was opened"), "event.customer.account_age_days"),
        (("last active", "days since the customer was last active"), "event.customer.last_active_days"),
        (("average monthly outgoing", "avg monthly out"), "event.customer.avg_monthly_out"),
        (("customer id", "customer's id"), "event.customer.id"),
        (("transfer rail", "the rail"), "event.rail"),
        (("the memo", "memo", "note"), "event.memo"),
        (("payee's account", "payee account"), "event.counterparty.account_id"),
        (("payee's bank", "payee bank"), "event.counterparty.bank"),
        (("payee's name", "payee name"), "event.counterparty.name"),
        (("first paid this payee", "first_seen"), "event.counterparty.first_seen"),
        (("mfs agent", "agent id"), "event.agent_id"),
        (("card id", "the card"), "event.card_id"),
        (("merchant's category", "merchant category"), "event.merchant.category"),
        (("merchant's country", "merchant country"), "event.merchant.country"),
        (("merchant id", "the merchant"), "event.merchant.id"),
        (("entry mode", "card was used"), "event.entry_mode"),
        (("biller category", "kind of bill"), "event.biller_category"),
        (("salary source", "who paid the salary"), "event.source"),
        (("source country", "remittance came from"), "event.source_country"),
        (("login succeeded", "login worked", "success"), "event.success"),
        (("old device", "device before"), "event.old_device_id"),
        (("new device", "device after"), "event.new_device_id"),
        (("reset method", "password was reset"), "event.method"),
        (("beneficiary's account", "beneficiary account"), "event.beneficiary.account_id"),
        (("beneficiary's bank", "beneficiary bank"), "event.beneficiary.bank"),
        (("beneficiary's name", "beneficiary name"), "event.beneficiary.name"),
        (("device id", "the device"), "event.device_id"),
        (("geo", "city", "district", "location", "place"), "event.geo"),
        (("reference seq", "earlier event"), "event.ref_seq"),
        (("verdict",), "event.verdict"),
    )
    for phrases, kw in exact_event_map:
        if any(p in s for p in phrases):
            return kw

    # Anything not defined in the Keyword Table evaluates safely as a missing fact (Rule Language §1.6 item 5)
    slug = re.sub(r"[^a-z0-9]+", "_", s).strip("_") or "unrecognized"
    return f"unknown.{slug}"


def _parse_leaf(clause: str, quotes: dict[str, str]) -> LeafCondition:
    """Parse an atomic English comparison into a LeafCondition."""
    text = _normalize_ws(clause).rstrip(".")
    lower = text.lower()

    # 1. Idiomatic transfer/payee-is-new phrase (Night 0 R-ATO-02)
    if re.match(
        r"^(?:it(?:'s| is)\s+a\s+transfer\s+to\s+a\s+payee\s+(?:they|this customer|the customer)\s+(?:have|has)\s+never\s+paid\s+before)$",
        lower,
    ):
        return LeafCondition(fact="counterparty.is_new", op="eq", value=True)

    # 2. Idiomatic event type phrasing ("it's a transfer", "it's a card payment", etc.)
    m_ev = re.match(r"^(?:it(?:'s| is)|this event is|the event is)\s+(?:an?\s+)?(.+)$", lower)
    if m_ev:
        tail = m_ev.group(1).strip()
        for plain, code in EVENT_TYPE_PLAIN_NAMES:
            if tail == plain:
                return LeafCondition(fact="event.type", op="eq", value=code)

    # 3. Idiomatic enum / boolean phrases without explicit operator
    if lower in {"sent by rtgs", "sent via rtgs", "over rtgs"}:
        return LeafCondition(fact="event.rail", op="eq", value="RTGS")
    if re.match(r"^(?:sent\s+(?:by|via)|over)\s+(npsb|beftn|rtgs|internal)$", lower):
        rail = re.match(r"^(?:sent\s+(?:by|via)|over)\s+(npsb|beftn|rtgs|internal)$", lower).group(1).upper()  # type: ignore[union-attr]
        return LeafCondition(fact="event.rail", op="eq", value=rail)
    if lower in {"the customer is elderly", "customer is elderly", "elderly customer", "elderly customers"}:
        return LeafCondition(fact="event.customer.segment", op="eq", value="ELDERLY")
    m_seg_in = re.match(
        r"^(?:the\s+)?customer\s+is\s+in\s+(?:the\s+)?segment\s+(.+)$",
        text,
        re.IGNORECASE,
    )
    if m_seg_in:
        val = _parse_single_value(m_seg_in.group(1), quotes, "event.customer.segment")
        return LeafCondition(fact="event.customer.segment", op="eq", value=val)
    m_age_in = re.match(
        r"^(?:the\s+)?customer\s+is\s+in\s+(?:the\s+)?age\s+band\s+(.+)$",
        text,
        re.IGNORECASE,
    )
    if m_age_in:
        val = _parse_single_value(m_age_in.group(1), quotes, "event.customer.age_band")
        return LeafCondition(fact="event.customer.age_band", op="eq", value=val)
    if lower in {"online card payment", "made online"}:
        return LeafCondition(fact="event.entry_mode", op="eq", value="ONLINE")
    if lower in {"the payee is confirmed fraud", "the payee has been confirmed as a fraudster", "payee is confirmed fraud"}:
        return LeafCondition(fact="counterparty.confirmed_fraud", op="eq", value=True)
    if lower in {"the login failed", "login failed"}:
        return LeafCondition(fact="event.success", op="eq", value=False)
    if lower in {"the login succeeded", "login succeeded"}:
        return LeafCondition(fact="event.success", op="eq", value=True)

    # 4. is_missing ("is missing or null" / "is missing")
    m_miss = re.match(r"^(.+?)\s+is\s+missing(?:\s+or\s+null)?$", text, re.IGNORECASE)
    if m_miss:
        fact = _resolve_subject_to_fact(m_miss.group(1), text)
        return LeafCondition(fact=fact, op="is_missing", value=None)

    # 5. contains_any ("contains any of these, ignoring case: ...")
    m_ca = re.match(
        r"^(.+?)\s+contains\s+any\s+of\s+these\s*,?\s*ignoring\s+case\s*:\s*(.*)$",
        text,
        re.IGNORECASE,
    )
    if m_ca:
        fact = _resolve_subject_to_fact(m_ca.group(1), text)
        rhs = m_ca.group(2).strip()
        vals = _parse_value_list(rhs, quotes, fact) if rhs else []
        return LeafCondition(fact=fact, op="contains_any", value=vals)

    # 6. in / not_in
    m_in = re.match(r"^(.+?)\s+is\s+(one|none)\s+of(?:\s+these)?(?:\s*:\s*|\s+)(.+)$", text, re.IGNORECASE)
    if m_in:
        fact = _resolve_subject_to_fact(m_in.group(1), text)
        op: Operator = "in" if m_in.group(2).lower() == "one" else "not_in"
        vals = _parse_value_list(m_in.group(3), quotes, fact)
        return LeafCondition(fact=fact, op=op, value=vals)

    # 7. Embedded minutes-ago / count-in-window comparisons (Rule Language §1.7, p. 8)
    m_ago = re.match(
        r"^(.+?)\s+(?:was(?:\s+(?:swapped|reset|changed|added))?|happened)\s+(-?\d+)\s+minutes?\s+ago\s+(or\s+(?:more|less))$",
        text,
        re.IGNORECASE,
    )
    if m_ago:
        fact = _resolve_subject_to_fact(m_ago.group(0), text)
        op = "gte" if "more" in m_ago.group(3).lower() else "lte"
        return LeafCondition(fact=fact, op=op, value=int(m_ago.group(2)))

    m_ago_prefix = re.match(
        r"^(.+?)\s+(?:was(?:\s+(?:swapped|reset|changed|added))?|happened)\s+(at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+(-?\d+)\s+minutes?\s+ago$",
        text,
        re.IGNORECASE,
    )
    if m_ago_prefix:
        fact = _resolve_subject_to_fact(m_ago_prefix.group(0), text)
        op_word = m_ago_prefix.group(2).lower()
        op = {"at least": "gte", "no more than": "lte", "more than": "gt", "less than": "lt"}[
            _normalize_ws(op_word)
        ]  # type: ignore[assignment]
        return LeafCondition(fact=fact, op=op, value=int(m_ago_prefix.group(3)))

    # Embedded count/sum patterns: "... (-?\d+) or (more|less) ... in the W minutes before this ..."
    m_win_suffix = re.match(
        r"^(.+?)\s+(-?\d+)\s+or\s+(more|less)\s+(.+)$",
        text,
        re.IGNORECASE,
    )
    if m_win_suffix and _extract_window_minutes(m_win_suffix.group(4)) is not None:
        fact = _resolve_subject_to_fact(text, text)
        op = "gte" if m_win_suffix.group(3).lower() == "more" else "lte"
        return LeafCondition(fact=fact, op=op, value=int(m_win_suffix.group(2)))

    m_win_prefix = re.match(
        r"^(.+?)\s+(at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+(-?\d+)\s+(.+)$",
        text,
        re.IGNORECASE,
    )
    if m_win_prefix and _extract_window_minutes(m_win_prefix.group(4)) is not None:
        fact = _resolve_subject_to_fact(text, text)
        op_word = _normalize_ws(m_win_prefix.group(2).lower())
        op = {"at least": "gte", "no more than": "lte", "more than": "gt", "less than": "lt"}[
            op_word
        ]  # type: ignore[assignment]
        return LeafCondition(fact=fact, op=op, value=int(m_win_prefix.group(3)))

    # 8. neq ("is not equal to", "is something other than", "does not equal")
    m_neq = re.match(
        r"^(.+?)\s+(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than|does\s+not\s+equal)\s+(.+)$",
        text,
        re.IGNORECASE,
    )
    if m_neq:
        fact = _resolve_subject_to_fact(m_neq.group(1), text)
        val = _parse_single_value(m_neq.group(2), quotes, fact)
        return LeafCondition(fact=fact, op="neq", value=val)

    # 9. Numeric boundaries: "<subject> is <N> [Taka|minutes] or more/less"
    m_bnd_suffix = re.match(
        r"^(.+?)\s+(?:is|equals?)\s+(-?\d+)(?:\s+(?:taka|minutes?|days?|times?|%))?\s+or\s+(more|less)$",
        text,
        re.IGNORECASE,
    )
    if m_bnd_suffix:
        fact = _resolve_subject_to_fact(m_bnd_suffix.group(1), text)
        op = "gte" if m_bnd_suffix.group(3).lower() == "more" else "lte"
        return LeafCondition(fact=fact, op=op, value=int(m_bnd_suffix.group(2)))

    # Numeric boundaries: "<subject> is (at least|no more than|more than|less than) <N>"
    m_bnd_prefix = re.match(
        r"^(.+?)\s+(?:is\s+)?(at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+(-?\d+)(?:\s+(?:taka|minutes?|days?|times?|%))?$",
        text,
        re.IGNORECASE,
    )
    if m_bnd_prefix:
        fact = _resolve_subject_to_fact(m_bnd_prefix.group(1), text)
        op_word = _normalize_ws(m_bnd_prefix.group(2).lower())
        op = {"at least": "gte", "no more than": "lte", "more than": "gt", "less than": "lt"}[
            op_word
        ]  # type: ignore[assignment]
        return LeafCondition(fact=fact, op=op, value=int(m_bnd_prefix.group(3)))

    # 10. eq ("is equal to" / "equals" checked before generic "is" so subjects like "whether the payee is new equals 1" work)
    m_eq_explicit = re.match(r"^(.+?)\s+(?:is\s+equal\s+to|equals)\s+(.+)$", text, re.IGNORECASE)
    if m_eq_explicit:
        fact = _resolve_subject_to_fact(m_eq_explicit.group(1), text)
        val = _parse_single_value(m_eq_explicit.group(2), quotes, fact)
        return LeafCondition(fact=fact, op="eq", value=val)

    m_eq = re.match(r"^(.+?)\s+is\s+(.+)$", text, re.IGNORECASE)
    if m_eq:
        fact = _resolve_subject_to_fact(m_eq.group(1), text)
        val = _parse_single_value(m_eq.group(2), quotes, fact)
        return LeafCondition(fact=fact, op="eq", value=val)

    raise RuleCompilationError(f"Could not parse leaf condition: {_unmask(text, quotes)!r}")


def compile_rule_text(rule_id: str, priority: int, enabled: bool, text: str) -> CompiledRule:
    """Compile a single English rule text into a CompiledRule AST."""
    if not isinstance(text, str) or not text.strip():
        raise RuleCompilationError(f"Empty rule text for rule {rule_id}")

    masked, quotes = _mask_quotes(text)
    cond_text, outcome, stop = _split_rule_text(masked)
    when = _parse_condition(cond_text, quotes)
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        then=outcome,
        stop=stop,
    )


def compile_ruleset(ruleset_payload: dict[str, Any]) -> CompiledRuleset:
    """Compile an entire JSON ruleset payload deterministically."""
    try:
        version = str(ruleset_payload["version"])
        default_obj = ruleset_payload["default"]
        default_decision: Decision = default_obj["decision"]
        default_reason: ReasonCode = default_obj["reason"]
        raw_rules = ruleset_payload["rules"]
    except (KeyError, TypeError) as exc:
        raise RuleCompilationError(f"Invalid ruleset structure: {exc}") from exc

    compiled: list[CompiledRule] = []
    for raw in raw_rules:
        compiled.append(
            compile_rule_text(
                rule_id=str(raw["id"]),
                priority=int(raw["priority"]),
                enabled=bool(raw["enabled"]),
                text=str(raw["text"]),
            )
        )

    return CompiledRuleset(
        version=version,
        default_decision=default_decision,
        default_reason=default_reason,
        rules=tuple(compiled),
    )


def fact_is_known(fact: str) -> bool:
    """Return True iff the fact keyword is in the Keyword Table."""
    return fact in ALL_FACT_KEYWORDS
