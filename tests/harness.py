import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

import httpx


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def server(hooks=True, gateway_port=None):
    with tempfile.TemporaryDirectory() as folder:
        admin = secrets.token_urlsafe(36)
        gateway, control = gateway_port or port(), port()
        url = f"http://127.0.0.1:{gateway}"
        env = dict(
            os.environ,
            HOST="127.0.0.1",
            PORT=str(gateway),
            CONTROL_PORT=str(control),
            ADMIN_TOKEN=admin,
            MODE="mock",
            ENABLE_EVAL_HOOKS=str(hooks),
            DATA_DIR=folder,
            PYTHON_DOTENV_DISABLED="1",
            GLOBAL_BUDGET_INR="200",
            USD_INR="85",
            OPENAI_API_KEY="",
            GROQ_API_KEY="",
        )
        process = subprocess.Popen(
            [sys.executable, "run.py", "--stop-on-eof"], env=env, stdin=subprocess.PIPE
        )
        try:
            with httpx.Client(base_url=url, trust_env=False, timeout=20) as c:
                for _ in range(120):
                    if process.poll() is not None:
                        raise RuntimeError("Test server exited during startup")
                    try:
                        health = c.get("/healthz", timeout=0.5)
                        if health.is_success and health.json()["mode"] == "mock":
                            c.get("/api/admin", headers={"Authorization": "Bearer " + admin}).raise_for_status()
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.2)
                else:
                    raise RuntimeError("startup timeout")
                yield c, admin
        finally:
            process.stdin.close()
            process.wait(timeout=35)
