# Tasks

## 1. Store layer

- [x] 1.1 Add `list_catalog(q=None)` to `src/postgres_store.py`: `UNION ALL` over `etfs`, `amundi_snapshots` and `blackrock_snapshots` (JSONB `data->>'ticker'`/`data->>'name'` for the snapshot tables), aggregated per ISIN with distinct `sources`, most-recent-non-null `ticker`/`name`, `q` applied after deduplication, ISIN-ascending order, and the module's existing `0`/`-1` error contract — verified by the store tests in 1.2 passing.
- [x] 1.2 Add store tests in `tests/test_postgres_store.py` covering three-source deduplication and `sources` aggregation, JSONB ticker/name extraction, most-recent-wins, `null` ticker, `q` filtering without losing sources, empty result, and failure return — verified by `pytest tests/test_postgres_store.py -k catalog` passing.

## 2. Service and API layers

- [x] 2.1 Add `api_service.list_catalog(q=None)` translating unconfigured-database and `-1` store results into `DatabaseUnavailableError`, mirroring `get_history` — verified by the API tests in 2.3 passing.
- [x] 2.2 Add the `GET /catalog` handler in `src/api.py` returning `{count, etfs}` and list `/catalog` in the root endpoint index — verified by `GET /` showing the new route in its `endpoints`.
- [x] 2.3 Add API tests in `tests/test_api.py` covering `200` shape and ordering, empty catalog, `503` when the database is not configured or unavailable, `q` filtering, and that no upstream source is called — verified by `pytest tests/test_api.py -k catalog` passing.

## 3. Documentation and verification

- [x] 3.1 Document `GET /catalog` in `README.md` (endpoint table row and a `curl` example with `q`) — verified by running the documented command against a local instance.
- [x] 3.2 Run the full test suite and `openspec validate add-etf-catalog`, then smoke-test `GET /catalog` against a configured database — verified by `pytest` and validation passing with no regressions in the existing detail/history endpoints.
