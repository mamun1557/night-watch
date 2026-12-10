# Night Watch — Event & Validation Specification

Extracted strictly from `competition-docs/Night_Watch_Problem_Statement.pdf` (§7, §8, §10) and `competition-docs/Night_Watch_Rule_Language.pdf` (§2).

---

## 1. Common Event Envelope (`Problem Statement §7.1–7.2`)

Every `POST /decide` request is a JSON object containing the 5 required envelope fields plus type-specific fields. Unlisted extra fields may appear on any event and MUST be ignored.

| Field | Type | Required | Description & Validation |
|---|---|---|---|
| `session_id` | `string` | Yes | Unique simulated night identifier. Non-empty string. |
| `seq` | `integer` | Yes | Event identity and position in the night (`1 ... N`). Must be positive integer (`>= 1`). |
| `type` | `string` | Yes | Must be one of the 15 defined event types (`UNKNOWN_TYPE` otherwise). |
| `ts` | `timestamp` | Yes | Event occurrence time in `YYYY-MM-DDTHH:MM:SS+06:00` (whole seconds, Bangladesh time). Strictly increasing with `seq`. |
| `received_at` | `timestamp` | Yes | Server receipt time in `YYYY-MM-DDTHH:MM:SS+06:00`. Never earlier than `ts`; NOT used by any rule or pipeline step. |

---

## 2. Shared Nested Blocks (`Problem Statement §7.5–7.7`)

### 2.1 `customer` Block (repeated on customer-scoped events; immutable per night; 1 customer = 1 account)
| Field | Type | Required | Allowed Values / Rules |
|---|---|---|---|
| `id` | `string` | Yes | Customer identifier (`C-...`). |
| `segment` | `enum` | Yes | `STUDENT`, `SALARIED`, `BUSINESS`, `ELDERLY`, `EXPAT_FAMILY`, `GENERAL` |
| `age_band` | `enum` | Yes | `18-25`, `26-35`, `36-45`, `46-59`, `60+` |
| `account_age_days` | `integer` | Yes | Whole-number days since account opened (`>= 0`). |
| `last_active_days` | `integer` | Yes | Whole-number days since last activity before tonight (`>= 0`). |
| `avg_monthly_out` | `integer` | Yes | Average monthly outgoing Taka (`>= 0`; can be `0`). |
| `home_geo` | `string` | Yes | Customer's usual city or district. |

### 2.2 `counterparty` Block (on `TRANSFER`)
| Field | Type | Required | Notes |
|---|---|---|---|
| `account_id` | `string` | Yes | Payee account (`A-...` at Byte City Bank or `X-...` external). If `rail == "INTERNAL"`, MUST exist in `config.accounts` (`UNKNOWN_ACCOUNT` otherwise). |
| `bank` | `string` | Yes | Payee bank name. |
| `name` | `string` | Yes | Payee name (free text). |
| `first_seen` | `date \| null` | **Key required** | `YYYY-MM-DD` date customer first paid this payee, or `null` if never. Key must be present (`MISSING_FIELD` if absent; `null` is valid here). |

### 2.3 `beneficiary` Block (on `BENEFICIARY_ADD`)
| Field | Type | Required | Notes |
|---|---|---|---|
| `account_id` | `string` | Yes | Account added as beneficiary. |
| `bank` | `string` | Yes | Beneficiary bank name. |
| `name` | `string` | Yes | Beneficiary name. |

### 2.4 `merchant` Block (on `CARD_TXN`)
| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `string` | Yes | Merchant identifier. |
| `category` | `string` | Yes | Merchant category (e.g., `"GROCERY"`). |
| `country` | `string` | Yes | Merchant country code (e.g., `"BD"`). |

### 2.5 `config` Block (on `SESSION_START`)
| Field | Type | Required | Notes |
|---|---|---|---|
| `night_start` | `timestamp` | Yes | Simulated night start (`YYYY-MM-DDTHH:MM:SS+06:00`). |
| `night_end` | `timestamp` | Yes | Simulated night end (`YYYY-MM-DDTHH:MM:SS+06:00`). |
| `hold_capacity_per_hour` | `integer` | Yes | Max final `HOLD`s analysts can take per Dhaka clock hour (`>= 0`). |
| `gap_timeout_ms` | `integer` | Yes | Missing-event wait timeout in ms (`1500` in every night). |
| `accounts` | `array[object]` | Yes | Every `A-` account of the night: `{account_id: string, customer_id: string, balance: integer}`. |
| `rules` | `object` | Yes | Initial ruleset (`{version, default, rules}`). |

