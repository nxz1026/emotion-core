from __future__ import annotations

import pytest

from emotion_core.llm.base import LLMNotEnabledError
from emotion_core.llm.decision import DecisionClient
from emotion_core.llm.vector import EmbeddingClient, cosine_similarity, top_k_similar


def test_cosine_similarity_and_top_k():
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([], []) == 0.0

    top = top_k_similar(
        [1.0, 0.0],
        [("2026-12-09", [0.2, 0.9]), ("2026-12-10", [0.95, 0.05]), ("2026-12-11", [0.6, 0.8])],
        k=2,
    )
    assert [d for d, _ in top] == ["2026-12-10", "2026-12-11"]


def test_clients_raise_when_unconfigured(monkeypatch):
    monkeypatch.delenv("EMOTION_EMBEDDING_BASE_URL", raising=False)
    monkeypatch.delenv("EMOTION_EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("EMOTION_DECISION_BASE_URL", raising=False)
    monkeypatch.delenv("EMOTION_DECISION_MODEL", raising=False)

    with pytest.raises(LLMNotEnabledError):
        EmbeddingClient()
    with pytest.raises(LLMNotEnabledError):
        DecisionClient()
