import pytest
from insight_agent.usage import prices
from insight_agent.store import Store


@pytest.mark.parametrize(
    "args", [(None, "2"), ("3", None), ("-1", "1"), ("nan", "1"), ("1e3", "2")]
)
def test_tariff_requires_a_pair_of_nonnegative_decimal_rates(args):
    with pytest.raises(ValueError):
        prices(*args)


def test_events_survive_restart_without_recounting_or_disclosing_text(tmp_path):
    store = Store(tmp_path / "usage.db")
    rid = store.create_run(
        store.new_session()["id"], "query", "deepseek", "test-pricing"
    )["id"]
    for attempt in [1, 2]:
        if attempt > 1:
            store.retry(rid, restart=True)
        assert store.claim_run(rid)
        for _ in range(201):
            store.progress(rid, attempt, "log", {})
        store.consume_model_attempt(rid)
        store.progress(
            rid,
            attempt,
            "model_started",
            {"provider": "deepseek", "rates": prices(str(attempt), "3")},
        )
        store.progress(
            rid,
            attempt,
            "model_output",
            {
                "content": "private example",
                "usage": {"input_tokens": 100, "output_tokens": 10},
            },
        )
        store.progress(rid, attempt, "model_finished", {"elapsed_ms": 123})
        store.fail(rid, "synthetic", [], attempt)
    measured = store.usage(rid)
    assert measured["estimated_cny"] == "0.00036"
    assert measured["registered"] == measured["usage_count"] == 2
    assert measured["input_tokens"] == 200 and measured["output_tokens"] == 20
    assert [c["attempt"] for c in measured["calls"]] == [1, 2]
    assert "private example" not in str(measured)
    store.consume_model_attempt(rid)
    assert store.usage(rid)["estimated_cny"] is None


def test_old_record_missing_tariff_or_timing_is_not_free(tmp_path):
    store = Store(tmp_path / "old.db")
    rid = store.create_run(
        store.new_session()["id"], "query", "deepseek", "legacy-meter"
    )["id"]
    assert store.claim_run(rid)
    store.consume_model_attempt(rid)
    store.progress(rid, 1, "model_started", {"provider": "deepseek"})
    store.progress(
        rid, 1, "model_output", {"usage": {"input_tokens": 15, "output_tokens": 3}}
    )
    store.progress(rid, 1, "model_finished", {})
    measured = store.usage(rid)
    assert measured["input_tokens"] == 15 and measured["estimated_cny"] is None
    assert measured["calls"][0]["elapsed_ms"] is None
