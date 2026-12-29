"""OpenAI chat adapter, using the existing httpx dependency."""

import json

import httpx

from issue_agent.prompts import SYSTEM_PROMPT, build_user_prompt, review_request
from issue_agent.schemas import TriageDraft

API_URL = "https://api.openai.com/v1/chat/completions"

# Strict mode needs every field listed and no extra ones. Pydantic then checks limits.
DRAFT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["labels", "reply", "evidence", "confidence", "needs_more_info"],
    "properties": {
        "labels": {"type": "array", "items": {"type": "string"}},
        "reply": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "needs_more_info": {"type": "boolean"},
    },
}


class OpenAIChat:
    def __init__(
        self,
        api_key: str,
        model: str,
        input_price: float = 0.10,
        output_price: float = 0.50,
        transport: httpx.BaseTransport | None = None,
    ):
        if not api_key or not model:
            raise ValueError("Set OPENAI_API_KEY and OPENAI_MODEL.")
        self.model = model
        self.prices = (input_price, output_price)  # dollars per million tokens
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=90,
            transport=transport,
        )

    def draft(
        self, issue, allowed_labels, similar_issues, code_evidence,
        approved_memories=None, previous_draft=None,
    ) -> TriageDraft:
        prompt = build_user_prompt(
            issue, allowed_labels, similar_issues, code_evidence, DRAFT_SCHEMA, approved_memories,
        )
        if previous_draft:
            prompt += review_request(previous_draft)
        response = self._http.post(
            API_URL,
            json={
                "model": self.model,
                "reasoning_effort": "low",
                # Includes hidden reasoning tokens, and caps the cost of one run.
                "max_completion_tokens": 3000,
                "store": False,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "triage_draft",
                        "strict": True,
                        "schema": DRAFT_SCHEMA,
                    },
                },
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt[:24000]},
                ],
            },
        )
        if response.status_code != 200:
            # OpenAI's error code is safe to show; headers and keys are not.
            try:
                code = response.json()["error"].get("code")
            except (ValueError, KeyError, AttributeError):
                code = None
            raise RuntimeError(f"OpenAI returned {response.status_code} ({code})")

        data = response.json()
        usage = data.get("usage", {})
        tokens_in = usage.get("prompt_tokens", 0)
        tokens_out = usage.get("completion_tokens", 0)
        cost = (tokens_in * self.prices[0] + tokens_out * self.prices[1]) / 1_000_000
        self.last_usage = (tokens_in, tokens_out)
        print(f"Model: {self.model} | tokens in {tokens_in}, out {tokens_out} | about ${cost:.5f}")

        content = data["choices"][0]["message"].get("content")
        if not content:
            raise RuntimeError("OpenAI returned no answer (refused or ran out of tokens).")
        return TriageDraft.model_validate(json.loads(content))
