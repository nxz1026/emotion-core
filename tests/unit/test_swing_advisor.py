"""swing_advisor 纯算法模块单测。"""

from __future__ import annotations

from datetime import date, timedelta

from emotion_core.algorithms.swing_advisor import (
    EXTREME_ICE_LIMIT_DOWN,
    MAX_5D_RUNUP_PCT,
    STOP_LOSS_PCT,
    SWING_STRATEGIES,
    TRAILING_ACTIVATE_PCT,
    TRAILING_DRAWDOWN_PCT,
    evaluate_holding,
    market_temperature,
    select_daily_picks,
)
from emotion_core.domain.holding import Levels


def _bar(day: date, close: float, high: float | None = None) -> dict:
    return {
        "date": day,
        "close": close,
        "high": high if high is not None else close,
        "low": close,
        "volume": 1000,
    }


def _bars(closes: list[float], start: date = date(2026, 1, 1)) -> list[dict]:
    return [_bar(start + timedelta(days=i), c) for i, c in enumerate(closes)]


def _hold_args(**overrides):
    args = {
        "code": "600000",
        "name": "测试股",
        "cost": 10.0,
        "shares": 1000,
        "entry_date": None,
        "bars": [],
        "market_stat": None,
        "cpt_levels": None,
    }
    args.update(overrides)
    return args


# ── 常量 ────────────────────────────────────────────────────────────────────
def test_constants():
    assert STOP_LOSS_PCT == 0.07
    assert TRAILING_ACTIVATE_PCT == 0.10
    assert TRAILING_DRAWDOWN_PCT == 0.05
    assert EXTREME_ICE_LIMIT_DOWN == 30
    assert MAX_5D_RUNUP_PCT == 25.0
    assert len(SWING_STRATEGIES) == 8


# ── market_temperature ──────────────────────────────────────────────────────
def test_market_temperature_ice():
    res = market_temperature({"phase": "冰点", "limit_up_count": 20, "limit_down_count": 10})
    assert res["level"] == "cold"
    assert res["label"] == "寒冬冰点"
    assert res["is_extreme_ice"] is True
    assert res["phase"] == "冰点"
    assert res["stats"]["limit_up_count"] == 20


def test_market_temperature_caution():
    res = market_temperature({"phase": "退潮", "limit_up_count": 40, "limit_down_count": 5})
    assert res["level"] == "caution"
    assert res["label"] == "退潮分歧"
    assert res["is_extreme_ice"] is False


def test_market_temperature_warm():
    for phase in ("高潮", "发酵"):
        res = market_temperature({"phase": phase, "limit_up_count": 80, "limit_down_count": 2})
        assert res["level"] == "warm"
        assert res["label"] == "情绪活跃"
        assert res["is_extreme_ice"] is False


def test_market_temperature_mild():
    res = market_temperature({"phase": "修复", "limit_up_count": 50, "limit_down_count": 3})
    assert res["level"] == "mild"
    assert res["label"] == "温和震荡"
    assert res["is_extreme_ice"] is False


def test_market_temperature_empty():
    for stat in (None, {}):
        res = market_temperature(stat)
        assert res["level"] == "mild"
        assert res["label"] == "暂无数据"
        assert res["is_extreme_ice"] is False
        assert res["phase"] == ""
        assert res["summary"]


def test_market_temperature_limit_down_over_30():
    res = market_temperature(
        {"phase": "正常", "limit_up_count": 30, "limit_down_count": EXTREME_ICE_LIMIT_DOWN}
    )
    assert res["is_extreme_ice"] is True
    assert res["level"] == "cold"
    assert res["label"] == "寒冬冰点"


def test_market_temperature_nan_and_force_liquidate():
    res = market_temperature(
        {
            "phase": None,
            "limit_up_count": float("nan"),
            "limit_down_count": None,
            "bomb_rate": float("nan"),
            "force_liquidate": True,
        }
    )
    assert res["is_extreme_ice"] is True
    assert res["stats"]["limit_up_count"] is None
    assert res["stats"]["bomb_rate"] is None


