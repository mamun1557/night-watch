# Night Watch — Rule Language & Deterministic Compiler Specification

Extracted strictly from `competition-docs/Night_Watch_Rule_Language.pdf` (16 pages) and `competition-docs/Night_Watch_Night_0.json`.

---

## 1. Overview

Fraud rules arrive inside `SESSION_START.config.rules` and `RULES_UPDATE.rules` as JSON containing metadata plus an English `text` string per rule. Every `text` follows strict published desk conventions (`Rule Language §1.7`) and maps unambiguously to a deterministic AST (`Rule Language §1.1`).

Rulesets from the grader are guaranteed well-formed (valid fields, up to 5 levels of nesting, texts adhering to §1.7). However, a rule may intentionally reference something **not defined** in the Keyword Table (§2); such references MUST NOT fail compilation — they evaluate as **missing facts** at runtime.

---

## 2. Ruleset & Rule JSON Schema

### 2.1 Input Schema
```json
{
  "version": "string",
  "default": { "decision": "APPROVE|HOLD|DECLINE", "reason": "REASON_CODE" },
  "rules": [
    {
      "id": "string",
      "priority": 10,
      "enabled": true,
      "text": "Natural English rule text..."
    }
  ]
}
```
- `version`: Ruleset identifier (for logging only).
- `default`: Fallback `{decision, reason}` when no enabled rule matches.
- `id`: Unique within ruleset; echoed in `matched_rules`. Never appears in `text`.
- `priority`: Integer; **lower number is evaluated first**. Ties broken by `id` in **ascending Unicode code-point order** (standard lexicographical `str` sort in Python).
- `enabled`: Boolean; `false` rules are skipped completely (and their referenced facts are NOT included in `facts`).
- `text`: Complete rule in English (condition, outcome, and stop flag).

