# Night Watch — 100-Mark Scoring Checklist

Based strictly on `Night_Watch_Problem_Statement.pdf` (§11) and `Night_Watch_Rule_Language.pdf`.

Formula per dimension:
$$\text{Dimension marks} = \text{marks} \times \frac{\text{checks passed in that dimension}}{\text{checks in that dimension}}$$
Every graded field (`HTTP status` / `error`, `decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, and each key in `facts`) is an individual check.

---

## 1. Facts & Features — **18 Marks**
- **Required implementation:**
  - Implement all 8 built-in facts (`account.balance`, `txn.hour`, `txn.geo_is_home`, `txn.amount_pct_of_monthly_avg`, `counterparty.is_new`, `counterparty.first_seen_days`, `counterparty.confirmed_fraud`, `counterparty.mins_since_beneficiary_add`).
  - Implement all 49 `f.*` historical features (`Rule Language §2`), honoring exact event-type filters, join keys, inclusive `[t - W, t]` windows, current-event inclusion vs exclusion, type-distinctness (`(type, value)`), and empty defaults (`0` vs `missing`/`null`).
  - Include in `facts` every built-in fact and `f.*` feature read by **any enabled rule** in the live ruleset when step 4 is reached, and exclude `event.*` fields, disabled rules' facts, and unreferenced features.
  - Ensure `RULES_UPDATE` features see pre-update events in `seq` order.
- **Potential failure cases:** Off-by-one boundary on `[t - W, t]`; including current event when spec says exclude (or vice versa, e.g., `f.out_sum_30m_inc` vs `f.out_sum_30m`); forgetting `max(1, avg_monthly_out)` when `avg_monthly_out == 0`; using `received_at` instead of `ts`; counting `400`/duplicate/lost events in history; emitting `event.*` or disabled rule facts in `facts`; omitting a fact from `facts` because an earlier `stop: true` rule matched.
- **Test cases needed:** Unit tests for every single one of the 8 built-in facts and 49 `f.*` features at window boundaries (`t - W`, `t - W - 1s`, `t`), empty history, missing keys, `avg_monthly_out=0`, pre/post `RULES_UPDATE`, and `facts` projection with enabled + disabled + `stop: true` rules.
- **Evidence to verify completion:** Passing pytest suite covering all 57 computed fact/feature definitions + exact match on Night 0 `seq=6` `facts`.

---

## 2. Rule Engine — **14 Marks**
- **Required implementation:**
  - Deterministic English-to-AST compiler following `Rule Language §1.7` & `§2` (handling varied phrasing, outcome-first/last, multi-sentence stop, quoted strings with Bangla/case/spacing, plain enums, typed mismatched values, empty lists/groups, and unknown keywords mapped to missing without failing compilation).
  - Evaluator enforcing `(priority, id)` ascending order, `enabled` filtering, two-valued boolean logic (`all`/`any`/`not`), `stop` short-circuiting, default fallback, strict JSON types (`bool != int`), NFC + lowercase `contains_any`, and `False` on missing/type-mismatched for all operators except `is_missing` (including `neq` and `not_in`).
- **Potential failure cases:** Returning `422` on an intentional unknown-keyword rule; treating `True == 1` in Python; trimming or lower-casing `eq`/`neq`; missing NFC normalization in `contains_any`; returning `True` on `neq`/`not_in` when fact is missing; evaluating disabled rules; wrong tie-break order on equal `priority`.
- **Test cases needed:** Compiler tests across all §1.7 phrasing variants (boundaries, `not`, `is_missing`, `in`/`not_in`, `contains_any` with Unicode/Bangla, empty `all`/`any`/`in`/`not_in`, `the number 1`, unknown facts); evaluator tests for priority tie-breaks, `stop: true`/`false`, and `RULES_UPDATE` hot swap.
- **Evidence to verify completion:** Compiler round-trip tests on Night 0 `R-1` & `R-2` matching the reference ASTs in `Rule Language §1.7` (p. 8) plus synthetic §1.7 adversarial corpus.

---

## 3. Concurrency — **12 Marks**
- **Required implementation:**
  - Safe handling of simultaneous bursts (~30 requests) targeting the same `session_id` and `account_id`, plus multiple concurrent sessions.
  - Per-session serialized execution (and DB transactional locking / `SELECT ... FOR UPDATE`) so balance checks, balance debits/holds/credits, freeze transitions, hold capacity increments, and duplicate checks are strictly atomic and serialized in `seq` order.
- **Potential failure cases:** TOCTOU double-spend where two concurrent withdrawals both pass `available_balance >= amount`; race condition exceeding `hold_capacity_per_hour`; two threads processing the same `seq` concurrently causing duplicate state mutation or `500` unique-constraint crash instead of idempotent replay.
- **Test cases needed:** `asyncio` / `httpx.AsyncClient` burst test firing 30 concurrent money-out requests for the same account (`available_balance` enough for only K of them) and verifying exact `balance_after`, zero negative balances, and exact `hold_capacity_per_hour` enforcement.
- **Evidence to verify completion:** Concurrent burst integration tests passing repeatedly against PostgreSQL without deadlocks, `500`s, or balance drift.

---

## 4. Out-of-Order Handling — **12 Marks**
- **Required implementation:**
  - Per-session resequencing buffer keyed by `seq` starting from `1`.
  - Hold `seq > next_expected_seq` up to `config.gap_timeout_ms` (`1500 ms`), releasing buffered events in strict ascending `seq` order once gaps fill or gap timer expires.
  - Advance watermark past expired gaps so subsequent late arrivals of skipped `seq`s return `409 STALE_SEQ`, while staying well within the `8 s` HTTP timeout.
- **Potential failure cases:** Processing `seq=4` before `seq=3` arrives; waiting forever on a permanently dropped event and hitting the `8 s` timeout; accepting a late dropped event (`>= 4 s` later) instead of returning `409 STALE_SEQ`; failing to trigger gap timer when multiple OOO events wait behind one missing `seq`.
- **Test cases needed:** OOO wave test (`[4, 3]` and multi-gap waves within `100 ms`); dropped-event test verifying `seq=4` completes near `1500 ms` (`< 8 s`) and late `seq=3` at `+4 s` returns `409 STALE_SEQ`.
- **Evidence to verify completion:** Night 0 `[4, 3]` wave simulation + timed gap-timeout/late-event integration tests.

---

## 5. Consequences (Taka) — **12 Marks**
- **Required implementation:**
  - Exact compliance with the 7-step decision pipeline (`Problem Statement §10.2`), exact rule compilation, exact `FREEZE` propagation (`§10.5`), and exact `ANALYST_VERDICT` handling (`§10.4` including `counterparty.confirmed_fraud`).
  - Ensuring every `/decide` request responds within `8 s` (timeouts have no money effect and lose checks/Taka).
- **Potential failure cases:** Compiling a rule incorrectly or raising `422` (causing attacks to pass unblocked and repeat); forgetting `freeze: true` on a `DECLINE` rule; failing to propagate `counterparty.confirmed_fraud`; adding custom heuristic checks not in the ruleset (explicitly penalized in `Rule Language p. 7` and `§11.1`).
- **Test cases needed:** End-to-end multi-event night simulations measuring `Saved` vs reference (`Saved_you / Saved_correct_service == 1.0`), covering `FREEZE` stopping follow-up attacks and `ANALYST_VERDICT` `FRAUD` flagging repeat transfers to fraudster payees.
- **Evidence to verify completion:** Scenario test suites verifying exact match with reference decisions and `Saved` ratio = `1.0` (including Night 0 `saved_reference = -22500.0`).

---

## 6. Ledger — **10 Marks**
- **Required implementation:**
  - Exact opening balances from `config.accounts`.
  - `SALARY_CREDIT` & `REMITTANCE_IN` always credit immediately (even when frozen).
  - Money-out `APPROVE` debits, `HOLD` reserves, `DECLINE` no-op, `INSUFFICIENT_FUNDS` check (`available_balance < amount`).
  - `INTERNAL` transfer credits receiver `A-` account on `APPROVE`, or on `ANALYST_VERDICT = LEGIT` for an open `HOLD`.
  - `ANALYST_VERDICT`: `FRAUD` releases open `HOLD`; `LEGIT` captures open `HOLD`; all non-open-hold cases have no money effect.
  - `hold_capacity_per_hour` tracked per Dhaka clock hour (`ts`), consumed only by final `HOLD`s, never returned on resolution.
- **Potential failure cases:** Blocking `SALARY_CREDIT`/`REMITTANCE_IN` on frozen account; crediting `INTERNAL` receiver on `HOLD` before `LEGIT`; refunding `hold_capacity_per_hour` on `ANALYST_VERDICT`; using `received_at` hour instead of `ts` Dhaka hour for capacity; returning `balance_after` on non-money events or wrong `balance_after` on `INTERNAL` receiver vs sender (`balance_after` is always `account_id`'s balance).
- **Test cases needed:** Ledger tests for every money flow path, `INTERNAL` `APPROVE`/`HOLD`/`DECLINE` + `LEGIT`/`FRAUD`, frozen account credit vs debit, and hour-boundary `hold_capacity_per_hour` exhaustion + recovery in next hour.
- **Evidence to verify completion:** Passing ledger integration tests verifying exact `balance_after` and capacity counters across all paths.

---

## 7. Idempotency — **9 Marks**
- **Required implementation:**
  - Persist `(session_id, seq)` -> canonical request payload hash/JSON + response status + response body.
  - Duplicate `(session_id, seq)` with identical payload returns the exact original response (even after `RULES_UPDATE`, balance changes, or freeze).
  - Duplicate `(session_id, seq)` with different payload returns `409 PAYLOAD_MISMATCH`.
  - `400` errors are NOT stored and do NOT consume `seq`; `422` errors ARE stored and replay `422`.
- **Potential failure cases:** Re-evaluating a duplicate `seq` under newer rules or new balance; returning `409 STALE_SEQ` instead of replaying an already-processed `seq`; failing payload comparison due to JSON key ordering or ignored extra fields (verify canonical JSON comparison); storing `400` errors and rejecting retry with `PAYLOAD_MISMATCH` or `STALE_SEQ`.
- **Test cases needed:** Duplicate delivery after `RULES_UPDATE` and after balance change; modified-payload retry returning `409 PAYLOAD_MISMATCH`; `400` error followed by valid retry of same `seq` succeeding; `422` followed by duplicate returning `422`.
- **Evidence to verify completion:** Idempotency pytest suite passing 100%.

---

## 8. Validation — **7 Marks**
- **Required implementation:**
  - Exact mapping to all `400` codes (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) and `409` codes (`PAYLOAD_MISMATCH`, `STALE_SEQ`) with `{"error": "<CODE>"}`.
  - Ignore unlisted extra fields on any event; accept optional/null `memo`; require key `counterparty.first_seen` while allowing `null`.
  - Strict JSON type checking (reject `bool` as `int`, `float` as `int`, non-positive `amount`, bad `+06:00` timestamps, unknown enums).
- **Potential failure cases:** Returning FastAPI's default `422 Unprocessable Entity` with Pydantic `detail` array instead of `400 {"error": "MISSING_FIELD"|"INVALID_FIELD"|"MALFORMED_JSON"}`; rejecting unlisted extra fields; rejecting `counterparty.first_seen: null` as `MISSING_FIELD`; allowing `true`/`false` for `amount` or `seq`.
- **Test cases needed:** Negative validation matrix testing every `400` error code across malformed JSON, non-object JSON (`[]`, `"x"`), missing vs null fields, `first_seen: null` vs missing key, `memo` absent/null, extra unknown fields allowed, strict types, invalid timestamps/enums, unknown session, unknown account, and unknown `INTERNAL` counterparty.
- **Evidence to verify completion:** Passing validation test matrix confirming exact HTTP status + `{"error": "..."}` JSON for every case.

---

## 9. Isolation — **6 Marks**
- **Required implementation:**
  - Strict `session_id` partitioning on every DB table, index, cache, and in-memory coordinator lock/buffer.
  - Zero shared state between sessions (accounts, balances, freezes, fraudsters, rulesets, `seq` watermarks, event history).
- **Potential failure cases:** Global/module-level ruleset or account cache without `session_id` key; leaking `counterparty.confirmed_fraud` across sessions (`X-771` marked fraud in Session A affecting Session B); cross-session lock contention causing timeouts during parallel nights.
- **Test cases needed:** Interleaved & concurrent multi-session tests using identical `account_id` (`A-113`), `customer.id` (`C-113`), and `counterparty.account_id` (`X-771`) with different rulesets, freezes, balances, and `FRAUD` verdicts across sessions.
- **Evidence to verify completion:** Passing multi-session isolation tests with parallel execution.
