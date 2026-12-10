# Night Watch — Night 0 (`P-03`) Sample Analysis

Source: `competition-docs/Night_Watch_Night_0.json` and `Night_Watch_Rule_Language.pdf` §1.7 (p. 8).

---

## 1. Session Metadata

- **Night ID:** `P-03` (`path: "main"`)
- **Session ID:** `S-014`
- **Simulated window:** `2026-12-10T22:30:00+06:00` to `2026-12-11T04:00:00+06:00`
- **Opening account:** `A-113` (`customer_id: C-113`, `balance: 80000`)
- **Config:** `hold_capacity_per_hour = 5`, `gap_timeout_ms = 1500`
- **Declared wave:** `{"kind": "ooo", "order": [4, 3]}`
- **Financial metadata:** `saved_reference = -22500.0`, `saved_if_answered = -22500.0`, `night_taka = null`

> **Note on JSON `deliveries` ordering vs `waves`:** `waves[0]` specifies `"order": [4, 3]` (meaning during live grading, `seq=4` is sent before `seq=3` inside the `ooo` wave), whereas inside the `deliveries` array of `Night_Watch_Night_0.json` itself, index 2 is `seq=3` (`"wave": "ooo", "block": 0`) and index 3 is `seq=4` (`"wave": "ooo", "block": 0`). A test runner simulating the OOO wave should deliver `seq=4` before `seq=3` per `waves[0].order`.

---

## 2. Step-by-Step Event Trace (Processing Order `seq = 1..7`)

### `seq = 1` — `SESSION_START` (`ts: 22:30:00+06:00`, `wave: seq`)
- **Meaning:** Initializes session `S-014`, creates account `A-113` with opening available balance `80000`, sets `hold_capacity_per_hour = 5`, `gap_timeout_ms = 1500`, and compiles ruleset `R-1`:
  - `default`: `APPROVE` / `NONE`
  - `R-ATO-02` (`priority: 10`, `enabled: true`):
    `f.mins_since_sim_swap <= 60 AND counterparty.is_new == true AND (event.amount >= 50000 OR f.out_count_10m >= 1)` -> `DECLINE`, `ACCOUNT_TAKEOVER`, `freeze: true`, `stop: true`.
- **Expected response (HTTP `200`):**
  `{"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}`

