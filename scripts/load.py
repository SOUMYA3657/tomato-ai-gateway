"""Measure the full HTTP streaming path on loopback, excluding only a fixed 150 ms wait."""

import argparse
import asyncio
import json
import math
import os
import platform
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import aiohttp

from app import GATEWAY_LOOP, WindowsSocketLoop
from tests.harness import port


def gateway():
    from app import config as cfg
    from app import store

    cfg.URL = {
        p: "http://127.0.0.1:" + os.environ["FIXTURE_PORT"] + "/" + p
        for p in cfg.MODELS
    }
    store.init()
    with store.write():
        store.issue(store.create("load", 10000, 1000, 5000000), os.environ["TEST_KEY"])
    try:
        serve_local("app.gateway:app", cfg.PORT)
    finally:
        store.db.close()


def serve_local(app, port_number):
    import uvicorn

    stop = Path(os.environ["DATA_DIR"]) / "stop"
    server = uvicorn.Server(
        uvicorn.Config(
            app, host="127.0.0.1", port=port_number, log_level="error",
            access_log=False, loop=GATEWAY_LOOP,
        )
    )

    async def serve():
        task = asyncio.create_task(server.serve())
        while not task.done() and not stop.exists():
            await asyncio.sleep(0.2)
        server.should_exit = True
        await task

    asyncio.run(serve(), loop_factory=server.config.get_loop_factory())


async def bench(url, key):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
        # This fixture runs the gateway without control/worker heartbeats.
        # Its first health response can be 503. Wait for the socket, with a
        # short connect timeout so a cold Windows start cannot stall the run.
        for _ in range(90):
            try:
                async with client.get(url + "/healthz", timeout=0.5) as response:
                    if (await response.json())["mode"] == "live":
                        break
            except (aiohttp.ClientError, TimeoutError):
                await asyncio.sleep(0.2)
        else:
            raise RuntimeError("Fixture gateway failed to start")

        async def request(i):
            start = time.perf_counter()
            response = await client.post(
                url + "/v1/chat/completions",
                headers={"Authorization": "Bearer " + key},
                json={
                    "messages": [
                        {"role": "user", "content": "Explain caching in one sentence."}
                    ],
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "model": "groq" if i % 2 else "openai",
                },
            )
            text = await response.text()
            ms = (time.perf_counter() - start) * 1000
            response.raise_for_status()
            if not (
                text.endswith("data: [DONE]\n\n")
                and '"total_tokens":24' in text
                and '"error":' not in text
                and response.headers["x-tomato-provider"] == ("groq" if i % 2 else "openai")
            ):
                raise ValueError("Invalid SSE response or provider mismatch")
            return ms

        results = []
        errors = 0
        for i in range(6):
            batch = await asyncio.gather(
                *(request(j) for j in range(50)), return_exceptions=True
            )
            failures = [x for x in batch if isinstance(x, Exception)]
            errors += len(failures)
            if failures:
                raise RuntimeError(f"Batch {i} had {errors} failed streams") from failures[0]
            if i:
                results.extend(batch)
        results.sort()

        def pct(p):
            return round(results[math.ceil(len(results) * p) - 1], 2)

        return {
            "os": platform.system(),
            "python": platform.python_version(),
            "concurrency": 50,
            "warmup": 50,
            "errors": errors,
            "streams": len(results),
            "fixture_delay_ms": 150,
            "total_p95_ms": pct(0.95),
            "overhead_p50_ms": round(pct(0.5) - 150, 2),
            "overhead_p95_ms": round(pct(0.95) - 150, 2),
        }


def trial():
    with tempfile.TemporaryDirectory() as d:
        # Force test-only credentials and destinations, independent of the user's .env.
        env = dict(
            os.environ,
            ADMIN_TOKEN=secrets.token_hex(32),
            MODE="live",
            PORT=str(port()),
            FIXTURE_PORT=str(port()),
            DATA_DIR=d,
            PYTHON_DOTENV_DISABLED="1",
            TEST_KEY=secrets.token_hex(24),
            GROQ_API_KEY="fixture-groq",
            OPENAI_API_KEY="fixture-openai",
            GLOBAL_BUDGET_INR="2000",
        )
        children = []
        try:
            for role in ("fixture", "gateway"):
                children.append(subprocess.Popen(
                    [sys.executable, "-m", "scripts.load", role], env=env
                ))
            return asyncio.run(
                bench("http://127.0.0.1:" + env["PORT"], env["TEST_KEY"]),
                loop_factory=WindowsSocketLoop if sys.platform == "win32" else None,
            )
        finally:
            # Let both loops release their timers and the gateway close SQLite.
            (Path(d) / "stop").touch()
            for p in children:
                try:
                    p.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=1, help="Fresh runs with separate ledgers")
    parser.add_argument("--check", action="store_true", help="Fail if any p95 reaches 50 ms")
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    runs = []
    for i in range(args.trials):
        result = trial()
        runs.append(result)
        if args.trials > 1:
            print(f"Trial {i+1}: {result['overhead_p95_ms']:.2f} ms p95 overhead",
                  file=sys.stderr, flush=True)
    worst = max(r["overhead_p95_ms"] for r in runs)
    report = runs[0] if args.trials == 1 else {
        "trials": runs, "worst_overhead_p95_ms": worst,
        "all_below_50_ms": worst < 50,
    }
    print(json.dumps(report, indent=2))
    if args.check and worst >= 50:
        raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1:] == ["gateway"]:
        gateway()
    elif sys.argv[1:] == ["fixture"]:
        serve_local("tests.fixture:app", int(os.environ["FIXTURE_PORT"]))
    else:
        main()
