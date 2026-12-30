"""每日波段简报 + 持仓 CRUD 服务（Phase 2）。

职责：
- 持仓增删改查的参数校验与 `holding_store` 调用（供 HTTP API / CLI 复用）；
- 汇总当日大盘温度、策略精选、在仓评估，产出 `daily_brief()` 与推送文本；
- CPT 结构位为可选增强：任何异常/缺失一律降级，绝不阻断简报生成。
"""

from __future__ import annotations

import logging
import math
from datetime import date, datetime
from typing import Any

import pandas as pd

from emotion_core.algorithms import levels, swing_advisor
from emotion_core.data import holding_store
from emotion_core.services import cpt_client
from emotion_core.utils.db import query_df

log = logging.getLogger("emotion_core.services.advisor_service")

_SIGNAL_SQL = """
SELECT code, name, strategy, action, score, confidence, reason
FROM strategy_signal
WHERE trade_date = %s AND action IN ('BUY', 'WATCH')
ORDER BY score DESC, code
"""
_STOCK_BASIC_BY_CODES_SQL = "SELECT code, name, is_st FROM stock_basic WHERE code = ANY(%s)"
_DERIVED_BY_CODES_SQL = (
    "SELECT code, is_limit_up, is_one_word, is_limit_down FROM derived_bar "
    "WHERE code = ANY(%s) AND date = %s"
)
_BARS_BY_CODES_SQL = """
SELECT code, date, close, high, low, volume, pre_close
FROM (
    SELECT code, date, close, high, low, volume, pre_close,
           row_number() OVER (PARTITION BY code ORDER BY date DESC) AS rn
    FROM daily_bar
    WHERE code = ANY(%s) AND date <= %s
) t
WHERE rn <= %s
ORDER BY code, date
"""
_FALLBACK_TOP_SQL = """
SELECT b.code, b.close, b.pre_close, b.amount, s.name, s.is_st
FROM daily_bar b
JOIN stock_basic s ON s.code = b.code
WHERE b.date = %s AND COALESCE(s.is_st, false) = false
ORDER BY b.amount DESC NULLS LAST
LIMIT 50
"""
_HOLDING_BARS_SQL = """
SELECT date, close, high, low, volume
FROM (
    SELECT date, close, high, low, volume,
           row_number() OVER (ORDER BY date DESC) AS rn
    FROM daily_bar
    WHERE code = %s AND date <= %s
) t
WHERE rn <= 60 OR date >= %s
ORDER BY date
"""


def _norm_code(code: Any) -> str:
    if isinstance(code, bool) or code is None:
        raise ValueError("code 必须是 6 位数字")
    text = str(code).strip()
    if not text.isdigit() or len(text) > 6:
        raise ValueError(f"code 必须是 6 位数字：{code!r}")
    return text.zfill(6)


def _try_norm_code(code: Any) -> str | None:
    try:
        return _norm_code(code)
    except ValueError:
        return None


def _parse_date(val: Any, default: date | None = None) -> date | None:
    if val is None:
        return default
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text:
        return default
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise ValueError(f"日期格式非法：{val!r}") from exc


def _finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _pos_float(val: Any, field: str) -> float:
    num = _finite_float(val)
    if num is None or num <= 0:
        raise ValueError(f"{field} 必须为正数：{val!r}")
    return num


def _pos_int(val: Any, field: str) -> int:
    num = _finite_float(val)
    if num is None or num <= 0 or not num.is_integer():
        raise ValueError(f"{field} 必须为正整数：{val!r}")
    return int(num)


def _rows(df: Any) -> list[dict[str, Any]]:
    if df is None or getattr(df, "empty", True):
        return []
    return [dict(r) for r in df.to_dict("records")]


def _latest_trade_date() -> date | None:
    rows = _rows(query_df("SELECT max(date) AS d FROM daily_bar"))
    if not rows:
        return None
    val = rows[0].get("d")
    if val is None or pd.isna(val):
        return None
    return _parse_date(val)