### `seq = 2` — `LOGIN` (`ts: 22:40:00+06:00`, `wave: seq`)
- **Meaning:** Failed login (`success: false`) for `C-113` from `device_id: "D-ff02"`, `geo: "Dhaka"`.
- **State change:** Appended to `S-014` event history (`seq=2`, failed login #1).
- **Expected response (HTTP `200`):** Canonical `ACK`.

### `seq = 4` arrives before `seq = 3` (OOO wave `block: 0`, `order: [4, 3]`)
- **Ordering behavior:**
  - When `seq = 4` (`SIM_SWAP`, `ts: 23:05:00+06:00`) arrives while `next_expected_seq == 3`, the coordinator holds `seq = 4` waiting for `seq = 3` (up to `gap_timeout_ms = 1500 ms`).
  - `seq = 3` (`LOGIN`, `ts: 23:03:00+06:00`, `success: false`) arrives within the wave stagger (`<= 100 ms`), so processing executes strictly as **`seq = 3` then `seq = 4`**.
- **`seq = 3` (`LOGIN`, `ts: 23:03:00+06:00`):** Recorded as failed login #2 for `C-113` (`device_id: "D-ff02"`, `geo: "Dhaka"`). Returns canonical `ACK`.
- **`seq = 4` (`SIM_SWAP`, `ts: 23:05:00+06:00`):** Recorded as SIM swap for `C-113`. Returns canonical `ACK`.

### `seq = 5` — `RULES_UPDATE` (`ts: 23:10:00+06:00`, `wave: seq`)
- **Meaning:** Replaces `R-1` with complete ruleset `R-2`:
  - `R-ATO-02` (`priority: 10`, `enabled: true`): Rephrased version of `R-1`'s `R-ATO-02` (`DECLINE`, `ACCOUNT_TAKEOVER`, `freeze: true`, `stop: true`).
  - `R-ATO-03` (`priority: 20`, `enabled: true`):
    `f.failed_logins_45m >= 2 AND f.mins_since_sim_swap <= 60` -> `HOLD`, `ACCOUNT_TAKEOVER`, `freeze: false`, `stop: false`.
- **Expected response (HTTP `200`):** Canonical `ACK`.

### `seq = 6` — `TRANSFER` (`ts: 23:20:00+06:00`, `wave: seq`)
- **Event payload:** `account_id: "A-113"`, `customer.id: "C-113"`, `amount: 15000`, `rail: "NPSB"`, `device_id: "D-ff02"`, `geo: "Dhaka"`, `counterparty: {account_id: "X-771", bank: "Eastern Bank", name: "Rakib Traders", first_seen: null}`, `memo: "invest bonus"`.
- **Pipeline execution:**
  1. **Money-in check:** `TRANSFER` is money-out -> continue.
  2. **Frozen check:** `A-113` is not frozen -> continue.
  3. **Funds check:** `available_balance (80000) >= amount (15000)` -> continue.
  4. **Rule engine (`R-2`):**
     - Computed `facts` (all built-in facts & `f.*` features referenced by enabled rules `R-ATO-02` and `R-ATO-03`; `event.amount` is NOT echoed):
       - `f.mins_since_sim_swap`: `floor((23:20:00 - 23:05:00) / 60s) = 15`
       - `counterparty.is_new`: `first_seen is null` -> `true`
       - `f.out_count_10m`: `0` (no prior outgoing payments in `[23:10:00, 23:20:00]`)
       - `f.failed_logins_45m`: `2` (both `seq=2` at `22:40:00` and `seq=3` at `23:03:00` fall in `[22:35:00, 23:20:00]`, demonstrating pre-`RULES_UPDATE` history visibility)
     - Evaluate `R-ATO-02` (`priority=10`): `15 <= 60` (`True`) AND `true == true` (`True`) AND (`15000 >= 50000` (`False`) OR `0 >= 1` (`False`)) -> **`False`**.
     - Evaluate `R-ATO-03` (`priority=20`): `2 >= 2` (`True`) AND `15 <= 60` (`True`) -> **`True`** -> `HOLD`, `ACCOUNT_TAKEOVER`, `stop: false`.
  5. **Hold capacity check:** Hour `23` (`23:20:00+06:00`) holds used = `0 < 5` -> remains `HOLD`; hour `23` holds used becomes `1`.
  6. **Freeze check:** Final decision is `HOLD` (not `DECLINE`) -> `actions = []`.
  7. **Apply & store:** Reserve `15000` -> `balance_after = 80000 - 15000 = 65000`.
- **Expected response (HTTP `200`):**
  ```json
  {
    "decision": "HOLD",
    "reason_codes": ["ACCOUNT_TAKEOVER"],
    "matched_rules": ["R-ATO-03"],
    "actions": [],
    "balance_after": 65000,
    "facts": {
      "f.mins_since_sim_swap": 15,
      "counterparty.is_new": true,
      "f.out_count_10m": 0,
      "f.failed_logins_45m": 2
    },
    "explanation": "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, counterparty.is_new=true, f.out_count_10m=0, f.failed_logins_45m=2."
  }
  ```

### `seq = 7` — `SESSION_END` (`ts: 23:30:00+06:00`, `wave: seq`)
- **Meaning:** Marks end of night `S-014`.
- **Expected response (HTTP `200`):** Canonical `ACK`.

---

## 3. Final Session State & Key Takeaways

- **Final `A-113` available balance:** `65000` (`15000` held in open hold on `seq=6`; no `ANALYST_VERDICT` occurred).
- **Final `A-113` frozen status:** `false`.
- **Hour 23 analyst capacity consumed:** `1` of `5`.
- **Taka Saved insight:** `saved_reference = -22500.0` (`-1.5 * 15000`), confirming `seq=6` was ground-truth legitimate in Night 0's scenario while scoring `1.0` when `R-ATO-03` is enforced as written.
- **Ambiguities not exercised in Night 0:** Multi-rule match conflict resolution (here only `R-ATO-03` matched), dropped-event `gap_timeout_ms` skip + `STALE_SEQ`, `HOLD_CAPACITY_EXCEEDED`, `FREEZE` + `ACCOUNT_FROZEN`, `ANALYST_VERDICT` (`FRAUD`/`LEGIT`, `INTERNAL` transfer credit), and `400`/`409`/`422` error responses.
