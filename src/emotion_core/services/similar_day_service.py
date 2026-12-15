"""历史相似情绪日 PIT 检索服务（Phase 4.1，本机向量模型）。

红线（ADR 0004）：
- 默认关闭、fail-soft：未配置 EMOTION_EMBEDDING_* 时静默返回空结果，绝不阻塞主链；
- 严格 PIT：只检索 `trade_date < target_date` 的历史交易日，杜绝未来信息泄漏。
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date
from typing import Any

from emotion_core.utils.db import execute, query_df

log = logging.getLogger(__name__)


def build_day_feature_text(row: dict[str, Any]) -> str:
    """将 market_stat 单日指标编码为确定性的中文结构化描述文本。"""
    return (
        f"阶段={row.get('phase') or '未知'} "
        f"涨停={row.get('limit_up_count') or 0}家 "
        f"跌停={row.get('limit_down_count') or 0}家 "
        f"炸板率={row.get('bomb_rate') or 0:.1f}% "
        f"昨涨停均涨={row.get('zt_yesterday_perf') or 0:.2f}% "
        f"最高板={row.get('max_limit_days') or 0} "
        f"换手最高板={row.get('tradable_max_days') or 0} "
        f"生态={row.get('dragon_env') or '未知'}"
    )


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def sync_embeddings(limit: int = 100) -> int:
    """为缺失或文本已更新的交易日生成情绪向量并落库 `market_day_embedding`。"""
    from emotion_core.llm.base import LLMNotEnabledError
    from emotion_core.llm.vector import EmbeddingClient

    try:
        client = EmbeddingClient()
    except LLMNotEnabledError:
        return 0

    df = query_df(
        """
        SELECT m.date, m.phase, m.limit_up_count, m.limit_down_count,
               m.bomb_rate, m.zt_yesterday_perf, m.max_limit_days,
               m.tradable_max_days, m.dragon_env
        FROM market_stat m
        LEFT JOIN market_day_embedding e ON e.trade_date = m.date
        WHERE e.trade_date IS NULL
        ORDER BY m.date DESC
        LIMIT %s
        """,
        (limit,),
    )
    if df.empty:
        return 0

    records = df.to_dict("records")
    texts = [build_day_feature_text(r) for r in records]
    vectors = client.embed(texts)
    written = 0
    for rec, txt, vec in zip(records, texts, vectors, strict=True):
        execute(
            """
            INSERT INTO market_day_embedding (trade_date, model, text_digest, embedding)
            VALUES (%s, %s, %s, %s::jsonb)
            ON CONFLICT (trade_date) DO UPDATE SET
                model = EXCLUDED.model,
                text_digest = EXCLUDED.text_digest,
                embedding = EXCLUDED.embedding,
                created_at = now()
            """,
            (rec["date"], client.model, _digest(txt), json.dumps(vec)),
        )
        written += 1
    return written


def find_similar_days(target_date: date, k: int = 5) -> list[dict[str, Any]]:
    """严格 PIT 检索 `trade_date < target_date` 中最像 target_date 的 Top-K 交易日。"""
    cur = query_df(
        "SELECT embedding FROM market_day_embedding WHERE trade_date = %s",
        (target_date,),
    )
    if cur.empty:
        return []
    q_vec = cur.iloc[0]["embedding"]
    if isinstance(q_vec, str):
        q_vec = json.loads(q_vec)

    hist = query_df(
        """
        SELECT trade_date, embedding
        FROM market_day_embedding
        WHERE trade_date < %s
        ORDER BY trade_date ASC
        """,
        (target_date,),
    )
    if hist.empty:
        return []

    candidates: list[tuple[str, list[float]]] = []
    for r in hist.itertuples(index=False):
        vec = json.loads(r.embedding) if isinstance(r.embedding, str) else r.embedding
        candidates.append((str(r.trade_date), vec))

    from emotion_core.llm.vector import top_k_similar

    top = top_k_similar(q_vec, candidates, k=k)
    if not top:
        return []

    dates = [date.fromisoformat(d) for d, _ in top]
    # 拉取这 Top-K 日及其下一个交易日的真实演变
    nxt_df = query_df(
        """
        WITH ordered AS (
            SELECT date, phase, limit_up_count, limit_down_count,
                   LEAD(date) OVER (ORDER BY date) AS next_date,
                   LEAD(phase) OVER (ORDER BY date) AS next_phase,
                   LEAD(limit_up_count) OVER (ORDER BY date) AS next_zt,
                   LEAD(zt_yesterday_perf) OVER (ORDER BY date) AS next_zt_perf
            FROM market_stat
        )
        SELECT * FROM ordered WHERE date = ANY(%s)
        """,
        (dates,),
    )
    by_date = {str(r.date): r for r in nxt_df.itertuples(index=False)}
    out: list[dict[str, Any]] = []
    for d_str, sim in top:
        row = by_date.get(d_str)
        out.append(
            {
                "date": d_str,
                "similarity": round(float(sim), 3),
                "phase": getattr(row, "phase", None) if row else None,
                "next_phase": getattr(row, "next_phase", None) if row else None,
                "next_zt": getattr(row, "next_zt", None) if row else None,
                "next_zt_perf": getattr(row, "next_zt_perf", None) if row else None,
            }
        )
    return out


def safe_similar_days_md(target_date: date, k: int = 5) -> str:
    """fail-soft 渲染日报相似情绪日小表；未启用或无向量时静默返回空串。"""
    try:
        rows = find_similar_days(target_date, k=k)
    except Exception as exc:  # noqa: BLE001
        log.debug("similar days skipped: %s", exc)
        return ""
    if not rows:
        return ""
    lines = [
        "",
        "**历史相似情绪日（本机向量模型 PIT 检索，Top-5）**",
        "",
        "| 历史日期 | 相似度 | 当日相位 | 次日相位 | 次日涨停 | 次日昨涨停溢价 |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        perf = f"{float(r['next_zt_perf']):+.2f}%" if r["next_zt_perf"] is not None else "—"
        zt = str(r["next_zt"]) if r["next_zt"] is not None else "—"
        lines.append(
            f"| {r['date']} | {r['similarity']:.3f} | {r['phase'] or '—'} "
            f"| {r['next_phase'] or '—'} | {zt} | {perf} |"
        )
    return "\n".join(lines)
