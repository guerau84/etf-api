#!/usr/bin/env python3
"""
app - root entrypoint for FPS.ms Containers (and local runs).

FPS.ms runs `app.py` from the main folder and forwards the Public URL to
`0.0.0.0:$SERVER_PORT`. The FastAPI application itself lives in `src/api.py`;
the modules in `src/` import each other by bare name, so `src/` is put on
`sys.path` here (mirroring `uvicorn api:app --app-dir src` and the tests).

Run locally:
    python app.py                 # listens on 0.0.0.0:8000
    SERVER_PORT=9000 python app.py

Importing this module only re-exports the application object (`app`) - no
server starts and no port is bound; that happens solely under `__main__`.
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from api import app  # noqa: E402  (needs src/ on sys.path first)


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("SERVER_PORT") or 8000)
    # Passing the app object means a single worker process: the rate limiter
    # and the in-memory caches are per process.
    uvicorn.run(app, host="0.0.0.0", port=port)
