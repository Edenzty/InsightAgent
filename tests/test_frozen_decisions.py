"""Protect each previously passing development case. Keep holdout for separate audits."""

from insight_agent.decision_audit import evaluate


def test_no_new_decision_failures_on_fixed_development_cases():
    report = evaluate("dev")
    assert report["split"] == "dev"
    assert report["dataset_sha256"] == (
        "6716a330184ed35ef52c6a2780958895d08eda24ef6827183ec25889e68b911c"
    )
    assert report["snapshot_id"] == "S-70c9cc24f6773a95ca11"
    assert report["paid_requests"] == 0
    rows = report["rows"]
    assert len(rows) == len({row["id"] for row in rows}) == 20

    # R06 was already a miss in f7b3bd5. It may improve, but its run must complete.
    failures = [
        (r["id"], r["expected"], r["actual"], r["errors"], r["error"])
        for r in rows
        if r["actual"] == "failed"
        or r["error"]
        or (not r["passed"] and r["id"] != "R06")
    ]
    assert not failures, failures
