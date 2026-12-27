# Tomato Live engineering and concurrency test report

Date: 27 December 2026 (IST). All figures below are actual observed results. Local results are not public-deployment certification.

Subsequent optional-feature implementation and regression results are tracked in `docs/BONUS_REPORT.md`. The load metrics in this report are the original pre-bonus runs; no bonus throughput improvement should be inferred from functional tests.

## Infrastructure and regression

- Python 3.12, Django 5.2, real PostgreSQL and real Redis were available in the project environment. Two separate disposable simulation databases (`tomato_sim_eval_20261227` and `tomato_sim_stress_20261227`) and separate Redis namespaces were created; production orders were not targeted. The API ran as a Uvicorn process, and dispatch ran as a separate management-command process.
- `python -m pytest -q --tb=short --durations=8`: **161 passed, 2 skipped in 466.53 seconds**, with no failures. The run started before the new simulator tests were written. The skipped live provider tests were OpenAI (no key configured) and Groq (opt-in flag not set). Tests used the actual PostgreSQL/Redis services, including separate connections in race tests and an actual Uvicorn SSE connection.
- `python -m pytest tests/test_simulator.py -q --tb=short`: **4 passed in 0.73 seconds** on the final harness (earlier run: 4 passed in 0.76 seconds), including preset/percentile validation, interval-based capacity reconstruction, the asynchronous simulator's complete signed HTTP workflow using a mock HTTP transport, and deliberate late acceptance. These are simulator tests, not evidence of load throughput. The combined separate runs cover 165 passing test cases; the full suite was not rerun after adding the simulator-specific cases.
- `python manage.py check`: passed (zero issues). `python manage.py makemigrations --check --dry-run`: passed (no changes). `python manage.py spectacular --validate --file ...`: exit 0. All migrations applied successfully in both dedicated simulation databases.
- Prior user-provided Docker output confirmed PostgreSQL/Redis/web healthy and dispatch-worker running. The user also supplied a successful real Groq smoke test (`1 passed, 1 deselected in 3.89 seconds`) against that Docker environment; official OpenAI remains unverified with real credentials. The pytest cache warning in the user-provided output was non-fatal. These are earlier observations, not a new live provider run.
- GitHub Actions pipeline added with PostgreSQL 16, Redis 7 and Python 3.12. YAML parsed successfully locally and the new Python files compiled. It has not run on GitHub because this working tree has not been published. No public deployment verified.

## Load verification (both runs executed; throughput target not met)

The simulator creates actors via `/api/eval/actors`, uses authenticated HTTP requests, signs payment events, transitions orders, polls offers, accepts, drives movement and completes delivery. Default arrival window: 60 seconds (200 orders, 100 riders). Stress arrival window: 120 seconds (300 orders, 100 riders). Both default to two carrying slots, five restaurants and twenty customers. Configure ignore/offline/late rider subsets independently. Leave the 30-second server offer timeout and 60-second offline threshold unchanged.

An initial default attempt failed before sending any request because inherited SOCKS proxy support was missing. Fixed loopback-only HTTP handling while preserving remote proxy configuration. The actual default run finished with exit code 1 and a saved `docs/simulator-default.json`. The workload shared PostgreSQL and Redis with the full regression suite, so it is not a clean capacity benchmark. The client limiter was subsequently improved to reserve connections for business operations instead of allowing polling and pings to monopolize all connections. Historical metrics in the saved default report use the original shared semaphore, before that improvement. Stress is on a separate database/Redis namespace, with the improved client.

| Metric | Default run (200 orders / 100 riders) | Stress run (300 orders / 100 riders) |
| --- | ---: | ---: |
| Elapsed | 350.27 s | 272.91 s |
| Actual creation submission span | Not instrumented | 126.61 s |
| Orders created | 200 | 300 |
| Orders assigned | 20 | 86 |
| Orders delivered | 7 | 78 |
| Orders pending | 193 | 222 |
| DB average READY-to-accept latency | 109.693 s (20 samples) | 132.335 s (86 samples) |
| DB p95 READY-to-accept latency | 132.771 s | 193.721 s |
| Client average / p95 | 144.413 / 167.235 s | 137.877 / 197.391 s |
| Database duplicate accepted assignments | 0 | 0 |
| Database historical capacity violations | 0 | 0 |
| Peak active / reserved plus active per rider | 2 / 2 | 2 / 2 |
| Expired offers | 47 | 25 |
| Overdue pending offers | 13 | 54 |
| Unexpected API errors | 45 (offer accept HTTP 409) | 7 (offer accept HTTP 409) |

