"""Fetch pinned public ONNX assets with per-file hashes; never runs during queries."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess


def download(directory):
    spec = json.loads(Path(__file__).with_name("model_source.json").read_text("utf-8"))
    target = Path(directory) / "verified"
    target.mkdir(parents=True, exist_ok=True)
    curl = shutil.which("curl.exe") or shutil.which("curl")
    for name, expected in spec["files"].items():
        path = target / name
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == expected:
            continue
        if not curl:
            raise RuntimeError("curl_required_to_prepare_pinned_model")
        completed = False
        for host in ["huggingface.co", "hf-mirror.com"]:
            url = f"https://{host}/{spec['repository']}/resolve/{spec['revision']}/{name}?download=true"
            partial = target / (name + ".part")
            # Routing change is local to this curl process; TLS remains verified.
            result = subprocess.run(
                [
                    curl,
                    "--noproxy",
                    "*",
                    "--fail",
                    "--location",
                    "--connect-timeout",
                    "8",
                    "--max-time",
                    "90",
                    "--silent",
                    "--show-error",
                    "--output",
                    str(partial),
                    url,
                ],
                capture_output=True,
                timeout=100,
            )
            if (
                result.returncode == 0
                and partial.exists()
                and hashlib.sha256(partial.read_bytes()).hexdigest() == expected
            ):
                partial.replace(path)
                completed = True
                break
        if not completed:
            raise RuntimeError("pinned_model_download_failed:" + name)
    return target
