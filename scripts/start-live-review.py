"""Open the existing acceptance database in a local workbench; startup sends no model request."""

import json
import os
import pathlib
import socket
import subprocess
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
PORT = 8783
with socket.socket() as probe:
    if probe.connect_ex(("127.0.0.1", PORT)) == 0:
        print(
            "Live acceptance workbench already has a listener: http://127.0.0.1:8783/"
        )
        raise SystemExit(0)
env = os.environ.copy()
env["INSIGHT_MODEL"] = "deepseek-flash"
env["PYTHONUTF8"] = "1"
runtime = ROOT / ".runtime"
database = ROOT / "data/live-acceptance/ACCEPT-20261201/live.sqlite3"
if not database.exists():
    raise RuntimeError(
        "No acceptance database; this launcher does not run evaluation automatically"
    )
runtime.mkdir(exist_ok=True)
args = [
    str(ROOT / ".venv/Scripts/python.exe"),
    "-m",
    "insight_agent",
    "serve",
    "--database",
    str(database),
    "--port",
    str(PORT),
    "--live",
    "--model-directory",
    str(ROOT / "data/models/bge-small-zh-v1.5"),
]
proc = subprocess.Popen(
    args,
    cwd=ROOT,
    env=env,
    stdout=open(runtime / "live-app.out.log", "a"),
    stderr=open(runtime / "live-app.err.log", "a"),
    creationflags=subprocess.CREATE_NO_WINDOW,
)
for _ in range(50):
    if proc.poll() is not None:
        raise RuntimeError(
            "Live review server exited; inspect .runtime/live-app.err.log"
        )
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{PORT}/api/config", timeout=1
        ) as response:
            config = json.load(response)
        if config.get("name") == "InsightAgent":
            break
    except Exception:
        time.sleep(0.4)
else:
    raise RuntimeError("Live review startup timeout")
state = {
    "pid": proc.pid,
    "port": PORT,
    "database": str(database),
    "model": "deepseek-flash",
    "live_enabled": True,
    "requests_used": config["budget"]["used"],
    "startup_model_requests": 0,
}
(runtime / "live-app.json").write_text(json.dumps(state), encoding="utf-8")
print(json.dumps(state))
