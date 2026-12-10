# Night Watch — Requirements Specification

Extracted strictly from:
- `competition-docs/Night_Watch_Problem_Statement.pdf` (17 pages)
- `competition-docs/Night_Watch_Rule_Language.pdf` (16 pages)
- `competition-docs/Night_Watch_Night_0.json`

---

## 1. System Overview & Constraints

- **System role:** Real-time fraud rule enforcement and stateful bank transaction decision engine (`Night Watch`) for synthetic Byte City Bank nights.
- **Submission & Runtime Constraints (Competition + Project):**
  - Deployed public HTTPS base URL exposing `GET /health` and `POST /decide`.
  - Stack: Python 3.12, FastAPI, Pydantic, PostgreSQL (via Supabase), SQLAlchemy 2.x, Alembic, Pytest + HTTPX.
  - **No Docker / containers / Docker Compose.**
  - **No ML/DL models** for the core decision engine; **no external LLM API** for runtime rule interpretation (deterministic parser/compiler).
  - No frontend required or judged.
  - Must remain up for the 48-hour evaluation window (10 Dec 10:00 PM – 12 Dec 10:00 PM BST).

---

## 2. API Endpoints & HTTP Contract

### 2.1 `GET /health`
- **Purpose:** Readiness check before automated nights begin.
- **Response:** HTTP `200` with JSON body:
  ```json
  {"status": "ok"}
  ```
- **Timing:** Grader waits up to **90 seconds** for HTTP `200` on first call (allowing cold starts).

### 2.2 `POST /decide`
- **Purpose:** Single ingestion and decision endpoint for every event type (`type` field determines event kind).
- **Timeout:** Every `/decide` request MUST be answered within **8 seconds**, including events held back for out-of-order resequencing.
- **Success Response (HTTP `200`):**
  ```json
  {
    "decision": "APPROVE" | "HOLD" | "DECLINE" | "ACK",
    "reason_codes": ["..."],
    "matched_rules": ["..."],
    "actions": [{"type": "FREEZE", "account_id": "..."}],
    "balance_after": 65000,
    "facts": {"fact_name": "value"},
    "explanation": "..."
  }
  ```
- **Field Rules (Problem Statement §8.2):**
  - `decision` (`enum`, required):
    - Money-out events: `"APPROVE"`, `"HOLD"`, or `"DECLINE"`.
    - Money-in events (`SALARY_CREDIT`, `REMITTANCE_IN`): `"APPROVE"`.
    - Non-money events: `"ACK"`.
  - `reason_codes` (`array[string]`, required): From matched rules, or one system code from the pipeline (`ACCOUNT_FROZEN`, `INSUFFICIENT_FUNDS`, `HOLD_CAPACITY_EXCEEDED`). Order matters. `["NONE"]` when nothing to report.
  - `matched_rules` (`array[string]`, required): Rule `id`s in evaluation order. `[]` if no rule matched or rules were not evaluated.
  - `actions` (`array[object]`, required): `[]`, or `[{"type": "FREEZE", "account_id": "<account_id>"}]` when final decision is `DECLINE` and any matched `DECLINE` rule has `freeze: true`.
  - `balance_after` (`integer`, conditional): Available balance of `account_id` after this event. **Money events only**; omit or send `null` otherwise.
  - `facts` (`object`, conditional): For every response that reached the rule engine (step 4), MUST contain every feature (`f.*`) and built-in fact referenced by **any enabled rule of the live ruleset**, computed for this event (`null` if missing). Do NOT echo `event.*` fields, disabled rules' facts, or unreferenced features. Names not in the keyword table may be echoed as `null` or omitted. Responses that did not reach the rule engine may omit `facts` or send `{}`.
  - `explanation` (`string`, required on every money event): Human-readable explanation faithful to the rules and facts that produced the decision (not scored).
  - **Canonical non-money event response:**
    ```json
    {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
    ```
  - All enum values must match exact uppercase + underscore spelling. Extra unlisted fields are ignored by the grader.

