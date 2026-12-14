# Wallet-Based Per-Minute Session Billing (Django + DRF + PostgreSQL)

Backend for a paid 1:1 consultation: prepaid wallet, mock recharge, a session state machine,
per-minute billing with duplicate protection, and automatic termination when the wallet cannot
pay for the next minute. Everything runs in **Docker** (PostgreSQL 16 + Django 5.2 + DRF).

> **AI-tool disclosure:** this project was built with the help of an AI coding assistant (Claude Code).
> I reviewed the design and code and can explain every part of it; see [docs/DESIGN.md](docs/DESIGN.md).

## Quick start (Docker only, no local Python needed)

```bash
git clone https://github.com/Prakashuniyal02/Django-Backend-Developer-AstroKarma-new.git
cd Django-Backend-Developer-AstroKarma-new
docker compose up -d --build web        # API on http://localhost:8010 (migrations run automatically)
```

Run the automated tests (inside Docker, against PostgreSQL):

```bash
docker compose run --rm web pytest -v
```

Scripted end-to-end walkthrough against the running API (~65 s, real clock):

```bash
python3 scripts/demo.py
```

Optional periodic billing worker (simple loop, bills every 10 s): `docker compose --profile biller up -d biller`.
`make up | test | demo | down` are shortcuts. Port is configurable with `WEB_PORT` (see `.env.example`).

Without Docker (optional, SQLite fallback): `pip install -r requirements.txt && python manage.py migrate && pytest`.
On SQLite 47 tests run and the 2 multi-threaded locking tests are skipped (SQLite has no row locks);
run the full 49 on PostgreSQL via Docker.

### Quick manual try with curl

```bash
BASE=http://localhost:8010
# register a user and a provider (₹50/min); each call returns a token
curl -s $BASE/api/auth/register/ -H 'Content-Type: application/json' -d '{"username":"alice","password":"S3cure-pass!"}'
curl -s $BASE/api/auth/register/ -H 'Content-Type: application/json' -d '{"username":"bob","password":"S3cure-pass!","role":"PROVIDER","per_minute_rate":"50"}'
# then: POST /api/wallet/recharge/ -> POST webhook (signed) -> POST /api/sessions/ -> accept -> start -> bill -> end
```

`python3 scripts/demo.py` runs that whole flow (including the HMAC-signed webhook) for you.

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `WEB_PORT` | `8010` | host port for the API |
| `WEBHOOK_SECRET` | `dev-webhook-secret` | HMAC key for the mock gateway callback (**change outside dev**) |
| `MIN_BALANCE_MINUTES` | `5` | minutes of balance required to start a session |
| `RECHARGE_MIN_AMOUNT` / `RECHARGE_MAX_AMOUNT` | `1` / `100000` | allowed recharge range (₹) |
| `DJANGO_SECRET_KEY`, `DJANGO_DEBUG` | dev values / `1` | standard Django settings |
| `POSTGRES_DB/USER/PASSWORD` | `wallet` | database credentials (Docker) |

## API

Auth: DRF token (`Authorization: Token <key>`). Roles: `USER` and `PROVIDER`.
Errors always look like `{"error": {"code": "...", "message": "..."}}`.

| Method & path | Who | Purpose |
|---|---|---|
| `POST /api/auth/register/` | public | `{username, password, role?, per_minute_rate?}` (provider needs a rate). Returns token |
| `POST /api/auth/token/` | public | login → token |
| `GET  /api/auth/providers/` | any | list providers + rates |
| `GET  /api/wallet/` | any | current balance |
| `GET  /api/wallet/transactions/` | any | ledger |
| `POST /api/wallet/recharge/` | any | `{amount}` → `pending` recharge with a `reference` |
| `POST /api/wallet/recharge/webhook/` | gateway (HMAC) | `{reference, status: success\|failed}`; idempotent |
| `POST /api/sessions/` | USER | create session, optional `{provider_id}` (→ `assigned`) |
| `POST /api/sessions/{id}/assign/` | USER (owner) | `{provider_id}` (`unassigned → assigned`) |
| `POST /api/sessions/{id}/accept/` · `/reject/` | PROVIDER (assigned) | `assigned → accepted_by_provider` / back to `unassigned` |
| `POST /api/sessions/{id}/start/` | USER (owner) | `accepted → in_progress`, needs balance ≥ 5 × cost |
| `POST /api/sessions/{id}/end/` | USER or PROVIDER | `in_progress → completed` (bills the final minute) |
| `POST /api/sessions/{id}/cancel/` | participant | allowed only before start |
| `POST /api/sessions/{id}/bill/` | participant | bill all completed, unbilled minutes (idempotent) |
| `GET  /api/sessions/` · `/{id}/` | participant | list / detail |

