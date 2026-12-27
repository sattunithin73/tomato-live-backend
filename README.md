# Tomato Live

A modular Python backend for order dispatch and live delivery tracking, with an optional interactive demonstration dashboard. Identity, evaluation actors, order creation, state changes, signed payments, Redis rider location ingestion/search, durable rider assignment, customer SSE tracking and function-calling support are implemented. See the test reports for measured load-test limitations; public deployment verification remains pending.

## Architecture and stack

Python 3.12 · Django 5.2 · Django REST Framework · PostgreSQL · Redis · SimpleJWT · ASGI/Uvicorn · drf-spectacular · OpenAI · pytest · Docker

- `apps/accounts`: UUID identities, JWT, roles, customer and restaurant profiles, and account/ownership permissions.
- `apps/orders`, `apps/payments`: order state and payment processing.
- `apps/riders`, `apps/dispatch`: location ingestion and queue-driven dispatch.
- `apps/tracking`: authenticated async SSE, snapshots and ETA updates.
- `apps/support`: authorized order tools, OpenAI function calling, deterministic answers/fallback and operations delay classification.
- `apps/evaluation`: feature-gated evaluation actor creation.
- `apps/demo`: optional responsive dashboard, authorized demo payment and status history.
- `apps/common`: shared liveness and JSON error format.

PostgreSQL is the durable source of truth, including the dispatch queue. Redis GEO indexes rider positions and Redis Pub/Sub distributes live updates. The dispatch worker runs as a separate process, never inside order HTTP handlers.

```mermaid
flowchart LR
    C[Customer / dashboard] -->|JWT REST and SSE| API[Django ASGI / Uvicorn]
    K[Restaurant] -->|Status updates| API
    R[Rider] -->|5s pings and offer acceptance| API
    P[Mock payment provider] -->|HMAC webhook| API
    API -->|Transactions and durable jobs| DB[(PostgreSQL)]
    API -->|GEOADD and Pub/Sub| KV[(Redis / Key Value)]
    W[Separate dispatch worker] -->|SKIP LOCKED claim / offer| DB
    W -->|GEOSEARCH / heartbeat| KV
    KV -->|Notifications| API
    API -->|Authorized read-only tools| AI[Configured AI provider]
    API -->|SSE snapshots and ETA| C
```

```mermaid
erDiagram
    USER ||--o| CUSTOMER : has
    USER ||--o| RESTAURANT : has
    USER ||--o| RIDER : has
    CUSTOMER ||--o{ ORDER : places
    RESTAURANT ||--o{ ORDER : prepares
    RIDER o|--o{ ORDER : assigned
    ORDER ||--o{ ORDER_STATUS_HISTORY : records
    USER o|--o{ ORDER_STATUS_HISTORY : changes
    ORDER ||--o{ DISPATCH_OFFER : receives
    RIDER ||--o{ DISPATCH_OFFER : receives
    ORDER ||--o| DISPATCH_JOB : queues
    ORDER ||--o{ PAYMENT_EVENT : records
    CUSTOMER ||--o{ IDEMPOTENCY_RECORD : scopes
    ORDER ||--o| IDEMPOTENCY_RECORD : created_by
```

UUID primary keys identify entities. Partial unique constraints limit pending and accepted offers per order, a unique provider event ID prevents double payment, and the per-customer idempotency key prevents duplicate order creation. A rider's active-order count has a database check constraint and unexpired reservations are checked under the rider lock.

## Verification status

| Requirement | Implementation | Tests |
|---|---|---|
| M1 Auth, roles and validation | `apps/accounts`, `apps/common/errors.py`, `apps/evaluation` | `tests/test_identity.py` |
| M2 State and idempotency | `apps/orders` | `tests/test_orders.py` |
| M3 Redis location and freshness | `apps/riders` | `tests/test_rider_locations.py` |
| M4 Durable concurrent dispatch | `apps/dispatch` | `tests/test_dispatch.py` |
| M5 ASGI SSE / ETA | `apps/tracking` | `tests/test_tracking.py`, `tests/test_demo.py` |
| M6 Signed mock payments | `apps/payments` | `tests/test_payments.py` |
| M7 Grounded AI and delays | `apps/support` | `tests/test_support.py`, `tests/test_support_live.py` |
| G1 Race tests | PostgreSQL transactional tests | `tests/test_dispatch.py`, `tests/test_orders.py`, `tests/test_payments.py` |
| G2 Simulator | `scripts/simulator.py`, `scripts/simulator_audit.py` | `tests/test_simulator.py` |

Prior measured regression: 183 passed, 2 credential-gated skips; dashboard verification: 3 passed with a complete browser workflow. The earlier 200-order and 300-order load tests did **not** meet delivery/latency targets: 7/200 and 78/300 delivered respectively, with zero duplicate assignments and capacity violations in the recorded database audit. See [test report](docs/TEST_REPORT.md), [bonus report](docs/BONUS_REPORT.md), [dashboard report](docs/DEMO_REPORT.md) and [deployment guide](docs/DEPLOYMENT.md). No public URL or unmeasured performance claim is presented in this README.

## Run locally with Docker

