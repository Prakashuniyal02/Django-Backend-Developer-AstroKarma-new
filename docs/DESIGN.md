# Design: diagrams and key decisions

## State diagram (session lifecycle)

```mermaid
stateDiagram-v2
    [*] --> unassigned: user creates session
    unassigned --> assigned: user assigns provider
    assigned --> accepted_by_provider: provider accepts
    assigned --> unassigned: provider rejects
    accepted_by_provider --> in_progress: user starts (balance >= 5 x cost)
    in_progress --> completed: user ends / provider ends / SYSTEM (balance exhausted)
    unassigned --> cancelled: cancel
    assigned --> cancelled: cancel
    accepted_by_provider --> cancelled: cancel
    completed --> [*]
    cancelled --> [*]
```

Anything not on this diagram is rejected with **HTTP 400** (`invalid_state_transition`).
The table lives in [`state_machine.py`](../apps/consultations/state_machine.py) as plain data.

## ER diagram

```mermaid
erDiagram
    USER ||--|| WALLET : has
    USER ||--o{ RECHARGE : initiates
    WALLET ||--o{ WALLET_TRANSACTION : "ledger entries"
    USER ||--o{ SESSION : "books (user)"
    USER ||--o{ SESSION : "serves (provider)"
    SESSION ||--o{ SESSION_BILLING : "one row per billed minute"

    USER {
        bigint id PK
        string role "USER | PROVIDER"
        decimal per_minute_rate "providers only"
    }
    WALLET {
        bigint id PK
        bigint user_id FK "unique"
        decimal balance "CHECK >= 0"
    }
    WALLET_TRANSACTION {
        bigint id PK
        bigint wallet_id FK
        string type "credit | debit"
        decimal amount "CHECK > 0"
        decimal balance_after
        string reference "UNIQUE (idempotency key)"
    }
    RECHARGE {
        bigint id PK
        bigint user_id FK
        decimal amount
        string reference "UNIQUE"
        string status "pending | success | failed"
    }
    SESSION {
        bigint id PK
        bigint user_id FK
        bigint provider_id FK "nullable"
        string state
        decimal per_minute_cost "frozen snapshot"
        datetime started_at
        datetime ended_at
        string ended_by "user | provider | system"
        string end_reason "user_ended | provider_ended | insufficient_balance | cancelled"
        int billed_minutes
        decimal total_billed
        int talk_seconds
    }
    SESSION_BILLING {
        bigint id PK
        bigint session_id FK
        int minute_number "UNIQUE with session_id"
        decimal amount
    }
```

Database-level guarantees (not just application checks):

| Rule | Enforced by |
|---|---|
| Wallet never negative | `CHECK (balance >= 0)` on `wallet` |
| Same ledger event applied once | `UNIQUE (reference)` on `wallet_transaction` |
| Same minute billed once | `UNIQUE (session_id, minute_number)` on `session_billing` |
| One `in_progress` session per user | partial `UNIQUE (user_id) WHERE state = 'in_progress'` |
| Providers have a positive rate | `CHECK (role = 'USER' OR per_minute_rate > 0)` |

## Key implementation decisions

1. **Service layer, thin views.** Views only parse input and check the role; all rules live in
   `services.py` (`wallets`, `consultations`). That keeps the logic unit-testable and reusable from the
   management command without going through HTTP.

2. **Ledger, not just a balance.** Every money movement is an immutable `WalletTransaction` with
   `balance_after` and a unique `reference`. The balance is a cached total of the ledger, and the
   reference is the idempotency key (`recharge:<ref>`, `session:<id>:minute:<n>`).

3. **Idempotency at three levels.**
   *Recharge:* the callback locks the `Recharge` row (`SELECT … FOR UPDATE`); a repeated `success` is a
   no-op (`duplicate: true`), a contradictory one (`failed` after `success`) returns 409.
   *Billing:* `session.billed_minutes` is a high-water mark, so billing twice in the same minute
   charges 0. A concurrent double call is serialised by the row lock.
   *Database:* unique constraints (table above) make a double charge impossible even if the app had a bug.

4. **Locking order: session, then wallet.** Every mutating operation takes the session lock first,
   then the wallet lock, so concurrent requests queue instead of deadlocking. Locking the wallet during
   `start` also serialises two simultaneous "start" calls from the same user. Tests include real
   multi-threaded runs against PostgreSQL.

5. **Billing model.** Minute *N* is charged when the session has run *N* full minutes. After each charge
   we check whether the wallet can pay for the *next* minute; if not the system ends the session at that
   boundary (`ended_by=system`, `end_reason=insufficient_balance`). We never debit a minute that cannot
   be fully paid, so the wallet cannot go negative and the leftover stays untouched (₹40 with ₹50/min
   stays ₹40). If a user/provider ends mid-minute, the started minute is billed (per-started-minute,
   minimum one minute). This is a documented product choice and is easy to change in `end_session`.

6. **Catch-up billing.** `POST /sessions/{id}/bill/` (or the management command) bills *all* completed
   unbilled minutes, so a missed cron tick never loses revenue and a late call never double-charges.
   `talk_seconds` records the real paid talk time (e.g. 300 s even if the call was only noticed at 10 min).

7. **Price is frozen at assignment.** `per_minute_cost` is copied from the provider's rate when the
   session is assigned and never re-read, so a provider changing their rate cannot affect a booked or
   running session (there is a test for it).

8. **Minimum balance is checked at `start`**, under the wallet lock (5 x cost, configurable via
   `MIN_BALANCE_MINUTES`). Creating/assigning a session does not need money; starting it does.

9. **Roles & visibility.** `USER` books/starts; `PROVIDER` accepts/rejects; either participant can end.
   A non-participant gets 404 (existence is not leaked), a wrong role gets 403.

10. **Mock gateway callback is HMAC-signed** (`X-Webhook-Signature` over the raw body), because an
    unauthenticated "credit this wallet" endpoint would be a real hole even in a mock.

11. **Money is `Decimal`**, never float, with fixed 2 decimal places.

12. **One error envelope**: `{"error": {"code", "message", "details?"}}` for every failure.

## Known simplifications / what I would do next in production

* Billing is triggered by an endpoint / management command (`--loop` mode in `docker compose --profile biller`);
  production would use Celery beat or a scheduled job, plus a provider heartbeat.
* No rate limiting, no refresh-token rotation (DRF token auth is used as the assignment allows).
* A provider can have several `in_progress` sessions (only the *user* is limited by the spec).
