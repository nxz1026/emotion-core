"""决策模型抽象：用于信号风险评估、复盘归因与告警自诊断。

优先读取 ``EMOTION_DECISION_BASE_URL`` / ``EMOTION_DECISION_MODEL``；
未配置时抛出 ``LLMNotEnabledError``，主链捕获后静默降级。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

import httpx

from emotion_core.llm.base import LLMNotEnabledError


@dataclass(frozen=True)
class DecisionAssessment:
    """决策模型输出的结构化评估结果。"""

    stance: str  # e.g. "pass" / "caution" / "reject"
    confidence: float
    rationale: str
    risks: list[str]


@dataclass
class DecisionClient:
    """OpenAI 兼容 ``/v1/chat/completions`` 决策模型客户端。"""

    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    timeout: float = 60.0

    def __post_init__(self) -> None:
        self.base_url = (self.base_url or os.environ.get("EMOTION_DECISION_BASE_URL") or "").rstrip("/")
        self.model = self.model or os.environ.get("EMOTION_DECISION_MODEL") or ""
        self.api_key = self.api_key or os.environ.get("EMOTION_DECISION_API_KEY") or ""
        if not self.base_url or not self.model:
            raise LLMNotEnabledError(
                "决策模型未启用；请设置 EMOTION_DECISION_BASE_URL 与 EMOTION_DECISION_MODEL"
            )

    def assess(self, prompt: str, *, system: str | None = None) -> DecisionAssessment:
        """对给定市场/信号/告警上下文输出结构化决策评估。"""
        sys_msg = system or (
            "你是 A 股短线情绪与风控决策助手。请仅输出 JSON："
            '{"stance": "pass|caution|reject", "confidence": 0.0~1.0, '
            '"rationale": "一句话依据", "risks": ["风险1", ...]}'
        )
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        resp = httpx.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json={
                "model": self.model,
                "temperature": 0.0,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip()
        payload = json.loads(content)
        return DecisionAssessment(
            stance=str(payload.get("stance", "caution")),
            confidence=float(payload.get("confidence", 0.5)),
            rationale=str(payload.get("rationale", "")),
            risks=[str(r) for r in payload.get("risks", [])],
        )
