# Night Watch — Open Questions, Ambiguities & Risks

Every item below was identified by cross-checking `Night_Watch_Problem_Statement.pdf`, `Night_Watch_Rule_Language.pdf`, and `Night_Watch_Night_0.json`. Items marked **[Ambiguity]** are not explicitly settled in the three provided files; items marked **[Doc Gap]** reference external info or structural quirks.

---

## 1. Multi-Rule Match Precedence (`stop: false`) **[UNRESOLVED — High Impact]**
- **Status:** **UNRESOLVED** (not explicitly defined in `Night_Watch_Problem_Statement.pdf`, `Night_Watch_Rule_Language.pdf`, or `Night_Watch_Night_0.json`).
- **Where:** `Rule Language §1.2` (p. 4), `Rule Language §1.7` (p. 8), `Problem Statement §8.2` (p. 11), `Problem Statement §8.3` (p. 12), `Problem Statement §10.2 step 6` (p. 13), `Night_Watch_Night_0.json` (`seq=6`).
- **What IS explicitly stated:**
  - Rules execute in `(priority, id)` ascending code-point order; `enabled: false` rules are skipped (`Rule Language §1.2`, p. 4).
  - If a matching rule has `stop: true`, no later rule is evaluated; `default` is used when no rule matches (`Rule Language §1.2`, p. 4).
  - `matched_rules`: *"Rule ids in evaluation order."* (`Problem Statement §8.2`, p. 11).
  - `reason_codes`: *"From the matched rules, or one system code from the pipeline. Order matters. `["NONE"]` when there is nothing to report."* (`Problem Statement §8.2`, p. 11).
  - `then.reason`: A fraud family (*Problem Statement §8.3*, p. 12) or `NONE` (`Rule Language §1.2`, p. 4).
  - Step 6: *"The final decision is `DECLINE` and **any matched `DECLINE` rule** has `"freeze": true`..."* (`Problem Statement §10.2`, p. 13), confirming multiple matched rules can accumulate when an earlier matching rule has `stop: false`.
  - Night 0 (`P-03`, `seq=6`) only matches one rule (`R-ATO-03`), so multi-rule overlap is not demonstrated (`Night_Watch_Night_0.json` lines 227–244; `Rule Language §1.7`, p. 8).
- **What is UNRESOLVED (not explicitly specified):**
  1. **Final `decision` when 2+ rules match (`stop: false`):** Neither PDF states whether the final `decision` uses **severity precedence** (`DECLINE > HOLD > APPROVE`), **last matched rule wins** (overwrite in evaluation order), or **first matched rule wins**.
  2. **`reason_codes` aggregation across multiple matched rules:** Neither PDF explicitly specifies whether duplicate reason codes across matched rules are **deduplicated** (preserving evaluation order) or **repeated**, whether `"NONE"` from a matched rule is **filtered out** when a fraud family reason is also matched, or whether `reason_codes` collects reasons from **all** matched rules vs only rules matching the winning decision.
- **Risk:** Directly affects `decision`, `reason_codes`, `actions` (`FREEZE`), and Consequences (Taka) whenever multiple enabled rules match with `stop: false`. Phase 4 must isolate this behind an explicit, configurable decision/reason aggregation strategy rather than silently hardcoding an assumption.

## 2. `Night_Watch_Night_0.json` `waves` vs `deliveries` Ordering **[Doc Gap — Low Risk]**
- **Where:** `Night_Watch_Night_0.json` lines 4–11 vs lines 95–155; `Problem Statement §14`.
- **Observation:** `Problem Statement §14` states Night 0 "lists every delivery in the order the grader sends it", and `waves[0]` declares `{"kind": "ooo", "order": [4, 3]}`. However, in the `deliveries` JSON array, `seq = 3` appears before `seq = 4` (both labeled `"wave": "ooo", "block": 0`).
- **Action:** Treat `waves[0].order` (`[4, 3]`) as the OOO delivery simulation order in tests while verifying expected bodies against each `seq`.