Prerequisites: Docker Engine/Desktop with Compose v2. From this project's root (PowerShell):

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose logs -f web
```

The web container applies migrations, collects static files and starts Uvicorn. The `dispatch-worker` starts once the web health check passes, and automatically restarts on failure. PostgreSQL and Redis run as Compose services; ports are bound to localhost for development. Visit:

- Health: http://localhost:8000/health (process liveness only)
- Dashboard: http://localhost:8000/ (optional demo)
- Swagger: http://localhost:8000/docs
- OpenAPI: http://localhost:8000/schema

```powershell
docker compose exec web python manage.py check
docker compose exec web python manage.py makemigrations --check --dry-run
docker compose exec web python manage.py spectacular --validate --file /tmp/schema.yaml
docker compose exec web python -m pytest
docker compose down
```

## Interactive dashboard

On a dedicated evaluation or local demo environment, set `ENABLE_EVAL_ACTORS=true` and configure `PAYMENT_WEBHOOK_SECRET` in `.env` (never in JavaScript). Rebuild with `docker compose up -d --build`. Open `/` while both the web and dispatch-worker services are running.

1. Select **Create demo actors**. The existing evaluation endpoint creates a customer, restaurant and rider. The rider starts submitting real Redis location pings every five seconds.
2. Place an order and select **Simulate payment**. The server signs a deterministic mock provider event for the actual order amount, verifies it and invokes the same payment processor as the public webhook. No money is charged.
3. In the restaurant panel select **Accept order**, then **Mark food ready**. Wait for the worker to offer the order; accept it promptly within the 30-second offer lifetime.
4. Watch the live SSE tracking map, backend ETA and database-backed timeline. Select **Picked up** and **Delivered** to complete the flow.
5. Ask the support panel about the order; the response labels its actual provider mode (including deterministic fallback when applicable).

The dashboard uses short-lived eval JWTs in tab memory only, with bearer authorization for all private API requests and fetch-based SSE. Reloading loses this demo session. Its two additive routes, `POST /api/demo/orders/{id}/pay` and `GET /api/demo/orders/{id}/timeline`, are disabled unless `ENABLE_EVAL_ACTORS=true` and restricted to the owning evaluation customer and an evaluation restaurant. The payment action is idempotent and takes no client-supplied amount or event ID. All existing challenge routes remain unchanged. Disable evaluation mode outside demo/evaluation environments.

Leaflet 1.9.4 is loaded with pinned integrity checks and OpenStreetMap attribution. Tile access requires internet; the dashboard still displays actual coordinates and backend ETA if maps are unavailable. Use **Hide map tiles** if the tile provider is unavailable; live markers continue to work. The public dashboard sends only its origin as the cross-origin referrer, in accordance with the [OSM tile usage policy](https://operations.osmfoundation.org/policies/tiles/). Motion is a simple simulated interpolation, not road navigation. In a shared evaluation environment another nearby rider can receive the offer; the dashboard will not accept offers for unrelated orders. Use a dedicated demo environment for the single-rider walkthrough.

Run the dashboard-specific verification with `docker compose exec web python -m pytest tests/test_demo.py -v`.

## Run Django without a web container

Install Python 3.12, start PostgreSQL and Redis (or `docker compose up -d db redis` after copying `.env`), then run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m uvicorn config.asgi:application --reload --port 8000
```

For native local services, ensure database name, user and password match `.env`. The app reads environment variables and an optional root `.env` file; explicit process environment variables take precedence.

## Production configuration

Set `DJANGO_SETTINGS_MODULE=config.settings.production`, independent strong `DJANGO_SECRET_KEY` and `JWT_SIGNING_KEY`, explicit `ALLOWED_HOSTS`, `DATABASE_URL` (or separate `POSTGRES_*` values) and `REDIS_URL` in the deployment environment. Configure TLS at the hosting layer and enable `DJANGO_TRUST_PROXY` only if the trusted proxy strips client-supplied forwarded headers. The production settings force debug off and require non-development database credentials. `render.yaml` provisions an explicitly free evaluation web service, PostgreSQL and Key Value, using `python -m scripts.render_start` to serialize migrations, collect static assets and supervise Uvicorn plus an independent worker process. `/health` is liveness; `/ready` checks PostgreSQL, Redis and a recent worker heartbeat. See [deployment instructions](docs/DEPLOYMENT.md) for costs, configuration and public smoke testing. The Compose file is for local development, not public exposure.

Set `ENABLE_EVAL_ACTORS=true` only for the challenge evaluation deployment; this intentionally enables unauthenticated test-actor creation. Configure `PAYMENT_WEBHOOK_SECRET` in the deployment environment using the exact evaluation secret in `docs/PROBLEM_STATEMENT.md`; never commit deployment credentials or use the challenge secret for a real payment integration. Set `OPENAI_API_KEY` through deployment secrets when AI support is configured. Do not publish `.env`.

## Authentication and evaluation API

- `POST /api/auth/token`: username and password → access and refresh JWTs.
- `POST /api/auth/token/refresh`: `{"refresh": "..."}` → access JWT.
- `GET /api/auth/me`: authenticated account and its actor UUID (if applicable).
- `GET /api/accounts/<user UUID>`: account owner or admin only.
- `POST /api/eval/actors`: exact evaluator request and response from the brief. Requires `ENABLE_EVAL_ACTORS=true` but no authentication; disabled otherwise (404). Returns HTTP 201 and unique profile UUIDs with usable access tokens, no passwords. For safety, at most 1000 actors total per call and capacity 1–100. Restaurants are generated near the supplied coordinates. Rider positions are populated through the location ingestion API.

Example actor request:

```json
{"riders":1,"restaurants":1,"customers":1,"near":{"lat":17.385,"lng":78.4867},"rider_capacity":2}
```

Example response (placeholders, not tokens):

```json
{"riders":[{"id":"<rider UUID>","token":"<rider JWT>","capacity":2}],"restaurants":[{"id":"<restaurant UUID>","token":"<restaurant JWT>"}],"customers":[{"id":"<customer UUID>","token":"<customer JWT>"}]}
```

`POST /api/auth/token` accepts `{"username":"<username>","password":"<password>"}` and returns `{"access":"<access JWT>","refresh":"<refresh JWT>"}`. Use customer, restaurant and rider tokens only for their own orders/profiles. Admin access is provisioned with Django's interactive `createsuperuser` command, not public registration.

## Order management API

All routes require a JWT access token. Create an order as a customer using `POST /api/orders` with `Idempotency-Key` (1–255 non-control characters):

```json
{
  "restaurant_id": "<restaurant UUID returned by actor creation>",
  "items": [{"name": "Biryani", "quantity": 2}],
  "total": "240.00",
  "delivery": {"lat": 17.392, "lng": 78.493}
}
```

