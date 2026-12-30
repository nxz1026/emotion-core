"""个人波段选股 + 持仓盯盘纯算法模块。

零 SQL、零网络、零 LLM、零副作用：只吃调用方已经取好的行情/情绪/结构数据，
输出可直接展示或落库的普通字典。供后续 ``services/advisor_service.py`` 调用。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, Final

from emotion_core.domain.holding import Levels

STOP_LOSS_PCT: Final[float] = 0.07
TRAILING_ACTIVATE_PCT: Final[float] = 0.10
TRAILING_DRAWDOWN_PCT: Final[float] = 0.05
EXTREME_ICE_LIMIT_DOWN: Final[int] = 50
MAX_5D_RUNUP_PCT: Final[float] = 25.0

SWING_STRATEGIES: Final[frozenset[str]] = frozenset(
    {
        "bull_trend",
        "shrink_pullback",
        "volume_breakout",
        "ma_golden_cross",
        "box_oscillation",
        "growth_quality",
        "one_yang_three_yin",
        "chan_theory",
    }
)

STRATEGY_LABELS: Final[dict[str, str]] = {
    "bull_trend": "多头趋势",
    "shrink_pullback": "缩量回踩",
    "volume_breakout": "放量突破",
    "ma_golden_cross": "均线金叉",
    "box_oscillation": "箱体震荡",
    "growth_quality": "成长质地",
    "one_yang_three_yin": "一阳三阴",
    "chan_theory": "缠论结构",
}


def _to_float(value: Any) -> float | None:
    """把可能缺失/None/NaN/非数值的值转成有限 float，否则 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _to_int(value: Any) -> int | None:
    num = _to_float(value)
    if num is None:
        return None
    return int(num)


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    if len(text) == 8 and text.isdigit():
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    return None


def _is_st_name(name: str) -> bool:
    cleaned = "".join(name.split()).upper()
    return cleaned.startswith("ST") or cleaned.startswith("*ST")


def market_temperature(market_stat: dict[str, Any] | None) -> dict[str, Any]:
    """把市场情绪统计翻译成普通人能懂的「市场温度」。"""
    stat = market_stat if isinstance(market_stat, dict) else {}
    empty = not stat

    phase_raw = stat.get("phase")
    phase = str(phase_raw).strip() if phase_raw is not None else ""

    limit_up_count = _to_int(stat.get("limit_up_count"))
    limit_down_count = _to_int(stat.get("limit_down_count"))
    max_limit_days = _to_int(stat.get("max_limit_days"))
    bomb_rate = _to_float(stat.get("bomb_rate"))
    force_liquidate = bool(stat.get("force_liquidate"))
    buy_window = stat.get("buy_window")

    is_extreme_ice = (
        phase == "冰点"
        or force_liquidate
        or (
            limit_down_count is not None
            and limit_down_count >= EXTREME_ICE_LIMIT_DOWN
            and (limit_up_count is None or limit_down_count >= limit_up_count)
        )
    )

    if empty:
        level = "mild"
        label = "暂无数据"
    elif is_extreme_ice:
        level = "cold"
        label = "寒冬冰点"
    elif phase == "退潮":
        level = "caution"
        label = "退潮分歧"
    elif phase in ("高潮", "发酵"):
        level = "warm"
        label = "情绪活跃"
    else:
        level = "mild"
        label = "温和震荡"

    parts: list[str] = []
    if is_extreme_ice:
        parts.append("市场极度冰冷，亏钱效应明显，控制仓位、多看少动，持仓破位要果断减仓。")
    elif level == "caution":
        parts.append("情绪正在退潮，分歧加大，不宜追高，持仓以保住利润为主。")
    elif level == "warm":
        parts.append("市场情绪活跃，可以按计划参与波段，但别追涨，注意分批和止损。")
    elif empty:
        parts.append("暂无市场情绪数据，建议轻仓试探、严格按个股纪律操作。")
    else:
        parts.append("市场情绪温和震荡，适合精选个股、低吸高抛，保持耐心。")

    if limit_up_count is not None or limit_down_count is not None:
        up_text = str(limit_up_count) if limit_up_count is not None else "?"
        down_text = str(limit_down_count) if limit_down_count is not None else "?"
        parts.append(f"当前涨停 {up_text} 家、跌停 {down_text} 家。")
    if force_liquidate:
        parts.append("盘面出现强制出清信号。")
    if buy_window is False or (
        isinstance(buy_window, str) and buy_window.strip().upper() == "NONE"
    ):
        parts.append("当前不在建议开仓窗口。")

    return {
        "level": level,
        "label": label,
        "is_extreme_ice": is_extreme_ice,
        "phase": phase,
        "summary": "".join(parts),
        "stats": {
            "limit_up_count": limit_up_count,
            "limit_down_count": limit_down_count,
            "max_limit_days": max_limit_days,
            "bomb_rate": bomb_rate,
        },
    }


