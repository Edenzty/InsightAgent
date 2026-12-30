"""HTTP contract checks for the real ChatOpenAI adapter, with NO external model requests."""

import json
import time
from uuid import uuid4
import httpx
import pytest
import langchain_openai
from insight_agent.agent import Investigator, Settings
from insight_agent.usage import prices
from insight_agent.store import Store


def connect(monkeypatch, handler):
    original = langchain_openai.ChatOpenAI
    client = httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unit-test-placeholder-never-transmitted")

    def factory(**kwargs):
        assert kwargs["base_url"] == "https://api.deepseek.com"
        assert kwargs["timeout"] == 15 and kwargs["max_retries"] == 0
        assert kwargs["use_responses_api"] is False
        assert kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
        return original(**kwargs, http_client=client)

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", factory)
    return client


def task(tmp_path):
    store = Store(tmp_path / "sdk-contract.sqlite3")
    run = store.create_run(
        store.new_session()["id"], "HTTP 401身份认证怎么排查", "deepseek", uuid4().hex
    )
    return store, run


def response(message, tools=False):
    return httpx.Response(
        200,
        json={
            "id": "sdk-fixture",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": "deepseek-flash",
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "tool_calls" if tools else "stop",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
        },
    )


def test_sdk_serializes_tools_and_reads_usage_without_external_network(
    tmp_path, monkeypatch
):
    calls = []

    def handler(request):
        assert (
            request.url.host == "api.deepseek.com"
            and request.url.path == "/chat/completions"
        )
        body = json.loads(request.content)
        calls.append(body)
        assert body["model"] == "deepseek-flash"
        assert body["thinking"] == {"type": "disabled"}
        assert {x["function"]["name"] for x in body["tools"]} == {
            "get_conversation_context",
            "search_knowledge",
            "read_evidence",
        }
        step = len(calls)
        if step == 1:
            name, args = "get_conversation_context", {}
        elif step == 2:
            name, args = "search_knowledge", {"query": "HTTP 401身份认证"}
        elif step == 3:
            previous = json.loads(
                next(
                    m["content"]
                    for m in reversed(body["messages"])
                    if m["role"] == "tool"
                )
            )
            name, args = (
                "read_evidence",
                {"chunk_ids": [previous["results"][0]["chunk_id"]]},
            )
        else:
            evidence = json.loads(
                next(
                    m["content"]
                    for m in reversed(body["messages"])
                    if m["role"] == "tool"
                )
            )["chunks"][0]
            answer = {
                "decision": "answer",
                "summary": "已找到可核查资料",
                "claims": [
                    {
                        "text": evidence["text"],
                        "quote": evidence["text"],
                        "chunk_id": evidence["chunk_id"],
                    }
                ],
                "questions": [],
            }
            return response(
                {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)}
            )
        return response(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "fixture-" + str(step),
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(args, ensure_ascii=False),
                        },
                    }
                ],
            },
            True,
        )

    client = connect(monkeypatch, handler)
    try:
        store, run = task(tmp_path)
        result = Investigator(
            store, Settings(True, "deepseek-flash", prices("1.5", "5"))
        ).execute(run["id"])
        assert result["status"] == "SUCCEEDED", result["error"]
        assert len(calls) == 4 and store.budget()["used"] == 4
        assert result["result"]["tokens"] == {"input_tokens": 40, "output_tokens": 12}
        assert len(result["trace"]) == 3
        usage = store.usage(run["id"])
        assert usage["registered"] == usage["usage_count"] == usage["priced_count"] == 4
        assert float(usage["estimated_cny"]) == 0.00012
        assert len(usage["calls"]) == 7
        assert all(c["elapsed_ms"] >= 0 for c in usage["calls"])
    finally:
        client.close()


@pytest.mark.parametrize("code", [401, 429])
def test_http_failures_are_not_retried_or_disguised_as_success(
    tmp_path, monkeypatch, code
):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(
            code,
            json={
                "error": {
                    "message": "synthetic provider failure",
                    "type": "test",
                    "code": str(code),
                }
            },
        )

    client = connect(monkeypatch, handler)
    try:
        store, run = task(tmp_path)
        result = Investigator(store, Settings(True, "deepseek-flash")).execute(
            run["id"]
        )
        assert result["status"] == "FAILED" and result["result"] is None
        assert len(calls) == store.budget()["used"] == 1
    finally:
        client.close()


def test_transport_timeout_keeps_failed_state_and_attempt_budget(tmp_path, monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("synthetic timeout", request=request)

    client = connect(monkeypatch, handler)
    try:
        store, run = task(tmp_path)
        result = Investigator(store, Settings(True, "deepseek-flash")).execute(
            run["id"]
        )
        assert result["status"] == "FAILED" and result["result"] is None
        assert len(calls) == store.budget()["used"] == 1
        usage = store.usage(run["id"])
        assert usage["estimated_cny"] is None and usage["calls"][0]["status"] == "error"
    finally:
        client.close()


def test_exhausted_budget_blocks_sdk_transport_before_sending(tmp_path, monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        raise AssertionError("request must not be sent")

    client = connect(monkeypatch, handler)
    try:
        store, run = task(tmp_path)
        for _ in range(40):
            store.consume_model_attempt(run["id"])
        result = Investigator(store, Settings(True, "deepseek-flash")).execute(
            run["id"]
        )
        assert (
            result["status"] == "FAILED"
            and result["error"] == "shared_model_budget_exhausted"
        )
        assert calls == [] and store.budget()["used"] == 40
    finally:
        client.close()