`restaurant_id`, positive two-decimal `total`, and delivery coordinates are required. Item metadata is optional (defaults to `[]`) because the challenge has no menu catalog; when supplied, items must be non-empty objects or names. The server derives the customer from the JWT and snapshots the restaurant's pickup coordinates. The mock challenge uses the supplied total without menu price verification. Safe aliases: `restaurant`, `total_amount`/`amount`, `delivery_location`/`dropoff`/`dropoff_location`, flat `delivery_lat`/`delivery_lng`, `dropoff_lat`/`dropoff_lng`, or `customer_lat`/`customer_lng`; nested `latitude` and `longitude`/`lon` are accepted. Conflicting aliases are rejected. Other fields, including caller-selected customer or pickup values, are ignored.

The HTTP 201 response contains `id`, `status`, `total` (decimal string), `customer_id`, `restaurant_id`, `assigned_rider_id` (nullable), `items`, `pickup`, `delivery`, `payment_status` (`UNPAID` or `PAID`), `paid_at`, `created_at` and `updated_at`. An identical replay returns the original 201 response, even if the order later changes state; the current state is available through `GET /api/orders/<order UUID>` (participants or admins only). Reusing the key with a different normalized request returns HTTP 409. Keys are scoped by customer, with a database unique constraint and customer row lock inside the creation transaction; the order, initial history and stored response are committed together.

Creation / detail / status response example (illustrative values):

```json
{"id":"<order UUID>","status":"PLACED","total":"240.00","customer_id":"<customer UUID>","restaurant_id":"<restaurant UUID>","assigned_rider_id":null,"items":[{"name":"Biryani","quantity":2}],"pickup":{"lat":17.385,"lng":78.4867},"delivery":{"lat":17.392,"lng":78.493},"payment_status":"UNPAID","paid_at":null,"created_at":"2026-12-27T10:00:00Z","updated_at":"2026-12-27T10:00:00Z"}
```

Use `POST /api/orders/<order UUID>/status` with `{"status":"READY","reason":"Prepared"}`. `reason` is optional; `new_status` is a supported alias. Status names are case-insensitive on input. Permission and transition rules:

| From | To | Allowed actor |
| --- | --- | --- |
| PLACED | ACCEPTED | Owning restaurant, only after successful payment |
| ACCEPTED | READY | Owning restaurant |
| READY | PICKED_UP | Assigned rider only |
| PICKED_UP | DELIVERED | Assigned rider only |
| PLACED | CANCELLED | Owning customer, owning restaurant, admin |
| ACCEPTED or READY | CANCELLED | Owning restaurant or admin |

`DELIVERED` and `CANCELLED` are terminal. Admins cannot bypass normal fulfillment or cancel after pickup. Repeated or illegal state changes are rejected (409); unauthorized actors receive 403. Every successful transition is audited. READY atomically creates or schedules one durable dispatch job, with no rider matching in the request. Cancellation closes outstanding offers/jobs and releases an assigned rider's capacity; delivery also releases rider capacity. The separate dispatch worker processes eligible jobs. Payment status is updated through the authenticated provider webhook below, not through the customer or restaurant API.

## Mock payment provider and webhook

`POST /api/payments/webhook` uses the provider signature instead of JWT. The request must be JSON and contain the following fields:

```json
{
  "id": "evt_unique_id",
  "type": "payment.succeeded",
  "data": {"order_id": "<order UUID>", "amount": 450}
}
```

Header: `X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>`.

The signed bytes are `ASCII(timestamp) + b"." + raw_request_body`. The receiver reads the raw body before parsing JSON and uses the configured `PAYMENT_WEBHOOK_SECRET` and `hmac.compare_digest`. The clock tolerance is inclusive ±300 seconds; malformed, missing, forged, stale or excessively future signatures return 401, even on retries. An absent configured secret returns 503. Only `payment.succeeded` is supported, and the amount must equal the order's exact decimal total.

Replay rules and responses:

- First valid success for an unpaid PLACED order: HTTP 200, `{"id":"evt_unique_id","order_id":"<order UUID>","status":"processed","payment_status":"PAID"}`. The event and paid timestamp commit in one transaction. The order remains PLACED; only the restaurant can subsequently accept it.
- Same event ID, order, type and amount, with a fresh valid signature: HTTP 200 with `status: "duplicate"`, including after a later order-state change. No second payment, timestamp change or new event is written. An expired replay is still rejected with 401.
- Same event ID with different payment data, a distinct successful event for an already-paid order, or a new payment for a cancelled/non-PLACED order: HTTP 409. The mock provider has no refund implementation.
- Invalid payload or mismatched amount: 400; unknown order: 404. Unpaid restaurant acceptance remains 409.

The service locks the order row (the same lock used for order transitions) and uses the globally unique `PaymentEvent.provider_event_id`. A nested savepoint handles simultaneous event-ID collisions across different orders without double-applying a payment. The mock provider does not charge real money.

Create an order against a running local backend, then send a correctly signed event using the included script:

```powershell
.\.venv\Scripts\python.exe -m scripts.mock_payment --order-id <order-uuid> --amount 450 --event-id evt_demo_1
```

The script reads the secret from the environment or ignored `.env`, serializes the exact decimal amount as a JSON number, signs the bytes it sends and prints only the HTTP result. Repeat the same command to exercise duplicate acknowledgement; use `--base-url` for an authorized evaluation server. No real credentials are required beyond the configured mock signing secret.

Use `Authorization: Bearer <access token>` for protected endpoints. Access tokens last 30 minutes, refresh tokens one day. The database is the authority for active-user and role checks; evaluation actors have unusable passwords. No public privileged registration endpoint exists. To bootstrap an admin, run the interactive command after migrations and supply a strong password at the prompt (never put passwords in source files or shell history):

```powershell
.\.venv\Scripts\python.exe manage.py createsuperuser
```

