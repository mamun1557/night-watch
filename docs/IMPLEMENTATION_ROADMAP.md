# Night Watch — Implementation Roadmap

Phase 1 (Native Python Environment) and Phase 2 (Analysis & Architecture) are complete. Below is the recommended implementation sequence for Phases 3–8, ordered to de-risk the highest-weight scoring dimensions early.

---

## Phase 3 — Database Models, Supabase Wiring & Migrations
1. Configure `DATABASE_URL` for Supabase PostgreSQL in `.env` and test connectivity via `app/database/connection.py`.
2. Define SQLAlchemy 2.x models (`sessions`, `accounts`, `rulesets`, `events`, `holds`, `hold_hour_usage`, `confirmed_fraud_payees`) in `app/database/models.py`.
3. Initialize Alembic (`alembic init`) and generate the initial migration.
4. Verify schema creation and rollback cleanly against Supabase.

## Phase 4 — Validation, Idempotency & Error Handling (Validation: 7 pts, Idempotency: 9 pts, Isolation: 6 pts)
1. Implement raw JSON body parsing (`400 MALFORMED_JSON`) and strict Pydantic v2 event schemas (`app/schemas/events.py`) for all 15 event types.
2. Enforce exact validation precedence (`MISSING_FIELD`, `UNKNOWN_TYPE`, `INVALID_FIELD`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) while ignoring unknown extra fields.
3. Implement `(session_id, seq)` idempotency replay and `409 PAYLOAD_MISMATCH` / `409 STALE_SEQ`.
4. Add unit & integration tests covering every `400`/`409` case and multi-session isolation.

## Phase 5 — Deterministic Rule Compiler & Evaluator (Rule Engine: 14 pts)
1. Implement AST classes, strict type-aware operators (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any` with NFC+lower, `is_missing`), and two-valued logic (`all`, `any`, `not`).
2. Build the deterministic English-to-AST parser (`app/engine/compiler.py`) covering all `Rule Language §1.7` phrasing conventions and all `§2` keywords (handling unknown keywords gracefully as missing facts).
3. Verify compiler output against Night 0 `R-1` and `R-2` reference ASTs (`Rule Language` p. 8) plus comprehensive §1.7 phrasing variations.

## Phase 6 — Facts, Features & Bank Ledger Pipeline (Facts/Features: 18 pts, Ledger: 10 pts, Consequences: 12 pts)
1. Implement all 8 built-in facts and all 49 `f.*` historical features (`app/engine/features.py`) with exact inclusive `[t - W, t]` windows, Dhaka calendar math, type-distinct sets, and pre-`RULES_UPDATE` history visibility.
2. Implement the 7-step money pipeline (`app/ledger/`), `hold_capacity_per_hour` (Dhaka clock), `FREEZE`, `INTERNAL` transfer credits, and `ANALYST_VERDICT`.
3. Verify against `Night_Watch_Night_0.json` end-to-end (`seq = 1..7`) and extensive unit tests for all 57 facts/features.

## Phase 7 — Out-of-Order Coordinator & Concurrency Hardening (Out-of-order: 12 pts, Concurrency: 12 pts)
1. Implement `SessionCoordinator` with per-`session_id` `asyncio` resequencing buffer, `gap_timeout_ms` (`1500 ms`) expiry, `409 STALE_SEQ` on late dropped events, and `< 8 s` safety guarantees.
2. Wire PostgreSQL row-level locking (`SELECT ... FOR UPDATE`) and verify ~30-request intra-session bursts and parallel multi-session execution via `httpx.AsyncClient` tests.

## Phase 8 — Production Hardening, Deployment & Final Verification
1. Verify cold-start `GET /health` (< 90 s) and `/decide` latency (< 8 s) on Railway or Render (native Python, no Docker).
2. Run full regression suite (Night 0 OOO replay, dropped-event simulation, burst concurrency, idempotency, validation matrix, multi-session isolation).
3. Confirm 48-hour uptime readiness and prepare submission (base URL, GitHub repo, explanation video).