def _load_bars(codes: list[str], trade_date: date, max_bars: int = 25) -> dict[str, list[dict]]:
    if not codes:
        return {}
    rows = _rows(query_df(_BARS_BY_CODES_SQL, (codes, trade_date, max_bars)))
    out: dict[str, list[dict]] = {}
    for row in rows:
        code = _try_norm_code(row.get("code"))
        if code is None:
            continue
        out.setdefault(code, []).append(row)
    for items in out.values():
        items.sort(key=lambda r: str(r.get("date") or ""))
    return out


def _load_derived(codes: list[str], trade_date: date) -> dict[str, dict]:
    if not codes:
        return {}
    rows = _rows(query_df(_DERIVED_BY_CODES_SQL, (codes, trade_date)))
    out: dict[str, dict] = {}
    for row in rows:
        code = _try_norm_code(row.get("code"))
        if code is not None:
            out[code] = row
    return out


def _metrics_from_bars(bars: list[dict[str, Any]]) -> dict[str, Any]:
    valid: list[dict[str, Any]] = []
    closes: list[float] = []
    for bar in bars or ():
        close = _finite_float(bar.get("close"))
        if close is None or close <= 0:
            continue
        valid.append(bar)
        closes.append(close)
    if not closes:
        return {}
    close = round(closes[-1], 3)
    pre_close = _finite_float(valid[-1].get("pre_close"))
    if (pre_close is None or pre_close <= 0) and len(closes) >= 2:
        pre_close = closes[-2]
    pct_chg = (
        round((close / pre_close - 1.0) * 100.0, 2)
        if pre_close is not None and pre_close > 0
        else None
    )
    base5 = closes[-6] if len(closes) >= 6 else (closes[0] if len(closes) > 1 else None)
    pct_chg_5d = (
        round((close / base5 - 1.0) * 100.0, 2)
        if base5 is not None and base5 > 0
        else None
    )

    def _ma(n: int) -> float | None:
        if len(closes) < n:
            return None
        return round(sum(closes[-n:]) / n, 2)

    return {
        "close": close,
        "pct_chg": pct_chg,
        "pct_chg_5d": pct_chg_5d,
        "ma5": _ma(5),
        "ma10": _ma(10),
        "ma20": _ma(20),
    }


def create_holding(
    *,
    code: str,
    entry_price: float,
    shares: int,
    entry_date: date | str | None = None,
    note: str = "",
) -> dict[str, Any]:
    norm_code = _norm_code(code)
    price = _pos_float(entry_price, "entry_price")
    qty = _pos_int(shares, "shares")
    parsed = _parse_date(entry_date)
    if parsed is None:
        parsed = _latest_trade_date()
        if parsed is None:
            raise ValueError("无法确定最新交易日，请显式传入 entry_date")
    clean_note = str(note or "")
    position_id = holding_store.add_position(norm_code, price, qty, parsed, clean_note)
    return {
        "id": int(position_id),
        "code": norm_code,
        "entry_date": parsed.isoformat(),
        "entry_price": price,
        "shares": qty,
        "note": clean_note,
    }


def edit_holding(
    position_id: int,
    *,
    entry_price: float | None = None,
    shares: int | None = None,
    entry_date: date | str | None = None,
    note: str | None = None,
) -> bool:
    pid = _pos_int(position_id, "position_id")
    price = _pos_float(entry_price, "entry_price") if entry_price is not None else None
    qty = _pos_int(shares, "shares") if shares is not None else None
    parsed = _parse_date(entry_date) if entry_date is not None else None
    clean_note = str(note) if note is not None else None
    return holding_store.update_position(
        pid,
        entry_price=price,
        shares=qty,
        entry_date=parsed,
        note=clean_note,
    )


def close_holding(
    position_id: int,
    *,
    close_price: float | None = None,
    closed_date: date | str | None = None,
) -> bool:
    pid = _pos_int(position_id, "position_id")
    price = _pos_float(close_price, "close_price") if close_price is not None else None
    parsed = _parse_date(closed_date) if closed_date is not None else None
    return holding_store.close_position(pid, close_price=price, closed_date=parsed)


def remove_holding(position_id: int) -> bool:
    pid = _pos_int(position_id, "position_id")
    return holding_store.delete_position(pid)