Or use `docker compose exec web python manage.py createsuperuser`. The custom manager assigns role `ADMIN` to superusers. API errors use `{"error":{"code":"...","message":"...","details":{}}}`; validation errors contain field-level details. API routes have no required trailing slash.

### Database relationships

- `User` has a UUID and a database-validated role. `Customer`, `Restaurant` and `Rider` each link one-to-one to a user with their own UUID, returned as `id` by the evaluation API. User UUIDs and profile UUIDs are distinct; JWT authenticates the user and ownership checks compare the profile's `user_id`.
- `Order` references one customer, one restaurant and at most one assigned rider. History references the order and optionally the actor who changed its state. Payment and pickup database checks supplement the state-transition service.
- `DispatchOffer` references a rider and order; partial unique constraints allow at most one pending and one accepted offer per order. `DispatchJob` has one row per order, indexed by state and eligibility/lease time for durable retries.
- `PaymentEvent` has a unique provider event ID. `IdempotencyRecord` has a unique customer/key pair and a one-to-one order link. All monetary fields use decimals, not floating point.
- `HasRole` narrows actions to explicit roles, `IsActorOwnerOrAdmin` restricts actor/account objects, and `IsOrderParticipantOrAdmin` restricts order reads. The order service enforces state-specific mutation permissions and transaction locks. The dispatch worker must preserve these locking rules; constraints alone cannot prevent every concurrency race.

The Stage 1 initial user migration was regenerated to use UUID primary keys before any successful PostgreSQL migration was recorded. Use a fresh development database for these initial migrations. If an earlier migration was applied elsewhere, do not overwrite that database or fake migrations; create a migration plan first.

## Project status and contracts

- [Original problem statement](docs/PROBLEM_STATEMENT.md)
- [Implementation plan and test mapping](docs/IMPLEMENTATION_PLAN.md)
- [Development rules](AGENTS.md)

Authentication, actor creation, account endpoints, order management, signed mock payments, Redis rider locations, asynchronous dispatch, customer SSE tracking and AI support are implemented. Live provider verification, simulator and deployment remain pending. See the implementation plan for actual test results.

## Rider locations and nearby search

`POST /api/riders/<rider UUID>/location` requires the JWT of that exact rider (not an admin, customer, restaurant or another rider). Send a ping every five seconds:

```json
{"lat": 17.3850, "lng": 78.4867}
```

HTTP 200 returns `type: "rider.location"`, `rider_id`, exact `lat`/`lng`, `last_seen_ms` (Unix milliseconds from Redis server time), and `online: true`. Client-supplied timestamps are ignored. Longitude is in [-180, 180]; Redis GEO latitude must be in [-85.05112878, 85.05112878], and all coordinates must be finite. Invalid coordinates get 400, unauthorized requests 401/403, and Redis failures return 503 with error code `location_unavailable`.

### Redis data and application service

`apps.riders.location_service.get_location_service()` reuses a Redis connection pool. It exposes:

| Method | Purpose |
| --- | --- |
| `update_location(rider_id, lat, lng)` | Atomic GEOADD, last-seen update, exact snapshot and Pub/Sub event |
| `get_location(rider_id, include_stale=False)` | Consistent snapshot, or `None` if missing or offline by default |
| `nearby_riders(lat, lng, radius_km=None, limit=100)` | GEOSEARCH ascending distance, filtered for freshness; result includes `distance_km` |
| `cleanup_stale(batch_size=512)` | Atomic bounded stale cleanup |
| `rider_channel(rider_id)` | Internal channel for the tracking gateway to subscribe to an assigned rider |

The namespace defaults to `tomato:locations`, configurable by `REDIS_LOCATION_PREFIX`. Its `:geo` sorted set holds the geospatial index, `:last_seen` sorted set stores Redis timestamps, and `:snapshots` hash holds exact coordinate/event data. A Lua script stores all three and publishes on `tomato:locations:rider:<rider UUID>` as one non-interleaved operation. The gateway authorizes the customer/order and subscribes only to the assigned rider's channel; there is no public Redis subscription route. Pub/Sub is ephemeral, so SSE subscribers read a current snapshot on connect/reconnect.

Riders are online only when their last ping is **strictly less than 60 seconds old**. Search first prunes a bounded batch of 512 stale riders, uses `GEOSEARCH ... ASC COUNT 256 WITHDIST`, then checks last-seen freshness inside the same Lua script. The default `DISPATCH_RADIUS_KM=5` is configurable (positive and at most 100 km). The returned candidates are online, distance-sorted, and bounded; they are not a capacity or assignment decision. The dispatch worker rechecks freshness and PostgreSQL capacity inside its assignment workflow. In a dense backlog with more stale entries than the cleanup and candidate limits, a search may return fewer candidates until a later cleanup/retry clears the backlog; it never returns an offline candidate as online at search time.

Each ping opportunistically prunes up to 16 stale entries; searches prune up to 512. Cleanup selects/removes stale entries from all three structures in one script, so a concurrent new ping is preserved. An operator may also run one bounded cleanup batch:

```powershell
.\.venv\Scripts\python.exe manage.py cleanup_rider_locations --batch-size 512
```

At 1,000 moving riders with five-second pings, the estimated ingestion rate is 200 pings/second. Each ping uses one Redis script round trip, indexed sorted-set operations, a hash update and one event publication; authentication/ownership still read PostgreSQL, but the ping makes no PostgreSQL writes. GEOSEARCH uses the spatial index rather than scanning the entire rider population. This is the architectural scaling estimate, not a measured throughput guarantee. Redis loss is treated as unavailable (503/retry), not as valid empty availability or a database write fallback.

## Asynchronous dispatch

Run the separate worker alongside Uvicorn (only necessary if not already using the Compose worker):

```powershell
.\.venv\Scripts\python.exe manage.py dispatch_worker
```

`--once` processes at most one due job, and `--poll-interval 0.25` controls idle polling in seconds. With Docker, inspect `docker compose logs -f dispatch-worker`; scale the same worker service with `docker compose up -d --scale dispatch-worker=2`. No external queue broker is required.

