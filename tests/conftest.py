import pytest


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Tests never call a real LLM; individual tests stub `chat` / `chat_json` when needed."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
