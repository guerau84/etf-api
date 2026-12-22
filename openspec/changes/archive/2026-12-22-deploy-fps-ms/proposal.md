# Proposal

## Why

The API can only be started today with `uvicorn api:app --app-dir src`, but FPS.ms starts a Python Container by running `app.py` from the main folder after installing the root `requirements.txt`, and expects the service to listen on `$SERVER_PORT`. There is no root `app.py` in the repository and `src/api.py` has no `__main__` block, so the current code cannot be deployed to FPS.ms as-is. The `deploy/fps.ms` branch was created for this work, and the target plan is decided: the free **c.pico** plan (128MB RAM / 25% CPU / 250MB SSD).

## What Changes

- Add a root `app.py` entrypoint shim: it puts `src/` on `sys.path` (the `src/` modules use bare sibling imports that only work with `--app-dir src` today), imports the existing FastAPI `app` from `src/api.py`, and — only when run as `__main__` — starts Uvicorn on `0.0.0.0:$SERVER_PORT` (falling back to `8000` for local runs), single worker.
- Pin the runtime dependencies in the root `requirements.txt` (`fastapi`, `uvicorn`, `psycopg[binary,pool]`, `certifi`) to exact tested versions, because FPS.ms re-installs with `pip install -U` on every start; unpinned `>=` ranges would let a restart silently upgrade them. The file must stay limited to what `src/` imports at runtime — the root-level `amundi.py`/`blackrock.py` helper scripts (which need `requests`/`pandas`) are not part of the API and must not be added.
- Document the FPS.ms deployment in the README "Deployment notes": Container creation (Python 3.12, c.pico free), panel environment variables, files to upload, and post-deploy verification checks.
- No endpoint, response-shape, or database-schema changes: the deployed service is the existing `src/api.py` application, backed by the existing external Aiven PostgreSQL (`db/schema.sql` applied outside the API, as today).

## Capabilities

### New Capabilities

- `fps-ms-deployment`: the service must be startable by FPS.ms via the root `app.py`, listen on the platform-injected port behind the FPS.ms proxy, be configured by panel environment variables within the free-plan limits, and keep serving when the database is unavailable (best-effort persistence), all within the c.pico free-plan resource envelope.

### Modified Capabilities

- None. The existing capabilities (`amundi-etf-data`, `blackrock-etf-data`, `etf-catalog`) are unchanged; their requirements already specify the runtime behavior the deployment must preserve.

## Impact

- **Code**: new root `app.py`; no changes to `src/` modules (the shim reuses `src/api.py`'s `app` object unchanged).
- **Dependencies**: `requirements.txt` gains exact version pins for the four existing runtime dependencies; no new packages.
- **Documentation**: README deployment section gains the FPS.ms (c.pico free) procedure.
- **External systems**: one FPS.ms Python Container (c.pico free, Python 3.12) publishing a random `*.hostedbyfps.com` Public URL; the existing Aiven PostgreSQL is reused via `DATABASE_URL` (its schema must already be applied — a pre-flight check in the tasks).
- **Out of scope**: paid FPS.ms features (GitHub deploys, custom domain, >8 env vars), plan upgrades (the c.pico fit — especially the cold BlackRock catalog load in 128MB — is measured during validation; exceeding it is an explicit upgrade trigger, not a silent failure), `src/` restructuring/package conversion, and any API behavior change.
