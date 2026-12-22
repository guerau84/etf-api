# fps-ms-deployment Specification

## Purpose

Define how the existing ETF Data API must run on FPS.ms: started from the root `app.py` entrypoint on the platform-injected port, configured by panel environment variables, and stable within the free c.pico plan's resource envelope, without changing any endpoint behavior.

## Requirements

### Requirement: Root entrypoint starts the existing API

The system SHALL serve the existing FastAPI application — with unchanged routes and responses — when FPS.ms executes `python app.py` from the main folder. Importing `app.py` as a module MUST NOT start a server or bind a port.

#### Scenario: Platform starts the service from the root entrypoint

- **GIVEN** the repository main folder is the FPS.ms Container main folder
- **WHEN** FPS.ms starts the server by running `app.py`
- **THEN** `GET /` on the Public URL responds `200` with the existing service-info payload

#### Scenario: Importing the entrypoint has no side effects

- **WHEN** `app.py` is imported by a test or tool process
- **THEN** no port is bound and no server loop starts

### Requirement: Port and address binding

When run as the platform entrypoint, the service SHALL listen on `0.0.0.0` on the port given by the `SERVER_PORT` environment variable that FPS.ms injects, falling back to `8000` when `SERVER_PORT` is unset (local runs). It MUST run as a single worker process.

#### Scenario: Port injected by FPS.ms

- **GIVEN** `SERVER_PORT` is set by FPS.ms
- **WHEN** the service starts via `app.py`
- **THEN** it listens on `0.0.0.0:$SERVER_PORT` and answers on the Public URL

#### Scenario: Local run without SERVER_PORT

- **WHEN** `app.py` is run locally with `SERVER_PORT` unset
- **THEN** it listens on `0.0.0.0:8000`

### Requirement: Deterministic minimal dependency install

The root `requirements.txt` SHALL pin exact (`==`) versions for every runtime dependency the service imports, and SHALL NOT include dependencies of the non-API root helper scripts. A container restart MUST reinstall the same versions and start successfully.

#### Scenario: Restart reinstalls the same versions

- **WHEN** the FPS.ms Container restarts and reinstalls from `requirements.txt`
- **THEN** the installed versions match the pinned ones and the service starts

#### Scenario: Helper-script dependencies are absent but harmless

- **GIVEN** only the pinned runtime dependencies are installed
- **WHEN** the service starts via `app.py`
- **THEN** it serves normally without `requests` or `pandas` being installed

### Requirement: Environment-based configuration within free-plan limits

Deployment configuration SHALL be supplied through FPS.ms panel environment variables — at most the 8 custom variables allowed on the free plan — and secrets such as `DATABASE_URL` MUST NOT be committed to the repository or hardcoded. `SERVER_PORT` is platform-injected and MUST NOT be defined by the user.

#### Scenario: Database configured from the panel

- **GIVEN** `DATABASE_URL` is set in the FPS.ms Environment tab and no `.env` file is deployed
- **WHEN** the service starts
- **THEN** `GET /health` reports the database as configured
- **AND** `GET /catalog` is served from PostgreSQL instead of returning `503` for missing configuration

#### Scenario: Secret only in panel variables

- **WHEN** the deployed files are inspected
- **THEN** no database credential appears in any committed file

### Requirement: Real client IP behind the FPS.ms proxy

FPS.ms terminates HTTPS and forwards plain HTTP, so the deployment SHALL run with `ETF_API_TRUST_PROXY=true` and the rate limiter SHALL key requests by the first `X-Forwarded-For` client IP rather than the shared proxy address.

#### Scenario: Two clients do not share one rate-limit bucket

- **GIVEN** `ETF_API_TRUST_PROXY=true` and two clients arrive through the FPS.ms proxy with different `X-Forwarded-For` values
- **WHEN** the first client exceeds the per-minute limit
- **THEN** it receives `429`
- **AND** the second client is not rate-limited by the first client's hits

### Requirement: Database outage does not stop the deployed service

The deployed service SHALL start and keep serving live (cache-miss) detail requests when `DATABASE_URL` is missing or PostgreSQL is unreachable, consistent with the existing best-effort persistence contract. It MUST NOT crash on startup because of the database.

#### Scenario: Startup without DATABASE_URL

- **WHEN** the service starts via `app.py` with no database configured
- **THEN** `GET /` and `GET /health` respond `200`, with `/health` reporting the database as not configured
- **AND** `GET /catalog` responds `503`

#### Scenario: Cached data survives a container restart

- **GIVEN** a snapshot was persisted to PostgreSQL before a restart
- **WHEN** the same ETF is requested after the restart
- **THEN** it is served with `X-Data-Source: cache` from PostgreSQL

### Requirement: Stability within the c.pico free-plan envelope

The deployed service SHALL start and serve `/`, `/health`, `/docs` and cache-hit detail requests within the c.pico limits (128MB RAM, 250MB SSD) without being killed, and a cold-cache request that triggers a provider catalog load MUST NOT crash the process.

#### Scenario: Cold start within limits

- **WHEN** the Container starts on c.pico and the installed packages plus application are measured
- **THEN** the process stays running and answers `GET /health` with `200`

#### Scenario: Cold BlackRock catalog load stays alive

- **WHEN** the first `GET /blackrock/{identifier}` request after a restart triggers a catalog download and parse
- **THEN** the response follows the existing BlackRock error/response contract
- **AND** the process remains alive for subsequent requests (no OOM kill)