### 2.3 Reason Codes (Problem Statement §8.3)
- **Fraud families (used by rules):**
  - `ACCOUNT_TAKEOVER`
  - `MULE_ACTIVITY`
  - `SOCIAL_ENGINEERING_SCAM`
  - `CARD_TESTING`
  - `DORMANT_REACTIVATION`
  - `NONE`
- **System codes (set only by pipeline, never by rules):**
  - `ACCOUNT_FROZEN`
  - `INSUFFICIENT_FUNDS`
  - `HOLD_CAPACITY_EXCEEDED`

### 2.4 Error Responses (Problem Statement §8.4 & Rule Language §1.8)
Format: `{"error": "<CODE>"}` — both HTTP status and `error` code are graded.

| HTTP Status | `error` Code | Trigger Condition | State Effect |
|---|---|---|---|
| `400` | `MALFORMED_JSON` | Body is not valid JSON or not a JSON object. | No state change, not stored, does not consume `seq`. |
| `400` | `MISSING_FIELD` | A required field is absent or `null` (except optional `memo` or nullable `first_seen` where key is required). | No state change, not stored, does not consume `seq`. |
| `400` | `INVALID_FIELD` | Wrong type or impossible value (e.g., non-integer or non-positive `amount`, unknown `rail`/`entry_mode`/`segment`/`age_band`/`verdict`, malformed timestamp, etc.). | No state change, not stored, does not consume `seq`. |
| `400` | `UNKNOWN_TYPE` | `type` is not one of the 14 defined event types. | No state change, not stored, does not consume `seq`. |
| `400` | `UNKNOWN_SESSION` | `session_id` has had no `SESSION_START`. | No state change, not stored, does not consume `seq`. |
| `400` | `UNKNOWN_ACCOUNT` | Money event's `account_id`, or `counterparty.account_id` on an `INTERNAL` transfer, is not in `config.accounts`. | No state change, not stored, does not consume `seq`. |
| `409` | `PAYLOAD_MISMATCH` | A `seq` already stored for this `session_id` arrives with a different payload. | Existing stored response/state unchanged. |
| `409` | `STALE_SEQ` | An event arrives after the night has already moved past its `seq` without it. | No state change, not stored. |
| `422` | `COMPILATION_FAILED` | Valid `SESSION_START` or `RULES_UPDATE` whose English rules cannot be compiled (never the expected answer in grading). | **Does** take `seq`'s turn; duplicate returns `422`. On failed `SESSION_START`, session exists with config/accounts and no rules (default applies). On failed `RULES_UPDATE`, previous ruleset stays active. |

> Each invalid test event has **exactly one** problem (Problem Statement §8.4). Any other HTTP status or non-JSON body fails all checks on that event.

---

## 3. Session Isolation, Ordering, Duplicates & Timing

### 3.1 Session Identification & Isolation
- Every night has a unique `session_id`.
- **Complete isolation:** Balances, holds, freezes, confirmed-fraud payees, rulesets, event history, and `seq` watermarks are strictly scoped per `session_id`. Nothing carries over between sessions.
- Multiple nights run **concurrently** against the service (plus bursts up to ~30 requests).

### 3.2 Event Ordering (`seq`, Out-of-Order, Missing, Late)
- Within a night, events are numbered `seq = 1 ... N`.
- `seq = 1` is always `SESSION_START`; `seq = N` is always `SESSION_END`.
- Grader sends `SESSION_START` alone and waits for `ACK` before sending subsequent events in that night.
- `ts` (`YYYY-MM-DDTHH:MM:SS+06:00`, whole seconds, Bangladesh time) is strictly increasing with `seq`.
- `received_at` has no ordering significance and MUST NOT be used by any rule or pipeline step.
- **Out-of-order (OOO) handling:**
  - Events for `seq > next_expected_seq` must wait for missing lower `seq` events up to `config.gap_timeout_ms` (`1500 ms` in every night; OOO wave stagger is at most `100 ms`).
  - Once missing `seq`s arrive (or after `gap_timeout_ms` elapses and the gap slot is given up), buffered events are processed strictly in ascending `seq` order.
  - **Late arrival after gap timeout:** A late copy of a dropped event arrives at least `4 s` after its slot was given up and must receive `409 STALE_SEQ`.
  - Must never deadlock or exceed the `8 s` HTTP request timeout (including held-back events).

