"""One command on Windows, Linux or Docker. Restart the container if a child fails."""

import os
import signal
import subprocess
import sys
import threading

from app import GATEWAY_LOOP
from app import config as cfg
from app import store


def main():
    cfg.check()
    from scripts.check_disk import check_disk

    check_disk(cfg.DATA)
    store.init()
    store.db.close()
    processes = []

    def stop(*args):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    # Windows terminate() kills only the supervisor. Test clients instead close
    # their pipe, allowing the supervisor to reap its own children on either OS.
    stopping = threading.Event()
    if sys.argv[1:] == ["--stop-on-eof"]:
        def watch_parent():
            sys.stdin.read()
            stopping.set()

        threading.Thread(target=watch_parent, daemon=True).start()
    try:
        common = [
            "uvicorn",
            "--no-access-log",
            "--log-level",
            "warning",
            "--no-proxy-headers",
        ]
        for args in [
            common
            + ["app.control:app", "--host", "127.0.0.1", "--port", str(cfg.CONTROL)],
            ["app.worker"],
            common
            + [
                "app.gateway:app",
                "--loop",
                GATEWAY_LOOP,
                "--host",
                os.getenv("HOST", "127.0.0.1"),
                "--port",
                str(cfg.PORT),
            ],
        ]:
            processes.append(subprocess.Popen([sys.executable, "-m", *args], stdin=subprocess.DEVNULL))
        print(f"Tomato | {cfg.MODE} | {cfg.BASE} | Ctrl+C to stop", flush=True)
        while all(p.poll() is None for p in processes):
            if stopping.wait(0.4):
                return
        raise SystemExit("Child exited, stopping platform.")
    except KeyboardInterrupt:
        pass
    finally:
        for p in processes:
            if p.poll() is None:
                p.terminate()
        for p in processes:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


if __name__ == "__main__":
    main()
