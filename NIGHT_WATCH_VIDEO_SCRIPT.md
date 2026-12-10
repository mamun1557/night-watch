# Night Watch — Hackathon Demonstration Video Script (4–5 Minutes)

- **Competition:** RUET CSE Fest 2K27 — BYTE CITY AI Hackathon (Mission 01)
- **Project:** NIGHT WATCH — Real-Time Banking Fraud Detection System
- **Team:** **VIONUX** (RAJ — Team Leader, MD ABDULLAH AL MAMUN, MORTOZA, TANJIN)
- **Target Duration:** ~4 minutes 30 seconds (20–30 seconds per slide)

---

## Slide 1 — Title & Team Introduction (~25s | 0:00–0:25)
> Hello everyone! We are Team **VIONUX** from the RUET CSE Fest 2K27 Byte City AI Hackathon. I am **Raj**, the Team Leader, and my teammates are **Md Abdullah Al Mamun**, **Mortoza**, and **Tanjin**. Today we are presenting **Night Watch**, our real-time banking fraud detection backend built for Mission 01. Let's start by looking at the problem our system solves.

## Slide 2 — Problem Statement (~28s | 0:25–0:53)
> At peak banking hours, fraudsters attack using account takeovers, mule accounts, and stolen cards. A slow or offline check is not enough, because once money leaves an account, the bank loses funds and the attacker strikes again. At the same time, blocking honest customers carries a 1.5 times penalty, network deliveries arrive out of order or twice, and the risk desk rewrites rules live in plain English. So the bank needs exact decisions within 8 seconds.

## Slide 3 — Our Solution (~26s | 0:53–1:19)
> Our solution is **Night Watch**, a deterministic fraud rule engine built specifically for Mission 01. Instead of relying on external LLMs or guesswork at runtime, Night Watch parses the risk desk's English rules into an exact syntax tree. Every incoming event goes through four stages: restoring sequence order, loading session state, evaluating historical features and rules, and updating balances synchronously in one `POST /decide` response.

## Slide 4 — System Architecture (~28s | 1:19–1:47)
> Here is our live system architecture. Requests arrive over HTTPS on Railway running FastAPI with Uvicorn. First, our schema layer validates every field strictly. Next, our `SessionCoordinator` resequences out-of-order events without holding any database connection open during waits. Once an event's turn arrives, the deterministic rule engine computes historical features from PostgreSQL, evaluates the rules, and our financial ledger commits balance updates atomically on Supabase.

## Slide 5 — How the Rule Engine Works (~28s | 1:47–2:15)
> Let's look inside the deterministic rule engine. When a session starts or rules update, our recursive-descent compiler links English phrases to the official keyword table: 36 `event.*` fields, 8 built-in facts, and 49 historical `f.*` features. It enforces strict JSON types so booleans never equal integers, applies Unicode NFC normalization for Bangla and English memos, and evaluates enabled rules in priority order. Crucially, we do not invent undocumented multi-rule conflict policies—any unresolved `stop: false` overlap raises an explicit internal error.

## Slide 6 — Three Possible Decisions (~27s | 2:15–2:42)
> Every money-out transaction ends with one of three decisions. **APPROVE** allows the payment and immediately deducts the sender's available balance, or credits the receiver on an internal transfer. **HOLD** reserves the amount in the ledger and counts against that Dhaka hour's analyst capacity until an analyst verdict releases it as fraud or captures it as legitimate. **DECLINE** rejects the transaction without changing the balance, and if a rule requests a freeze, the account stays frozen for the rest of the night.

## Slide 7 — Database & Financial Ledger (~27s | 2:42–3:09)
> Our database uses seven SQLAlchemy models managed by Alembic on Supabase PostgreSQL. Sessions, accounts, rulesets, events, holds, hold hour usage, and confirmed fraud payees are all scoped by `session_id` with composite primary keys. Monetary amounts use exact 38-digit `NUMERIC` precision so large Taka values never overflow, and every hold, freeze, and verdict updates balances inside an atomic transaction.

## Slide 8 — Reliability & Important Features (~27s | 3:09–3:36)
> Night Watch is built for messy real-world traffic. Duplicates replay the exact original response even if rules changed later, and payload mismatches return 409. Out-of-order waves wait up to 1500 milliseconds without keeping database connections open. All 27 tests in our automated pytest suite—covering validation, rule compilation, Night 0 replay, out-of-order waves, and 30-request concurrency—passed against Supabase.

## Slide 9 — Live API Demonstration (~26s | 3:36–4:02)
> Our backend is deployed natively on Railway without Docker, exposing the public endpoints shown here. `GET /health` checks service readiness, `/docs` provides the interactive Swagger UI—which you can also open via the QR code—and `/openapi.json` serves the schema. The core `POST /decide` endpoint receives event JSON and returns the synchronous decision, reason codes, matched rules, actions, balance after, and evaluated facts.

## Slide 10 — Conclusion & Team VIONUX (~25s | 4:02–4:27)
> To summarize, Night Watch delivers deterministic fraud rule enforcement, atomic financial ledger protection, and reliable out-of-order and concurrent event processing on FastAPI, Supabase PostgreSQL, and Railway. On behalf of **Team VIONUX**—**Raj**, **Md Abdullah Al Mamun**, **Mortoza**, and **Tanjin**—thank you for watching our Mission 01 demonstration!