Authenticated riders poll `GET /api/riders/<rider UUID>/offers`. Exact response:

```json
{"offers": [{"offer_id": "<offer UUID>", "order_id": "<order UUID>"}]}
```

`POST /api/riders/<rider UUID>/offers/<offer UUID>/accept` needs no request body. Success is HTTP 200 with `offer_id`, `order_id`, `rider_id` and `status: "ACCEPTED"`; duplicate acceptance returns the same response without incrementing capacity again. The order remains READY and has its assigned rider set. Only that rider can pick it up and deliver it. Unknown offers return 404, other users' rider paths are forbidden, expired or unavailable offers return 409, and unavailable Redis returns 503.

### Queue and concurrency

- READY and its one-to-one durable job commit in one order transaction. The worker selects due jobs with PostgreSQL `SELECT FOR UPDATE SKIP LOCKED`, sets a fresh UUID claim token and a 15-second lease, and commits the claim before processing. Expired RUNNING leases are reclaimable. Every worker mutation validates the current token and lease under the queue row lock; obsolete workers cannot overwrite a newer schedule.
- Redis GEO returns up to 256 online candidates inside `DISPATCH_RADIUS_KM`. A bulk capacity filter uses active assignments plus unexpired pending reservations. The worker tries candidates in order of fewest prior offers, then nearest distance; it locks only one candidate per transaction and rechecks capacity, latest position and order availability. A locked rider can be skipped temporarily during contention; no candidate means the durable job retries in two seconds, without dropping the order.
- A candidate receives one pending offer per order (partial unique constraint), expiring exactly 30 seconds after creation. The job next becomes due at the offer deadline. Expiration or a late accept releases that reservation and enables another attempt. Returning 409 occurs outside the accepting transaction so a late rejection does not roll back expiry or retry scheduling.
- Business mutations always lock order, rider, offer and job in that order when those rows are needed. The rider row serializes changes across different orders. The capacity invariant is `active_order_count + unexpired_pending_count <= capacity`; accepting an offer converts its reservation to active capacity atomically. Cancellation and delivery decrement the assigned rider count under the same lock. An order has one assigned-rider FK and at most one accepted offer enforced by a database constraint.
- Assignment and status notifications publish after commit to `<REDIS_LOCATION_PREFIX>:order:<order UUID>` (event keys `type`, `order_id`, `status`, `rider_id`). Redis Pub/Sub is best-effort; the SSE endpoint reads PostgreSQL on reconnection. Workers emit structured event names with IDs, assignment latency in milliseconds, retry reasons and failures. No full evaluation-scale throughput claim yet: search is intentionally bounded to the nearest 256 candidates per attempt.


## Live order tracking (SSE)

`GET /api/orders/<order UUID>/track` works through Django ASGI/Uvicorn. Send the access JWT in the `Authorization: Bearer <token>` header; never place it in the URL. Only a customer who owns the order or an active admin can connect. Restaurant/rider accounts and other customers receive 403; missing/invalid access JWTs receive 401; unknown orders receive 404. The JWT expiry and current role/ownership are rechecked during the stream. If access is revoked or expires after the response begins, the stream closes and a new authorized request is required.

```powershell
# Use an access token already stored privately in your environment.
curl.exe -N -H "Authorization: Bearer $env:TOMATO_ACCESS_TOKEN" -H "Accept: text/event-stream" "http://localhost:8000/api/orders/$env:TOMATO_ORDER_ID/track"
```

Example SSE frame (illustrative values):

```text
event: snapshot
data: {"order_id":"<order UUID>","status":"READY","payment_status":"PAID","rider_id":"<rider UUID>","latitude":17.385,"longitude":78.4867,"lat":17.385,"lng":78.4867,"eta":420,"eta_seconds":420,"last_location_at":"2026-12-27T05:00:00+00:00","order_updated_at":"2026-12-27T04:59:50+00:00","last_updated":"2026-12-27T05:00:01+00:00"}

```

- `snapshot`: sent immediately on every new connection, including reconnects.
- `assignment`, `payment`, `status`, `location`, `update`: full current snapshot when authoritative data changes, regardless of whether the change was discovered by notification or reconciliation. Multiple near-simultaneous changes may be coalesced into one current snapshot.
- `heartbeat`: approximately every 15 seconds; contains `order_id` and `last_updated` only. Keep reading the stream rather than polling the endpoint. `last_updated` is the snapshot generation time, `last_location_at` is the Redis ping time, and `order_updated_at` is PostgreSQL's timestamp.

The async gateway subscribes to the authorized order's internal Pub/Sub channel and, only while its delivery is active, its assigned rider's location channel. Notifications are wakeups rather than trusted data: each refresh reads the current authorized order from PostgreSQL and the last fresh position from Redis. It reconciles every 10 seconds even without notifications, so missed Pub/Sub messages, offline riders and changed assignment/status are recovered. The stream uses an async Redis client (one subscription connection and at most one command connection per client), an async generator and short database reads that release connections after each snapshot. Disconnect closes the subscriptions and Redis client. Redis unavailability produces an honest null location/ETA and later reconciliation tries to reconnect. PostgreSQL remains authoritative; no durable SSE event history is promised. After delivery or cancellation, the gateway stops exposing and subscribing to the rider's movement, protecting subsequent deliveries. Response headers include `Content-Type: text/event-stream`, `Cache-Control: no-cache, no-store, no-transform` and `X-Accel-Buffering: no`. Configure any external proxy to disable buffering/compression for this route and use a read timeout exceeding the heartbeat interval.

### ETA

`eta` and `eta_seconds` are equivalent, in seconds. Before pickup, estimate Haversine distance from rider to restaurant plus restaurant to customer. After pickup, estimate rider to customer directly. Multiply the straight-line distance by `TRACKING_ROAD_MULTIPLIER` (default 1.3), divide by `TRACKING_AVERAGE_SPEED_KMH` (default 25), and convert hours to seconds (round up). Configure these in the deployment environment. This is an estimate, not live navigation, traffic or food-preparation prediction. ETA is null when there is no fresh assigned rider position (including offline after 60 seconds or Redis failure) or the order is cancelled; delivered orders always have ETA zero. Coordinates are null after terminal status to protect rider privacy.

