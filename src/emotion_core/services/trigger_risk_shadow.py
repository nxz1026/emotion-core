"""盘中首板（trigger_log）炸板风控影子模式 + 告警自诊断（Phase 4.4 / 4.5）。

红线（ADR 0004）：
1. 严格 ex-ante：送入决策模型的特征仅限 EX_ANTE_FIELDS 白名单，严禁泄漏
   closed_sealed / broke / ret_pct 等事后字段；
2. 严格影子模式：只落库 `trigger_assessment`，绝不拦截触发或推送；
3. 默认关闭、fail-soft：未配置 EMOTION_DECISION_* 时静默返回。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from emotion_core.utils.db import execute, query_df

log = logging.getLogger(__name__)

#: 允许喂给决策模型的触发时刻特征白名单（防未来函数泄漏）
EX_ANTE_FIELDS: frozenset[str] = frozenset(
    {
        "date",
        "code",
        "name",
        "first_seal_ts",
        "trigger_price",
        "seal_bid1_vol",
        "prev_days",
        "seal_to_vol_ratio",
    }
)


def build_ex_ante_prompt(trigger_row: Mapping[str, Any]) -> str:
    """按白名单构造仅含触发时刻可见特征的 prompt（防未来信息泄漏）。"""
    safe = {k: trigger_row.get(k) for k in sorted(EX_ANTE_FIELDS) if k in trigger_row}
    return (
        "请基于以下 A 股盘中首板触发时刻的实时特征，评估该标的当日收盘前炸板风险：\n"
        + json.dumps(safe, ensure_ascii=False, default=str)
        + "\n输出 JSON：stance=pass(低炸板风险)/caution(谨慎)/reject(高炸板风险)。"
    )


def assess_trigger_shadow(
    trigger_row: Mapping[str, Any], *, persist: bool = True
) -> Any:
    """对单条盘中首板触发做影子风控评估；未启用决策模型时返回 None。"""
    from emotion_core.llm.base import LLMNotEnabledError
    from emotion_core.llm.decision import DecisionClient

    try:
        client = DecisionClient()
    except LLMNotEnabledError:
        return None

    prompt = build_ex_ante_prompt(trigger_row)
    assessment = client.assess(prompt)
    if persist:
        execute(
            """
            INSERT INTO trigger_assessment
                (date, code, model, stance, confidence, rationale, risks)
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
            ON CONFLICT (date, code, model) DO UPDATE SET
                stance = EXCLUDED.stance,
                confidence = EXCLUDED.confidence,
                rationale = EXCLUDED.rationale,
                risks = EXCLUDED.risks,
                assessed_at = now()
            """,
            (
                trigger_row["date"],
                str(trigger_row["code"]),
                client.model,
                assessment.stance,
                assessment.confidence,
                assessment.rationale,
                json.dumps(assessment.risks, ensure_ascii=False),
            ),
        )
    return assessment


def shadow_bucket_stats() -> list[dict[str, Any]]:
    """按 stance 分桶对比实际封住率与收益，检验影子风控是否真有区分力。"""
    df = query_df(
        """
        SELECT a.stance,
               count(*) AS n,
               round(avg(t.ret_pct)::numeric, 3) AS avg_ret,
               round(avg(t.closed_sealed::int) * 100.0, 1) AS seal_rate
        FROM trigger_assessment a
        JOIN trigger_log t ON t.date = a.date AND t.code = a.code
        WHERE t.ret_pct IS NOT NULL
        GROUP BY a.stance
        ORDER BY a.stance
        """
    )
    return df.to_dict("records") if not df.empty else []


def diagnose_degraded_alert(step: str, detail: str, recent_logs: str = "") -> str | None:
    """Phase 4.5：对 DEGRADED / 异常告警输出一线根因假设；未启用决策模型时返回 None。"""
    from emotion_core.llm.base import LLMNotEnabledError
    from emotion_core.llm.decision import DecisionClient

    try:
        client = DecisionClient()
    except LLMNotEnabledError:
        return None
    try:
        prompt = (
            f"流水线步骤 `{step}` 出现降级或告警。\n"
            f"摘要：{detail}\n"
            f"近期日志：{recent_logs[:1000]}\n"
            "请给出最可能的根因（rationale）与排查清单（risks）。"
        )
        res = client.assess(prompt)
        risk_txt = "；".join(res.risks[:3]) if res.risks else ""
        return f"[决策自诊断] {res.rationale}" + (f"（排查：{risk_txt}）" if risk_txt else "")
    except Exception as exc:  # noqa: BLE001
        log.debug("alert self-diagnose skipped: %s", exc)
        return None


def diagnose_weekly_feedback(comp: Mapping[str, Any]) -> str | None:
    """Phase 4.5：对周度交易反馈三列对比生成精炼复盘归因（fail-soft）。"""
    from emotion_core.llm.base import LLMNotEnabledError
    from emotion_core.llm.decision import DecisionClient

    try:
        client = DecisionClient()
    except LLMNotEnabledError:
        return None
    try:
        prompt = (
            "以下是本周 A 股短线交易反馈三列对比（系统触发 vs 我的实际采纳 vs 我跳过的信号）：\n"
            + json.dumps(dict(comp), ensure_ascii=False, default=str)
            + "\n请总结 1 句核心归因（rationale）和最多 3 条改进建议（risks）。"
        )
        res = client.assess(prompt)
        tips = "；".join(res.risks[:3])
        return f"{res.rationale}" + (f" | 建议：{tips}" if tips else "")
    except Exception as exc:  # noqa: BLE001
        log.debug("weekly feedback diagnose skipped: %s", exc)
        return None
