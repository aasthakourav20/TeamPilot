"""The hosted OpenAI-compatible provider (LLM_PROVIDER=openai), against a fake HTTP server.

No real API is contacted: requests go to an httpx.MockTransport.
"""

import dataclasses
import json
import math

import httpx
import pytest
from fastapi.testclient import TestClient

from app import agent, llm, main
from app.rag import retrieval as rag
from app.config import settings

API = dataclasses.replace(settings, llm_provider="openai", llm_api_key="test-key",
                          llm_base_url="https://api.example/v1", chat_model="chat-x",
                          embed_model="embed-x")


@pytest.fixture
def api(monkeypatch):
    """Switch to the hosted provider; returns (requests seen, list of responses to play back)."""
    seen, replies = [], []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        status, body = replies.pop(0)
        return httpx.Response(status, json=body)

    for mod in (llm, rag, agent, main):
        monkeypatch.setattr(mod, "settings", API)
    monkeypatch.setattr(llm, "_api", httpx.Client(base_url=API.llm_base_url, transport=httpx.MockTransport(handler),
                                                  headers={"Authorization": "Bearer test-key"}))
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setitem(main._health_cache, "value", None)
    return seen, replies


def answer(text):
    return 200, {"choices": [{"message": {"role": "assistant", "content": text}}]}


def test_tool_ids_pair_and_provider_extras_survive(api, ids):
    seen, replies = api
    extra = {"google": {"thought_signature": "sig-1"}}
    replies += [
        (200, {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "abc", "type": "function", "extra_content": extra,
             "function": {"name": "run_sql", "arguments": '{"query": "SELECT count(*) AS n FROM employees"}'}}]}}]}),
        answer("80 people."),
    ]
    out = agent.run_agent_collect("How many employees?", ids["Karthik Reddy"])
    assert out["answer"] == "80 people." and not out["error"]

    second = json.loads(seen[1].content)
    assert seen[1].url.path == "/v1/chat/completions" and second["model"] == "chat-x"
    assert seen[1].headers["authorization"] == "Bearer test-key"
    call = next(m for m in second["messages"] if m.get("tool_calls"))["tool_calls"][0]
    assert call["id"] == "abc" and call["extra_content"] == extra
    tool = next(m for m in second["messages"] if m["role"] == "tool")
    assert tool["tool_call_id"] == "abc" and "80" in tool["content"]


def test_text_written_calls_get_paired_ids():
    msgs = [{"role": "user", "content": "q"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "a", "arguments": {"x": 1}}},
                {"function": {"name": "b", "arguments": {}}}]},
            {"role": "tool", "tool_name": "a", "content": "{}"},
            {"role": "tool", "tool_name": "b", "content": "{}"}]
    out = llm.to_openai_messages(msgs)
    ids = [c["id"] for c in out[1]["tool_calls"]]
    assert len(set(ids)) == 2 and [m["tool_call_id"] for m in out[2:]] == ids
    assert out[1]["tool_calls"][0]["function"]["arguments"] == '{"x": 1}'
    assert "tool_name" not in out[2]


def test_rate_limit_is_retried_then_succeeds(api):
    seen, replies = api
    replies += [(429, {"error": "slow down"}), answer("ok")]
    assert llm.OpenAICompatChat().chat([{"role": "user", "content": "hi"}], None)["content"] == "ok"
    assert len(seen) == 2


def test_bad_key_and_missing_key_give_clear_errors(api, monkeypatch):
    seen, replies = api
    replies.append((401, {"error": "invalid key"}))
    with pytest.raises(llm.LLMError, match="LLM_API_KEY"):
        llm.OpenAICompatChat().chat([{"role": "user", "content": "hi"}], None)
    monkeypatch.setattr(llm, "settings", dataclasses.replace(API, llm_api_key=""))
    with pytest.raises(llm.LLMError, match="not set"):
        llm.api_post("chat/completions", {})


def test_embeddings_are_ordered_and_fitted_to_768(api):
    seen, replies = api
    replies.append((200, {"data": [{"index": 1, "embedding": [0.0] * 3071 + [1.0]},
                                   {"index": 0, "embedding": [3.0, 4.0] + [0.0] * 3070}]}))
    a, b = rag.embed_documents(["first", "second"])
    assert len(a) == len(b) == 768
    assert a[:2] == pytest.approx([0.6, 0.8])            # index 0 first, rescaled to length 1
    assert json.loads(seen[0].content) == {"model": "embed-x", "input": ["first", "second"]}  # no nomic prefix
    with pytest.raises(rag.EmbeddingError):
        rag.fit_dim([1.0] * 512)
    assert math.isclose(sum(x * x for x in rag.fit_dim([2.0] * 1536)), 1.0)


def test_health_and_worker_readiness_need_only_a_key(api, monkeypatch):
    with TestClient(main.app) as c:
        h = c.get("/api/health").json()
    assert h["llm"] is True and h["llm_provider"] == "openai" and all(h["models"].values())
    assert rag.embedder_ready() is True
    monkeypatch.setattr(rag, "settings", dataclasses.replace(API, llm_api_key=""))
    assert rag.embedder_ready() is False
