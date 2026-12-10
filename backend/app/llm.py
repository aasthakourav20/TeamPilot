"""Chat clients (local Ollama, or any OpenAI-compatible hosted API) + robust tool-call extraction.

Small models sometimes write the tool call into the message text instead of the
structured `tool_calls` field (e.g. `<tool_call>{...}</tool_call>` or a bare JSON
object). parse_tool_calls() accepts all of those.
"""

from __future__ import annotations

import json
import re
import time
from typing import Protocol

import httpx

from .config import settings


class LLMError(RuntimeError):
    """The model couldn't be reached or refused the request; the message is user-facing."""
    pass


class ChatModel(Protocol):
    """What the agent needs from a chat model: messages (+ tool specs) in, one assistant
    message out. Tests pass a scripted fake with the same shape.
    """
    def chat(self, messages: list[dict], tools: list[dict] | None) -> dict: ...


class OllamaChat:
    """Chat with a local Ollama server (LLM_PROVIDER=ollama)."""
    def __init__(self, model: str | None = None, url: str | None = None):
        """Defaults to CHAT_MODEL and OLLAMA_URL from settings."""
        self.model = model or settings.chat_model
        self.url = (url or settings.ollama_url).rstrip("/")
        self.client = httpx.Client(timeout=settings.llm_timeout_s)

    def chat(self, messages: list[dict], tools: list[dict] | None) -> dict:
        """One non-streaming /api/chat call. Low temperature keeps tool calls and SQL steady."""
        body = {"model": self.model, "messages": messages, "stream": False, "keep_alive": "30m",
                "options": {"temperature": 0.1, "num_ctx": settings.num_ctx}}
        if tools:
            body["tools"] = tools
        try:
            r = self.client.post(f"{self.url}/api/chat", json=body)
        except httpx.HTTPError as e:
            raise LLMError(f"Could not reach Ollama at {self.url}: {e}") from e
        if r.status_code == 404:
            raise LLMError(f"Model '{self.model}' not found in Ollama. Run: ollama pull {self.model}")
        if r.status_code >= 400:
            raise LLMError(f"Ollama error {r.status_code}: {r.text[:300]}")
        return r.json().get("message", {})


# --------------------------------------------------------------------------
# OpenAI-compatible hosted API (LLM_PROVIDER=openai): Gemini, OpenAI, OpenRouter, ...
# --------------------------------------------------------------------------
_api: httpx.Client | None = None
RETRY_STATUS = {429, 500, 502, 503, 504}


def api_post(path: str, body: dict, tries: int = 4) -> dict:
    """POST to LLM_BASE_URL/<path> with the API key. Retries rate limits and server errors."""
    global _api
    if not settings.llm_api_key:
        raise LLMError("LLM_API_KEY is not set. Put your API key in .env (see run.md) and restart.")
    if _api is None:
        _api = httpx.Client(base_url=settings.llm_base_url, timeout=settings.llm_timeout_s,
                            headers={"Authorization": f"Bearer {settings.llm_api_key}"})
    for attempt in range(tries):
        try:
            r = _api.post(path, json=body)
        except httpx.HTTPError as e:
            raise LLMError(f"Could not reach the model API at {settings.llm_base_url}: {e}") from e
        if r.status_code not in RETRY_STATUS or attempt == tries - 1:
            break
        try:
            wait = float(r.headers.get("retry-after", ""))
        except ValueError:
            wait = 2.0 ** (attempt + 1)
        time.sleep(min(wait, 20))
    if r.status_code in (401, 403):
        raise LLMError(f"The model API rejected LLM_API_KEY (HTTP {r.status_code}). Check the key in .env.")
    if r.status_code == 429:
        raise LLMError("The model API's rate limit was reached. Wait a minute and try again "
                       "(free tiers allow only a few requests per minute).")
    if r.status_code >= 400:
        raise LLMError(f"Model API error {r.status_code}: {r.text[:300]}")
    try:
        return r.json()
    except ValueError as e:
        raise LLMError(f"Model API returned invalid JSON: {r.text[:200]}") from e


def to_openai_messages(messages: list[dict]) -> list[dict]:
    """The agent's history is Ollama-style. OpenAI-style APIs also need an id pairing each
    tool result with its call, and the arguments as a JSON string."""
    out, pending = [], []
    for m in messages:
        if m["role"] == "assistant" and m.get("tool_calls"):
            calls = []
            for i, tc in enumerate(m["tool_calls"]):
                fn = tc.get("function") or {}
                args = fn.get("arguments", {})
                # Keep provider extras (e.g. Gemini's thought signature) that must be sent back.
                calls.append({**tc, "id": tc.get("id") or f"call_{len(out)}_{i}", "type": "function",
                              "function": {"name": fn.get("name"),
                                           "arguments": args if isinstance(args, str) else json.dumps(args)}})
            pending = [c["id"] for c in calls]
            out.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
        elif m["role"] == "tool":
            out.append({"role": "tool", "tool_call_id": pending.pop(0) if pending else "call_unpaired",
                        "content": m["content"]})
        else:
            out.append({"role": m["role"], "content": m["content"]})
    return out


class OpenAICompatChat:
    """Chat with any OpenAI-compatible API (Gemini, OpenAI, OpenRouter ...)."""
    def __init__(self, model: str | None = None):
        """Defaults to CHAT_MODEL from settings."""
        self.model = model or settings.chat_model

    def chat(self, messages: list[dict], tools: list[dict] | None) -> dict:
        """One chat/completions call, with the history converted to OpenAI's format."""
        body = {"model": self.model, "messages": to_openai_messages(messages), "temperature": 0.1}
        if tools:
            body["tools"] = tools
        data = api_post("chat/completions", body)
        try:
            return data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"Unexpected model API response: {str(data)[:300]}") from e


_TAGGED = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)
_FENCED = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def _coerce_args(args) -> dict:
    """Tool arguments as a dict, whether sent as a dict or a JSON string; else {}."""
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        try:
            v = json.loads(args)
            return v if isinstance(v, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def parse_tool_calls(message: dict, known: set[str]) -> list[tuple[str, dict]]:
    """Extract (tool name, arguments) pairs from a model reply.

    Uses the structured tool_calls field when present; otherwise looks for a
    call written as text (<tool_call> tags, a ```json block or bare JSON).
    Names not in `known` are ignored.
    """
    calls = []
    for tc in message.get("tool_calls") or []:
        fn = tc.get("function") or {}
        if fn.get("name"):
            calls.append((fn["name"], _coerce_args(fn.get("arguments"))))
    if calls:
        return calls
    text = (message.get("content") or "").strip()
    if not text:
        return []
    candidates = _TAGGED.findall(text) or _FENCED.findall(text)
    if not candidates and text.startswith("{") and text.endswith("}"):
        candidates = [text]
    for c in candidates:
        try:
            obj = json.loads(c)
        except json.JSONDecodeError:
            continue
        name = obj.get("name") or (obj.get("function") or {}).get("name")
        args = obj.get("arguments", obj.get("parameters", {}))
        if name in known:
            calls.append((name, _coerce_args(args)))
    return calls