---

## 3. All 15 Event Types (`Problem Statement §7.3–7.4`)

Every listed field is **required** (and non-`null`), **except** `memo` (which may be absent or `null`) and `counterparty.first_seen` (key required, value may be `null`).

### 3.1 Session & Rules Lifecycle Events (Non-Money)
1. **`SESSION_START`** (`seq == 1`):
   - Fields: `config`.
   - Semantics: Initializes session accounts, opening balances, timing/capacity settings, and compiles initial ruleset. Sent alone before any other event in the session.
   - Response: Canonical `ACK` (or `422 COMPILATION_FAILED` if ruleset compilation fails).
2. **`SESSION_END`** (`seq == N`):
   - Fields: *(none beyond envelope)*.
   - Semantics: Closes the night.
   - Response: Canonical `ACK`.
3. **`RULES_UPDATE`**:
   - Fields: `rules` (`{version, default, rules}`).
   - Semantics: Replaces the entire live ruleset for all subsequent events (`seq > current`). Does not retroactively alter prior decisions.
   - Response: Canonical `ACK` (or `422 COMPILATION_FAILED`; on `422`, previous ruleset remains active).

### 3.2 Behavioral / Non-Money Events
4. **`LOGIN`**:
   - Fields: `customer`, `device_id` (`string`), `geo` (`string`), `success` (`boolean`).
   - Semantics: Records login attempt (used by `f.failed_*`, `f.dev_fail_30m`, `f.devices_60m`, `f.dev_people_60m`, `f.mins_since_login`, `f.mins_since_fail`, `f.cust_amt_60m`).
   - Response: Canonical `ACK`.
5. **`DEVICE_CHANGE`**:
   - Fields: `customer`, `old_device_id` (`string`), `new_device_id` (`string`).
   - Semantics: Customer switched device (used by `f.mins_since_device_change`, `f.new_device`).
   - Response: Canonical `ACK`.
6. **`SIM_SWAP`**:
   - Fields: `customer`.
   - Semantics: Customer's SIM card replaced (used by `f.mins_since_sim_swap`).
   - Response: Canonical `ACK`.
7. **`PASSWORD_RESET`**:
   - Fields: `customer`, `device_id` (`string`), `method` (`string`, e.g., `"SMS_OTP"`, `"CALL_CENTER"`).
   - Semantics: Password reset event (used by `f.mins_since_reset`, `f.last_reset_method`).
   - Response: Canonical `ACK`.
8. **`BENEFICIARY_ADD`**:
   - Fields: `customer`, `beneficiary` (`{account_id, bank, name}`).
   - Semantics: Customer saved a payee as beneficiary (used by `counterparty.mins_since_beneficiary_add`).
   - Response: Canonical `ACK`.
9. **`ANALYST_VERDICT`**:
   - Fields: `ref_seq` (`integer`), `verdict` (`enum`: `"FRAUD"`, `"LEGIT"`).
   - Semantics: Resolves an open `HOLD` at `ref_seq` (`FRAUD` releases sender reservation; `LEGIT` captures debit and credits receiver if `INTERNAL` `TRANSFER`); if `ref_seq` was a `TRANSFER` and `verdict == "FRAUD"`, marks `counterparty.account_id` as `confirmed_fraud` regardless of prior decision. No money effect in any other case.
   - Response: Canonical `ACK`.

### 3.3 Money-In Events (Always `APPROVE`, Bypass Rules & Freeze)
10. **`SALARY_CREDIT`**:
    - Fields: `customer`, `account_id` (`string`), `amount` (`integer > 0`), `source` (`string`).
    - Semantics: Credits `account_id` immediately (even if frozen).
    - Response: `decision: "APPROVE"`, `reason_codes: ["NONE"]`, `matched_rules: []`, `actions: []`, `balance_after`, `explanation`. (`facts` omitted or `{}`.)
