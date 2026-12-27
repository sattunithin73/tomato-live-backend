# Dashboard demonstration verification (2026-12-27)

## Observed local results

- `python -m pytest tests/test_demo.py -q -s`: **3 passed in 72.30s** (real PostgreSQL and Redis, including a real Uvicorn HTTP server and independent dispatch call). Initial run failed on exact floating-point coordinate equality in Redis's Lua JSON output; corrected the assertion to a 1e-9-degree tolerance and reran all three tests.
- `python -m pytest tests/test_demo.py::test_dashboard_does_not_expose_credentials tests/test_foundation.py -q`: **5 passed in 3.97s** after the map referrer adjustment. This includes one overlapping dashboard test, not five new unique dashboard tests.
- `node --check apps/demo/static/demo/dashboard.js`, `manage.py check`, `manage.py makemigrations --check --dry-run`, and `manage.py spectacular --validate`: passed. No schema changes.

## Real browser walkthrough

Used an isolated PostgreSQL database and Redis namespace, real Uvicorn server and separate Django dispatch worker. From the dashboard, created evaluation actors, submitted rider pings, placed a ₹450 mock order, processed payment, accepted and marked food ready, accepted the rider offer, and completed pickup and delivery. Authorized live SSE updated the assigned rider, movement and ETA (observed 4 min, 3 min, then 0 min after delivery). The history displayed all five persisted status transitions. Customer support returned grounded in-transit and delivered answers in explicitly labelled fallback mode. The preview intentionally had no external AI credentials, so the real provider was not retested here. Public deployment and evaluation-scale throughput were not tested here.

Inspected a narrow browser preview and desktop-width view; no horizontal overflow at 1265px. OpenStreetMap initially returned 403 placeholder tiles. Corrected the dashboard-only Referrer-Policy to strict-origin-when-cross-origin and confirmed real Hyderabad map tiles loaded on a fresh preview. Hide-map-tiles control was also verified. The map is still dependent on internet and tile provider availability.

No existing evaluation endpoint was modified. The mock payment route is restricted to the evaluation flag, authenticated evaluation customer ownership and an evaluation restaurant; payment amount and deterministic event ID are derived server-side. It uses the existing signature and payment validation/processing functions, not a real charge. No production secrets were sent to the browser.

The previous full-suite result (183 passed, 2 skipped) predates this dashboard; the full suite was not rerun in this stage. Earlier load-test limits remain outstanding.
