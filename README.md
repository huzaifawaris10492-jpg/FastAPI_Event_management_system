# Event & Workshop Management API

A multi-role backend (Admin, Organizer, Attendee) for publishing events, taking bookings, running waitlists,
simulating payments and reporting. Built with FastAPI, Pydantic v2, async SQLAlchemy 2.x and Alembic.

Requires **Python 3.11+**. PostgreSQL is the target database; SQLite is supported for local runs and tests.

## Project map

```text
app/
  main.py            create_app(): routers, CORS, error handlers, lifespan (expiry sweeper, shutdown drain)
  core/              config (Pydantic Settings), security (bcrypt, JWT), clock, money, errors, rate limit, logging
  database/          base + naming convention, UTCDateTime type, async engine/session, transaction()
  models/            SQLAlchemy models: users, events, bookings, waitlist, payments, coupons, reviews, notifications, audit
  schemas/           Pydantic request/response models (strict, extra fields forbidden)
  repositories/      plain async query functions (search, atomic seat updates, compare-and-set transitions)
  services/          business rules; services own commits (booking, waitlist, payment, coupon, event, review, report ...)
  dependencies/      current user, role guards, pagination, query-parameter checks, idempotency key
  api/v1/endpoints/  thin route handlers: auth, users, categories, events, bookings, payments, coupons,
                     notifications, organizer, admin
  tasks/             mock email outbox, after-commit notifications, pending-hold expiry sweeper
  scripts/           create_admin CLI
frontend/            box-office console (static HTML/CSS/JS) — served at /console
alembic/             async migration environment + initial schema
tests/               pytest suite grouped by feature
docs/requests.http   sample requests
```

Request flow: endpoint -> service (rules + transaction) -> repository (SQL) -> model.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # then edit it (see below)
alembic upgrade head          # create the schema
uvicorn app.main:app --reload
```

Docs: <http://localhost:8000/docs> (Swagger), `/redoc`, and `/openapi.json` (import into Postman or Insomnia).

The console (a small front end for exercising the API by hand) is served at <http://localhost:8000/console>
once the server is running.

### Docker

```bash
export JWT_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
docker compose up --build     # postgres:16 + api; the api runs `alembic upgrade head` on start
```

Compose reads `JWT_SECRET` from your shell or from `.env`, and refuses to start if it is missing. The `.env.example`
placeholder is rejected by the app. Compose runs the API in `production` mode.

### Create the first admin

Registration always creates an attendee, so the first admin is made from the command line:

```bash
ADMIN_PASSWORD='choose-a-strong-pass1' python -m app.scripts.create_admin --email admin@example.com --name "Admin"
```

If `ADMIN_PASSWORD` is unset you are prompted. Running it for an existing email promotes that user to admin.

Reserved domains such as `.test` or `.local` are rejected, so use an address like `admin@example.com`.

## Configuration

All settings come from environment variables or `.env`. Invalid values stop the app at start-up.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | none | `postgresql+asyncpg://...` or `sqlite+aiosqlite:///file.db` (async drivers only) |
| `JWT_SECRET` | none, required | At least 32 characters; the `.env.example` placeholder is rejected |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | 30 | Token lifetime |
| `CORS_ORIGINS` | `http://localhost:3000` | Explicit origins; `*` is rejected |
| `PENDING_HOLD_MINUTES` | 15 | How long an unpaid booking holds its seats |
| `CANCELLATION_CUTOFF_HOURS` | 24 | Confirmed bookings cannot be cancelled by the attendee inside this window |
| `MAX_SEATS_PER_BOOKING` | 10 | Seats per booking or waitlist request |
| `ENVIRONMENT`, `LOG_LEVEL` | development, INFO | |

`.env.example` contains no real secrets. Never commit `.env`.

Outside `production`, mock emails are logged with their full body, **including password-reset tokens**. Use
`ENVIRONMENT=production` anywhere other people can read the logs.

## Using the API

Base path `/api/v1`. Typical flow (see `docs/requests.http` for 16 ready-made requests):

1. `POST /auth/register`, then `POST /auth/login` -> `access_token`; send `Authorization: Bearer <token>`.
2. Organizer: `POST /events`, then `POST /events/{id}/publish`.
3. Attendee: `GET /events?q=&category_id=&sort=&order=&page=&page_size=` (filtering, sorting and paging run in SQL),
   `POST /events/{id}/bookings` with `{"quantity": 2, "coupon_code": null}`.