### Browser fetch streaming

Native `EventSource` cannot set an Authorization header. Use fetch with a privately held access token (never a URL query parameter). This example handles chunk boundaries and lets the caller cancel the stream. On disconnect, call it again with a valid/refreshed token to receive a new snapshot. For a cross-origin frontend, explicitly configure an allowed origin at deployment; same-origin is assumed here.

```javascript
async function trackOrder(orderId, accessToken, onEvent, signal) {
  const response = await fetch(`/api/orders/${encodeURIComponent(orderId)}/track`, {
    headers: { Authorization: `Bearer ${accessToken}`, Accept: 'text/event-stream' },
    signal,
    cache: 'no-store'
  });
  if (!response.ok) throw new Error(`Tracking failed: ${response.status}`);
  if (!response.body) throw new Error('Streaming unsupported');
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let boundary;
      while ((boundary = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const lines = frame.split('\n');
        const event = lines.find(line => line.startsWith('event: '))?.slice(7);
        const payload = lines.filter(line => line.startsWith('data: ')).map(line => line.slice(6)).join('\n');
        if (event && payload) onEvent(event, JSON.parse(payload));
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

// orderId and accessToken are held by your authenticated client.
const controller = new AbortController();
trackOrder(orderId, accessToken, (event, data) => console.log(event, data), controller.signal)
  .catch(error => { if (error.name !== 'AbortError') console.error(error.message); });
// controller.abort() when leaving the tracking screen.
```

Swagger documents the SSE route; use curl or fetch for continuous streaming rather than expecting Swagger UI to display an endless body. In local development run Uvicorn (`python -m uvicorn config.asgi:application`), not the synchronous WSGI development server.

Local troubleshooting: if synchronous Redis ping succeeds but `redis.asyncio` TCP connection times out in a restricted Windows workspace, set `TRACKING_CONNECT_IN_THREAD=true` in the ignored local `.env` and restart Uvicorn. This only offloads initial TCP socket establishment to a short executor task; all Redis protocol reads, writes, Pub/Sub and SSE remain asynchronous. Leave the flag `false` for normal production/Docker environments. TLS Redis (`rediss://`) always uses the normal async transport.


## AI customer support

`POST /api/support/ask` requires an authenticated customer who owns the given order. It does not accept a user/actor ID or allow a customer to query someone else's order. Send a JSON question (1–1000 characters):

```json
{"order_id":"<order UUID>","question":"Why is my order late?"}
```

Example response when a synthetic order has no confirmed payment and no OpenAI key is configured:

```json
{
  "answer":"Payment has not been confirmed; the restaurant cannot accept the order yet. Your order has been placed and is awaiting restaurant acceptance. Payment is not confirmed. I cannot estimate the arrival time without a fresh assigned rider location.",
  "order_id":"<order UUID>",
  "status":"PLACED",
  "delay_reason":"PAYMENT_PENDING",
  "mode":"fallback",
  "ai_tools":[],
  "eta_seconds":null,
  "payment_status":"UNPAID",
  "observed_at":"2026-12-27T05:00:00+00:00"
}
```

For local testing, set the following privately in the ignored `.env` or deployment environment; do not commit the API key. The default model is `gpt-4o-mini`, which supports Chat Completions function calling and structured output. A different compatible model may be configured.

```env
OPENAI_API_KEY=
OPENAI_MODEL=gpt-4o-mini
SUPPORT_AI_PROVIDER=openai
SUPPORT_AI_TIMEOUT_SECONDS=8
```

For a budget-friendly alternative, Groq's OpenAI-compatible endpoint can run the same support tools with GPT-OSS 20B. Set these private environment variables instead:

```env
SUPPORT_AI_PROVIDER=groq
GROQ_API_KEY=
GROQ_MODEL=openai/gpt-oss-20b
```

Create the key at https://console.groq.com/keys and enter it only in `.env` or deployment secrets. Groq's free plan is subject to rate limits. Groq is a separate provider, not the official OpenAI API; switch `SUPPORT_AI_PROVIDER=openai` to use the original OpenAI integration. Docker Compose reads `.env`; recreate the container after changing provider configuration.

### Function-calling workflow

1. JWT and role/ownership checks happen before any AI request. `OrderTools` is bound to the authorized order, and captures current order status, payment, timeline, fresh rider location and ETA from PostgreSQL/Redis. It never receives an order identifier from the model. The snapshot has an `observed_at` timestamp, not a guarantee that state cannot change during an external API call.
2. The server sends the customer's question and six strict function definitions to OpenAI Chat Completions with `tool_choice="required"`. Functions accept an empty JSON object only. The server checks function names, call IDs, arguments and the maximum number of calls; unknown tools, SQL, nonempty arguments and invalid JSON are rejected. Real function calls return the authorized snapshot's memoized tool results, with matching `tool_call_id` values. Any facts the model did not request are supplied by the same server tools, not inferred by the model.
3. A second bounded OpenAI request receives the tool results and verified facts; structured output selects a single allowed answer focus (`status`, `delay`, `preparation`, `pickup`, `eta`, `payment`, `location` or `timeline`). The first call's raw prose and any unapproved final output are ignored. The application renders the answer from the verified facts using fixed natural-language templates. This deliberately prioritizes factual correctness over unrestricted generated prose; the model cannot insert a made-up status, coordinates, ETA, payment or cause into the response.
4. `mode: "openai"` or `mode: "groq"` identifies the selected provider only when both requests and actual function calls complete successfully; `ai_tools` lists the model-requested functions. No API key, rate limit, provider timeout, unsupported model, malformed tool call or unapproved response triggers the deterministic tool-backed result marked `mode: "fallback"` and `ai_tools: []`. The fallback uses the same facts, not cached canned order statuses. Each provider request has an eight-second configurable timeout and no automatic retries. Groq uses a non-parallel function call followed by a separate structured request with verified data, without tool definitions in the second request. No automatic switch to another paid provider occurs.