The database audits reported no recorded invariant violations, but **both runs failed the throughput/delivery target**. Many offers expired or were rejected, and most orders remained incomplete. The 409 response is consistent with a timed-out/unavailable offer; these runs did not retain detailed error codes, so the precise distribution is not established. The final harness now records allowlisted error codes without recording raw bodies. The stress run started with one worker and a second worker was added during the run to exercise concurrent processing without sharing the default database. It finished with exit code 1; raw results are in `docs/simulator-stress.json`. It did not submit all orders within exactly 120 seconds and sent only 556 location requests across the run, far below the intended five-second cadence for all 100 riders. It is not a valid success claim at the full requested load. The workspace also disconnected between the runs; the precise cause of the low throughput is not proven. The database audit proves recorded consistency only for the assignments that actually occurred, not capacity at the requested load. The simulator fault modes were implemented and covered by smaller automated tests, but a full separate fault-injection load run was not performed.

Next verification: rerun the final harness sequentially in the user's native Linux Docker environment with a fresh database for each run, measure actual ping/offer polling rates, database connection/query timing and worker processing rates, and compare fixed worker replica counts (1, 2, 4). Do not extend expiry or offline thresholds merely to pass. Both isolated test API/worker processes have been stopped; their databases remain for investigation. No changes were made to business rules or existing assertions.

## Mandatory requirement and test mapping

| Requirement | Implementation | Integration tests / evidence |
| --- | --- | --- |
| M1 Auth, RBAC, validation, errors, docs | `apps/accounts/`, `apps/common/errors.py`, `apps/evaluation/`, `config/urls.py` | `tests/test_identity.py`, `tests/test_foundation.py`, ownership checks across order, dispatch, tracking and support tests |
| M2 State machine and idempotency | `apps/orders/models.py`, `services.py`, `serializers.py`, `views.py` | `tests/test_orders.py` (legal and illegal transitions, cancellation, idempotency retry and concurrent creation) |
| M3 High-frequency location and offline detection | `apps/riders/location_service.py`, `location_scripts.py`, `views.py` | `tests/test_rider_locations.py` (real Redis GEO, fresh/stale pings, ordering, concurrent updates, cleanup and boundaries) |
| M4 Async dispatch and capacity | `apps/dispatch/queue.py`, `services.py`, `models.py`, `views.py`, `management/commands/dispatch_worker.py` | `tests/test_dispatch.py` (parallel accept and workers, capacity, expired and late acceptance, cancellation, duplicate jobs, restart fencing) |
| M5 SSE and ETA | `apps/tracking/stream.py`, `views.py`, `eta.py`, `events.py`, `access.py`, `redis_client.py` | `tests/test_tracking.py` (authorization, movement/status/payment, ETA/reconnect, cleanup, actual ASGI HTTP stream) |
| M6 Signed and idempotent payment | `apps/payments/signatures.py`, `services.py`, `models.py`, `views.py`, `scripts/mock_payment.py` | `tests/test_payments.py`, unpaid-order tests in `tests/test_orders.py` (forgery, missing/expired signature, replay, amount and concurrent events) |
| M7 Grounded support | `apps/support/ai.py`, `tools.py`, `delays.py`, `answers.py`, `views.py` | `tests/test_support.py`, credential-gated `tests/test_support_live.py`; real Groq smoke evidence noted above |
| G1 Concurrency races | Order/rider locks and DB constraints in `apps/orders/`, `apps/riders/`, `apps/dispatch/` | `tests/test_dispatch.py`, `tests/test_orders.py`, `tests/test_payments.py` use real independent PostgreSQL transactions |
| G2 Simulator | `scripts/simulator.py`, `scripts/simulator_audit.py` | `tests/test_simulator.py`; full-scale local measurements not yet certified |

## Reproduce in Docker

Use an isolated evaluation instance with `ENABLE_EVAL_ACTORS=true` and the challenge webhook signing secret set privately in `.env`. Recreate containers after settings changes. Do not load-test an instance serving real customers.

```cmd
docker compose up -d --build
docker compose exec web python -m pytest -p no:cacheprovider -q --tb=short
docker compose exec -e RUN_GROQ_SMOKE=1 web python -m pytest -p no:cacheprovider tests/test_support_live.py -k groq -v
docker compose exec web python -m scripts.simulator --scenario default --audit-db
docker compose exec web python -m scripts.simulator --scenario stress --audit-db
docker compose exec web python -m scripts.simulator --scenario stress --ignore-riders 5 --offline-riders 5 --late-riders 5 --audit-db
```

Run sequentially on fresh isolated instances to avoid background jobs or old online actors skewing measurements. Remote audit uses only authorized order snapshots; expired offers and historical violations cannot be proven remotely without the database. Local audit uses a read-only consistent PostgreSQL snapshot, reconstructs accepted assignment and reserved-offer intervals, checks recorded history, compares active rider counters and computes READY-to-accept latency. A zero sample count is not successful dispatch. No benchmark results are inferred from test counts.
