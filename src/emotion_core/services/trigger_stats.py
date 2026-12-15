"""盘中首板（trigger_log）滚动战绩与成交校准统计（Phase 2.2 / 2.3）。

归属：Owner 层（ADR 0004），与奎爷层盘后主线并排展示、不混排。
口径：
- 仅统计已结算（ret_pct IS NOT NULL）记录；
- 按笔统计均值、中位、胜率、封住率（盈亏平衡线 71%，ADR 0003 C3）；
- 按交易日等权聚合均值、标准差与 t 统计量；
- 支持按 seal_to_vol_ratio（封单/成交额比）分桶观察排队逆向选择。
"""

from __future__ import annotations

import logging
import math
from datetime import date
from typing import Any

from emotion_core.utils.db import query_df

log = logging.getLogger(__name__)

GATE_START_DATE = date(2026, 10, 23)
GATE_TARGET_DATE = date(2027, 1, 23)
GATE_MIN_SAMPLES = 60
BREAKEVEN_SEAL_RATE = 71.0


def _round_or_none(v: Any, digits: int = 3) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, digits)


def compute_trigger_stats(as_of: date | None = None) -> dict[str, Any]:
    """从 trigger_log 计算截至 as_of（默认全量）的滚动战绩。"""
    where = "WHERE date <= %s" if as_of is not None else ""
    params: tuple[Any, ...] = (as_of,) if as_of is not None else ()

    df = query_df(
        f"""
        SELECT date, code, closed_sealed, ret_pct, seal_to_vol_ratio, reopen_after_trigger
        FROM trigger_log
        {where}
        ORDER BY date, code
        """,
        params,
    )
    if df.empty:
        return {
            "total": 0,
            "settled": 0,
            "days": 0,
            "start_date": None,
            "end_date": None,
            "avg_ret": None,
            "median_ret": None,
            "win_rate": None,
            "seal_rate": None,
            "sealed_avg_ret": None,
            "broke_avg_ret": None,
            "daily_avg_ret": None,
            "daily_std": None,
            "daily_t_stat": None,
            "monthly": [],
            "queue_buckets": [],
            "gate_days_left": None,
            "gate_passed": False,
        }

    settled = df[df["ret_pct"].notna()].copy()
    total = int(len(df))
    n_settled = int(len(settled))
    start_d = df["date"].min()
    end_d = df["date"].max()
    n_days = int(df["date"].nunique())

    avg_ret = _round_or_none(settled["ret_pct"].mean(), 3) if n_settled else None
    median_ret = _round_or_none(settled["ret_pct"].median(), 3) if n_settled else None
    win_rate = (
        _round_or_none((settled["ret_pct"] > 0).mean() * 100.0, 1) if n_settled else None
    )

    sealed_mask = settled["closed_sealed"].fillna(False).astype(bool)
    seal_rate = _round_or_none(sealed_mask.mean() * 100.0, 1) if n_settled else None
    sealed_avg = (
        _round_or_none(settled.loc[sealed_mask, "ret_pct"].mean(), 3)
        if sealed_mask.any()
        else None
    )
    broke_avg = (
        _round_or_none(settled.loc[~sealed_mask, "ret_pct"].mean(), 3)
        if (~sealed_mask).any()
        else None
    )

    # 按日等权聚合算 t 统计量
    daily_avg_ret: float | None = None
    daily_std: float | None = None
    daily_t_stat: float | None = None
    if n_settled:
        by_day = settled.groupby("date")["ret_pct"].mean()
        d_n = len(by_day)
        daily_avg_ret = _round_or_none(by_day.mean(), 3)
        if d_n >= 2:
            sd = float(by_day.std(ddof=1))
            daily_std = _round_or_none(sd, 3)
            if sd > 0 and daily_avg_ret is not None:
                daily_t_stat = _round_or_none(daily_avg_ret / (sd / math.sqrt(d_n)), 2)

    # 分月切片
    monthly: list[dict[str, Any]] = []
    if n_settled:
        settled["_ym"] = settled["date"].astype(str).str.slice(0, 7)
        for ym, sub in settled.groupby("_ym"):
            sm = sub["closed_sealed"].fillna(False).astype(bool)
            monthly.append(
                {
                    "month": str(ym),
                    "n": int(len(sub)),
                    "avg_ret": _round_or_none(sub["ret_pct"].mean(), 3),
                    "seal_rate": _round_or_none(sm.mean() * 100.0, 1),
                }
            )

    # 排队难度分桶（Phase 2.3：seal_to_vol_ratio 非空记录）
    queue_buckets: list[dict[str, Any]] = []
    if "seal_to_vol_ratio" in settled.columns:
        valid_q = settled[settled["seal_to_vol_ratio"].notna()]
        if not valid_q.empty:
            for label, cond in (
                ("易排队(封单/成交<0.5)", valid_q["seal_to_vol_ratio"] < 0.5),
                (
                    "中等(0.5~2.0)",
                    (valid_q["seal_to_vol_ratio"] >= 0.5) & (valid_q["seal_to_vol_ratio"] < 2.0),
                ),
                ("难排队(>=2.0)", valid_q["seal_to_vol_ratio"] >= 2.0),
            ):
                sub = valid_q[cond]
                if not sub.empty:
                    sm = sub["closed_sealed"].fillna(False).astype(bool)
                    queue_buckets.append(
                        {
                            "bucket": label,
                            "n": int(len(sub)),
                            "avg_ret": _round_or_none(sub["ret_pct"].mean(), 3),
                            "seal_rate": _round_or_none(sm.mean() * 100.0, 1),
                        }
                    )

    ref_date = as_of or end_d
    gate_days_left = (
        max(0, (GATE_TARGET_DATE - ref_date).days) if isinstance(ref_date, date) else None
    )
    gate_passed = bool(
        gate_days_left == 0
        and n_settled >= GATE_MIN_SAMPLES
        and (seal_rate or 0.0) >= BREAKEVEN_SEAL_RATE
        and (avg_ret or 0.0) > 0.0
    )

    return {
        "total": total,
        "settled": n_settled,
        "days": n_days,
        "start_date": str(start_d),
        "end_date": str(end_d),
        "avg_ret": avg_ret,
        "median_ret": median_ret,
        "win_rate": win_rate,
        "seal_rate": seal_rate,
        "sealed_avg_ret": sealed_avg,
        "broke_avg_ret": broke_avg,
        "daily_avg_ret": daily_avg_ret,
        "daily_std": daily_std,
        "daily_t_stat": daily_t_stat,
        "monthly": monthly,
        "queue_buckets": queue_buckets,
        "gate_days_left": gate_days_left,
        "gate_passed": gate_passed,
    }