The tools are `get_order_status`, `get_payment_status`, `get_rider_location`, `get_order_eta`, `get_order_timeline`, and `classify_delay_reason`. They are read-only, fixed, allowlisted application methods (no arbitrary SQL or writes, including no location-index pruning from support searches). Questions are untrusted and sent only as user messages; permissions and answer content are enforced by Python, not prompt instructions alone. Only relevant order facts and the question are sent to the configured provider, including fresh assigned rider coordinates if available; account IDs, JWTs, secrets, addresses, payment event IDs and free-form history notes are not included as tool facts. Terminal orders and changed assignments never expose later rider movements. The application logs only provider failure exception types, not prompts or provider response contents; `store=False` is requested for both official OpenAI model requests; Groq uses its own provider data handling policies.

### Deterministic delay classification

These are configurable operational timing **targets**, not promised delivery times or proof of external causes. Time comes from recorded state history, payment timestamps and offer acceptance timestamps. No traffic, weather, restaurant problem, or rider intent is invented.

| Classification | Evidence / default target |
| --- | --- |
| `PAYMENT_PENDING` | Payment is unconfirmed; order cannot be accepted. |
| `RESTAURANT_PREPARATION_DELAY` | ACCEPTED without READY after 25 minutes. |
| `RIDER_UNAVAILABLE` | READY/unassigned after 2 minutes, no eligible online rider found in the bounded search area and no valid online pending-offer candidate. |
| `RIDER_NOT_RESPONDING` | Assigned rider has no fresh location ping (60-second freshness rule); reason for missing ping unknown. |
| `PICKUP_DELAY` | READY and assigned with a fresh rider but not picked up after 10 minutes from offer acceptance, or READY time if assignment timestamp is missing. |
| `DELIVERY_DELAY` | PICKED_UP with fresh location; elapsed delivery time plus remaining Haversine ETA exceeds 45-minute target. |
| `UNKNOWN` | Missing timing/location service, paid PLACED awaiting acceptance beyond 5 minutes, or dispatch taking longer than target despite a candidate; exact cause cannot be established. |
| `NO_DELAY_DETECTED` | No threshold is exceeded on available evidence, or the order is terminal (not a retrospective lateness assessment). |

Configure thresholds with `SUPPORT_RESTAURANT_ACCEPT_MINUTES=5`, `SUPPORT_PREPARATION_MINUTES=25`, `SUPPORT_DISPATCH_MINUTES=2`, `SUPPORT_PICKUP_MINUTES=10`, and `SUPPORT_DELIVERY_MINUTES=45`. All classifications are computed by application rules and independent of the LLM's answer focus. ETA uses the same tracking calculation; absent coordinates produce null (delivered is zero), never a fabricated ETA.

### Operations monitoring

An active `ADMIN` can call `GET /api/support/delays?limit=20&offset=0`. It returns `results` containing `order_id`, `status`, `delay_reason`, `detail`, `eta_seconds`, and `observed_at`, plus `next_offset` (null on last page). Default query includes active orders only, maximum 50 per request. Add `?order_id=<UUID>` to retrieve one order, including a terminal order. Other roles receive 403 and unauthenticated users receive 401. This endpoint computes classifications directly with no AI call or API cost. Classifications are current observations, not persisted incident histories.

### Verification

Run the mocked-provider integration suite and credential-gated real-provider smoke test:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_support.py tests/test_support_live.py -q --tb=short
```

The smoke test uses only synthetic order data and requires `OPENAI_API_KEY` to be available in the private environment. To additionally verify Groq, set `$env:RUN_GROQ_SMOKE='1'` in PowerShell and rerun the smoke test with a configured Groq key. Without credentials the corresponding smoke test skips; if credentials are present but the provider fails, a fallback response does not count as a successful live AI smoke test. Both support routes are documented in `/docs`.

## Simulator and engineering verification

Use a dedicated evaluation database/deployment, not a production customer environment. Set `ENABLE_EVAL_ACTORS=true` and the evaluation payment signing secret in private environment variables, then restart the API. The simulator creates persistent synthetic actors and orders; it does not delete existing data. Configure sufficient JWT lifetime for your arrival + drain window. Run the default (100 riders, 200 orders, 60-second arrival window) or stress (100 riders, 300 orders over 120 seconds) scenario:

```cmd
docker compose exec web python -m scripts.simulator --scenario default --audit-db
docker compose exec web python -m scripts.simulator --scenario stress --audit-db
docker compose exec web python -m scripts.simulator --scenario stress --ignore-riders 5 --offline-riders 5 --late-riders 5 --audit-db
```

The script uses a five-second warmup and five-second location cadence, bounded asynchronous HTTP requests, two-second offer polling, signed payments, legal status changes and synthetic pickup/delivery timing. `--duration` controls the planned arrival window, `--drain-seconds` controls how long to wait for deliveries after the arrival work, `--concurrency` limits in-flight requests. Fault rider counts are disjoint; ignored riders never accept, offline riders stop pinging after `--offline-after` seconds, late riders try acceptance 31 seconds after first offer observation. A late 409 is counted separately from unexpected errors. Run the fault scenario with sufficient drain time for 60-second freshness and 30-second expiry boundaries.

For a remote target, set the matching signing key privately, pass `--base-url https://your-evaluation-host` and omit `--audit-db` unless the configured database is the same target and authorized for direct inspection. The existing read-only customer order details reconcile final statuses; there is no public historical assignment/expiry endpoint. Observations alone cannot prove historical invariants. Exact expired-offer counts remain null remotely. `--output path.json` saves sanitized metrics without tokens. Local `--audit-db` reconstructs historical assignment/reservation intervals from accepted offers and terminal status timestamps, compares active counters to actual orders, and checks legal status/payment history in a read-only PostgreSQL snapshot. Nonzero exit means incomplete delivery, unexpected API errors or detected invariant issues. The measured dispatch timing includes HTTP latency for the client; database dispatch latency is READY history timestamp to accepted offer timestamp. See [docs/TEST_REPORT.md](docs/TEST_REPORT.md) for actual results and limitations.

