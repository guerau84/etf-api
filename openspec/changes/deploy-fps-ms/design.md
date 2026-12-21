# Design

## Context

See `proposal.md` for motivation. Current state that shapes the approach:

- The application object is `app = create_app()` in `src/api.py:356`; the modules in `src/` import each other by bare name (`import api_service`, `import JustETFScraper_modern`, `from data_models import ...`), which works today only because every entrypoint puts `src/` on `sys.path` (`uvicorn --app-dir src`, `tests/conftest.py:9-12`, `src/store_example.py:23`). `src/api.py` has no `__main__` block.
- FPS.ms Python Containers run `app.py` from the main folder, first reinstalling the main-folder `requirements.txt` with `pip install -U --prefix .local` on **every** start, and expect the app on `0.0.0.0:$SERVER_PORT` (`SERVER_PORT` is platform-injected and reserved; there is no `PORT`). HTTPS is terminated by FPS.ms and forwarded as plain HTTP. Free plan: c.pico (128MB RAM / 25% CPU / 250MB SSD), max 8 custom environment variables, random `*.hostedbyfps.com` Public URL, manual file upload (GitHub deploys are paid).
- The database is an external Aiven PostgreSQL whose schema (`db/schema.sql`) is applied manually beforehand; the API never creates tables and degrades gracefully without it.

## Goals / Non-Goals

**Goals:**

- Make `python app.py` from the repository root a working production start command on FPS.ms, reusing the existing application object unchanged.
- Keep the deployment reproducible across container restarts (pinned dependencies) and configurable within the free plan's 8-variable limit.
- Prove, by measurement during validation, whether the c.pico envelope holds — especially the cold BlackRock catalog load.

**Non-Goals:**

- Restructuring `src/` into an installable package, or moving modules to the root.
- Changing rate-limit, cache, pool, or concurrency behavior in code (tuning via existing environment variables only, if measurement requires it).
- Paid-plan features: GitHub deploys, custom subdomain/domain, plan upgrade.

## Decisions

### D1. Root `app.py` shim instead of pointing FPS.ms at `src/api.py`

Add a new root `app.py` that (1) inserts `<root>/src` at the front of `sys.path` based on `__file__`, mirroring `src/store_example.py:23`; (2) imports the FastAPI application object from `src.api` and re-exports it as `app` (so `uvicorn app:app` also works locally); (3) under `if __name__ == "__main__":` only, calls `uvicorn.run(app, host="0.0.0.0", port=...)`.

Alternatives considered:

- *Startup tab → `src/api.py` plus a new `__main__` block in `src/api.py`*: works because Python puts the script's directory on `sys.path`, but modifies a tested module for one platform's benefit and leaves local runs with two different entrypoints. Rejected: the shim keeps `src/` untouched.
- *Flatten `src/` into the root*: eliminates the path shim but churns every import and test path (`conftest.py` inserts `src/`) and risks collisions with the root `amundi.py`/`blackrock.py` helper scripts. Rejected as disproportionate for a deployment change.

### D2. Port from `SERVER_PORT`, fallback `8000`, single worker

The shim reads `int(os.environ.get("SERVER_PORT") or 8000)`. FPS.ms injects `SERVER_PORT` and forwards the Public URL to it; `PORT` does not exist there, so it is not read. Passing the imported application object to `uvicorn.run` implies one worker, which is required: the rate limiter, in-memory caches, BlackRock catalog cache, and scrape semaphore are all per-process (see the README deployment notes). Multi-worker would need Redis; out of scope.

### D3. Pin the four runtime dependencies exactly

`requirements.txt` becomes exact pins of the versions developed and tested against locally (fastapi, uvicorn, `psycopg[binary,pool]`, certifi), and nothing else. FPS.ms runs `pip install -U` on every start, so the current `>=` ranges would silently upgrade on any restart; `==` pins make a restart a reinstall of the same set. The root helper scripts' dependencies (`requests`, `pandas`) must never be added — they are not imported by `src/` and `pandas` alone would threaten the 250MB disk.

### D4. Configuration via panel environment variables (2 required)

Set in the FPS.ms Environment tab: `DATABASE_URL` (the Aiven service URI — one variable instead of the five-variable `PG*` fallback) and `ETF_API_TRUST_PROXY=true`. Rationale for the latter: FPS.ms is the terminating TLS proxy, so without it the rate limiter keys every client to the proxy's address and the 30/min/IP limit becomes a single shared bucket.

