"""Offline CMRC checks. An HTTP stub supplies all model output."""

import hashlib
import json

import httpx
import pytest

from insight_agent import answer_benchmark as bench
from insight_agent.public_benchmark import build_cases


def test_failed_anchor_keeps_selection_separate_from_verified_evidence():
    chunks = [
        {"text": "甲地区处理时间为 24 小时。", "chunk_id": "passage1"},
        {"text": "乙地区 12 小时，复核为 12 小时。", "chunk_id": "passage2"},
    ]
    rejected = bench.assess_output(
        {"source": 2, "answer": "12 小时"}, chunks, True, ["12 小时"], "passage2"
    )
    assert rejected["selected_passage"] == "passage2"
    assert rejected["source_index"] == 2 and rejected["verbatim_match"] == "multiple"
    assert rejected["citation_status"] == "anchor_rejected"
    assert rejected["exact_match"] and rejected["cited_passage"] is None
    assert not rejected["grounded_exact"] and rejected["quote"] is None
    absent = bench.assess_output(
        {"source": 1, "answer": "２４小时"}, chunks, True, ["24 小时"], "passage1"
    )
    assert absent["exact_match"] and absent["verbatim_match"] == "absent"
    assert not absent["verifiable_quote"]
    invalid = bench.assess_output(
        {"source": True, "answer": "24 小时"}, chunks, True, ["24 小时"], "passage1"
    )
    assert invalid["selected_passage"] is None and invalid["source_index"] is None
    assert invalid["citation_status"] == "invalid_source_index"
    copied = bench.assess_output(
        {"source": 1, "answer": "24 小时", "quote": "甲地区处理时间为两天。"},
        chunks,
        False,
        ["24 小时"],
        "passage1",
    )
    assert copied["submitted_quote"] == "甲地区处理时间为两天。"
    assert (
        copied["quote"] is None
        and copied["citation_status"] == "quote_not_in_selected_passage"
    )
    valid = bench.assess_output(
        {"source": 1, "answer": "24 小时"}, chunks, True, ["24 小时"], "passage1"
    )
    assert valid["verbatim_match"] == "unique" and valid["grounded_exact"]


@pytest.fixture
def experiment(tmp_path, monkeypatch):
    pa = pytest.importorskip("pyarrow")
    parquet = pytest.importorskip("pyarrow.parquet")
    dataset = tmp_path / "mini.parquet"
    inputs = [
        {
            "id": "Q" + str(i),
            "question": "地点" + str(i) + "的办理时长？",
            "context": "时限为24小时，地点" + str(i),
            "answers": {"text": ["24小时"], "answer_start": [3]},
        }
        for i in range(3)
    ]
    parquet.write_table(pa.Table.from_pylist(inputs), dataset)
    chunks, cases = build_cases(inputs, 3)
    retrieval = tmp_path / "top.json"
    selected = [c["chunk_id"] for c in chunks]
    result = {
        "cases": 3,
        "source_sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
        "rows": [
            {
                **case,
                "modes": {
                    "bm25": {
                        "top5": [case["gold"]]
                        + [k for k in selected if k != case["gold"]]
                    }
                },
            }
            for case in cases
        ],
    }
    retrieval.write_text(json.dumps(result), encoding="utf-8")
    output = tmp_path / "new.json"
    state = {"queries": [], "digest": "weights-a"}

    def serve(request):
        assert request.url.host == "127.0.0.1"
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"model": "offline", "size": 300, "digest": state["digest"]}
                    ]
                },
            )
        assert request.url.path == "/api/chat"
        body = json.loads(request.content)
        item = json.loads(body["messages"][-1]["content"])
        state["queries"].append((item["question"], "passages" in item))
        if state.get("interrupt") == len(state["queries"]):
            raise KeyboardInterrupt
        if state.get("fail") == len(state["queries"]):
            return httpx.Response(503)
        if state.get("bad_shape") == len(state["queries"]):
            return httpx.Response(200, json={"message": {"content": None}})
        answer = {"answer": "24小时", "source": 1, "quote": "时限为24小时"}
        return httpx.Response(200, json={"message": {"content": json.dumps(answer)}})

    real = httpx.Client
    monkeypatch.setattr(
        bench.httpx,
        "Client",
        lambda **kw: real(transport=httpx.MockTransport(serve), **kw),
    )

    def run(count=3, anchored=False, **kw):
        return bench.evaluate(
            dataset, retrieval, output, "offline", count, anchored, **kw
        )

    return run, state, output, retrieval


