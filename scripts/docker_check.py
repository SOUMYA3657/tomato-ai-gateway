"""Build and verify a disposable Compose project with no live credentials."""

import os
import secrets
import subprocess
import tempfile
import time
from pathlib import Path

import httpx

from scripts.verify import verify
from tests.harness import port


def wait_ready(client):
    for _ in range(90):
        try:
            r = client.get("/healthz", timeout=1)
            if r.is_success and r.json()["ready"] and r.json()["mode"] == "mock":
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise RuntimeError("Mock container did not become ready")


def main():
    with tempfile.TemporaryDirectory() as folder:
        env_file = Path(folder) / "mock.env"
        env_file.write_text(
            "MODE=mock\nENABLE_EVAL_HOOKS=true\nADMIN_TOKEN=" + secrets.token_hex(32) + "\n"
        )
        host_port = port()
        env = dict(os.environ, TOMATO_ENV_FILE=str(env_file), TOMATO_PORT=str(host_port))
        project = "tomato-test-" + secrets.token_hex(6)

        def compose(*args):
            subprocess.run(
                ["docker", "compose", "--env-file", str(env_file), "-p", project, *args],
                env=env, check=True,
            )

        compose("build", "--quiet")
        try:
            compose("up", "-d", "--no-build")
            with httpx.Client(
                base_url=f"http://127.0.0.1:{host_port}", trust_env=False, timeout=30
            ) as client:
                wait_ready(client)
                verify(client, "mock")
                key = client.post("/api/eval/team").raise_for_status().json()["api_key"]
                first = client.post("/api/refund/T101").raise_for_status().json()
                assert first["steps"][-1]["result"]["decision"] == "refunded"
                compose("restart")
                wait_ready(client)
                client.get("/v1/models", headers={"Authorization": "Bearer " + key}).raise_for_status()
                again = client.post("/api/refund/T101").raise_for_status().json()
                assert again["steps"][-1]["result"]["decision"] == "already_refunded"
                print("Restart preserved the trial key and refund decision")
        finally:
            compose("down", "--volumes")


if __name__ == "__main__":
    main()
