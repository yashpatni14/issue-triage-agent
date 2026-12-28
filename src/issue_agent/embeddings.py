"""Turn text into vectors with a local Ollama model."""

import httpx


class OllamaEmbedder:
    def __init__(self, url: str, model: str):
        self.url, self.model = url.rstrip("/"), model

    def _embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for start in range(0, len(texts), 16):
            response = httpx.post(
                f"{self.url}/api/embed",
                json={"model": self.model, "input": texts[start : start + 16]},
                timeout=120,
            )
            response.raise_for_status()
            vectors += response.json()["embeddings"]
        return vectors

    # nomic-embed-text expects these prefixes for retrieval.
    def documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed(["search_document: " + t for t in texts])

    def query(self, text: str) -> list[float]:
        return self._embed(["search_query: " + text[:4000]])[0]
