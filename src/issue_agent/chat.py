"""Choose the drafting model from environment settings."""

import os

from issue_agent.ollama_chat import OllamaChat
from issue_agent.openai_chat import OpenAIChat
from issue_agent.reviewer import ReviewedChat


def build_chat():
    chat = _build_model()
    if os.getenv("REVIEWER", "false").strip().lower() == "true":
        return ReviewedChat(chat)
    return chat


def _build_model():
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