def _normalize_bars(bars: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """过滤出有效收盘价的 bar，并按原顺序保留规范化字段。"""
    result: list[dict[str, Any]] = []
    for bar in bars or ():
        if not isinstance(bar, dict):
            continue
        close = _to_float(bar.get("close"))
        if close is None or close <= 0:
            continue
        high = _to_float(bar.get("high"))
        low = _to_float(bar.get("low"))
        volume = _to_float(bar.get("volume"))
        result.append(
            {
                "date": _parse_date(bar.get("date")),
                "close": close,
                "high": high if high is not None and high > 0 else close,
                "low": low,
                "volume": volume,
            }
        )
    return result


def _ma(closes: list[float], n: int) -> float | None:
    if len(closes) < n or n <= 0:
        return None
    return round(sum(closes[-n:]) / n, 2)


def evaluate_holding(
    *,
    code: str,
    name: str,
    cost: float,
    shares: int,
    entry_date: date | None,
    bars: Sequence[dict[str, Any]],
    market_stat: dict[str, Any] | None = None,
    cpt_levels: Levels | None = None,
) -> dict[str, Any]:
    """对单笔持仓做波段风控判定，返回大白话动作与参考价位。"""
    temp = market_temperature(market_stat)
    entry_date_value: str | None
    entry_dt = _parse_date(entry_date)
    if entry_dt is not None:
        entry_date_value = entry_dt.isoformat()
    elif entry_date is not None:
        entry_date_value = str(entry_date)
    else:
        entry_date_value = None

    valid_bars = _normalize_bars(bars)
    if not valid_bars:
        return {
            "code": code,
            "name": name,
            "cost": cost,
            "shares": shares,
            "entry_date": entry_date_value,
            "current_price": None,
            "market_value": None,
            "pnl_pct": None,
            "pnl_pct_display": None,
            "pnl_amount": None,
            "peak_price": None,
            "max_pnl_pct": None,
            "drawdown_from_peak_pct": None,
            "action": "HOLD",
            "action_label": "暂无行情",
            "needs_attention": False,
            "headline": f"{name} 暂无有效行情，先按兵不动，等数据恢复后再判断。",
            "reasons": ["没有拿到有效的收盘行情，无法计算盈亏与支撑位，暂不操作。"],
            "levels": {
                "stop_loss_price": None,
                "trailing_stop_price": None,
                "support_price": None,
                "support_label": "20日均线",
                "target_price": None,
                "ma5": None,
                "ma10": None,
                "ma20": None,
            },
            "cpt_used": False,
        }

    closes = [b["close"] for b in valid_bars]
    current_price = round(closes[-1], 3)
    market_value = round(current_price * shares, 2)

    safe_cost = _to_float(cost) or 0.0
    pnl_pct = round(current_price / safe_cost - 1.0, 6) if safe_cost > 0 else None
    pnl_pct_display = round(pnl_pct * 100, 2) if pnl_pct is not None else None
    pnl_amount = round((current_price - safe_cost) * shares, 2) if safe_cost > 0 else None

    ma5 = _ma(closes, 5)
    ma10 = _ma(closes, 10)
    ma20 = _ma(closes, 20)

    bar_dates = [b["date"] for b in valid_bars if b["date"] is not None]
    last_bar_date = max(bar_dates) if bar_dates else None
    is_newly_opened = bool(
        entry_dt is not None and last_bar_date is not None and entry_dt > last_bar_date
    )

    if is_newly_opened:
        # 建仓日在最新行情之后：绝不回退拿买入前历史高点算峰值，也不提前跑止损/止盈
        peak_price = round(safe_cost if safe_cost > 0 else current_price, 3)
        max_pnl_pct = 0.0
        drawdown_from_peak_pct = 0.0
    else:
        peak_candidates: list[float] = []
        if entry_dt is not None:
            after_entry = [
                b for b in valid_bars if b["date"] is not None and b["date"] >= entry_dt
            ]
            if after_entry:
                for b in after_entry:
                    # 买入当日只用收盘价，避免盘中早盘冲高误触发移动止盈
                    if b["date"] == entry_dt:
                        peak_candidates.append(b["close"])
                    else:
                        peak_candidates.append(b["high"])
        if not peak_candidates:
            peak_candidates = [b["high"] for b in valid_bars]
        peak_price = round(max([*peak_candidates, safe_cost, current_price]), 3)
        max_pnl_pct = round(peak_price / safe_cost - 1.0, 6) if safe_cost > 0 else None
        drawdown_from_peak_pct = (
            round((peak_price - current_price) / peak_price, 6) if peak_price > 0 else None
        )

    stop_loss_price = round(safe_cost * (1 - STOP_LOSS_PCT), 2)
    trailing_stop_price = (
        None
        if is_newly_opened
        else (
            round(peak_price * (1 - TRAILING_DRAWDOWN_PCT), 2)
            if max_pnl_pct is not None and max_pnl_pct >= TRAILING_ACTIVATE_PCT
            else None
        )
    )

    cpt_used = bool(
        cpt_levels is not None
        and cpt_levels.basis == "cpt_structure"
        and cpt_levels.stop_price is not None
        and _to_float(cpt_levels.stop_price) is not None
        and float(cpt_levels.stop_price) > 0
    )
    support_price = round(float(cpt_levels.stop_price), 2) if cpt_used and cpt_levels else ma20
    support_label = "CPT结构支撑" if cpt_used else "20日均线"
    target_price = (
        round(float(cpt_levels.target_price), 2)
        if cpt_levels is not None
        and cpt_levels.basis == "cpt_structure"
        and cpt_levels.target_price is not None
        and _to_float(cpt_levels.target_price) is not None
        else None
    )

    reasons: list[str] = []
    if pnl_pct is not None and pnl_pct_display is not None:
        trend_word = "浮盈" if pnl_pct >= 0 else "浮亏"
        reasons.append(
            f"当前价 {current_price:.2f} 元，成本 {safe_cost:.2f} 元，{trend_word} "
            f"{abs(pnl_pct_display):.2f}%（约 {pnl_amount:.2f} 元）。"
        )
    if max_pnl_pct is not None and drawdown_from_peak_pct is not None:
        reasons.append(
            f"持有以来最高 {peak_price:.2f} 元，最高浮盈 {max_pnl_pct * 100:.2f}%，"
            f"从高点回撤 {drawdown_from_peak_pct * 100:.2f}%。"
        )

    if is_newly_opened:
        action = "HOLD"
        action_label = "刚建仓"
        trigger_reason = (
            "建仓日在最新行情之后，等待买入后首个交易日行情再做止损/止盈判定。"
        )
        reasons.append(trigger_reason)
    elif pnl_pct is not None and pnl_pct <= -STOP_LOSS_PCT:
        action = "SELL"
        action_label = "止损卖出"
        trigger_reason = (
            f"亏损已达到 {abs(pnl_pct * 100):.2f}%，触发 -{STOP_LOSS_PCT * 100:.0f}% "
            f"止损线（{stop_loss_price:.2f} 元），先卖出保住本金。"
        )
        reasons.append(trigger_reason)
    elif trailing_stop_price is not None and current_price <= trailing_stop_price:
        action = "SELL"
        action_label = "移动止盈"
        trigger_reason = (
            f"此前盈利超过 {TRAILING_ACTIVATE_PCT * 100:.0f}%，现价已跌破移动止盈线 "
            f"{trailing_stop_price:.2f} 元（高点回撤超 {TRAILING_DRAWDOWN_PCT * 100:.0f}%），"
            "落袋为安。"
        )
        reasons.append(trigger_reason)
    elif support_price is not None and current_price < support_price:
        if temp["is_extreme_ice"]:
            action = "SELL"
            action_label = "破位卖出"
            trigger_reason = (
                f"现价跌破{support_label} {support_price:.2f} 元，且市场处于寒冬冰点，"
                "破位叠加情绪极差，果断卖出避险。"
            )
            reasons.append(trigger_reason)
        else:
            action = "TRIM"
            action_label = "破位减仓"
            trigger_reason = (
                f"现价跌破{support_label} {support_price:.2f} 元，走势转弱，先减仓控制风险。"
            )
            reasons.append(trigger_reason)
    elif temp["is_extreme_ice"]:
        action = "TRIM"
        action_label = "冰点避险减仓"
        trigger_reason = (
            "虽然个股还没破位，但市场处于寒冬冰点，亏钱效应强，主动减仓降低风险。"
        )
        reasons.append(trigger_reason)
    else:
        action = "HOLD"
        action_label = "继续持有"
        trigger_reason = "走势尚未触发止损、移动止盈或破位条件，按计划继续持有。"
        reasons.append(trigger_reason)

    reasons.append(f"市场温度：{temp['label']}。{temp['summary']}")
    if trailing_stop_price is not None:
        reasons.append(f"移动止盈参考位：{trailing_stop_price:.2f} 元。")
    if target_price is not None:
        reasons.append(f"上方结构目标参考位：{target_price:.2f} 元，到目标可考虑分批止盈。")

    headline = f"{name}（{code}）{action_label}：{trigger_reason}"

    return {
        "code": code,
        "name": name,
        "cost": cost,
        "shares": shares,
        "entry_date": entry_date_value,
        "current_price": current_price,
        "market_value": market_value,
        "pnl_pct": pnl_pct,
        "pnl_pct_display": pnl_pct_display,
        "pnl_amount": pnl_amount,
        "peak_price": peak_price,
        "max_pnl_pct": max_pnl_pct,
        "drawdown_from_peak_pct": drawdown_from_peak_pct,
        "action": action,
        "action_label": action_label,
        "needs_attention": action != "HOLD",
        "headline": headline,
        "reasons": reasons,
        "levels": {
            "stop_loss_price": stop_loss_price,
            "trailing_stop_price": trailing_stop_price,
            "support_price": support_price,
            "support_label": support_label,
            "target_price": target_price,
            "ma5": ma5,
            "ma10": ma10,
            "ma20": ma20,
        },
        "cpt_used": cpt_used,
    }


def _truncate(text: str, limit: int = 60) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


def select_daily_picks(
    candidates: Sequence[dict[str, Any]],
    market_stat: dict[str, Any] | None = None,
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """从策略候选里挑出适合普通用户波段跟踪的少数几只票。"""
    temp = market_temperature(market_stat)
    is_ice = bool(temp["is_extreme_ice"])
    effective_limit = min(max(limit, 0), 1) if is_ice else max(limit, 0)
    if effective_limit <= 0:
        return []

    grouped: dict[str, list[dict[str, Any]]] = {}
    for raw in candidates or ():
        if not isinstance(raw, dict):
            continue
        code = str(raw.get("code") or "").strip()
        if not code:
            continue
        name = str(raw.get("name") or "").strip()
        if bool(raw.get("is_st")) or _is_st_name(name):
            continue
        if bool(raw.get("is_one_word")) or bool(raw.get("is_limit_down")):
            continue
        if bool(raw.get("is_limit_up")):
            continue
        runup_5d = _to_float(raw.get("pct_chg_5d"))
        if runup_5d is not None and runup_5d > MAX_5D_RUNUP_PCT:
            continue
        source = str(raw.get("source") or "strategy_signal")
        strategy = str(raw.get("strategy") or "").strip()
        if source != "fallback_trend" and strategy not in SWING_STRATEGIES:
            continue
        item = dict(raw)
        item["_source"] = source
        item["_strategy"] = strategy
        grouped.setdefault(code, []).append(item)

    picks: list[dict[str, Any]] = []
    for code, items in grouped.items():
        strategies: list[str] = []
        strategy_keys: list[str] = []
        scores: list[float] = []
        buy_count = 0
        for item in items:
            key = item["_strategy"] or "fallback_trend"
            label = STRATEGY_LABELS.get(item["_strategy"], item["_strategy"] or "趋势精选")
            if key not in strategy_keys:
                strategy_keys.append(key)
            if label not in strategies:
                strategies.append(label)
            score_val = _to_float(item.get("score"))
            if score_val is not None:
                scores.append(score_val)
            if (
                item["_source"] != "fallback_trend"
                and str(item.get("action") or "").strip().upper() == "BUY"
            ):
                buy_count += 1

        score = round(sum(scores) / len(scores), 1) if scores else 0.0
        name = next(
            (
                str(it.get("name") or "").strip()
                for it in items
                if str(it.get("name") or "").strip()
            ),
            "",
        )
        close = next(
            (v for it in items if (v := _to_float(it.get("close"))) is not None),
            None,
        )
        pct_chg = next(
            (v for it in items if (v := _to_float(it.get("pct_chg"))) is not None),
            None,
        )
        pct_chg_5d = next(
            (v for it in items if (v := _to_float(it.get("pct_chg_5d"))) is not None),
            None,
        )
        ma5 = next((v for it in items if (v := _to_float(it.get("ma5"))) is not None), None)
        ma10 = next((v for it in items if (v := _to_float(it.get("ma10"))) is not None), None)
        ma20 = next((v for it in items if (v := _to_float(it.get("ma20"))) is not None), None)
        reason_candidates = [
            (
                item["_source"] != "fallback_trend"
                and str(item.get("action") or "").strip().upper() == "BUY",
                _to_float(item.get("score")) or 0.0,
                str(item.get("reason") or "").strip(),
            )
            for item in items
            if str(item.get("reason") or "").strip()
        ]
        reason_candidates.sort(key=lambda r: (r[0], r[1]), reverse=True)
        reason_raw = reason_candidates[0][2] if reason_candidates else ""
        source = items[0]["_source"]
        trend_ok = bool(close is not None and ma20 is not None and close > ma20)

        # why：策略名 + 均线位置 + 原始理由（截断）
        why_parts = [f"入选策略：{'、'.join(strategies)}。"]
        if close is not None and ma20 is not None:
            if close > ma20:
                why_parts.append(f"现价 {close:.2f} 站上 20 日均线 {ma20:.2f}，中期趋势偏强。")
            else:
                why_parts.append(f"现价 {close:.2f} 暂低于 20 日均线 {ma20:.2f}，需等企稳确认。")
        if reason_raw:
            why_parts.append(f"策略理由：{_truncate(reason_raw)}")
        why = "".join(why_parts)

        # risk：冰点警示 + 短期涨幅提醒 + 波动提示
        risk_parts: list[str] = []
        if is_ice:
            risk_parts.append("市场处于寒冬冰点，亏钱效应强，仅作观察、务必轻仓并严格止损。")
        if pct_chg_5d is not None and pct_chg_5d > 10:
            risk_parts.append(f"近 5 日已涨 {pct_chg_5d:.1f}%，追高容易吃回撤，等回踩再考虑。")
        if pct_chg_5d is not None and pct_chg_5d > MAX_5D_RUNUP_PCT:
            risk_parts.append("短期涨幅过大，已超出追高阈值。")
        risk_parts.append("波段个股波动难免，单笔亏损到 -7% 要按纪律止损，不承诺必涨。")
        risk = "".join(risk_parts)

        # invalidation：走坏参考位优先 ma20，缺失用 close*(1-STOP_LOSS_PCT)
        if ma20 is not None:
            invalidation = f"收盘跌破 20 日均线 {ma20:.2f} 元视为走势走坏，应减仓或离场。"
        elif close is not None:
            fallback_stop = round(close * (1 - STOP_LOSS_PCT), 2)
            invalidation = (
                f"收盘跌破 {fallback_stop:.2f} 元（现价下方 {STOP_LOSS_PCT * 100:.0f}%）"
                "视为走势走坏，应减仓或离场。"
            )
        else:
            invalidation = "缺少价格数据，无法给出走坏参考位，暂不参与。"

        # watch_zone：观察/参考区间
        if ma5 is not None and ma10 is not None:
            low_ref = min(ma5, ma10)
            high_ref = max(ma5, ma10)
            watch_zone = (
                f"回踩 {low_ref:.2f}～{high_ref:.2f} 元（MA5/MA10 附近）企稳可小仓试错，"
                "不追高、分批参与。"
            )
        elif close is not None:
            watch_zone = (
                f"现价 {close:.2f} 元附近观察，回踩现价下方 2%～4% 分批小仓参与，"
                "不追涨、不承诺必涨。"
            )
        else:
            watch_zone = "缺少价格数据，先观察，不急于参与。"

        picks.append(
            {
                "code": code,
                "name": name,
                "close": close,
                "pct_chg": pct_chg,
                "pct_chg_5d": pct_chg_5d,
                "strategies": strategies,
                "strategy_keys": strategy_keys,
                "strategy_count": len(strategy_keys),
                "score": score,
                "why": why,
                "risk": risk,
                "invalidation": invalidation,
                "watch_zone": watch_zone,
                "source": source,
                "_buy_count": buy_count,
                "_strategy_count": len(strategy_keys),
                "_trend_ok": trend_ok,
            }
        )

    picks.sort(
        key=lambda p: (
            -int(p["_buy_count"] > 0),
            -int(p["_buy_count"]),
            -int(p["_strategy_count"]),
            -int(bool(p["_trend_ok"])),
            -float(p["score"]),
            str(p["code"]),
        )
    )
    selected = picks[:effective_limit]
    for pick in selected:
        pick.pop("_buy_count", None)
        pick.pop("_strategy_count", None)
        pick.pop("_trend_ok", None)
    return selected