4. Pay: `POST /bookings/{reference}/payments` with `{"payment_token": "tok_success"}`.
5. Cancel: `POST /bookings/{reference}/cancel`. Event full? `POST /events/{id}/waitlist`.

Booking and payment requests accept an `Idempotency-Key` header: the first call returns 201, a replay returns 200
with the same result.

Errors always look like
`{"error": {"code": "...", "message": "...", "details": ...}, "timestamp": "...Z"}`. Conflicts return 409,
validation 422 (submitted values are never echoed back). Control characters other than tab and newline (e.g. a NUL byte) in body fields,
path parameters and query parameters are rejected with 422 rather than reaching the database.

## Business rules

- **Money** is stored as integer cents and exposed as two-decimal strings (`"50.00"`). Percentage discounts round
  down; a fixed discount never exceeds the subtotal. A booking stores a price snapshot, so later event edits do not
  change it.
- **Event status:** draft -> published -> completed, or cancelled. Cancelling an event cancels all its bookings and
  waitlist entries; paid bookings become refunded.
- **Capacity** is enforced by one atomic conditional UPDATE plus a database CHECK, so concurrent bookings cannot
  oversell. One active booking per attendee per event.
- **Pending hold:** a paid event creates a `pending` booking holding seats for `PENDING_HOLD_MINUTES`. Expiry runs
  lazily on booking/payment and in a background sweeper. Free or fully discounted bookings confirm immediately.
- **Payments are simulated.** Tokens: `tok_success`, `tok_declined`, `tok_insufficient_funds`. A failed payment
  cancels the booking, releases the seats and the coupon use. No card data is ever accepted or stored.
- **Cancellation:** attendees may cancel until `CANCELLATION_CUTOFF_HOURS` before the start (confirmed bookings);
  admins bypass the cutoff. Cancelling a paid booking marks it refunded.
- **Waitlist:** strict FIFO. If the head entry does not fit, nobody behind it is served. Promotion creates a booking
  with a hold. Booking directly supersedes the person's waitlist spot.
- **Coupons:** percent or fixed; type and value are immutable. Invalid -> 400, usage limit reached -> 409.
  Use is released for unpaid cancellations, expiry and failed payment, not for paid-then-cancelled bookings.
- **Revenue** = bookings with payment status paid; refunded bookings are excluded.
- **Reviews:** only for attendees who attended an event that has ended or been completed, one per attendee per event.
- **Auth:** bcrypt passwords; JWT with a revocation list for logout and a per-user token version bumped on password
  reset. Roles are read from the database on every request, so demotion is immediate.
- **Time:** everything is UTC. Request datetimes must carry a timezone; naive query-string datetimes are read as UTC.
- **Notifications** are written after the transaction commits; a failure there never breaks the request.
- **Validation:** unknown fields and unknown list query parameters are rejected; integer fields reject JSON
  booleans; ids are bounded to 2,147,483,647; control characters (except tab and newline) are rejected in body, path and query values.

## Tests and lint

```bash
pytest -q          # 318 tests, about 30-70 seconds, SQLite by default, frozen clock
ruff check . && ruff format --check .
```

To run the tests against PostgreSQL, set `TEST_DATABASE_URL` to an **empty test database**: its tables are dropped
before every test.

```bash
TEST_DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/events_test pytest -q
```

Tests are grouped by feature (auth, permissions, events, bookings, payments, coupons, waitlist, concurrency,
notifications, reviews, dashboards, errors/docs, migrations, security/config, hostile input). The migration test
checks there is no drift between models and the migration and that downgrade works. CI (`.github/workflows/ci.yml`)
runs lint and tests on Python 3.11, 3.12 and 3.13 against SQLite, and a separate job runs the same suite against a
PostgreSQL 16 service container. Another job builds and starts the Docker setup.

## Mocked and out of scope

- Payment gateway and email are mocks (in-memory outbox). No real provider, no webhooks.
- The rate limiter is in-memory and per process; use a shared store when running several workers.
- The expiry sweeper runs inside the API process; there is no separate worker or queue.
- No file uploads, no refresh tokens, no real password-reset delivery.

## Known limitations

- Under SQLite, writes are serialized, so concurrency tests prove correctness, not Postgres-level throughput.
- The database port is not published to the host by `docker-compose.yml`; the API reaches it over the internal
  compose network. If you need a GUI client to connect directly for debugging, bind it to localhost only
  (`127.0.0.1:5432:5432`) rather than publishing it openly.