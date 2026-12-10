# Night Watch — System Architecture (No Docker)

Target stack: **Python 3.12 · FastAPI · Pydantic v2 · PostgreSQL (Supabase) · SQLAlchemy 2.x (`psycopg` 3) · Alembic · Pytest · HTTPX**

---

## 1. Module Responsibilities

Aligned with the existing Phase 1 directory layout inside `night-watch/app/`:

- **`app/main.py` & `app/config.py`**
  - FastAPI application setup, lifespan management (DB pool init/dispose, clean shutdown), and Pydantic Settings (`DATABASE_URL` normalized to `postgresql+psycopg://`, `PORT` defaulting to `8000`).
- **`app/api/`**
  - `health.py`: `GET /health` returning `{"status": "ok"}` (DB-independent for fast 90s startup readiness).
  - `decide.py`: `POST /decide` entrypoint. Parses raw request bytes (to catch `MALFORMED_JSON` before Pydantic), invokes validation, delegates to the session coordinator/pipeline, and formats `200`, `400`, `409`, or `422` JSON responses.
- **`app/schemas/`**
  - `events.py`: Strict Pydantic v2 validation models (`extra="ignore"` for unlisted fields, strict integer/bool separation, `+06:00` timestamp parser, per-type required field rules) and error-mapping helpers (`MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`), plus response models.
- **`app/engine/`**
  - Deterministic English-to-AST rule compiler (`Night_Watch_Rule_Language.pdf` §1.7 & §2).
  - AST data structures (`ConditionNode`, `CompiledRule`, `CompiledRuleset`), static dependency extractor (determines which built-in facts and `f.*` features enabled rules read), condition evaluator (two-valued logic, strict JSON types, NFC lowercase `contains_any`), and rule executor (`(priority, id)` order, `stop` handling, `default` fallback).
  - Built-in fact & feature computer: computes all 8 built-in facts and 49 `f.*` features from the session's ordered history (`seq` order, `ts`-windowed).
- **`app/ledger/`**
  - Bank state & ledger operations: opening accounts from `config.accounts`, available balance updates (`APPROVE`, `HOLD` reserve, `DECLINE`, `SALARY_CREDIT`/`REMITTANCE_IN` credit, `INTERNAL` receiver credit), `FREEZE` tracking, Dhaka-hour `hold_capacity_per_hour` counters, and `ANALYST_VERDICT` resolution + `counterparty.confirmed_fraud` tracking.
- **`app/services/`**
  - `SessionCoordinator` / `DecideService`: orchestrates per-`session_id` OOO resequencing (`gap_timeout_ms = 1500 ms`), duplicate/mismatch/stale checks, and sequential pipeline execution (`Problem Statement §10.2` steps 1–7).
- **`app/database/`**
  - `connection.py`: SQLAlchemy 2.x engine/sessionmaker configured for Supabase PostgreSQL (`psycopg` 3, `pool_pre_ping=True`, SSL-compatible `DATABASE_URL`).
  - ORM models & Alembic migrations (to be added in Phase 3+).

---

## 2. Database Schema & Interaction (PostgreSQL via Supabase)

All tables are strictly partitioned by `session_id`. Whole-number Taka amounts and rule integers use PostgreSQL `NUMERIC(38, 0)` (or `BIGINT` where safe, `NUMERIC` guarantees no >32-bit or >64-bit overflow).

1. **`sessions`**
   - `session_id` (PK, `TEXT`), `night_start` (`TIMESTAMPTZ`), `night_end` (`TIMESTAMPTZ`), `hold_capacity_per_hour` (`INTEGER`), `gap_timeout_ms` (`INTEGER`), `next_expected_seq` (`INTEGER`, default `1`), `created_at` (`TIMESTAMPTZ`).
2. **`accounts`**
   - PK `(session_id, account_id)`, `customer_id` (`TEXT`), `available_balance` (`NUMERIC(38, 0)`), `is_frozen` (`BOOLEAN`, default `False`).
3. **`rulesets`**
   - PK `(session_id, effective_seq)`, `version` (`TEXT`), `default_decision` (`TEXT`), `default_reason` (`TEXT`), `compiled_rules_json` (`JSONB`), `compilation_failed` (`BOOLEAN`).
