# Tomato Live development rules

- Read `docs/PROBLEM_STATEMENT.md` before modifying functionality. It is the unchanged evaluation contract. Track work in `docs/IMPLEMENTATION_PLAN.md`.
- Use Python 3.12, Django 5.2, DRF, PostgreSQL, Redis GEO/Pub/Sub, PostgreSQL durable jobs, SimpleJWT, OpenAI function calling, ASGI/Uvicorn SSE, drf-spectacular, pytest and Docker.
- Keep one modular application with a separate dispatch worker process; never perform dispatch inside the HTTP request. PostgreSQL is the source of truth for orders, assignments, capacity, payment events and jobs. Redis is for recent positions and live event transport.
- Preserve exact evaluator routes without mandatory trailing slashes, payloads and responses. Keep `/docs`, order `id/status/total`, evaluator actors and offers shapes, and signed webhook contract. Evaluation actors must be gated by `ENABLE_EVAL_ACTORS`. Configure the brief's test signing secret only in the evaluation deployment environment; never commit real secrets.
- Implement JWT roles and object ownership, validated inputs, consistent API errors, legal transitions and idempotency. Protect customer private data, including tracking and AI tools.
- Prevent assignment races with database transactions, row locks and constraints. Recheck offer expiry and rider capacity during accept. Offline after 60 seconds; offer timeout 30 seconds. Persist durable jobs and recover interrupted work.
- Verify webhook signature against the exact raw body, timestamp and configured secret; reject invalid/replayed events and keep processing idempotent. Payment must succeed before ACCEPTED.
- Ground AI answers and delay classification in authorized, real order data through tool calls; never invent a status. Provide explicit uncertainty/unavailability.
- Prefer simple, readable code, meaningful names, small focused modules and migrations for schema changes. No placeholders presented as working functionality, and no unnecessary service splits.
- Add tests for every implemented evaluation requirement. Race tests must use real PostgreSQL and independent transactions/connections; Redis tests must use real Redis. Report actual commands/results, not assumed passes. Test the deployed API before claiming completion.
- Keep `.env`, keys, tokens and local artifacts out of Git. The public GitHub repository must be created after the brief unlocks. Do not publish credentials.
- Explain key decisions and limitations after each implementation stage. This initial stage is infrastructure only; do not prematurely implement business logic.