### 3.3 Duplicate & Idempotency Behavior
- Same `session_id`, same `seq`, identical payload -> return the **exact response** returned the first time for that `seq`, even if rules updated since or account state changed.
- Same `session_id`, same `seq`, different payload -> return `409 PAYLOAD_MISMATCH`.
- Invalid `400` responses are NOT stored and do NOT consume `seq`; a later valid event with that `seq` must be processed normally.
- `422 COMPILATION_FAILED` DOES consume `seq`; a duplicate returns `422`.

---

## 4. Bank Mechanics & Decision Pipeline

### 4.1 Account Balances & Money Flow (Problem Statement §10.1)
- Each `A-...` account starts the night with `balance` from `config.accounts`.
- **Money-in events:** `SALARY_CREDIT`, `REMITTANCE_IN`.
  - Always credited immediately (`available_balance += amount`), **even if the account is frozen**.
  - Never evaluated against fraud rules. Return `APPROVE`, `reason_codes: ["NONE"]`, `matched_rules: []`, `actions: []`.
- **Money-out events:** All other event types carrying `amount`: `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`.
  - `APPROVE`: debits `amount` from `available_balance`.
  - `HOLD`: reserves `amount`, reducing `available_balance` until an analyst verdict resolves it.
  - `DECLINE`: no balance change.
- **Internal Transfers (`TRANSFER` with `rail == "INTERNAL"`):**
  - `counterparty.account_id` must be another `A-...` account in `config.accounts`.
  - If `APPROVE`: debits sender and **credits receiving `A-` account immediately**.
  - If `HOLD`: debits/reserves sender only; **credits receiving `A-` account only if an analyst later issues `LEGIT`**.
  - If `DECLINE`: neither sender nor receiver balance changes.

### 4.2 Ordered Decision Pipeline (Problem Statement §10.2)
Every valid, new money event passes through steps 1–7 in exact order (non-money events skip all steps and return canonical `ACK`):

1. **Money coming in:** If `SALARY_CREDIT` or `REMITTANCE_IN`, credit `amount`, respond `APPROVE` with `reason_codes: ["NONE"]`, `matched_rules: []`, `actions: []`. (Pipeline ends; set `balance_after` and store.)
2. **Frozen account:** If `account_id` is frozen -> `DECLINE` with `reason_codes: ["ACCOUNT_FROZEN"]`, `matched_rules: []`, `actions: []`. (Pipeline ends; set `balance_after` and store.)
3. **Funds check:** If `available_balance < amount` -> `DECLINE` with `reason_codes: ["INSUFFICIENT_FUNDS"]`, `matched_rules: []`, `actions: []`. (Pipeline ends; set `balance_after` and store.)
4. **Rule engine:** Evaluate the live ruleset (`Rule Language §1`).
5. **Hold capacity check:** If step 4 decision is `HOLD` and this hour's analyst hold capacity is already exhausted -> decision becomes `APPROVE`, `reason_codes` becomes `["HOLD_CAPACITY_EXCEEDED"]`, `matched_rules` stays unchanged.
6. **Freeze check:** If final decision is `DECLINE` AND **any matched `DECLINE` rule** has `freeze: true` -> `actions = [{"type": "FREEZE", "account_id": account_id}]` and mark `account_id` frozen for the remainder of the night. Otherwise `actions = []`.
7. **Apply & store:** Apply money effect, set `balance_after`, compute/attach `facts` (all built-in facts and features used by enabled rules) and `explanation`, and store response under `seq`.