def test_resume_after_one_condition_never_repeats_completed_work(experiment):
    run, state, output, _ = experiment
    previous = output.with_suffix(".tmp")
    previous.write_text("unrelated")
    state["interrupt"] = 2
    with pytest.raises(KeyboardInterrupt):
        run()
    checkpoint = json.loads(output.read_bytes())
    assert len(checkpoint["rows"]) == 1
    assert set(checkpoint["rows"][0]["conditions"]) == {"direct"}
    assert checkpoint["summary"]["retrieved"]["completed"] == 0
    assert previous.read_text() == "unrelated"
    resumed = run(resume=True)
    calls = state["queries"]
    assert len(calls) == 7 and calls[1] == calls[2] and calls.count(calls[0]) == 1
    assert resumed["summary"]["retrieved"]["grounded_exact_answers"] == 3
    frozen = output.read_bytes()
    run(resume=True)
    assert len(calls) == 7 and output.read_bytes() == frozen
    with pytest.raises(FileExistsError):
        run()
    assert output.read_bytes() == frozen


def test_resume_rejects_mismatch_and_modified_checkpoint(experiment):
    run, state, output, retrieval = experiment
    run(anchored=True)
    frozen = output.read_bytes()
    for changed in [dict(count=2, anchored=True), dict(anchored=False)]:
        with pytest.raises(ValueError):
            run(resume=True, **changed)
    state["digest"] = "weights-b"
    with pytest.raises(ValueError):
        run(anchored=True, resume=True)
    state["digest"] = "weights-a"
    retrieval.write_bytes(retrieval.read_bytes() + b" ")
    with pytest.raises(ValueError):
        run(anchored=True, resume=True)
    retrieval.write_bytes(retrieval.read_bytes()[:-1])
    assert output.read_bytes() == frozen
    tampered = json.loads(frozen)
    tampered["rows"][0]["conditions"]["anchored"]["answer"] = "not the recorded answer"
    output.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError):
        run(anchored=True, resume=True)
    assert len(state["queries"]) == 3


def test_retry_is_explicit_and_keeps_error_history(experiment):
    run, state, output, _ = experiment
    state["fail"] = 2
    first = run(anchored=True)
    assert first["summary"]["anchored"]["request_or_parse_errors"] == 1
    run(anchored=True, resume=True)
    assert len(state["queries"]) == 3
    last = run(anchored=True, resume=True, retry_errors=True, timeout_seconds=240)
    assert len(state["queries"]) == 4 and state["queries"][1] == state["queries"][3]
    assert last["summary"]["anchored"]["request_or_parse_errors"] == 0
    row = json.loads(output.read_bytes())["rows"][1]["conditions"]["anchored"]
    assert row["prior_errors"][0]["error"] == "HTTPStatusError"
    assert row["grounded_exact"] and row["source_index"] == 1
    assert (
        row["timeout_seconds"] == 240
        and row["prior_errors"][0]["timeout_seconds"] == 60
    )


def test_output_lock_and_input_integrity(experiment):
    from filelock import FileLock

    run, state, output, retrieval = experiment
    with pytest.raises(ValueError, match="timeout"):
        run(timeout_seconds=0)
    with pytest.raises(FileNotFoundError):
        run(resume=True)
    with pytest.raises(ValueError):
        run(retry_errors=True)
    with FileLock(str(output) + ".lock"):
        with pytest.raises(RuntimeError, match="already in use"):
            run()
    altered = json.loads(retrieval.read_bytes())
    altered["rows"][0]["gold"] = altered["rows"][1]["gold"]
    retrieval.write_text(json.dumps(altered), encoding="utf-8")
    with pytest.raises(ValueError, match="gold"):
        run()
    assert not output.exists() and not state["queries"]


def test_malformed_envelope_is_counted_without_stopping_other_cases(experiment):
    run, state, output, _ = experiment
    state["bad_shape"] = 1
    report = run(anchored=True)
    assert report["summary"]["anchored"]["completed"] == 3
    assert report["summary"]["anchored"]["request_or_parse_errors"] == 1
    assert report["rows"][0]["conditions"]["anchored"]["error"] == "ValueError"
    assert len(state["queries"]) == 3
    saved = b'{"rows":[]}'
    output.write_bytes(saved)
    with pytest.raises(ValueError, match="legacy"):
        run(anchored=True, resume=True)
    assert output.read_bytes() == saved and len(state["queries"]) == 3