## 3. `UNKNOWN_ACCOUNT` vs `customer.id` Ownership Mismatch **[Ambiguity — Low Risk]**
- **Where:** `Problem Statement §7.4`, `§7.5`, `§8.4`.
- **Observation:** `§7.4` states `account_id` is "Always one of `config.accounts`, and always the account of the event's customer." `§8.4` defines `UNKNOWN_ACCOUNT` as "A money event's `account_id`, or the `counterparty.account_id` of an `INTERNAL` transfer, is not in `config.accounts`."
- **Question:** If a test sends an `account_id` that IS in `config.accounts` but belongs to a different `customer_id`, is that `UNKNOWN_ACCOUNT` or `INVALID_FIELD` (or never tested since `§7.4` states it as an invariant)?

## 4. `gap_timeout_ms` Timer Anchor When Multiple Consecutive OOO Events Wait **[Ambiguity — Medium Risk]**
- **Where:** `Problem Statement §6.2` (`gap_timeout_ms = 1500 ms`, `late copy arrives at least 4 s after its slot was given up`), `§12` (`8 s` per-request timeout).
- **Observation:** Suppose `next_expected_seq = 3`, `seq = 4` arrives at `t = 0 ms`, and `seq = 5` arrives at `t = 50 ms` (`seq = 3` is dropped).
  - Clearly the timer for slot `3` starts at `t = 0 ms` (when `seq = 4` first detects the gap at `3`) and expires at `t = 1500 ms`, releasing both `seq = 4` and `seq = 5`.
  - What if `seq = 3` and `seq = 4` are BOTH dropped, `seq = 5` arrives at `t = 0 ms`? One `1500 ms` gap wait gives up both `3` and `4` together at `t = 1500 ms` (rather than waiting `1500 ms` per missing seq, which could approach/exceed `8 s` for multi-event drops). Worth documenting and ensuring total wait for any held request stays strictly bounded (`<= gap_timeout_ms` from gap start, well under `8 s`).

## 5. Non-Money Events Validation & Extra Edge Cases **[Ambiguity — Low Risk]**
- **Where:** `Problem Statement §6`, `§7.4`, `§8.4`.
- **Questions:**
  - Can `SESSION_START` arrive with `seq != 1`, or can `seq = 1` arrive with `type != "SESSION_START"`? (`§6` says grader sends `SESSION_START` alone at `seq=1`; if `type != "SESSION_START"` on an unknown `session_id`, `400 UNKNOWN_SESSION` applies.)
  - Does `ANALYST_VERDICT` with `ref_seq <= 0` return `400 INVALID_FIELD`, whereas `ref_seq >= 1` for a future/unprocessed/non-existent `seq` returns `200 ACK` with no money effect (`§10.4` explicitly covers "never processed, was given up, is still in the future")? Yes, `§10.4` confirms valid `ref_seq` pointing to future/missing `seq` is `ACK` (not `400`).
  - Does `customer` block on non-`SESSION_START` events need cross-checking against `config.accounts` if no `account_id` is present (e.g., `LOGIN`), or is `customer` block only schema-validated (`MISSING_FIELD` / `INVALID_FIELD`)? (`§8.4` explicitly limits `UNKNOWN_ACCOUNT` to money events' `account_id` and `INTERNAL` `counterparty.account_id`.)

## 6. `f.cust_amt_60m` Including `LOGIN`? **[Spec Observation — Exact Enforcement Needed]**
- **Where:** `Rule Language §2` p. 12 (`f.cust_amt_60m`).
- **Observation:** `f.cust_amt_60m` is defined verbatim as: *"Sum of `event.amount` over the earlier transfers or logins (`TRANSFER`, `LOGIN`) of the same customer (`customer.id`), whose time is in the 60 minutes before this event (both ends of the window included); events without `event.amount` are skipped. The current event does not count. 0 if none."*
- **Note:** Even though `LOGIN` normally lacks `event.amount` (or could carry an unlisted field? Note `§7.2` says ignore unlisted fields, and `Rule Language §1.5` says `event.*` reads fields of the event), implementing the filter literally (`type in {"TRANSFER", "LOGIN"}` and `amount is present`) matches the specification verbatim.

## 7. Missing Companion Document: `Night Watch Participant Guidelines` **[Doc Gap]**
- **Where:** `Problem Statement p. 4` ("Rules of conduct and the submission form are in the companion document, Night Watch Participant Guidelines.").
- **Observation:** Not present in `competition-docs/`. Contains conduct & submission form instructions rather than technical API/rule specs, so it does not block Phase 2 engineering specs, though you should review it before final submission (including organizer GitHub account details if private repo sharing is used).
