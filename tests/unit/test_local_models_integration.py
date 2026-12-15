"""Phase 4 单测：本机向量模型与决策模型可控接入（全 5 场景 + ADR 0004 红线校验）。"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pandas as pd

from emotion_core.algorithms.theme_cluster import cluster_themes
from emotion_core.llm.decision import DecisionAssessment
from emotion_core.services import similar_day_service, trigger_risk_shadow
from emotion_core.services.strategy import runner as strategy_runner


def test_theme_cluster_deduplicates_by_jaccard_and_cosine() -> None:
    groups = [
        {"theme": "充电桩", "members": {"002364", "300001"}, "completeness": 60.0},
        {"theme": "高压快充", "members": {"002364", "300001"}, "completeness": 54.0},
        {"theme": "核电核能", "members": {"002364"}, "completeness": 40.0},
        {"theme": "新能源汽车", "members": {"002594"}, "completeness": 50.0},
    ]
    # 无向量模型：靠成员 Jaccard 合并 充电桩 + 高压快充
    res_no_vec = cluster_themes(groups)
    assert len(res_no_vec) == 3
    top = res_no_vec[0]
    assert top["theme"] == "充电桩"
    assert "高压快充" in top["aliases"]

    # 启用向量模型：概念向量相似时也合并
    emb = {
        "充电桩": [1.0, 0.0],
        "高压快充": [0.99, 0.05],
        "新能源汽车": [0.98, 0.1],
        "核电核能": [0.0, 1.0],
    }
    res_vec = cluster_themes(groups, embeddings=emb, cosine_threshold=0.9)
    assert len(res_vec) == 2


def test_similar_days_pit_constraint_and_fail_soft(monkeypatch) -> None:
    monkeypatch.delenv("EMOTION_EMBEDDING_BASE_URL", raising=False)
    monkeypatch.delenv("EMOTION_EMBEDDING_MODEL", raising=False)
    assert similar_day_service.sync_embeddings() == 0

    cur_df = pd.DataFrame([{"embedding": [1.0, 0.0]}])
    hist_df = pd.DataFrame(
        [
            {"trade_date": date(2026, 11, 1), "embedding": [0.95, 0.1]},
            {"trade_date": date(2026, 11, 2), "embedding": [0.1, 0.99]},
        ]
    )
    nxt_df = pd.DataFrame(
        [
            {
                "date": date(2026, 11, 1),
                "phase": "退潮",
                "next_phase": "冰点",
                "next_zt": 35,
                "next_zt_perf": -1.2,
            }
        ]
    )
    sql_seen: list[str] = []

    def fake_query(sql: str, params=()):
        sql_seen.append(sql)
        if "WHERE trade_date = %s" in sql:
            return cur_df
        if "WHERE trade_date < %s" in sql:
            return hist_df
        return nxt_df

    with patch.object(similar_day_service, "query_df", side_effect=fake_query):
        rows = similar_day_service.find_similar_days(date(2026, 12, 15), k=1)

    assert any("trade_date < %s" in s for s in sql_seen), "必须严格 PIT（trade_date < target_date）"
    assert len(rows) == 1
    assert rows[0]["date"] == "2026-11-01"
    assert rows[0]["next_phase"] == "冰点"


def test_trigger_risk_shadow_ex_ante_whitelist_blocks_future_fields() -> None:
    row = {
        "date": date(2026, 12, 15),
        "code": "603370",
        "name": "华新精科",
        "first_seal_ts": "09:42:00",
        "trigger_price": 18.50,
        "seal_bid1_vol": 350000,
        "prev_days": 0,
        "seal_to_vol_ratio": 1.2,
        # 故意混入事后字段，校验绝不会出现在 prompt 里
        "closed_sealed": False,
        "broke": True,
        "ret_pct": -7.85,
    }
    prompt = trigger_risk_shadow.build_ex_ante_prompt(row)
    assert "603370" in prompt
    assert "closed_sealed" not in prompt
    assert "ret_pct" not in prompt
    assert "-7.85" not in prompt


def test_trigger_risk_shadow_and_diagnose_fail_soft(monkeypatch) -> None:
    monkeypatch.delenv("EMOTION_DECISION_BASE_URL", raising=False)
    monkeypatch.delenv("EMOTION_DECISION_MODEL", raising=False)

    sample = {"date": date(2026, 12, 15), "code": "000001"}
    assert trigger_risk_shadow.assess_trigger_shadow(sample) is None
    assert trigger_risk_shadow.diagnose_degraded_alert("theme", "0 组") is None
    assert trigger_risk_shadow.diagnose_weekly_feedback({"adopted_count": 0}) is None

    fake_res = DecisionAssessment(
        stance="reject", confidence=0.82, rationale="封单弱且开盘冲高", risks=["封单衰减"]
    )
    with (
        patch("emotion_core.llm.decision.DecisionClient") as mock_cls,
        patch.object(trigger_risk_shadow, "execute") as mock_exec,
    ):
        mock_cls.return_value.model = "qwen-decision"
        mock_cls.return_value.assess.return_value = fake_res
        got = trigger_risk_shadow.assess_trigger_shadow(
            {"date": date(2026, 12, 15), "code": "000001", "seal_bid1_vol": 100000}
        )
    assert got is not None
    assert got.stance == "reject"
    mock_exec.assert_called_once()


def test_strategy_runner_local_decision_fallback(monkeypatch) -> None:
    monkeypatch.setenv("EC_STRATEGY_USE_LOCAL_DECISION", "1")
    monkeypatch.delenv("EMOTION_DECISION_BASE_URL", raising=False)
    monkeypatch.delenv("EMOTION_DECISION_MODEL", raising=False)
    # 未配 EMOTION_DECISION_* 时自动优雅回退到默认 LLMClient
    client = strategy_runner._build_strategy_client()
    assert client.__class__.__name__ == "LLMClient"