def _load_cpt_levels(code: str, close: float) -> Any:
    if not cpt_client.cpt_enabled():
        return None
    try:
        snapshot = cpt_client.fetch_snapshot(code)
        overlays = cpt_client.snapshot_overlays(snapshot)
        if not overlays:
            log.warning("CPT overlays 缺失（%s），结构位降级", code)
            return None
        ratio = None
        if cpt_client.recommendation_enabled():
            rec = cpt_client.fetch_recommendation(code)
            ratio = cpt_client.price_ratio_of(rec)
        if ratio is None:
            log.warning("CPT price_ratio 缺失（%s），结构位降级", code)
            return None
        return levels.structure_levels(overlays, ratio, close=close)
    except Exception as exc:  # noqa: BLE001 - 任何异常都不得阻断简报
        log.warning("CPT 结构位计算失败（%s）：%s: %s", code, type(exc).__name__, exc)
        return None


def _build_signal_candidates(
    trade_date: date, stat_row: dict[str, Any] | None, limit: int
) -> list[dict[str, Any]]:
    signals = _rows(query_df(_SIGNAL_SQL, (trade_date,)))
    if not signals:
        return []
    codes: list[str] = []
    normalized: list[tuple[dict[str, Any], str]] = []
    for sig in signals:
        code = _try_norm_code(sig.get("code"))
        if code is None:
            continue
        normalized.append((sig, code))
        if code not in codes:
            codes.append(code)
    if not codes:
        return []
    stock_map: dict[str, dict] = {}
    for row in _rows(query_df(_STOCK_BASIC_BY_CODES_SQL, (codes,))):
        code = _try_norm_code(row.get("code"))
        if code is not None:
            stock_map[code] = row
    bars_map = _load_bars(codes, trade_date, 25)
    derived_map = _load_derived(codes, trade_date)
    candidates: list[dict[str, Any]] = []
    for sig, code in normalized:
        stock = stock_map.get(code, {})
        strategy_key = str(sig.get("strategy") or "").strip()
        sig_name = str(sig.get("name") or "").strip()
        # strategy_signal.name 在存量数据里实测存的是策略名而非股票简称，必须优先取 stock_basic.name
        fallback_name = sig_name if sig_name != strategy_key else ""
        name = str(stock.get("name") or fallback_name).strip()
        metrics = _metrics_from_bars(bars_map.get(code, []))
        drv = derived_map.get(code, {})
        candidates.append(
            {
                "code": code,
                "name": name,
                "strategy": strategy_key,
                "action": sig.get("action"),
                "score": sig.get("score"),
                "confidence": sig.get("confidence"),
                "reason": sig.get("reason") or "",
                "close": metrics.get("close"),
                "pct_chg": metrics.get("pct_chg"),
                "pct_chg_5d": metrics.get("pct_chg_5d"),
                "ma5": metrics.get("ma5"),
                "ma10": metrics.get("ma10"),
                "ma20": metrics.get("ma20"),
                "is_st": bool(stock.get("is_st")),
                "is_limit_up": bool(drv.get("is_limit_up")),
                "is_one_word": bool(drv.get("is_one_word")),
                "is_limit_down": bool(drv.get("is_limit_down")),
                "source": "strategy_signal",
            }
        )
    return swing_advisor.select_daily_picks(candidates, stat_row, limit=limit)


