"""Start the local review service; never enables paid model calls."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insight_agent import __version__

ROOT = Path(__file__).resolve().parents[1]
PORT = 8782


def probe():
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/config", timeout=2) as r:
        return json.load(r)


def main():
    runtime = ROOT / ".runtime"
    runtime.mkdir(exist_ok=True)
    with socket.socket() as sock:
        occupied = sock.connect_ex(("127.0.0.1", PORT)) == 0
    if occupied:
        try:
            result = probe()
            if (
                result.get("name") == "InsightAgent"
                and result.get("version") == __version__
            ):
                print(
                    f"InsightAgent v{__version__} already running: http://127.0.0.1:{PORT}/"
                )
                return
        except Exception:
            pass
        raise RuntimeError(
            "Port 8782 occupied by another service; no process was stopped."
        )
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    python = ROOT / ".venv/Scripts/python.exe"
    args = [
        str(python),
        "-m",
        "insight_agent",
        "serve",
        "--database",
        str(ROOT / "data/insight-v3.sqlite3"),
        "--port",
        str(PORT),
    ]
    proc = subprocess.Popen(
        args,
        cwd=ROOT,
        env=env,
        stdout=open(runtime / "app.out.log", "a", encoding="utf-8"),
        stderr=open(runtime / "app.err.log", "a", encoding="utf-8"),
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    for _ in range(40):
        if proc.poll() is not None:
            raise RuntimeError("Service exited; inspect .runtime/app.err.log")
        try:
            result = probe()
            if result.get("version") == __version__:
                break
        except Exception:
            time.sleep(0.5)
    else:
        raise RuntimeError("Service startup timeout")
    state = {
        "pid": proc.pid,
        "port": PORT,
        "database": "data/insight-v3.sqlite3",
        "version": __version__,
        "url": f"http://127.0.0.1:{PORT}/",
        "live_enabled": False,
    }
    (runtime / "app.json").write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps(state))


if __name__ == "__main__":
    main()