11. **`REMITTANCE_IN`**:
    - Fields: `customer`, `account_id` (`string`), `amount` (`integer > 0`), `source_country` (`string`).
    - Semantics: Credits `account_id` immediately (even if frozen).
    - Response: Same as `SALARY_CREDIT`.

### 3.4 Money-Out Events (Evaluated by Full Pipeline Steps 2–7)
12. **`TRANSFER`**:
    - Fields: `customer`, `account_id` (`string`), `amount` (`integer > 0`), `rail` (`enum`: `"NPSB"`, `"BEFTN"`, `"RTGS"`, `"INTERNAL"`), `device_id` (`string`), `geo` (`string`), `counterparty`, `memo` (`string | null`, optional).
    - Semantics: Outgoing transfer. If `rail == "INTERNAL"`, `counterparty.account_id` must be an `A-` account in `config.accounts` and receives funds on `APPROVE` (or on `ANALYST_VERDICT=LEGIT` after `HOLD`).
13. **`MFS_CASHOUT`**:
    - Fields: `customer`, `account_id` (`string`), `amount` (`integer > 0`), `agent_id` (`string`), `geo` (`string`), `memo` (`string | null`, optional).
    - Semantics: Outgoing cash-out via MFS agent.
14. **`CARD_TXN`**:
    - Fields: `customer`, `account_id` (`string`), `amount` (`integer > 0`), `card_id` (`string`), `merchant` (`{id, category, country}`), `entry_mode` (`enum`: `"ONLINE"`, `"POS"`).
    - Semantics: Outgoing card payment. (Has no `geo` -> `txn.geo_is_home` is missing.)
15. **`BILL_PAY`**:
    - Fields: `customer`, `account_id` (`string`), `amount` (`integer > 0`), `biller_category` (`string`).
    - Semantics: Outgoing bill payment. (Has no `geo` -> `txn.geo_is_home` is missing.)

---

## 4. Field Types & Validation Rules (`Problem Statement §7.2–7.6 & §8.4`)

Strict validation order to map cleanly to the single error per invalid test event:
1. **`400 MALFORMED_JSON`**: Body cannot be parsed as JSON, or root JSON value is not a `dict`/object.
2. **`400 MISSING_FIELD`**: Required envelope field or type-specific required field is absent or `null` (except `memo` on `TRANSFER`/`MFS_CASHOUT` which is optional/nullable, and `counterparty.first_seen` whose key must be present while its value may be `null`).
3. **`400 UNKNOWN_TYPE`**: `type` is not one of the 15 event types above.
4. **`400 INVALID_FIELD`**:
   - Wrong JSON type (e.g., `bool` where `int` expected, `float` for `amount`/`seq`, `int` where `string` expected).
   - `seq < 1`.
   - `amount <= 0` or non-integer on money events.
   - Malformed `ts` or `received_at` (must match `YYYY-MM-DDTHH:MM:SS+06:00` and be a valid calendar datetime), or `received_at < ts`, or malformed `counterparty.first_seen` (`YYYY-MM-DD`).
   - Invalid enum values for `rail`, `entry_mode`, `verdict`, `customer.segment`, `customer.age_band`.
   - Negative `account_age_days`, `last_active_days`, `avg_monthly_out`, `hold_capacity_per_hour`, `gap_timeout_ms`.
5. **`400 UNKNOWN_SESSION`**: For any event other than `SESSION_START`, `session_id` has not had a `SESSION_START` (even a failed-compilation `SESSION_START` creates the session!).
6. **`400 UNKNOWN_ACCOUNT`**: For money events, `account_id` is not in `config.accounts` (or does not belong to `customer.id` — check `OPEN_QUESTIONS.md`); for `TRANSFER` with `rail == "INTERNAL"`, `counterparty.account_id` is not in `config.accounts`.
7. **`409 PAYLOAD_MISMATCH`**: `seq` already stored for `session_id` with a different JSON payload.
8. **`409 STALE_SEQ`**: `seq` is below the session's current watermark (its slot was already skipped/given up after `gap_timeout_ms`).
