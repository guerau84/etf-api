"""Entrypoint tests for the root `app.py` shim used by FPS.ms.

The shim is exercised in real subprocesses because the behaviors under test
(no server on import, binding to $SERVER_PORT) only exist at process level.
"""
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    """Reserve an ephemeral port, then release it for the child process."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _child_env(port: int) -> dict:
    env = os.environ.copy()
    env["SERVER_PORT"] = str(port)
    # Keep the probe deterministic: no database, generous rate limit.
    env["DATABASE_URL"] = ""
    for pg_var in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE"):
        env[pg_var] = ""
    env["ETF_API_RATE_LIMIT"] = "1000"
    return env


def _popen_kwargs() -> dict:
    if os.name == "nt":
        # A new process group lets us send CTRL_BREAK_EVENT (graceful stop).
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {}


def _wait_for_health(url: str, timeout: float = 60.0) -> int:
    """Poll `url` until it answers; return the HTTP status."""
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                return response.status
        except (urllib.error.URLError, ConnectionError) as exc:
            last_error = exc
            time.sleep(0.25)
    pytest.fail(f"{url} did not answer within {timeout}s: {last_error}")


def _stop(proc: subprocess.Popen) -> bool:
    """Stop the child gracefully; return True if it had to be force-killed.

    Uvicorn re-raises the captured signal after shutting down, so the exit
    code is not 0; graceful shutdown is checked in the child's own log.
    """
    if proc.poll() is not None:
        return False
    if os.name == "nt":
        proc.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=15)
        return False
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=15)
        return True


def test_importing_app_starts_no_server():
    port = _free_port()
    # If the import started Uvicorn, this process would block on the port
    # and hit the timeout instead of exiting.
    result = subprocess.run(
        [sys.executable, "-c", "import app"],
        cwd=ROOT,
        env=_child_env(port),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    # Nothing was left listening on the port the import could have bound.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", port))


def test_app_serves_health_on_server_port_and_terminates():
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "app.py"],
        cwd=ROOT,
        env=_child_env(port),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        **_popen_kwargs(),
    )
    try:
        status = _wait_for_health(f"http://127.0.0.1:{port}/health")
    finally:
        force_killed = _stop(proc)
    output = proc.stdout.read()

    assert status == 200
    assert not force_killed
    assert "Application shutdown complete" in output
