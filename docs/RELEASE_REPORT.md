# Release verification

Date: 27 December 2026 (IST).

- New public GitHub repository verified: https://github.com/sattunithin73/tomato-live-backend (created for this submission).
- Django system checks, migration drift check and OpenAPI validation: exit 0.
- Deployment-focused tests: 6 passed in 12.29 seconds against PostgreSQL and Redis.
- Render Blueprint parsed as valid YAML locally; this is not a Render deployment validation.
- Production-settings local Uvicorn and supervised dispatch worker smoke, isolated PostgreSQL database and Redis namespace: all 18 checks passed (health, readiness, Swagger, actors, location, create, signed payment and replay, ACCEPTED, READY, offer, accept, SSE connection, assignment/ETA, pickup/movement, delivery/zero ETA, detail, grounded support). Support mode: fallback, not live OpenAI. Local TLS redirect was disabled for loopback and Windows Redis connection compatibility enabled; public HTTPS/SSE proxy not yet tested.
- Previous full regression: 183 passed, 2 skipped with all bonus flags enabled. Latest complete regression was started and is pending as of this entry.
- Previous simulator: both workloads created all requested orders and found no recorded historical duplicate assignment or capacity violations; both failed dispatch throughput targets. See TEST_REPORT.md for measured results. No remote simulator run.
- Public Render application and Swagger URL: not yet verified. No paid services authorized or provisioned.
- Prior real Groq smoke passed in the user's Docker environment. Official OpenAI API remains unverified with live credentials.