Alternative — uploading a `.env` file: `src/postgres_store.py` loads `<root>/.env` at import, so it would work and dodge the 8-variable cap, but the file is world-readable to anyone with Files access and is one accidental commit away from leaking credentials. The panel variables are hidden after saving and never override-conflict (`load_dotenv` already yields to real environment variables). Six free slots remain for optional tuning variables if pico measurements demand them (e.g. `ETF_API_SCRAPE_CONCURRENCY`, `DB_POOL_MAX`).

### D5. Deploy the minimal runtime tree by manual upload (free plan)

Upload only: `app.py`, `requirements.txt`, and `src/` (the runtime modules; harmless extras such as `store_example.py`/`ApiUsageExample.py` may ride along). Exclude `.venv/`, `.git/`, `__pycache__/`, `.pytest_cache/`, `tests/`, `docs/`, `resources/`, `.env`, and the root `amundi.py`/`blackrock.py` scripts (non-API, extra dependencies, `amundi.py` executes at import time). `db/schema.sql` may be uploaded for reference but is not read at runtime. This keeps the container well under the 250MB SSD alongside the `.local` install.

### D6. Database stays external Aiven PostgreSQL, schema pre-applied

No database change is deployed: FPS.ms's bundled database offering (MariaDB, paid plans) is incompatible and unnecessary. Pre-flight: confirm the target Aiven instance already has `db/schema.sql` applied (re-running it is a no-op) and keep its service URI only in the panel variable. The API's existing contract (no tables created at runtime; missing/unreachable DB degrades to live-only responses with `503` on `/catalog` and `/etf/{isin}/history`) is preserved unchanged.

## Risks / Trade-offs

- [Cold BlackRock catalog load exceeds 128MB RAM on c.pico] → Validation task measures RSS/usage graphs and a cold `GET /blackrock/{id}` after restart. First mitigations are configuration-only (lower `ETF_API_SCRAPE_CONCURRENCY`, `DB_POOL_MAX=...` within the 8-variable budget). If the process is still OOM-killed, that is an explicit stop-and-reassess gate (plan upgrade), not a silent ship.
- [25% CPU makes cold scrapes and catalog parsing slow] → Accepted for the free plan; the PostgreSQL cache-first strategy bounds the common case. Upstream timeouts (15–30s) already map to `504` rather than hanging.
- [Shared/dynamic FPS.ms egress IP vs. Aiven allowed-IP list] → Check `GET /health` (`database_configured`) after deploy; if Aiven restricts IPs, either add the observed egress or leave public access enabled, as a conscious decision recorded during rollout.
- [Free-plan renewal lapses or random subdomain changes] → Accepted trade-off of c.pico; paid plan later buys GitHub deploys and a chosen subdomain, which the same `app.py` supports unchanged.
- [Accidental secret upload] → Curated upload list (D5) excludes `.env`; the committed `.env.example` contains placeholders only. Verify the uploaded file list in the panel before starting.
- [Restart drift from `pip install -U`] → Exact pins (D3); console log line `Successfully installed` is part of post-deploy verification.

## Migration Plan

Deploy (apply phase, after the code tasks):

1. Pre-flight: confirm Aiven schema applied; confirm exact pins resolve for Python 3.12.
2. Create the FPS.ms Container: Python runtime, version 3.12, c.pico free plan.
3. Set panel variables: `DATABASE_URL`, `ETF_API_TRUST_PROXY=true`.
4. Upload the D5 file set; leave Startup defaults (`app.py`, `requirements.txt`).
5. Start from the Console; watch the pip install and Uvicorn bind lines.
6. Verify: Public URL `/`, `/health` (database reported configured), `/docs`, one endpoint per provider, a repeat request showing `X-Data-Source: cache`, a full container restart, and the cold BlackRock catalog request with memory observed in the usage graphs.

Rollback: the change is additive — delete/stop the FPS.ms Container and the previous local start command (`uvicorn api:app --app-dir src`) still works unchanged; no database migration exists to roll back (schema untouched), and no committed secret is involved.

## Open Questions

- What RSS does a cold BlackRock catalog load actually reach on c.pico, and does it stay under 128MB? (Measured in the validation task; only the outcome — ship on pico or escalate to a paid plan — depends on it, not the approach.)
- Does the target Aiven service have an allowed-IP list that would reject the FPS.ms egress address? (Checked via `/health` at deploy time; resolution is configuration, not code.)