def render_trigger_card_md(stats: dict[str, Any] | None = None, as_of: date | None = None) -> str:
    """渲染日报 ⓪ 速览区展示的「盘中首板滚动战绩卡」（Owner 层，并排不混排）。"""
    st = stats if stats is not None else compute_trigger_stats(as_of=as_of)
    if not st or not st.get("settled"):
        return ""
    avg_s = f"{st['avg_ret']:+.2f}%" if st["avg_ret"] is not None else "—"
    med_s = f"{st['median_ret']:+.2f}%" if st["median_ret"] is not None else "—"
    seal_s = f"{st['seal_rate']:.1f}%" if st["seal_rate"] is not None else "—"
    t_s = f"{st['daily_t_stat']:.2f}" if st["daily_t_stat"] is not None else "—"
    gate_s = (
        "已满 3 个月门禁"
        if st.get("gate_days_left") == 0
        else f"距 3 个月门禁（{GATE_TARGET_DATE}）还剩 {st.get('gate_days_left')} 天"
    )
    return (
        f"> **盘中首板（Owner 层观测，与奎爷层并排）**："
        f"{st['start_date']}~{st['end_date']} 共 {st['days']} 日 / 已结算 {st['settled']} 笔，"
        f"每笔均值 **{avg_s}**（中位 {med_s}），封住率 **{seal_s}**（盈亏平衡 71.0%），"
        f"按日 t={t_s}；{gate_s}（注：涨停价理论成交，尚待排队难度校准）。"
    )


def safe_trigger_card_md(as_of: date | None = None) -> str:
    """fail-soft 包装：供日报生成调用，异常时静默返回空串。"""
    try:
        return render_trigger_card_md(as_of=as_of)
    except Exception as exc:  # noqa: BLE001
        log.debug("trigger card skipped: %s", exc)
        return ""


__all__ = (
    "BREAKEVEN_SEAL_RATE",
    "GATE_MIN_SAMPLES",
    "GATE_START_DATE",
    "GATE_TARGET_DATE",
    "compute_trigger_stats",
    "render_trigger_card_md",
    "safe_trigger_card_md",
)
