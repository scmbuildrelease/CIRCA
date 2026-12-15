"""Shared test setup: keep the suite independent of the developer's shell and local services."""

import pytest

_CIRCA_ENVIRONMENT = ("CIRCA_LLM_MODEL", "CIRCA_EMBEDDING_MODEL", "CIRCA_OLLAMA_URL")


@pytest.fixture(autouse=True)
def _isolated_circa_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear CIRCA settings and point Ollama at a closed local port.

    A developer may export CIRCA_LLM_MODEL or run Ollama locally; neither may change test
    results, and the default suite must never reach a real model. Tests that need a setting
    set it themselves with ``monkeypatch``.
    """

    for name in _CIRCA_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CIRCA_OLLAMA_URL", "http://127.0.0.1:9")