Webhook signature: `X-Webhook-Signature: hex(HMAC_SHA256(WEBHOOK_SECRET, raw_body))`
(see `scripts/demo.py` for a working example).

## Session state diagram

```mermaid
stateDiagram-v2
    [*] --> unassigned
    unassigned --> assigned: assign provider
    assigned --> accepted_by_provider: provider accepts
    assigned --> unassigned: provider rejects
    accepted_by_provider --> in_progress: user starts (balance >= 5 x cost)
    in_progress --> completed: user / provider / SYSTEM (balance exhausted)
    unassigned --> cancelled
    assigned --> cancelled
    accepted_by_provider --> cancelled
```

The ER diagram and the design note are in [docs/DESIGN.md](docs/DESIGN.md).

## Business rules at a glance

* Wallet never negative (service check **and** DB `CHECK`).
* Start needs `balance ≥ 5 × per_minute_cost`; cost is frozen when the session is assigned.
* One `in_progress` session per user (DB partial unique index).
* Minute *N* is billed after *N* full minutes; if the wallet cannot pay the next minute the system ends
  the session: `ended_by=system`, `end_reason=insufficient_balance`, wallet left untouched.
  Example: ₹40 wallet, ₹50/min → ends, wallet stays ₹40.
* Duplicate recharge callbacks credit once; duplicate billing calls charge once.
* Invalid transitions → **HTTP 400** with a message listing what is allowed.

## Tests

49 tests, all green (`docker compose run --rm web pytest -v`). They cover every required scenario:

| Required scenario | Test(s) |
|---|---|
| 1. Insufficient balance | `test_cannot_start_with_less_than_five_minutes_of_balance`, `…exactly_five_minutes…` |
| 2. Happy path (recharge → … → 2 min billed → end) | `test_happy_path_bills_two_minutes_and_debits_correctly` |
| 3. Balance runs out | `test_session_auto_ends_when_wallet_cannot_cover_next_minute`, `test_spec_example_balance_40_cost_50…` |
| 4. Invalid transition → 400 | `test_cannot_end_a_session_that_has_not_started` + more |
| 5. Duplicate recharge callback | `test_duplicate_success_callback_credits_only_once`, concurrent variant |
| 6. Duplicate billing | `test_billing_twice_for_the_same_minute_charges_once`, concurrent variant |

![pytest: 49 passed](docs/screenshots/01_pytest_49_passed.png)

Live run against the Dockerised API (`scripts/demo.py`):

![live API demo](docs/screenshots/02_live_api_demo.png)

Time is simulated with `freezegun`, so "2 minutes" takes no real time. Two tests use real threads against
PostgreSQL to prove the row-locking works.

## Project layout

```
config/                 settings, urls
apps/common/            error classes + JSON error envelope
apps/accounts/          User (role), registration
apps/wallets/           Wallet, WalletTransaction (ledger), Recharge, webhook, services
apps/consultations/     Session, SessionBilling, state_machine.py, services.py, bill command
docs/DESIGN.md          state diagram, ER diagram, design decisions
docs/screenshots/       test run + live demo output
scripts/demo.py         end-to-end walkthrough
Dockerfile, docker-compose.yml, Makefile
```

## Diagrams and design note

See **[docs/DESIGN.md](docs/DESIGN.md)** (Mermaid state diagram, ER diagram, key decisions).
