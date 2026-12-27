# Submission and deployment (Render)

This is a dedicated challenge evaluation app, not a real payment/food delivery system. Keep the evaluation flag off on any genuine production system.

## Free plan and limitations

Checked Render's [free service documentation](https://render.com/docs/free), [Blueprint reference](https://render.com/docs/blueprint-spec), [health checks](https://render.com/docs/health-checks) and [pricing](https://render.com/pricing) on 27 December 2026. `render.yaml` explicitly requests **free** web, Postgres and Redis-compatible Key Value plans in Singapore. A standalone background worker starts at $7/month (0.5 CPU / 512 MB); it is not free. The selected approach instead supervises two independent OS processes in a single free web container, not a thread or an HTTP handler. There is no paid service in the Blueprint.

Free web has 512 MB RAM, limited CPU, spins down after 15 idle minutes and may take about a minute to wake. Both processes stop when it sleeps. Free Postgres is 1 GB, expires after 30 days, has no backups and is limited to one free database per workspace. Free Key Value is memory-only (25 MB, 50 connections), so riders must reping when it restarts. Free web hours, build time and bandwidth are limited. Check the creation preview and billing/spend controls before deploying; if any paid resource is proposed, stop. Avoid load tests that exhaust the free quota. These resources cannot be represented as proven capable of the official 100-rider/300-order load.

## Publish a new GitHub repository

A new public repository was created for this challenge: https://github.com/sattunithin73/tomato-live-backend. Do not create or reuse a different repository. The local secret scanner checks tracked and nonignored files plus reachable Git history using common key patterns and exact configured private values without printing them; it is a heuristic, not a guarantee. Rotate any previously exposed provider key. Never commit .env.

If the repository is still empty, use the following commands from the local project directory:

```powershell
.\.venv\Scripts\python.exe -m scripts.check_secrets
git add .
git diff --cached --stat
.\.venv\Scripts\python.exe -m scripts.check_secrets
git commit -m "Initial Tomato Live evaluation submission"
git branch -M main
git remote add origin https://github.com/sattunithin73/tomato-live-backend.git
git push -u origin main
```

If the source has already been uploaded through GitHub, instead clone the new repository into a separate directory (or connect and fetch its main branch before reconciling the local working tree). Never force-push over the uploaded source.

## Create the Render Blueprint

1. Sign in at <https://dashboard.render.com/> and connect GitHub (authorize only this new repo if possible).
2. Select **New > Blueprint** and select the newly created repository, branch `main`, `render.yaml`. Review the generated resource list: all three plans must say Free. If the account already has a free database or Key Value, do not silently upgrade or replace it. Stop and resolve the free-instance limit first.
3. Provide prompted values for `PAYMENT_WEBHOOK_SECRET` (the exact public test value specified in `docs/PROBLEM_STATEMENT.md`) and `OPENAI_API_KEY` (private key, if you have one). If you cannot use OpenAI, leave it empty if the dashboard permits, or create the web service using manual environment setup below; the deterministic fallback remains usable, but it is **not** a passing real OpenAI provider test. Never supply a real payment provider secret. Do not paste credentials into GitHub or the README.
4. Deploy. Wait for migration/static collection, web and worker startup, and `/ready` returning 200. Render assigns the actual public hostname; copy that URL from the service dashboard. Do not assume it matches the service name.

### Environment variables

