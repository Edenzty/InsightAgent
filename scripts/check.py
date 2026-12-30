"""Offline development checks. No writes to the workbench database."""

from importlib.metadata import version
import os
import tomllib
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def main():
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    for name in ("DEEPSEEK_API_KEY", "INSIGHT_MODEL"):
        env.pop(name, None)
    env.update(PYTHONUTF8="1", LANGSMITH_TRACING="false", HF_HUB_OFFLINE="1")

    def run(*args):
        print(">", *args, flush=True)
        subprocess.run(args, cwd=root, env=env, check=True)

    python = sys.executable
    run(python, "-m", "pip", "check")
    spec = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]
    if version(spec["name"]) != spec["version"]:
        raise SystemExit("Version mismatch. Reinstall the project.")
    run(python, "-m", "ruff", "check", "insight_agent", "scripts", "tests")
    run(python, "-m", "ruff", "format", "--check", "insight_agent", "scripts", "tests")
    run("node", "--check", "insight_agent/web/editor.js")
    run("node", "--check", "insight_agent/web/publications.js")
    run("node", "--check", "insight_agent/web/app.js")
    run(
        "node",
        "--test",
        "tests/usability.test.cjs",
        "tests/manual_pdf.test.mjs",
        "tests/revision.test.cjs",
    )
    run(python, "-m", "pytest", "-q")
    with TemporaryDirectory(prefix="insight-demo-") as work:
        run(python, "-m", "insight_agent", "demo", "--output", str(Path(work) / "demo"))


if __name__ == "__main__":
    main()
