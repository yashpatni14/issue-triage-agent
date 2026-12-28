import json

import httpx
import pytest

from issue_agent.chat import build_chat
from issue_agent.openai_chat import OpenAIChat

DRAFT = {"labels": ["bug"], "reply": "Found it.", "evidence": ["login.py"],
         "confidence": 0.9, "needs_more_info": False}
ISSUE = {"title": "Crash", "body": "It fails"}


def chat(handler):
    return OpenAIChat("sk-test-123", "gpt-6-luna", transport=httpx.MockTransport(handler))


def test_returns_a_validated_draft():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(DRAFT)}}],
            "usage": {"prompt_tokens": 800, "completion_tokens": 200},
        })

    assert chat(handler).draft(ISSUE, ["bug"], [], []).labels == ["bug"]
    assert seen["store"] is False and seen["max_completion_tokens"] == 3000


def test_errors_do_not_reveal_the_key():
    def handler(request):
        return httpx.Response(401, json={"error": {"code": "invalid_api_key"}})

    with pytest.raises(RuntimeError) as error:
        chat(handler).draft(ISSUE, ["bug"], [], [])
    assert "sk-test-123" not in str(error.value)


def test_unknown_provider_is_refused(monkeypatch):
    monkeypatch.setenv("CHAT_PROVIDER", "other")
    with pytest.raises(ValueError):
        build_chat()
