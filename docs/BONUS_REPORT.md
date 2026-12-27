# Optional bonus implementation and verification

## Mandatory gate

Reviewed the unchanged problem statement, implementation plan and measured Stage 7 report. M1–M7 are implemented and their existing functional/concurrency tests passed in the prior regression (161 passed, 2 credential-gated skips). The user's earlier real Groq Docker smoke passed, but official OpenAI and public deployment are unverified. The default and stress simulation database audits found zero recorded double assignments and zero capacity violations, but both missed the throughput/delivery target; the stress arrival span was 126.61s, and 222 of 300 orders remained incomplete. This means M4 at evaluator scale is **not yet certified**. Optional features are independently disabled by default and must be verified on the target environment before enabling. Do not change the 30s offer deadline, 60s rider freshness rule, role checks, payment/state requirements, or database constraints to improve a benchmark.

Credential hygiene: a nonempty Groq credential was found in `.env.example` and removed. The private ignored `.env` was not changed. Revoke/rotate the exposed credential before publishing; never put it in an example or repository.

## Stage 1: rate limiting

- `apps/common/throttling.py` uses an atomic Redis Lua window counter for both a per-user total and a per-user named endpoint quota; resource UUIDs do not create new buckets. Anonymous token/evaluation/webhook routes use the actual peer IP, not spoofable forwarded headers. Tracking handshake enforces the same quota after authentication; public health/docs are not throttled. A disabled evaluator remains 404.
- Default rider ping quota 120/min is ten times the expected 12/min, offers polling 240/min, ordinary endpoint quota 600/min, aggregate user quota 1200/min and webhook 1200/min. Redis keys expire, 429 uses normal JSON and Retry-After, Redis failure defaults to fail-open (configurable 503 fail-closed). These settings are generous for the evaluator, but no official enabled-feature load test has run.
- Targeted `python -m pytest tests/test_rate_limiting.py -q --tb=short`: **5 passed in 22.93s** using real Redis / PostgreSQL. Checks covered per-user and endpoint/resource isolation, retry header, 12 rider pings, atomic concurrent quota, total user limit, anonymous peer, disable flag and Redis failure policy. Django check and OpenAPI validation completed successfully.
- Full suite with `ENABLE_RATE_LIMITING=true`: **170 passed, 2 skipped in 479.14s**. The two credential-gated live provider skips are expected. This regression collected the tests before the separate batching and SSE-throttle test files were added. A separate SSE reconnection test initially failed because it looked up a mixed-case HTTP header as lowercase; the response status was 429. Normalize case according to HTTP header semantics, retaining the Retry-After and error-envelope assertions; targeted rerun **1 passed in 31.81s**. Neither rate limiting nor later optional feature flags have been enabled in the private environment or public deployment.

## Stage 2: route-aware batching

- `apps/dispatch/batching.py` calculates pickup and delivery Haversine distance plus the shortest two-pickup/two-drop route overhead. Capacity-two riders with compatible active or reserved orders are preferred only within the configured extra pickup radius and retry tier. Incompatible pairs are excluded; capacity-one and capacity-greater-than-two riders retain normal behavior. An optional policy is not the same as ordinary capacity-two assignment. Current per-order ETAs are unchanged; the heuristic does not provide route navigation or guarantee actual rider stop order.
- Advisory bulk query avoids one query per candidate. The same compatibility requirement is checked while locking the target order and rider at both reservation creation and acceptance. No cross-order locks are added, and accepted/pending offers, rider capacity and 30-second offer checks are preserved. A route-incompatible acceptance commits decline/retry and returns HTTP 409.
- Six batching tests passed on real PostgreSQL/Redis (separate test database), including compatible preference, incompatible routes, maximum extra pickup distance, concurrent incompatible reservations, acceptance-time recheck and capacity release. The same targeted run also included the initial SSE assertion failure noted above; do not call that combined run a clean pass. Full regression with rate limiting and route batching enabled: **177 passed, 2 skipped in 534.33s**, no failures. The two skipped tests require live provider credentials/opt-in. This process collected and imported the stage-2 code before the separate surge hooks/tests were activated.

## Stage 3: demand-pressure dispatch priority

- `apps/dispatch/surge.py` computes a bounded advisory ratio of sampled local pending demand to online available carrying slots. Cells with zero slots are not preferred. Local slots include both active assignments and unexpired offer reservations. Job scoring is outside the claim transaction; `queue.py` preserves short job-only fenced claims, rechecks eligibility, and prioritizes due expiry/recovery/aged jobs in FIFO order. Aging uses original job creation time, not retry time. Redis unavailable falls back to FIFO. Nearest-rider rules, offer deadlines, assignments and payment gates still apply.
- The score is a coarse estimate (not pricing, traffic, actual citywide counts, or a route-aware supply forecast) and can overcount riders near overlapping cells. Disabled by default to avoid adding load before evaluator-scale performance is proven. Targeted tests: **6 passed in 37.79s** on real PostgreSQL/Redis, including serviceable-demand pressure preference and nearest-rider behavior, aged FIFO, disabled flag, offer expiration/abandoned leases, parallel fenced claims and Redis failure outside the claim transaction. Final full regression with all three flags enabled: **183 passed, 2 skipped in 563.46s**, no failures. The skips were the credential-gated OpenAI test and opt-in Groq smoke. All new and original tests were collected. Final Django system checks, migration drift, OpenAPI validation and Python compilation passed.

| Stage | Features enabled during full regression | Passed | Failed | Skipped | Duration |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | Rate limiting | 170 | 0 | 2 | 479.14 s |
| 2 | Rate limiting, route batching | 177 | 0 | 2 | 534.33 s |
| 3 | All three bonuses | 183 | 0 | 2 | 563.46 s |

The final run covers M1–M7 and G1 functional assertions on PostgreSQL/Redis with bonus features enabled, plus simulator harness tests (G2). These results do **not** prove evaluation-scale throughput or deployed behavior, and the previous failed Stage 7 load results remain unchanged. No assertions in existing mandatory tests or business constraints were relaxed. No migration required. The optional feature defaults are false even after passing the functional regressions.

## Reproduce and enable safely

All flags remain false in normal application settings (verified via Django shell). The private Groq key remains configured; rotate it separately. The parallel regression processes use separate test databases and Redis namespaces to avoid test-data conflicts; they share the same infrastructure, so their timings are not throughput benchmarks.

```cmd
docker compose up -d --build
docker compose exec -e ENABLE_RATE_LIMITING=true web python -m pytest -p no:cacheprovider -q
docker compose exec -e ENABLE_RATE_LIMITING=true -e ENABLE_ROUTE_BATCHING=true web python -m pytest -p no:cacheprovider -q
docker compose exec -e ENABLE_RATE_LIMITING=true -e ENABLE_ROUTE_BATCHING=true -e ENABLE_SURGE_PRIORITY=true web python -m pytest -p no:cacheprovider -q
```

These commands enable flags only for the test process, not existing web/worker processes. After the base performance target is met, enable one flag at a time privately in `.env`; recreate both web and worker services with `docker compose up -d --build --force-recreate web dispatch-worker`. Run both simulator configurations against a fresh isolated evaluation deployment after each setting change. Investigate any throttling, assignment backlog or latency regression. If performance or safety worsens, turn the feature off, recreate both processes and retest; no schema migration is needed. Public deployment and enabled-feature simulator runs have not been performed here.
