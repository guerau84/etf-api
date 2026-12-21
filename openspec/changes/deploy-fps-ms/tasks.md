# Tasks

## 1. Root entrypoint `app.py`

- [ ] 1.1 Create root `app.py` per design D1/D2: insert `<root>/src` on `sys.path` from `__file__`, re-export the FastAPI `app` object from `src/api.py`, and only under `__main__` run Uvicorn single-worker on `0.0.0.0:$SERVER_PORT` (fallback `8000`). Verify: `python -c "import app"` exits without binding a port, and `SERVER_PORT=<free-port> python app.py` answers `GET /health` with `200`.
- [ ] 1.2 Add entrypoint tests (subprocess-based) covering the spec scenarios: importing `app.py` starts no server, and launching it with a test `SERVER_PORT` serves `/health`, then terminates cleanly. Verify: the new test file passes under `python -m pytest`.
- [ ] 1.3 Verify the trust-proxy scenario locally: with `ETF_API_TRUST_PROXY=true`, two clients arriving with different `X-Forwarded-For` values have independent rate-limit buckets (second client not `429` when the first is limited). Verify: a targeted test passes; if existing rate-limit tests already cover this, extend them instead of duplicating.
- [ ] 1.4 Run the full test suite (`python -m pytest tests`) and confirm no `src/` module needed changes and all pre-existing tests still pass.

## 2. Dependency pinning

- [ ] 2.1 Rewrite `requirements.txt` as exact `==` pins for only the four runtime dependencies (`fastapi`, `uvicorn`, `psycopg[binary,pool]`, `certifi`), using the versions currently tested in the project venv; do not add `requests`/`pandas` or any other package. Verify: the file contains exactly those four `==` lines and `python -m pip install -r requirements.txt` plus an import smoke test (`python -c "import app"`) succeed.

## 3. Documentation

- [ ] 3.1 Extend the README "Deployment notes" with the FPS.ms c.pico procedure: Container Python 3.12 (free), panel variables `DATABASE_URL` + `ETF_API_TRUST_PROXY=true` (max 8 custom vars; `SERVER_PORT` is injected, never set), the minimal upload set (D5) and exclusions (`.env`, root helper scripts, `.venv`), daily-renewal/random-subdomain caveats, and the BlackRock-cold-load upgrade trigger. Verify: the documented local command `python app.py` and example `curl` checks run as written.

## 4. FPS.ms deployment and validation

- [ ] 4.1 Pre-flight: confirm the target Aiven PostgreSQL already has `db/schema.sql` applied (re-running the idempotent schema is acceptable) and that the pinned versions resolve for Python 3.12. Verify: `psql "$DATABASE_URL" -c '\dt'` lists the seven tables.
- [ ] 4.2 Create the FPS.ms Container (Python, 3.12, c.pico free), set the two panel variables from D4, and upload the D5 minimal file set. Verify: the Files listing shows no `.env` or secret, and Startup keeps the defaults `app.py` / `requirements.txt`.
- [ ] 4.3 Start the server from the Console and verify from the log plus the Public URL: pinned `Successfully installed` versions, Uvicorn bound to `0.0.0.0:$SERVER_PORT`, `GET /` → `200`, `GET /health` → `200`. If `/health` reports the database unconfigured/unreachable, resolve the Aiven allowed-IP gate (add observed egress or consciously leave public access) before continuing — verify afterwards via `GET /catalog` → `200`.
- [ ] 4.4 Smoke-test one endpoint per provider through the Public URL (`/etf/IE00B4L5Y983`, `/amundi/LU1681043599`, `/blackrock/IE00B4L5Y983`) and repeat one request. Verify: first responses follow the existing contracts and the repeat carries `X-Data-Source: cache`.
- [ ] 4.5 Restart resilience and c.pico envelope: restart the Container, re-check `GET /health`, then make a cold `GET /blackrock/{identifier}` request and observe peak memory in the usage graphs; record the observed peak in the deployment notes. Verify: the process stays alive and answers subsequent requests. If it is OOM-killed, first retry with config-only tuning within the 8-variable budget (e.g. `ETF_API_SCRAPE_CONCURRENCY`, `DB_POOL_MAX`); if it still OOMs, STOP and report the paid-plan upgrade trigger instead of marking this change complete.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result: `openspec/specs/fps-ms-deployment/spec.md` exists and the provider specs are unchanged.
