"""Choose the drafting model from environment settings."""

import os

from issue_agent.ollama_chat import OllamaChat
from issue_agent.openai_chat import OpenAIChat


def build_chat():
    provider = os.getenv("CHAT_PROVIDER", "ollama").strip().lower()
    if provider == "openai":
        return OpenAIChat(
            os.getenv("OPENAI_API_KEY", "").strip(),
            os.getenv("OPENAI_MODEL", "gpt-6-luna").strip(),
        )
    if provider == "ollama":
        return OllamaChat(
            os.getenv("OLLAMA_URL", "http://127.0.0.1:11434"),
            os.getenv("OLLAMA_CHAT_MODEL", "").strip(),
        )
    raise ValueError("CHAT_PROVIDER must be 'ollama' or 'openai'.")