def _fallback_picks(
    trade_date: date, stat_row: dict[str, Any] | None, limit: int
) -> list[dict[str, Any]]:
    rows = _rows(query_df(_FALLBACK_TOP_SQL, (trade_date,)))
    if not rows:
        return []
    codes: list[str] = []
    for row in rows:
        code = _try_norm_code(row.get("code"))
        if code is not None and code not in codes:
            codes.append(code)
    bars_map = _load_bars(codes, trade_date, 25)
    derived_map = _load_derived(codes, trade_date)
    candidates: list[dict[str, Any]] = []
    for row in rows:
        code = _try_norm_code(row.get("code"))
        if code is None:
            continue
        name = str(row.get("name") or "").strip()
        if bool(row.get("is_st")):
            continue
        metrics = _metrics_from_bars(bars_map.get(code, []))
        close = metrics.get("close")
        ma20 = metrics.get("ma20")
        pct_chg = metrics.get("pct_chg")
        if close is None or ma20 is None or pct_chg is None:
            continue
        if close <= ma20 or not (1.0 <= pct_chg <= 6.0):
            continue
        drv = derived_map.get(code, {})
        candidates.append(
            {
                "code": code,
                "name": name,
                "strategy": "",
                "reason": (
                    f"当日涨幅 {pct_chg:.2f}%，收盘 {close:.2f} 站上 20 日均线 {ma20:.2f}。"
                ),
                "close": close,
                "pct_chg": pct_chg,
                "pct_chg_5d": metrics.get("pct_chg_5d"),
                "ma5": metrics.get("ma5"),
                "ma10": metrics.get("ma10"),
                "ma20": ma20,
                "is_st": False,
                "is_limit_up": bool(drv.get("is_limit_up")),
                "is_one_word": bool(drv.get("is_one_word")),
                "is_limit_down": bool(drv.get("is_limit_down")),
                "source": "fallback_trend",
            }
        )
    return swing_advisor.select_daily_picks(candidates, stat_row, limit=limit)


def _empty_summary() -> dict[str, Any]:
    return {
        "holding_count": 0,
        "total_market_value": 0.0,
        "total_cost_value": 0.0,
        "total_pnl_amount": 0.0,
        "total_pnl_pct_display": 0.0,
        "attention_count": 0,
    }


def _summarize(holdings: list[dict[str, Any]]) -> dict[str, Any]:
    total_mv = 0.0
    total_cost = 0.0
    total_pnl = 0.0
    attention = 0
    for h in holdings:
        mv = _finite_float(h.get("market_value"))
        if mv is not None:
            total_mv += mv
        cost = _finite_float(h.get("cost")) or 0.0
        shares = _finite_float(h.get("shares")) or 0.0
        total_cost += cost * shares
        pnl = _finite_float(h.get("pnl_amount"))
        if pnl is not None:
            total_pnl += pnl
        if h.get("needs_attention"):
            attention += 1
    pnl_pct_display = (
        round(total_pnl / total_cost * 100.0, 2) if total_cost > 0 else 0.0
    )
    return {
        "holding_count": len(holdings),
        "total_market_value": round(total_mv, 2),
        "total_cost_value": round(total_cost, 2),
        "total_pnl_amount": round(total_pnl, 2),
        "total_pnl_pct_display": pnl_pct_display,
        "attention_count": attention,
    }


def _evaluate_positions(
    trade_date: date,
    stat_row: dict[str, Any] | None,
    use_cpt: bool,
) -> list[dict[str, Any]]:
    positions = holding_store.open_positions_full()
    valid_positions: list[tuple[dict[str, Any], str]] = []
    codes: list[str] = []
    for pos in positions:
        code = _try_norm_code(pos.get("code"))
        if code is None:
            log.warning("持仓 code 非法：%r，跳过", pos.get("code"))
            continue
        valid_positions.append((pos, code))
        if code not in codes:
            codes.append(code)
    names_map: dict[str, str] = {}
    if codes:
        for row in _rows(query_df(_STOCK_BASIC_BY_CODES_SQL, (codes,))):
            code = _try_norm_code(row.get("code"))
            if code is not None:
                names_map[code] = str(row.get("name") or "")
    holdings: list[dict[str, Any]] = []
    for pos, code in valid_positions:
        entry_date = _parse_date(pos.get("entry_date"))
        name = names_map.get(code, "")
        bars = _rows(
            query_df(_HOLDING_BARS_SQL, (code, trade_date, entry_date or trade_date))
        )
        metrics = _metrics_from_bars(bars)
        close = metrics.get("close")
        cpt_levels = None
        if use_cpt and cpt_client.cpt_enabled() and close is not None:
            cpt_levels = _load_cpt_levels(code, close)
        result = swing_advisor.evaluate_holding(
            code=code,
            name=name,
            cost=float(pos.get("entry_price") or 0.0),
            shares=int(pos.get("shares") or 0),
            entry_date=entry_date,
            bars=bars,
            market_stat=stat_row,
            cpt_levels=cpt_levels,
        )
        result["position_id"] = pos.get("id")
        result["note"] = pos.get("note") or ""
        holdings.append(result)
    return holdings


