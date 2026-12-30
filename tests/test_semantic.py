import json
from pathlib import Path
import numpy as np
import pytest
from insight_agent.semantic import Retriever
from insight_agent.store import Store, Problem


class DummyEncoder:
    ready = True
    fingerprint = "explicit-test-double-v1"
    manifest = {"model": "unit-test-double"}

    def __init__(self):
        self.calls = []

    def encode(self, texts, query=False):
        self.calls.append((len(texts), query))
        result = []
        for text in texts:
            if any(word in text for word in ["身份", "证明我是谁"]):
                result.append([1, 0, 0])
            elif any(word in text for word in ["库存", "商品数量"]):
                result.append([0, 1, 0])
            else:
                result.append([0, 0, 1])
        return np.asarray(result, dtype=np.float32)


@pytest.fixture
def environment(tmp_path):
    store = Store(tmp_path / "retrieval.sqlite3", seed=False)
    for did, title, body in [
        (
            "identity",
            "身份凭据",
            "# 身份凭据\n## 有效期\n身份令牌过期要重新取得有效凭据。",
        ),
        ("stock", "库存管理", "# 库存管理\n## 可售数量\n库存不足时不能继续下单。"),
        ("other", "其他资料", "# 其他资料\n## 内容\n普通的其他知识片段。"),
    ]:
        store.stage(did, title, body)
        store.publish(did, 1, None)
    encoder = DummyEncoder()
    return store, encoder, Retriever(store, encoder)


def test_real_rrf_math_and_semantic_only_paraphrase(environment):
    store, encoder, retriever = environment
    snapshot = store.snapshot()
    question = "证明我是谁的东西失效了"
    assert not retriever.retrieve(snapshot, question, "bm25")["results"]
    hybrid = retriever.retrieve(snapshot, question, "hybrid")
    top = hybrid["results"][0]
    assert top["document_id"] == "identity" and top["bm25_rank"] is None
    assert top["score"] == pytest.approx(1 / 61)
    assert top["vector_score"] == pytest.approx(1)
    assert hybrid["evidence_gate"]


def test_vectors_persist_across_retriever_instances_and_model_fingerprint(environment):
    store, encoder, retriever = environment
    snapshot = store.snapshot()
    assert retriever.retrieve(snapshot, "身份认证", "vector")["new_vectors"] == 3
    again = Retriever(Store(store.path, seed=False), encoder)
    assert again.retrieve(snapshot, "身份认证", "vector")["new_vectors"] == 0
    encoder.fingerprint = "explicit-test-double-v2"
    assert again.retrieve(snapshot, "身份认证", "vector")["new_vectors"] == 3


def test_filter_happens_before_ranking_and_snapshot_versions_do_not_mix(environment):
    store, encoder, retriever = environment
    old = store.snapshot()
    result = retriever.retrieve(old, "身份", "hybrid", document_ids=["stock"])
    assert {c["document_id"] for c in result["results"]} == {"stock"}
    rev = store.stage(
        "identity", "新版身份说明", "# 新版\n## 新条件\n新的身份条件与旧版不同。"
    )
    store.publish("identity", rev["revision"], 1)
    newer = store.snapshot()
    assert newer["id"] != old["id"]
    assert all(
        c["revision"] == 1
        for c in retriever.retrieve(old, "身份", "vector")["results"]
        if c["document_id"] == "identity"
    )
    assert all(
        c["revision"] == 2
        for c in retriever.retrieve(newer, "身份", "vector")["results"]
        if c["document_id"] == "identity"
    )


def test_missing_semantic_model_is_explicit_not_fake_vectors(tmp_path):
    retriever = Retriever(Store(tmp_path / "empty.sqlite3", seed=False))
    with pytest.raises(Problem, match="semantic_model_not_ready"):
        retriever.retrieve({"id": "S-empty", "chunks": []}, "问题", "hybrid")
    assert (
        retriever.retrieve({"id": "S-empty", "chunks": []}, "问题", "bm25")["results"]
        == []
    )


def test_frozen_benchmark_has_section_labels_and_a_disjoint_split(environment):
    from insight_agent import benchmark

    path = Path(benchmark.__file__).with_name("benchmark_cases.json")
    cases = json.loads(path.read_text("utf-8"))["cases"]
    assert sum(c["split"] == "dev" for c in cases) == 20
    assert sum(c["split"] == "test" for c in cases) == 40
    assert len({c["id"] for c in cases}) == len(cases)
    dev = {c["question"] for c in cases if c["split"] == "dev"}
    test = {c["question"] for c in cases if c["split"] == "test"}
    assert not dev & test
    assert all(c["gold"] or not c["relevant"] for c in cases)


def test_rerank_never_adds_a_candidate_or_changes_the_gate(environment):
    from insight_agent.benchmark import rerank

    store, _, engine = environment
    snapshot = store.snapshot()
    for q in ("证明我是谁的东西失效了", "身份凭据库存", "库存不足时不能继续下单"):
        original = engine.retrieve(snapshot, q, "bm25", limit=10)
        after = rerank(engine, snapshot, q)
        assert after["evidence_gate"] == original["evidence_gate"]
        assert after["candidate_ids"] == [c["chunk_id"] for c in original["results"]]
        assert {c["chunk_id"] for c in after["results"]} <= set(after["candidate_ids"])
        assert len(after["results"]) == min(5, len(original["results"]))
        for i, c in enumerate(after["results"], 1):
            assert c["rank"] == i and c["vector_score"] == c["score"]
            assert c["chunk_id"] == after["candidate_ids"][c["bm25_rank"] - 1]


def test_rerank_is_opt_in_and_uses_paired_positive_rows(tmp_path):
    from insight_agent.benchmark import benchmark

    normal = benchmark(tmp_path / "normal", DummyEncoder(), "dev")
    assert "rerank" not in normal["summary"]
    comparison = benchmark(
        tmp_path / "comparison", DummyEncoder(), "dev", compare_rerank=True
    )
    assert (
        comparison["summary"]["rerank"]["negative_false_accepts"]
        == normal["summary"]["bm25"]["negative_false_accepts"]
    )
    for result in comparison["rerank_vs_bm25"].values():
        assert (
            len(result["improved"]) + len(result["regressed"]) + result["unchanged"]
            == comparison["positive_cases"]
        )