# ── evaluate_holding ────────────────────────────────────────────────────────
def test_evaluate_holding_no_bars():
    res = evaluate_holding(**_hold_args(bars=[]))
    assert res["current_price"] is None
    assert res["market_value"] is None
    assert res["pnl_pct"] is None
    assert res["pnl_amount"] is None
    assert res["action"] == "HOLD"
    assert res["action_label"] == "暂无行情"
    assert res["needs_attention"] is False
    assert res["cpt_used"] is False
    assert isinstance(res["reasons"], list)
    assert res["levels"]["support_price"] is None


def test_evaluate_holding_stop_loss():
    res = evaluate_holding(**_hold_args(bars=_bars([9.2])))
    assert res["action"] == "SELL"
    assert res["action_label"] == "止损卖出"
    assert res["needs_attention"] is True
    assert res["pnl_pct"] <= -STOP_LOSS_PCT
    assert res["pnl_pct_display"] < 0
    assert res["levels"]["stop_loss_price"] == 9.3


def test_evaluate_holding_trailing_take_profit():
    bars = [
        _bar(date(2026, 1, 1), 10.0, 10.0),
        _bar(date(2026, 1, 2), 10.6, 11.2),
        _bar(date(2026, 1, 3), 10.5, 10.6),
    ]
    res = evaluate_holding(
        **_hold_args(entry_date=date(2026, 1, 1), bars=bars)
    )
    assert res["max_pnl_pct"] >= TRAILING_ACTIVATE_PCT
    assert res["drawdown_from_peak_pct"] > TRAILING_DRAWDOWN_PCT
    assert res["levels"]["trailing_stop_price"] == 10.64
    assert res["action"] == "SELL"
    assert res["action_label"] == "移动止盈"


def test_evaluate_holding_trailing_not_triggered():
    bars = [
        _bar(date(2026, 1, 1), 10.0, 10.0),
        _bar(date(2026, 1, 2), 10.6, 11.2),
        _bar(date(2026, 1, 3), 11.0, 11.0),
    ]
    res = evaluate_holding(
        **_hold_args(entry_date=date(2026, 1, 1), bars=bars)
    )
    assert res["max_pnl_pct"] >= TRAILING_ACTIVATE_PCT
    assert res["levels"]["trailing_stop_price"] == 10.64
    assert res["action"] == "HOLD"
    assert res["action_label"] == "继续持有"


def test_evaluate_holding_break_ma20_trim():
    closes = [10.0] * 19 + [9.5]
    res = evaluate_holding(**_hold_args(bars=_bars(closes)))
    assert res["levels"]["ma20"] == 9.97
    assert res["action"] == "TRIM"
    assert res["action_label"] == "破位减仓"
    assert res["levels"]["support_label"] == "20日均线"


def test_evaluate_holding_extreme_ice_and_break():
    closes = [10.0] * 19 + [9.5]
    res = evaluate_holding(
        **_hold_args(
            bars=_bars(closes),
            market_stat={"phase": "冰点", "limit_down_count": 10},
        )
    )
    assert res["action"] == "SELL"
    assert res["action_label"] == "破位卖出"


def test_evaluate_holding_extreme_ice_no_break():
    res = evaluate_holding(
        **_hold_args(
            bars=_bars([10.0]),
            market_stat={"phase": "冰点", "limit_down_count": 10},
        )
    )
    assert res["action"] == "TRIM"
    assert res["action_label"] == "冰点避险减仓"


def test_evaluate_holding_normal_hold():
    res = evaluate_holding(**_hold_args(bars=_bars([10.2])))
    assert res["action"] == "HOLD"
    assert res["action_label"] == "继续持有"
    assert res["needs_attention"] is False
    assert res["levels"]["ma5"] is None
    assert res["levels"]["ma10"] is None
    assert res["levels"]["ma20"] is None


def test_evaluate_holding_cpt_support_priority():
    closes = [10.0] * 19 + [9.5]
    cpt = Levels(
        buy_reference=9.0,
        stop_price=9.4,
        target_price=12.345,
        basis="cpt_structure",
        detail="test",
    )
    res = evaluate_holding(**_hold_args(bars=_bars(closes), cpt_levels=cpt))
    assert res["cpt_used"] is True
    assert res["levels"]["support_price"] == 9.4
    assert res["levels"]["support_label"] == "CPT结构支撑"
    assert res["levels"]["target_price"] == 12.35
    # 现价 9.5 在 CPT 支撑 9.4 之上，虽低于 MA20 也不触发破位
    assert res["action"] == "HOLD"
    assert res["action_label"] == "继续持有"