CI (`.github/workflows/ci.yml`) provisions PostgreSQL 16 and Redis 7, checks Django, migrations and OpenAPI, and runs pytest. It deliberately skips credential-gated live AI calls. Never put real keys in CI or the repository; use deployment secrets.

For controlled load testing, the durable queue supports multiple worker replicas: `docker compose up -d --scale dispatch-worker=2` (or a higher measured count). This increases processing concurrency without changing the offer/capacity rules. Record the worker count and actual arrival window for every benchmark; more replicas do not guarantee target throughput.

## Optional bonus: rate limiting

Set `ENABLE_RATE_LIMITING=true` in the private environment to activate Redis-backed quotas, then restart the API. The default is off until enabled and verified in the target environment. Each authenticated account has an aggregate quota and a separate stable endpoint quota (resource UUIDs cannot bypass the limit). Anonymous JWT, evaluation and payment requests use the actual TCP peer address; untrusted `X-Forwarded-For` values are ignored. If deployed behind a shared proxy, enforce per-client anonymous rate limits at the trusted edge as well. SSE handshakes share the authenticated quota; individual events do not consume it.

| Endpoint | Default requests per 60 seconds |
| --- | ---: |
| All endpoints combined, per authenticated user | 1200 |
| Ordinary APIs, per user/endpoint | 600 |
| Rider location | 120 (normal cadence is 12/min) |
| Offers polling | 240 |
| Token obtain/refresh, eval actors, AI support | 60 each |
| Mock payment webhook | 1200 per peer |
| Tracking reconnections | 120 |

See `.env.example` for independently configurable limits. Both counters are checked and incremented atomically in a single Redis Lua execution using expiring keys. HTTP 429 uses the normal JSON error envelope and `Retry-After` header. These fixed windows start at first use; they allow a boundary burst rather than implementing a rolling limit. On Redis failure, `RATE_LIMIT_FAIL_OPEN=true` preserves unrelated order and payment availability; set false to return HTTP 503 instead. This limiter is additional to JWT, ownership, HMAC and evaluator gating, not a replacement. The generous defaults avoid throttling ordinary evaluator traffic, but the official simulator has not been benchmarked with the feature enabled.

## Optional bonus: route-aware two-order batching

Set `ENABLE_ROUTE_BATCHING=true` for the API and worker on an isolated evaluation deployment. The default is off. A second order for a capacity-two rider is compatible only if both pickup coordinates are within `BATCH_PICKUP_GAP_KM=1.0`, both delivery coordinates within `BATCH_DELIVERY_GAP_KM=1.5`, and the shortest Haversine route visiting both pickups before both dropoffs adds at most `BATCH_MAX_DETOUR_KM=2.0` to the longer standalone pickup-to-delivery distance. This is an intentionally conservative geographic heuristic rather than road navigation or live traffic prediction. Both existing active assignments and unexpired offers count as the rider's current route and reserve capacity. An incompatible second order is offered to an idle rider or retried instead.

Candidate ranking prefers a compatible already-loaded rider only within `BATCH_EXTRA_PICKUP_KM=0.5` of the nearest eligible rider in the same retry tier. Previously untried riders still have precedence; capacity-one and capacity greater than two retain the standard policy. The database rechecks compatibility under the existing order-then-rider lock before offer creation and acceptance; no lock on another order is introduced, and the one-pending/one-accepted-offer constraints remain unchanged. Changing the flag while old offers are pending may cause a route-incompatible 409 and a safe requeue. Enable/disable consistently for all workers and API replicas. The feature does not provide turn-by-turn routes, change SSE's per-order ETA, or guarantee the chosen delivery sequence; a rider can pick up and deliver both accepted orders using the existing status endpoints. Do not claim ordinary capacity-two assignment is batching when this flag is off.

## Optional bonus: demand-pressure dispatch priority

Set `ENABLE_SURGE_PRIORITY=true` for all dispatch workers to enable an advisory local demand-pressure heuristic. It does not change prices, rider compensation, offer timeouts or the nearest-eligible-rider decision. It considers the oldest `SURGE_LOOKAHEAD_JOBS=16` due READY/unassigned jobs without pending offers, groups pickup coordinates in `SURGE_CELL_DEGREES=0.01` degree cells (roughly 1 km latitude), and scores up to `SURGE_MAX_CELLS=4` cells using fresh nearby GEO candidates at a radius of `SURGE_RADIUS_KM=2` (bounded by the dispatch radius) and up to `SURGE_RIDER_LIMIT=100` riders. Pressure = sampled pending demand / available carrying slots; slots are capacity minus active assignments and unexpired reservations. A cell with zero slots receives score zero so impossible assignments do not dominate; normal retry and aging still apply. Equal or unscored cells retain FIFO order.

Scoring reads occur outside the claim transaction, with no queue or order locks. The job-only `SELECT FOR UPDATE SKIP LOCKED` claim still checks due state and generates a fenced lease token. Expiration work, abandoned leases and jobs at least `SURGE_STARVATION_SECONDS=15` old bypass scoring and follow FIFO by due time, so new high-pressure work cannot indefinitely jump ahead of old work. Redis unavailability falls back to ordinary FIFO. The score is a bounded, approximate local snapshot, not a citywide demand model; it can overcount overlapping rider pools and does not account for live traffic or route compatibility in its slot estimate. Actual offer/accept checks remain authoritative. This flag is off by default because extra queries can increase dispatch latency; benchmark before deployment.

Latest release preparation and local production startup smoke evidence: [docs/RELEASE_REPORT.md](docs/RELEASE_REPORT.md). Public deployment instructions: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