### 4.3 HOLD & Analyst Capacity (Problem Statement §10.3)
- Analysts can take at most `config.hold_capacity_per_hour` holds per clock hour (Bangladesh/Dhaka clock, `UTC+06:00`) in which the held events occurred (`ts`).
- Only **final `HOLD`s** consume capacity; a `HOLD` downgraded to `APPROVE` at step 5 does NOT consume capacity.
- **Capacity never returns during that hour**, even if an analyst resolves a hold via `ANALYST_VERDICT`.

### 4.4 Analyst Verdicts (`ANALYST_VERDICT`) (Problem Statement §10.4)
- Targets an earlier event via `ref_seq` with `verdict` in `{"FRAUD", "LEGIT"}`.
- **If stored decision for `ref_seq` was `HOLD` and the hold is still open:**
  - `FRAUD`: releases reserved `amount` back to sender's `available_balance`.
  - `LEGIT`: captures reservation into a final debit (sender `available_balance` already reduced at `HOLD` time); if `ref_seq` was an `INTERNAL` `TRANSFER`, credits receiving `A-` account.
- **In all other cases** (not `HOLD`, already resolved, never processed, given up/missing, in the future, or non-money event): **no money effect**.
- **Confirmed fraud side-effect:** A `FRAUD` verdict on a `TRANSFER` (regardless of what decision your service originally gave that transfer) marks `counterparty.account_id` as a confirmed fraudster for the rest of the night (`counterparty.confirmed_fraud = true` for all subsequent transfers to that payee). Repeated verdicts change nothing more.
- `ANALYST_VERDICT` itself is a non-money event and returns canonical `ACK`.

### 4.5 FREEZE Behavior (Problem Statement §10.5)
- A freeze applies to `account_id`, lasts for the **entire rest of the night**, and **cannot be undone**.
- Every subsequent money-out event from a frozen account is declined at step 2 with `["ACCOUNT_FROZEN"]`.
- Money-in events (`SALARY_CREDIT`, `REMITTANCE_IN`) are NOT blocked by a freeze.

---

## 5. Rules & Concurrency Requirements

### 5.1 Ruleset Lifecycle
- Initial ruleset arrives in `SESSION_START.config.rules`.
- `RULES_UPDATE` replaces the entire active ruleset for subsequent events (`seq > update_seq`).
- Features in a newly added/updated rule MUST see all valid non-duplicate earlier events already processed in the night (even those from before the `RULES_UPDATE`), without retroactively changing past decisions.

### 5.2 Concurrency Requirements
- **Cross-session concurrency:** Multiple `session_id`s run simultaneously; DB and in-memory state must not leak or block across sessions.
- **Intra-session rush hour:** Bursts of ~30 concurrent requests for the same `session_id` and same `account_id`.
- Must prevent race conditions (double-spending available balance, double-counting hold capacity, inconsistent `seq` ordering, duplicate-vs-concurrent races) via per-session/per-account serialization and transactional locking (`SELECT ... FOR UPDATE` / advisory locks / per-session coordinator).

---

## 6. Scoring & Financial Consequences (Problem Statement §11)

- **100 marks across 9 dimensions:** Facts & features (18), Rule engine (14), Concurrency (12), Out-of-order handling (12), Consequences / Taka (12), Ledger (10), Idempotency (9), Validation (7), Isolation (6).
- **Per-dimension score:** `marks * (checks_passed / total_checks)`.
- **Graded against your own night:** Downstream checks are evaluated against what a correct service would answer given *your* prior decisions (so a single mistake does not cascade-penalize every subsequent balance/fact).
- **Taka Saved (12 marks):**
  $$\text{Saved} = \text{Taka of fraud held or declined} - 1.5 \times \text{Taka of legitimate payments held or declined}$$
  - Night Taka score = `clamp(Saved_you / Saved_correct_service, 0, 1)`.
  - Consequences marks = `average(night_taka_score over fraud nights) * 12`.
  - Exact rule enforcement scores `1.0` even when official rules miss fraud or stop legitimate payments.
- **Ranking tie-breakers:** (1) Total score, (2) Total Taka saved, (3) Explanation video.
