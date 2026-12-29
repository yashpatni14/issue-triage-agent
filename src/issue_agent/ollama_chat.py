"""Small Ollama chat adapter; uses the existing httpx dependency."""

import json

import httpx

from issue_agent.prompts import review_request, SYSTEM_PROMPT, build_user_prompt
from issue_agent.schemas import TriageDraft


class OllamaChat:
    def __init__(self, url: str, model: str, timeout: float = 120.0):
        if not model:
            raise ValueError("Set OLLAMA_CHAT_MODEL to an installed Ollama chat model.")
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def draft(
        self,
        issue: dict,
        allowed_labels: list[str],
        similar_issues: list[dict],
        code_evidence: list[dict],
        approved_memories: list[dict] | None = None,
        previous_draft: dict | None = None,
    ) -> TriageDraft:
        user_prompt = build_user_prompt(
            issue,
            allowed_labels,
            similar_issues,
            code_evidence,
            TriageDraft.model_json_schema(),
            approved_memories,
        )
        if previous_draft:
            user_prompt += review_request(previous_draft)
        response = httpx.post(
            f"{self.url}/api/chat",
            json={
                "model": self.model,
                "stream": False,
                "format": TriageDraft.model_json_schema(),
                "options": {"temperature": 0, "num_predict": 900, "num_ctx": 6144},
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt[:24000]},
                ],
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        self.last_usage = (data.get("prompt_eval_count", 0), data.get("eval_count", 0))
        print("Prompt tokens:", self.last_usage[0])
        content = response.json()["message"]["content"]
        # Strict schema validation happens again in Pydantic, not in the prompt.
        return TriageDraft.model_validate(json.loads(content))