def daily_brief(
    trade_date: date | None = None,
    *,
    limit: int = 3,
    use_cpt: bool = True,
) -> dict[str, Any]:
    if trade_date is None:
        trade_date = _latest_trade_date()
    else:
        trade_date = _parse_date(trade_date)
    if trade_date is None:
        return {
            "trade_date": None,
            "market_temp": swing_advisor.market_temperature(None),
            "picks": [],
            "picks_source": "none",
            "holdings": [],
            "summary": _empty_summary(),
            "cpt_enabled": cpt_client.cpt_enabled(),
        }

    stat_rows = _rows(
        query_df("SELECT * FROM market_stat WHERE date = %s", (trade_date,))
    )
    stat_row = stat_rows[0] if stat_rows else None
    temp = swing_advisor.market_temperature(stat_row)

    picks = _build_signal_candidates(trade_date, stat_row, limit)
    picks_source = "strategy_signal" if picks else "none"
    if not picks:
        picks = _fallback_picks(trade_date, stat_row, limit)
        if picks:
            picks_source = "fallback_trend"
        else:
            picks_source = "none"

    holdings = _evaluate_positions(trade_date, stat_row, use_cpt)
    summary = _summarize(holdings)
    return {
        "trade_date": trade_date.isoformat(),
        "market_temp": temp,
        "picks": picks,
        "picks_source": picks_source,
        "holdings": holdings,
        "summary": summary,
        "cpt_enabled": bool(use_cpt and cpt_client.cpt_enabled()),
    }


def format_push_message(brief: dict[str, Any]) -> str:
    trade_date = brief.get("trade_date") or "未知日期"
    temp = brief.get("market_temp") or {}
    label = temp.get("label") or "暂无数据"
    advice = temp.get("summary") or ""
    lines: list[str] = [f"【每日波段简报】{trade_date}｜大盘温度：{label}"]
    if advice:
        lines.append(f"一句话建议：{advice}")
    lines.append("")
    lines.append("【持仓盯盘】")
    holdings = brief.get("holdings") or []
    if not holdings:
        lines.append("当前无在仓记录")
    else:
        ordered = sorted(
            holdings, key=lambda h: 0 if h.get("needs_attention") else 1
        )
        for h in ordered:
            name = h.get("name") or ""
            code = h.get("code") or ""
            action_label = h.get("action_label") or h.get("action") or ""
            pnl = h.get("pnl_pct_display")
            pnl_text = f"{pnl:+.2f}%" if pnl is not None else "--"
            lv = h.get("levels") or {}
            key_parts: list[str] = []
            stop = lv.get("stop_loss_price")
            if stop is not None:
                key_parts.append(f"止损 {stop:.2f}")
            support = lv.get("support_price")
            if support is not None:
                support_label = lv.get("support_label") or "支撑"
                key_parts.append(f"{support_label} {support:.2f}")
            trailing = lv.get("trailing_stop_price")
            if trailing is not None:
                key_parts.append(f"移动止盈 {trailing:.2f}")
            target = lv.get("target_price")
            if target is not None:
                key_parts.append(f"目标 {target:.2f}")
            head = f"- {name}（{code}）{action_label}｜盈亏 {pnl_text}"
            if key_parts:
                head += f"｜关键位：{' / '.join(key_parts)}"
            lines.append(head)
            headline = h.get("headline") or ""
            if not headline:
                reasons = h.get("reasons") or []
                headline = reasons[0] if reasons else ""
            if headline:
                lines.append(f"  {headline}")
    lines.append("")
    lines.append("【今日精选】")
    picks = brief.get("picks") or []
    if not picks:
        lines.append("今日暂无精选标的。")
    else:
        for pick in picks[:3]:
            code = pick.get("code") or ""
            name = pick.get("name") or ""
            strategies = pick.get("strategies") or []
            strategy_text = "、".join(str(s) for s in strategies) or "趋势精选"
            lines.append(f"- {code} {name}｜策略：{strategy_text}")
            lines.append(f"  为什么选：{pick.get('why') or ''}")
            lines.append(f"  走坏参考：{pick.get('invalidation') or ''}")
    return "\n".join(lines)