### 2.2 Compiled Rule Target AST (`Rule Language §1.1`)
```json
{
  "id": "string",
  "when": { "...": "condition" },
  "then": {
    "decision": "APPROVE | HOLD | DECLINE",
    "reason": "ACCOUNT_TAKEOVER | MULE_ACTIVITY | SOCIAL_ENGINEERING_SCAM | CARD_TESTING | DORMANT_REACTIVATION | NONE",
    "freeze": true
  },
  "stop": true
}
```
- `then.freeze`: Only possible on `DECLINE` rules; omitted / not said means `false`.
- `stop`: Always explicitly stated (`true` = don't check further rules on match; `false` = keep checking). A `stop: true` rule that does NOT match has no effect.

---

## 3. Condition Grammar & Semantics (`Rule Language §1.3`)

Every condition evaluates strictly to `True` or `False` (two-valued logic; no three-valued logic, no runtime exceptions):

| AST Node | Semantics |
|---|---|
| `{"fact": f, "op": o, "value": v}` | Leaf comparison of fact `f` against `v` using operator `o`. |
| `{"all": [c1, c2, ...]}` | True iff every child is true. **Empty `all` (`[]`) is `True`.** |
| `{"any": [c1, c2, ...]}` | True iff at least one child is true. **Empty `any` (`[]`) is `False`.** |
| `{"not": c}` | True iff `c` is `False`. |

---

## 4. Operators & Strict Type Rules (`Rule Language §1.4`)

| Operator | Expected `value` | True When |
|---|---|---|
| `eq` | Same JSON type as fact | Exact equality. Strings: case-sensitive, no trimming. |
| `neq` | Same JSON type as fact | Exact inequality (if fact is present and compatible type; see missing/type rule below!). |
| `gt`, `gte`, `lt`, `lte` | `integer` | Numeric comparison (`>`, `>=`, `<`, `<=`). Fact MUST be a whole-number integer (NOT boolean!). |
| `in` | `array` | Fact equals at least one element of `value` with matching JSON type. Empty array -> `False`. |
| `not_in` | `array` | Fact is present and equals none of the elements of `value` (elements of a different type never equal fact). Empty array -> `True` (when fact is present). |
| `contains_any` | `array[string]` | After **Unicode NFC normalization and lower-casing** (`unicodedata.normalize("NFC", s).lower()`) of both sides, string fact contains at least one element as a substring. Empty array -> `False`. Empty-string element `""` matches any present string. |
| `is_missing` | ignored | Fact is missing, `null`, or undefined in Keyword Table. |

### Critical Missing-Fact & Type-Mismatch Rules
1. **For EVERY operator except `is_missing`**, the leaf evaluates to **`False`** if the fact is missing, `null`, not applicable to this event type, not in the Keyword Table, or of a type incompatible with the operator/value.
   - **This explicitly includes `neq` and `not_in`!**
   - A wrapping `not` turns that `False` into `True` (intended by spec).
2. **Strict JSON Types (`bool` != `int`):**
   - Python's `isinstance(True, int)` is `True` and `True == 1` is `True`. The implementation MUST separate `bool` from `int`!
   - Example from spec: `{"fact": "counterparty.is_new", "op": "eq", "value": 1}` is `False` even when `counterparty.is_new` is `True`.
   - In `in` / `not_in`, an element of a different type never equals the fact.
3. **Whole numbers > 32 bits:** Every number in a ruleset and every numeric fact is an arbitrary-precision integer (can exceed 32-bit `int32`; store/compute as 64-bit `BIGINT` / `NUMERIC` in PostgreSQL and Python `int`).

---

## 5. Complete Fact & Feature Reference (`Rule Language §1.5–1.6 & §2`)

### 5.1 Kind 1: Event Fields (`event.<path>`)
Direct dotted path into the current event JSON (`event.type`, `event.amount`, `event.customer.segment`, `event.memo`, `event.counterparty.first_seen`, etc.).
- Absent or `null` -> missing.
- Empty string `""` -> **present** (not missing).
- Array elements cannot be addressed.
- **Note:** `event.*` fields MUST NOT be emitted in response `facts`.

### 5.2 Kind 2: Built-in Facts (8 keywords)

| Keyword | Type | Scope | Definition |
|---|---|---|---|
| `account.balance` | `integer` | Money-out only | Available balance of `account_id` just before this event. |
| `txn.hour` | `integer` | Money-out only | Dhaka clock hour (`0`–`23`) of `event.ts`. |
| `txn.geo_is_home` | `boolean` | Money-out with `geo` (`TRANSFER`, `MFS_CASHOUT`) | `event.geo == event.customer.home_geo` (exact string match). Missing on events without `geo` (e.g., `CARD_TXN`, `BILL_PAY`, non-money events). |
| `txn.amount_pct_of_monthly_avg` | `integer` | Money-out only | `floor(amount * 100 / max(1, avg_monthly_out))` (`(amount * 100) // max(1, avg_monthly_out)`). |
| `counterparty.is_new` | `boolean` | `TRANSFER` only | `event.counterparty.first_seen is None`. |
| `counterparty.first_seen_days` | `integer` | `TRANSFER` only | Calendar days in Dhaka (`UTC+06:00`) between `first_seen` (`YYYY-MM-DD`) and `event.ts` date. Missing if `first_seen` is `null`. |
| `counterparty.confirmed_fraud` | `boolean` | `TRANSFER` only | Whether an earlier `ANALYST_VERDICT` with `verdict == "FRAUD"` targeted a `TRANSFER` to this `counterparty.account_id`. |
| `counterparty.mins_since_beneficiary_add` | `integer` | `TRANSFER` only | Full minutes (rounded down) since this customer last executed `BENEFICIARY_ADD` with `beneficiary.account_id == counterparty.account_id`. Missing if never. |

### 5.3 Kind 3: Historical Features (`f.<name>`)

**Global Feature Computation Rules (`Rule Language §1.6`):**
1. **History:** Every valid, non-duplicate event already processed in this night (`seq` order), regardless of decision (`APPROVE`, `HOLD`, `DECLINE`, `ACK`). Lost, `400`-invalid, and duplicate events are NOT in history.
2. **Retroactive visibility after `RULES_UPDATE`:** Features read across the entire night's history, including events processed before the `RULES_UPDATE` that introduced the rule.
3. **Key matching:** If the current event lacks the feature's join key (`account_id`, `customer.id`, `card_id`, `device_id`, `counterparty.account_id`), the feature is **missing** (`null`). Past events lacking that key never count.
4. **Window `[t - W, t]`:** Both endpoints inclusive (`current.ts - W minutes <= past.ts <= current.ts`).
5. **Minutes since:** Whole minutes rounded down (`int((current.ts - past.ts).total_seconds() // 60)`).
6. **Distinct value counts:** "Values of different types differ" (e.g., compare `(type_tag, value)`).
7. **Evaluation trigger:** Features are computed only when an event reaches step 4 (the rule engine).

**Complete Keyword Table of Features (`Rule Language §2`, including parameterized `{N}` expansions):**

| Keyword | Event Types Counted | Filter | Key | Window / Inclusion | Empty Default |
|---|---|---|---|---|---|
| `f.agents_90m` | `MFS_CASHOUT` | distinct `event.agent_id` | `account_id` | 90m, **includes current** | `0` |
| `f.bills_20m` | `BILL_PAY` | count | `account_id` | 20m, excludes current | `0` |
| `f.card_30m` | `CARD_TXN` | count | `card_id` | 30m, excludes current | `0` |
| `f.card_cnt_5m` | `CARD_TXN` | count | `card_id` | 5m, excludes current | `0` |
| `f.card_count_10m` | `CARD_TXN` | count | `card_id` | 10m, excludes current | `0` |
| `f.card_max_120m` | `CARD_TXN` | max `event.amount` | `card_id` | 120m, **includes current** | `missing` |
| `f.card_max_30m` | `CARD_TXN` | max `event.amount` | `card_id` | 30m, excludes current | `missing` |
| `f.card_txn_15m` | `CARD_TXN` | count | `card_id` | 15m, excludes current | `0` |
| `f.cash_count_60m` | `MFS_CASHOUT` | count | `customer.id` | 60m, excludes current | `0` |
| `f.cash_max_45m` | `MFS_CASHOUT` | max `event.amount` | `account_id` | 45m, excludes current | `missing` |
| `f.cashouts_10m` | `MFS_CASHOUT` | count | `account_id` | 10m, excludes current | `0` |
| `f.cp_senders_30m` | `TRANSFER` | distinct `event.account_id` | `counterparty.account_id` | 30m, **includes current** | `0` |
| `f.cust_amt_60m` | `TRANSFER`, `LOGIN` | sum `event.amount` (skip if none) | `customer.id` | 60m, excludes current | `0` |
| `f.dev_big_60m` | `TRANSFER`, `MFS_CASHOUT` | `amount >= 10000` | `device_id` | 60m, excludes current | `0` |
| `f.dev_fail_30m` | `LOGIN` | `success == false` | `device_id` | 30m, excludes current | `0` |
| `f.dev_people_60m` | `LOGIN`, `TRANSFER` | distinct `event.customer.id` | `device_id` | 60m, excludes current | `0` |
| `f.devices_60m` | `LOGIN` | distinct `event.device_id` | `customer.id` | 60m, excludes current | `0` |
| `f.failed_25m` | `LOGIN` | `success == false` | `customer.id` | 25m, excludes current | `0` |
| `f.failed_logins_{N}m` (`N` in `{20, 30, 45, 60}`) | `LOGIN` | `success == false` | `customer.id` | `N`m, excludes current | `0` |
| `f.last_memo` | `TRANSFER` | latest `event.memo` | `account_id` | all earlier | `missing` (if none or latest has no memo) |
| `f.last_out_memo` | `TRANSFER`, `MFS_CASHOUT` | latest `event.memo` | `account_id` | all earlier | `missing` (if none or latest has no memo) |
| `f.last_reset_method` | `PASSWORD_RESET` | latest `event.method` | `customer.id` | all earlier | `missing` |
| `f.mins_since_device_change` | `DEVICE_CHANGE` | mins since latest | `customer.id` | all earlier | `missing` |
| `f.mins_since_fail` | `LOGIN` | `success == false`, mins since latest | `customer.id` | all earlier | `missing` |
| `f.mins_since_login` | `LOGIN` | `success == true`, mins since latest | `customer.id` | all earlier | `missing` |
| `f.mins_since_out` | `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY` | mins since latest | `account_id` | all earlier | `missing` |
| `f.mins_since_reset` | `PASSWORD_RESET` | mins since latest | `customer.id` | all earlier | `missing` |
| `f.mins_since_sim_swap` | `SIM_SWAP` | mins since latest | `customer.id` | all earlier | `missing` |
| `f.new_device` | `DEVICE_CHANGE` | latest `event.new_device_id` | `customer.id` | all earlier | `missing` |
| `f.out_cnt_60m` | `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY` | count | `account_id` | 60m, excludes current | `0` |
| `f.out_count_{N}m` (`N` in `{10, 15, 20, 25, 30}`) | `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY` | count | `account_id` | `N`m, excludes current | `0` |
| `f.out_new_sum_90m` | `TRANSFER` | `counterparty.first_seen` missing/null; sum `amount` | `account_id` | 90m, excludes current | `0` |
| `f.out_sum_30m_inc` | `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY` | sum `amount` | `account_id` | 30m, **includes current** | `0` |
| `f.out_sum_{N}m` (`N` in `{15, 30, 60, 90}`) | `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY` | sum `amount` | `account_id` | `N`m, excludes current | `0` |
| `f.payers_60m` | `TRANSFER` | distinct `event.account_id` | `counterparty.account_id` | 60m, excludes current | `0` |
| `f.senders_15m` | `TRANSFER` | distinct `event.account_id` | `counterparty.account_id` | 15m, **includes current** | `0` |
| `f.senders_to_cp_60m` | `TRANSFER` | distinct `event.account_id` | `counterparty.account_id` | 60m, **includes current** | `0` |
| `f.small_card_10m` | `CARD_TXN` | `amount <= 100`; count | `card_id` | 10m, excludes current | `0` |
| `f.tr_max_60m` | `TRANSFER` | max `event.amount` | `account_id` | 60m, excludes current | `missing` |

**Total defined feature keywords:** 49 distinct feature names (including all `{N}` expansions: 4 for `failed_logins`, 5 for `out_count`, 4 for `out_sum`).

---

## 6. How the Desk Speaks (`Rule Language §1.7`) — Deterministic Parser Contract

Every rule's English `text` obeys rigid conventions that make deterministic parsing feasible without an LLM:

1. **Outcome & Stop Flag:**
   - Decision words: `"approve"`, `"hold"`, `"decline"` (never `"stop"`, `"block"`, `"reject"`, `"flag"`, `"allow"`).
   - Reason phrases: `"as an account takeover"` -> `ACCOUNT_TAKEOVER`; `"as mule activity"` -> `MULE_ACTIVITY`; `"as a social engineering scam"` -> `SOCIAL_ENGINEERING_SCAM`; `"as card testing"` -> `CARD_TESTING`; `"as a dormant reactivation"` -> `DORMANT_REACTIVATION`; `"with no fraud reason"` -> `NONE`.
   - Freeze: `"freeze the account"` (`freeze = true`, only on `DECLINE`; absent = `false`).
   - Stop: `"don't check any further rules"` (`stop = true`) vs `"keep checking the rest"` (`stop = false`) — **always stated**.
   - Outcome may appear before the condition (`"Decline it as ... when ..."`) or after (`"If ..., then decline it as ..."`), or in two sentences (`"Once that matches, don't check any further rules."`).

2. **Names & Literals:**
   - No raw code names; every keyword is expressed by its meaning (e.g., outgoing payments always list all four kinds: transfers, MFS cash-outs, card payments, bill payments).
   - Numbers appear in plain digits (`50000`, `60`, `-5`) — never spelled out or formatted with commas.
   - Open text values (memos, names, places, categories, reset methods) are enclosed in double quotes `"..."` verbatim (preserving case, spacing, Bangla).
   - Published enum values appear as recognizable plain phrases (e.g., `"sent by RTGS"` -> `"RTGS"`, `"elderly customers"` -> `"ELDERLY"`, `"aged 60 or more"` -> `"60+"`).
   - Booleans: `true` / `false`; `null`. Typed mismatched literals explicitly state type (`"the number 1"`, `"the string \"7000\""`).

3. **Operators & Grouping:**
   - Boundaries: `gte` (`"X or more"`, `"at least X"`), `lte` (`"X or less"`, `"no more than X"`), `gt` (`"more than X"`), `lt` (`"less than X"`). Never vague comparators.
   - Negation & Missing: `neq` (`"is not equal to"`, `"is something other than"`), `not` (`"it is not the case that ..."`), `is_missing` (`"is missing or null"`). `"Unless"` is never used.
   - Lists: `in` (`"is one of"`), `not_in` (`"is none of"`), `contains_any` (`"contains any of these, ignoring case:"`). Empty lists/groups explicitly state `"one of an empty list of values, which is never true"` / `"all of an empty list of conditions are met, which is always true"`.
   - Grouping: Never bare `"A and B or C"`. Uses explicit combinators: `"both ... and ..."`, `"either ... or ..."`, `"all of these: ..."`, `"any one of these: ..."`, or spoken counts (`"three things come together: ..."`).

### Deterministic Python Compiler Design
1. **Sentence & Outcome Splitter:** Segment rule `text` into outcome+stop clause(s) and condition clause(s) (`If ... then ...`, `<outcome> when <cond>. <stop>.`, etc.). Extract `decision`, `reason`, `freeze`, and `stop` using exact keyword/phrase matchers from §1.7/§2.
2. **Condition Combinator Parser (Recursive Descent):**
   - Tokenize quoted strings (preserving exact contents), numbers (optional `-` prefix), punctuation (`:`, `,`, `;`, `.`), and words.
   - Parse explicit boolean wrappers: `it is not the case that <cond>` (`not`), `both <c1> and <c2>` / `all of these: ...` / `<N> things ...: ...` / `and` chains (`all`), `either <c1> or <c2>` / `any one of these: ...` / `or` chains (`any`), and empty-group literals.
3. **Atomic Clause Matcher (Fact + Operator + Value):**
   - Normalize non-quoted clause text; match operator phrase (`is missing or null`, `contains any of these, ignoring case:`, `is one of`, `is none of`, `is not equal to` / `is something other than`, `at least` / `or more`, `no more than` / `or less`, `more than`, `less than`, `is` / `equals`).
   - Resolve the subject phrase against a deterministic phrase-to-keyword catalog covering all `event.*` fields, all 8 built-in facts, and all 49 `f.*` features (including window `{N}` extraction). If no keyword in the table matches (e.g., an intentional undefined concept like `"risk score"` or an undefined window like `"35 minutes"`), compile it as `{"fact": "<unknown_placeholder>", ...}` so it evaluates safely to missing at runtime without raising `422`!
4. **422 Handling:** Only raise `COMPILATION_FAILED` (HTTP `422`) if structural parsing fails completely; never drop or invent conditions.

---

## 7. Precedence, Multi-Match, & Open Questions

- Rules are sorted by `(rule.priority, rule.id)` ascending; `enabled == false` rules are skipped.
- When `stop == true` and the rule matches, stop evaluating further rules.
- **Unresolved edge case (see `OPEN_QUESTIONS.md`):** When multiple enabled rules match (e.g., Rule A with `stop: false` matches, followed by Rule B matching), the specification does not explicitly define whether the final `decision` is last-match-wins vs severity-wins (`DECLINE > HOLD > APPROVE`) or how `reason_codes` across multiple matched rules are ordered/deduplicated.
