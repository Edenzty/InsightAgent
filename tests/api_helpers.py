"""Bounded polling for local FastAPI jobs, including a cold first import."""

import time

import pytest


def await_run(client, rid, headers=None):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        response = client.get("/api/runs/" + rid, headers=headers)
        response.raise_for_status()
        run = response.json()
        if run["status"] not in {"QUEUED", "RUNNING"}:
            return run
        time.sleep(0.1)
    pytest.fail(f"{rid} did not finish within 30 seconds")