| Key | Value / source |
|---|---|
| `DJANGO_SETTINGS_MODULE` | `config.settings.production` |
| `DEBUG` | `False` (production also forces debug off) |
| `DJANGO_SECRET_KEY` | Render Generate Value, independent strong secret |
| `JWT_SIGNING_KEY` | Second Render Generate Value, different from Django key |
| `ALLOWED_HOSTS` | Actual Render public hostname without `https://`; Blueprint references `RENDER_EXTERNAL_HOSTNAME` |
| `DATABASE_URL` | Internal Postgres connection string; Blueprint references database |
| `REDIS_URL` | Internal Key Value connection string; Blueprint references service |
| `REDIS_LOCATION_PREFIX` | `tomato:render:evaluation` |
| `ENABLE_EVAL_ACTORS` | `true` on evaluation only |
| `PAYMENT_WEBHOOK_SECRET` | Exact challenge mock signing secret, set privately |
| `OPENAI_API_KEY` | Private API key (optional fallback if absent) |
| `OPENAI_MODEL` | `gpt-4o-mini` (or a supported model you have access to) |
| `SUPPORT_AI_PROVIDER` | `openai`; if using Groq intentionally set `groq` and configure `GROQ_API_KEY` and `GROQ_MODEL` privately |
| `PORT` | Supplied by Render; Uvicorn binds `0.0.0.0:$PORT` |
| `DJANGO_TRUST_PROXY` | `true` behind Render's TLS proxy only |
| `DJANGO_SECURE_SSL_REDIRECT` | `true` |
| `SUPERVISE_DISPATCH` | `true` for free supervised web-plus-worker instance |
| `TRACKING_CONNECT_IN_THREAD` | `false` in Linux |
| `ENABLE_RATE_LIMITING` | `true` with documented simulator-friendly defaults; restrict at trusted edge if needed |
| `ENABLE_ROUTE_BATCHING`, `ENABLE_SURGE_PRIORITY` | `false` until load-tested in target environment |

If creating resources manually, use the same region, disable public ingress to the datastores, select the Docker runtime and free plan, set Docker Command `python -m scripts.render_start`, and set the HTTP health check path `/ready`. Render terminates HTTPS; the app uses Django's trusted proxy header with Uvicorn proxy processing disabled. Free web instances cannot provide a standalone continuously running worker during spin-down. Do not deploy the Docker default command alone: it does not supervise the worker.

Migration startup uses `manage.py deploy_migrate`: PostgreSQL session advisory lock serializes concurrent deploys running migrations. The process does not accept traffic until migrations/static collection complete. `collectstatic` is at runtime because Render's build does not have the same runtime secrets. A five-second worker heartbeat expires after 30 seconds, `/ready` returns 503 if a dependency/heartbeat is unavailable, and `/health` remains process liveness (not a readiness assertion). The supervisor exits if either child stops, allowing Render to restart the instance. Lease recovery handles interrupted jobs. This is not a zero-downtime schema migration guarantee: future incompatible schema changes need expand/contract migrations. If moving to a paid worker, set `SUPERVISE_DISPATCH=false` on web, start a separate worker with `python manage.py dispatch_worker`, share identical DB/Redis namespace and feature settings, and verify `/ready`; enable paid resources only with explicit approval.

## Public smoke tests and simulator

Use the **actual** HTTPS URL from Render. Verify `/`, `/health`, `/ready`, `/docs`, `/schema` in a browser. In the local terminal, keep the matching mock webhook secret in ignored `.env` or a private environment variable, then run:

```powershell
.\.venv\Scripts\python.exe -m scripts.smoke_deployment --base-url https://YOUR-ACTUAL-RENDER-HOST
.\.venv\Scripts\python.exe -m scripts.smoke_deployment --base-url https://YOUR-ACTUAL-RENDER-HOST --require-ai
```

The script creates actors, pings the rider, creates a real synthetic order, sends a signed payment and duplicate event, performs legal status changes, polls and accepts the offer, checks streamed assignment, rider movement, pickup and delivery (zero ETA), then checks grounded support and order details. `--require-ai` fails if provider mode is fallback. Run the small smoke before the larger simulator; a passing health URL alone is not a successful deployment.

If the smoke passes and the free quotas are sufficient, on an isolated evaluation deployment run:

```powershell
.\.venv\Scripts\python.exe -m scripts.simulator --scenario stress --base-url https://YOUR-ACTUAL-RENDER-HOST --output docs/remote-stress.json
```

This is remote API observation, not a historical database proof. The previous local simulator failed the throughput goals; do not claim the free instance will meet them. Stop on resource exhaustion; no paid upgrade without approval. Record the real URL, provider mode and measured output separately. Until the GitHub repo and public URLs are verified and smoke succeeds, deployment is pending.