4. **`events`** (ordered, valid, committed `seq` history)
   - PK `(session_id, seq)`, `event_type` (`TEXT`), `ts` (`TIMESTAMPTZ`), `account_id` (`TEXT`, nullable), `customer_id` (`TEXT`, nullable), `card_id` (`TEXT`, nullable), `device_id` (`TEXT`, nullable), `counterparty_account_id` (`TEXT`, nullable), `amount` (`NUMERIC(38, 0)`, nullable), `payload_json` (`JSONB`), `decision` (`TEXT`), `response_status` (`INTEGER`), `response_json` (`JSONB`).
   - Indexes on `(session_id, customer_id, ts)`, `(session_id, account_id, ts)`, `(session_id, card_id, ts)`, `(session_id, device_id, ts)`, `(session_id, counterparty_account_id, ts)` for fast windowed feature queries.
5. **`holds`**
   - PK `(session_id, seq)`, `account_id` (`TEXT`), `amount` (`NUMERIC(38, 0)`), `receiver_account_id` (`TEXT`, nullable for `INTERNAL` transfers), `status` (`OPEN | RELEASED | CAPTURED`).
6. **`hold_hour_usage`**
   - PK `(session_id, hour_bucket_start)` (`TIMESTAMPTZ` truncated to Dhaka hour), `used_count` (`INTEGER`).
7. **`confirmed_fraud_payees`**
   - PK `(session_id, counterparty_account_id)`.

---

## 3. Transaction Boundaries & Concurrency Protection

### 3.1 Single-Process Coordinator + DB Transaction Model
- Deploy as a single async Uvicorn worker (`uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}`), which keeps per-`session_id` in-memory OOO wait queues (`asyncio.Condition` + `gap_timeout_ms` deadline) unified within one process while persisting all authoritative state in Supabase PostgreSQL.
- **Per-session serialization:** Each `session_id` has an independent coordinator lock (`session_locks[session_id]`), so different nights never block each other (100% session isolation).
- **Atomic DB transaction per `seq`:**
  - Before processing a `seq`, acquire the session row (`SELECT ... FROM sessions WHERE session_id = :sid FOR UPDATE`) inside an explicit SQLAlchemy transaction (`with session.begin():`).
  - Lock affected `accounts` rows in deterministic `(account_id)` order (`ORDER BY account_id FOR UPDATE`) to eliminate deadlocks on `INTERNAL` transfers.
  - **`400` invalid events:** Rejected before touching `next_expected_seq` or writing to `events`; any transaction rolls back cleanly.
  - **`422` compilation failure:** Committed with `next_expected_seq` advanced, `response_status = 422`, and `response_json = {"error": "COMPILATION_FAILED"}` so duplicate deliveries replay `422` and subsequent `seq`s proceed.
  - **`200` valid events:** Ledger mutation, hold/freeze/fraud-payee updates, `next_expected_seq` advance, and idempotency record (`events.response_json`) commit together atomically.

---

## 4. End-to-End Event Processing Flow (`POST /decide`)

1. **Raw Parse (`400 MALFORMED_JSON`):** Read raw request body; verify valid JSON object (`dict`).
2. **Envelope & Type Validation (`400 MISSING_FIELD`, `UNKNOWN_TYPE`, `INVALID_FIELD`):** Validate envelope (`session_id`, `seq`, `type`, `ts`, `received_at`) and type-specific schema with strict JSON types.
3. **Session Lookup (`400 UNKNOWN_SESSION`):**
   - If `type == "SESSION_START"`: validate `config`; check idempotency if `seq=1` already exists (`200`/`422` replay or `409 PAYLOAD_MISMATCH`).
   - Otherwise: verify `session_id` exists in `sessions` (`400 UNKNOWN_SESSION` if not).
4. **Account Existence Pre-Check (`400 UNKNOWN_ACCOUNT`):** For money events, verify `account_id` (and `counterparty.account_id` if `rail == "INTERNAL"`) exists in the session's `accounts`.
5. **Idempotency & Watermark Check (`200`/`422` replay, `409 PAYLOAD_MISMATCH`, `409 STALE_SEQ`):**
   - If `(session_id, seq)` already exists in `events`: compare canonical payload -> exact stored response if equal, else `409 PAYLOAD_MISMATCH`.
   - If `seq < next_expected_seq`: return `409 STALE_SEQ`.