# ── select_daily_picks ──────────────────────────────────────────────────────
def _cand(**overrides):
    base = {
        "code": "600001",
        "name": "候选股",
        "strategy": "bull_trend",
        "score": 80.0,
        "confidence": 0.8,
        "reason": "均线多头排列，量能温和",
        "close": 10.5,
        "pct_chg": 2.0,
        "pct_chg_5d": 5.0,
        "ma5": 10.2,
        "ma10": 10.0,
        "ma20": 9.8,
    }
    base.update(overrides)
    return base


def test_select_daily_picks_filters():
    candidates = [
        _cand(code="000001", name="ST风险"),
        _cand(code="000002", name="*st退市"),
        _cand(code="000003", name="正常股", is_st=True),
        _cand(code="000004", name="一字板", is_one_word=True),
        _cand(code="000005", name="跌停股", is_limit_down=True),
        _cand(code="000006", name="暴涨股", pct_chg_5d=25.1),
        _cand(code="000007", name="非波段", strategy="dragon_leader"),
        _cand(code="000008", name="保留股"),
    ]
    picks = select_daily_picks(candidates, limit=10)
    codes = [p["code"] for p in picks]
    assert codes == ["000008"]


def test_select_daily_picks_resonance_priority():
    candidates = [
        _cand(code="600002", strategy="bull_trend", score=90.0, close=10.5, ma20=9.8),
        _cand(
            code="600001",
            strategy="bull_trend",
            score=70.0,
            close=10.5,
            ma20=9.8,
        ),
        _cand(
            code="600001",
            strategy="shrink_pullback",
            score=80.0,
            close=10.5,
            ma20=9.8,
        ),
    ]
    picks = select_daily_picks(candidates, limit=3)
    assert [p["code"] for p in picks] == ["600001", "600002"]
    first = picks[0]
    assert first["strategy_count"] == 2
    assert first["strategy_keys"] == ["bull_trend", "shrink_pullback"]
    assert first["strategies"] == ["多头趋势", "缩量回踩"]
    assert first["score"] == 75.0


def test_select_daily_picks_ice_limits_to_one_with_warning():
    candidates = [
        _cand(code="600003", score=90.0),
        _cand(code="600004", score=85.0),
        _cand(code="600005", score=80.0),
    ]
    picks = select_daily_picks(
        candidates,
        {"phase": "冰点", "limit_up_count": 10, "limit_down_count": 40},
        limit=3,
    )
    assert len(picks) == 1
    assert "冰点" in picks[0]["risk"]


def test_select_daily_picks_fallback_trend_kept():
    candidates = [
        _cand(
            code="600006",
            name="兜底股",
            strategy="",
            source="fallback_trend",
            close=10.0,
            ma20=None,
            ma5=None,
            ma10=None,
        )
    ]
    picks = select_daily_picks(candidates, limit=3)
    assert len(picks) == 1
    pick = picks[0]
    assert pick["source"] == "fallback_trend"
    assert pick["strategies"] == ["趋势精选"]
    assert pick["invalidation"]
    assert "9.30" in pick["invalidation"]


def test_select_daily_picks_output_fields_and_determinism():
    candidates = [
        _cand(code="600008", score=80.0),
        _cand(code="600007", score=80.0),
    ]
    picks = select_daily_picks(candidates, limit=3)
    assert [p["code"] for p in picks] == ["600007", "600008"]
    expected_keys = {
        "code",
        "name",
        "close",
        "pct_chg",
        "pct_chg_5d",
        "strategies",
        "strategy_keys",
        "score",
        "why",
        "risk",
        "invalidation",
        "watch_zone",
        "source",
    }
    assert expected_keys <= set(picks[0])
    assert picks[0]["source"] == "strategy_signal"
    assert picks[0]["why"]
    assert picks[0]["watch_zone"]
