"""向量模型（Embedding）抽象与相似日检索工具。

默认关闭：未配置 ``EMOTION_EMBEDDING_BASE_URL`` / ``EMOTION_EMBEDDING_MODEL`` 时
抛出 ``LLMNotEnabledError``，主链捕获后静默跳过。
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Sequence

import httpx

from emotion_core.llm.base import LLMNotEnabledError


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """计算两个向量的余弦相似度；零向量或空向量返回 0.0。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def top_k_similar(
    query_vec: Sequence[float],
    candidates: Sequence[tuple[str, Sequence[float]]],
    k: int = 5,
) -> list[tuple[str, float]]:
    """从候选 ``(key, vector)`` 中返回余弦相似度最高的 Top-K ``(key, score)``。"""
    if k <= 0 or not candidates:
        return []
    scored = [(key, cosine_similarity(query_vec, vec)) for key, vec in candidates]
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:k]


@dataclass
class EmbeddingClient:
    """OpenAI 兼容 ``/v1/embeddings`` 客户端。"""

    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    timeout: float = 30.0

    def __post_init__(self) -> None:
        self.base_url = (self.base_url or os.environ.get("EMOTION_EMBEDDING_BASE_URL") or "").rstrip("/")
        self.model = self.model or os.environ.get("EMOTION_EMBEDDING_MODEL") or ""
        self.api_key = self.api_key or os.environ.get("EMOTION_EMBEDDING_API_KEY") or ""
        if not self.base_url or not self.model:
            raise LLMNotEnabledError(
                "向量模型未启用；请设置 EMOTION_EMBEDDING_BASE_URL 与 EMOTION_EMBEDDING_MODEL"
            )

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """批量将文本编码为向量列表。"""
        if not texts:
            return []
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        resp = httpx.post(
            f"{self.base_url}/embeddings",
            headers=headers,
            json={"model": self.model, "input": list(texts)},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json().get("data", [])
        data.sort(key=lambda item: item.get("index", 0))
        return [item["embedding"] for item in data]