6. **Out-of-Order Resequencing Gate:**
   - If `seq == next_expected_seq`: proceed immediately.
   - If `seq > next_expected_seq`: register `seq` in the session's pending wait map and `await` notification until either:
     - `next_expected_seq` reaches `seq`, **or**
     - the `gap_timeout_ms` (`1500 ms`) timer for the lowest missing `seq` expires, advancing `next_expected_seq` past the dropped slot(s) and unblocking waiting `seq`s in ascending order.
     - *(Cap per-request wait strictly below `8 s` so responses never time out.)*
7. **Execution Inside Atomic DB Transaction (`seq` order):**
   - **Non-money events:**
     - `SESSION_START`: compile `config.rules`, create session & accounts (`422` if compilation fails, still creating session/accounts with empty ruleset).
     - `RULES_UPDATE`: compile `rules`; replace active ruleset (`422` on failure keeps previous ruleset).
     - `ANALYST_VERDICT`: resolve open `HOLD` at `ref_seq` (release on `FRAUD`, capture + credit `INTERNAL` receiver on `LEGIT`) and mark `confirmed_fraud` if `FRAUD` on any `TRANSFER`.
     - `LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `SESSION_END`: store in `events`, advance `next_expected_seq`, return canonical `ACK`.
   - **Money events (Steps 1–7 of `Problem Statement §10.2`):**
     - Step 1 (`SALARY_CREDIT`, `REMITTANCE_IN`): credit `account_id`, return `APPROVE` + `["NONE"]` + `balance_after` + `explanation`.
     - Step 2 (Frozen check): if `is_frozen`, return `DECLINE` + `["ACCOUNT_FROZEN"]` + `balance_after` + `explanation`.
     - Step 3 (Funds check): if `available_balance < amount`, return `DECLINE` + `["INSUFFICIENT_FUNDS"]` + `balance_after` + `explanation`.
     - Step 4 (Rule engine): extract union of facts/features read by enabled rules -> compute built-in facts + `f.*` features from `events` history -> evaluate rules in `(priority, id)` order.
     - Step 5 (Hold capacity): if `HOLD` and Dhaka-hour `used_count >= hold_capacity_per_hour`, convert to `APPROVE`, `reason_codes = ["HOLD_CAPACITY_EXCEEDED"]` (keep `matched_rules`); else if `HOLD`, increment `used_count` and create open `holds` row.
     - Step 6 (Freeze): if final `DECLINE` and any matched `DECLINE` rule has `freeze: true`, set `is_frozen = True` and `actions = [{"type": "FREEZE", "account_id": account_id}]`.
     - Step 7 (Apply & store): apply debit/reserve/internal credit, compute `balance_after`, build `facts` and `explanation`, store `events` row + advance `next_expected_seq`, commit, and notify waiting OOO tasks.

---

## 5. Rule Parsing & Evaluation Flow

1. **Compile on `SESSION_START` / `RULES_UPDATE`:**
   - Sort enabled rules by `(priority, id)` ascending.
   - Parse each `enabled=true` rule's English `text` using the deterministic recursive-descent compiler into `CompiledRule(id, when_ast, decision, reason, freeze, stop)`.
   - Walk `when_ast` to collect `referenced_facts` (all `counterparty.*`, `account.*`, `txn.*`, and `f.*` keywords in enabled rules).
   - Persist compiled ASTs in `rulesets.compiled_rules_json` (plus in-memory session cache keyed by `(session_id, effective_seq)`).
2. **Evaluate on Money-Out Step 4:**
   - Compute only the `referenced_facts` needed by the active enabled ruleset (minimizes DB queries and keeps latency well below 8 s).
   - Evaluate rules sequentially; record matching rule `id`s and reasons; stop immediately when a matching rule has `stop == True`.
   - If zero rules match, apply `ruleset.default` (`matched_rules = []`).
