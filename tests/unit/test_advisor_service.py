"""`advisor_service`：持仓 CRUD 校验、每日简报主路/兜底/空库/CPT 降级、推送文本。"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd
import pytest

from emotion_core.services import advisor_service as adv

D = date(2026, 10, 13)


def _make_bars(
    code: str,
    *,
    n: int = 25,
    base: float = 10.0,
    last_close: float | None = None,
    last_pre_close: float | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    start = D - timedelta(days=n - 1)
    for i in range(n):
        day = start + timedelta(days=i)
        close = base
        pre_close = base
        if i == n - 1:
            if last_close is not None:
                close = last_close
            if last_pre_close is not None:
                pre_close = last_pre_close
            else:
                pre_close = base
        rows.append(
            {
                "code": code,
                "date": day,
                "close": close,
                "high": close * 1.01,
                "low": close * 0.99,
                "volume": 100000.0,
                "pre_close": pre_close,
            }
        )
    return rows


def _stat() -> dict[str, Any]:
    return {
        "date": D,
        "phase": "发酵",
        "limit_up_count": 55,
        "limit_down_count": 3,
        "max_limit_days": 5,
        "bomb_rate": 0.15,
        "buy_window": "OPEN",
        "force_liquidate": False,
    }


def _install_query(
    monkeypatch,
    *,
    latest: date | None = D,
    stat: dict[str, Any] | None = None,
    signals: list[dict[str, Any]] | None = None,
    fallback_rows: list[dict[str, Any]] | None = None,
    stock_rows: list[dict[str, Any]] | None = None,
    derived_rows: list[dict[str, Any]] | None = None,
    bars: dict[str, list[dict[str, Any]]] | None = None,
    holding_names: dict[str, str] | None = None,
    holding_bars: dict[str, list[dict[str, Any]]] | None = None,
) -> list[str]:
    seen: list[str] = []
    signals = signals or []
    fallback_rows = fallback_rows or []
    stock_rows = stock_rows or []
    derived_rows = derived_rows or []
    bars = bars or {}
    holding_names = holding_names or {}
    holding_bars = holding_bars or {}

    def _q(sql: str, params: Any = ()) -> pd.DataFrame:
        seen.append(sql)
        if "max(date)" in sql:
            if latest is None:
                return pd.DataFrame()
            return pd.DataFrame([{"d": latest}])
        if "FROM market_stat" in sql:
            return pd.DataFrame([stat]) if stat else pd.DataFrame()
        if "FROM strategy_signal" in sql:
            return pd.DataFrame(signals) if signals else pd.DataFrame()
        if "JOIN stock_basic" in sql:
            return pd.DataFrame(fallback_rows) if fallback_rows else pd.DataFrame()
        if "FROM derived_bar" in sql:
            return pd.DataFrame(derived_rows) if derived_rows else pd.DataFrame()
        if "FROM stock_basic" in sql:
            if "ANY" in sql:
                return pd.DataFrame(stock_rows) if stock_rows else pd.DataFrame()
            code = str(params[0])
            if code in holding_names:
                return pd.DataFrame([{"name": holding_names[code]}])
            return pd.DataFrame()
        if "rn <= 60" in sql:
            code = str(params[0])
            rows = holding_bars.get(code, [])
            if not rows:
                return pd.DataFrame()
            return pd.DataFrame(
                [
                    {k: r[k] for k in ("date", "close", "high", "low", "volume")}
                    for r in rows
                ]
            )
        if "row_number() OVER (PARTITION BY code" in sql:
            codes = list(params[0])
            out: list[dict[str, Any]] = []
            for code in codes:
                out.extend(bars.get(code, []))
            return pd.DataFrame(out) if out else pd.DataFrame()
        return pd.DataFrame()

    monkeypatch.setattr(adv, "query_df", _q)
    return seen


class TestHoldingCrud:
    def test_create_holding_normal(self, monkeypatch):
        captured: dict[str, Any] = {}

        def _add(code, price, shares, entry_date, note=""):
            captured.update(
                code=code, price=price, shares=shares, entry_date=entry_date, note=note
            )
            return 9

        monkeypatch.setattr(adv.holding_store, "add_position", _add)
        out = adv.create_holding(
            code="1811", entry_price=8.5, shares=1000, entry_date="2026-10-13", note="波段"
        )
        assert out == {
            "id": 9,
            "code": "001811",
            "entry_date": "2026-10-13",
            "entry_price": 8.5,
            "shares": 1000,
            "note": "波段",
        }
        assert captured["code"] == "001811"
        assert captured["entry_date"] == D

    def test_create_holding_default_latest_trade_date(self, monkeypatch):
        _install_query(monkeypatch, latest=D)
        captured: dict[str, Any] = {}

        def _add(code, price, shares, entry_date, note=""):
            captured["entry_date"] = entry_date
            return 3

        monkeypatch.setattr(adv.holding_store, "add_position", _add)
        out = adv.create_holding(code="601811", entry_price=10, shares=100)
        assert out["entry_date"] == D.isoformat()
        assert captured["entry_date"] == D

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"code": "ABC", "entry_price": 10, "shares": 100},
            {"code": "601811", "entry_price": 0, "shares": 100},
            {"code": "601811", "entry_price": 10, "shares": 0},
            {"code": "601811", "entry_price": 10, "shares": 100, "entry_date": "bad"},
        ],
    )
    def test_create_holding_validation(self, monkeypatch, kwargs):
        monkeypatch.setattr(
            adv.holding_store, "add_position", lambda *a, **k: pytest.fail("不该写库")
        )
        with pytest.raises(ValueError):
            adv.create_holding(**kwargs)

    def test_edit_holding_normal(self, monkeypatch):
        seen: dict[str, Any] = {}

        def _upd(position_id, **kwargs):
            seen["id"] = position_id
            seen.update(kwargs)
            return True

        monkeypatch.setattr(adv.holding_store, "update_position", _upd)
        assert (
            adv.edit_holding(
                5, entry_price=9.0, shares=200, entry_date="2026-10-12", note="改"
            )
            is True
        )
        assert seen == {
            "id": 5,
            "entry_price": 9.0,
            "shares": 200,
            "entry_date": date(2026, 10, 12),
            "note": "改",
        }

    def test_edit_holding_validation(self, monkeypatch):
        monkeypatch.setattr(
            adv.holding_store, "update_position", lambda *a, **k: pytest.fail("不该写库")
        )
        with pytest.raises(ValueError):
            adv.edit_holding(0, shares=100)
        with pytest.raises(ValueError):
            adv.edit_holding(1, entry_price=-1)
        with pytest.raises(ValueError):
            adv.edit_holding(1, shares=1.5)

    def test_close_holding_normal(self, monkeypatch):
        seen: dict[str, Any] = {}

        def _close(position_id, *, close_price=None, closed_date=None):
            seen.update(
                id=position_id, close_price=close_price, closed_date=closed_date
            )
            return True

        monkeypatch.setattr(adv.holding_store, "close_position", _close)
        assert adv.close_holding(7, close_price=11.0, closed_date="2026-10-14") is True
        assert seen == {"id": 7, "close_price": 11.0, "closed_date": date(2026, 10, 14)}

    def test_close_holding_validation(self, monkeypatch):
        monkeypatch.setattr(
            adv.holding_store, "close_position", lambda *a, **k: pytest.fail("不该写库")
        )
        with pytest.raises(ValueError):
            adv.close_holding(-1)
        with pytest.raises(ValueError):
            adv.close_holding(1, close_price=0)
        with pytest.raises(ValueError):
            adv.close_holding(1, closed_date="bad-date")

    def test_remove_holding_normal(self, monkeypatch):
        seen: list[int] = []
        monkeypatch.setattr(
            adv.holding_store, "delete_position", lambda pid: seen.append(pid) or True
        )
        assert adv.remove_holding(8) is True
        assert seen == [8]
        with pytest.raises(ValueError):
            adv.remove_holding(0)


class TestDailyBrief:
    def test_main_path_with_signal_and_holding(self, monkeypatch):
        _install_query(
            monkeypatch,
            stat=_stat(),
            signals=[
                {
                    "code": "601811",
                    "name": "新华文轩",
                    "strategy": "bull_trend",
                    "action": "BUY",
                    "score": 88,
                    "confidence": 0.8,
                    "reason": "均线多头排列，量能温和放大。",
                }
            ],
            stock_rows=[{"code": "601811", "name": "新华文轩", "is_st": False}],
            derived_rows=[
                {
                    "code": "601811",
                    "is_limit_up": False,
                    "is_one_word": False,
                    "is_limit_down": False,
                }
            ],
            bars={"601811": _make_bars("601811", last_close=10.3, last_pre_close=10.0)},
            holding_names={"601811": "新华文轩"},
            holding_bars={
                "601811": _make_bars("601811", last_close=10.0, last_pre_close=9.9)
            },
        )
        monkeypatch.setattr(
            adv.holding_store,
            "open_positions_full",
            lambda: [
                {
                    "id": 11,
                    "code": "601811",
                    "entry_date": D - timedelta(days=10),
                    "entry_price": 12.0,
                    "shares": 1000,
                    "status": "OPEN",
                    "note": "测试仓",
                }
            ],
        )
        monkeypatch.setattr(adv.cpt_client, "cpt_enabled", lambda: False)
        brief = adv.daily_brief(use_cpt=False)
        assert brief["trade_date"] == D.isoformat()
        assert brief["picks_source"] == "strategy_signal"
        assert len(brief["picks"]) == 1
        pick = brief["picks"][0]
        assert pick["code"] == "601811" and pick["source"] == "strategy_signal"
        assert "多头趋势" in pick["strategies"]
        assert len(brief["holdings"]) == 1
        h = brief["holdings"][0]
        assert h["position_id"] == 11 and h["note"] == "测试仓"
        assert h["action"] == "SELL"
        assert brief["summary"]["holding_count"] == 1
        assert brief["summary"]["attention_count"] == 1
        assert brief["summary"]["total_cost_value"] == 12000.0
        assert brief["summary"]["total_market_value"] == 10000.0
        assert brief["cpt_enabled"] is False

    def test_fallback_when_no_signal(self, monkeypatch):
        _install_query(
            monkeypatch,
            stat=_stat(),
            signals=[],
            fallback_rows=[
                {
                    "code": "000001",
                    "close": 10.3,
                    "pre_close": 10.0,
                    "amount": 5e9,
                    "name": "平安银行",
                    "is_st": False,
                }
            ],
            bars={"000001": _make_bars("000001", last_close=10.3, last_pre_close=10.0)},
            derived_rows=[
                {
                    "code": "000001",
                    "is_limit_up": False,
                    "is_one_word": False,
                    "is_limit_down": False,
                }
            ],
        )
        monkeypatch.setattr(adv.holding_store, "open_positions_full", lambda: [])
        monkeypatch.setattr(adv.cpt_client, "cpt_enabled", lambda: False)
        brief = adv.daily_brief(D, use_cpt=False)
        assert brief["picks_source"] == "fallback_trend"
        assert len(brief["picks"]) == 1
        pick = brief["picks"][0]
        assert pick["code"] == "000001"
        assert pick["source"] == "fallback_trend"
        assert pick["name"] == "平安银行"
        assert brief["summary"] == {
            "holding_count": 0,
            "total_market_value": 0.0,
            "total_cost_value": 0.0,
            "total_pnl_amount": 0.0,
            "total_pnl_pct_display": 0.0,
            "attention_count": 0,
        }

    def test_empty_db(self, monkeypatch):
        _install_query(monkeypatch, latest=None)
        monkeypatch.setattr(adv.cpt_client, "cpt_enabled", lambda: False)
        brief = adv.daily_brief()
        assert brief["trade_date"] is None
        assert brief["picks"] == []
        assert brief["picks_source"] == "none"
        assert brief["holdings"] == []
        assert brief["summary"]["holding_count"] == 0
        assert brief["summary"]["total_market_value"] == 0.0
        assert brief["market_temp"]["label"] == "暂无数据"
        assert brief["cpt_enabled"] is False

    def test_cpt_failure_degrades(self, monkeypatch):
        _install_query(
            monkeypatch,
            stat=_stat(),
            signals=[
                {
                    "code": "601811",
                    "name": "新华文轩",
                    "strategy": "bull_trend",
                    "action": "BUY",
                    "score": 88,
                    "confidence": 0.8,
                    "reason": "均线多头排列。",
                }
            ],
            stock_rows=[{"code": "601811", "name": "新华文轩", "is_st": False}],
            bars={"601811": _make_bars("601811", last_close=10.3, last_pre_close=10.0)},
            holding_names={"601811": "新华文轩"},
            holding_bars={
                "601811": _make_bars("601811", last_close=10.0, last_pre_close=9.9)
            },
        )
        monkeypatch.setattr(
            adv.holding_store,
            "open_positions_full",
            lambda: [
                {
                    "id": 1,
                    "code": "601811",
                    "entry_date": D - timedelta(days=5),
                    "entry_price": 9.0,
                    "shares": 100,
                    "status": "OPEN",
                    "note": "",
                }
            ],
        )
        monkeypatch.setattr(adv.cpt_client, "cpt_enabled", lambda: True)
        monkeypatch.setattr(adv.cpt_client, "recommendation_enabled", lambda: True)

        def _boom(*a, **k):
            raise RuntimeError("CPT down")

        monkeypatch.setattr(adv.cpt_client, "fetch_snapshot", _boom)
        brief = adv.daily_brief(D, use_cpt=True)
        assert brief["cpt_enabled"] is True
        assert len(brief["holdings"]) == 1
        assert brief["holdings"][0]["cpt_used"] is False

    def test_load_cpt_levels_returns_none_when_disabled(self, monkeypatch):
        monkeypatch.setattr(adv.cpt_client, "cpt_enabled", lambda: False)
        assert adv._load_cpt_levels("601811", 10.0) is None


class TestFormatPushMessage:
    def _brief(self, *, holdings: list[dict[str, Any]], picks: list[dict[str, Any]]):
        return {
            "trade_date": D.isoformat(),
            "market_temp": {
                "label": "情绪活跃",
                "summary": "市场情绪活跃，可以按计划参与波段。",
            },
            "picks": picks,
            "picks_source": "strategy_signal",
            "holdings": holdings,
            "summary": {},
            "cpt_enabled": False,
        }

    def test_message_contains_key_sections(self):
        brief = self._brief(
            holdings=[
                {
                    "code": "601811",
                    "name": "新华文轩",
                    "action": "SELL",
                    "action_label": "止损卖出",
                    "pnl_pct_display": -16.67,
                    "needs_attention": True,
                    "headline": "新华文轩（601811）止损卖出：现价 10.00 元",
                    "levels": {
                        "stop_loss_price": 11.16,
                        "support_price": 9.8,
                        "support_label": "20日均线",
                        "trailing_stop_price": None,
                        "target_price": 12.5,
                    },
                }
            ],
            picks=[
                {
                    "code": "000001",
                    "name": "平安银行",
                    "strategies": ["多头趋势"],
                    "why": "入选策略：多头趋势。",
                    "invalidation": "收盘跌破 20 日均线 9.50 元视为走势走坏。",
                }
            ],
        )
        text = adv.format_push_message(brief)
        assert "2026-10-13" in text
        assert "情绪活跃" in text
        assert "市场情绪活跃" in text
        assert "持仓盯盘" in text
        assert "止损卖出" in text
        assert "-16.67%" in text
        assert "关键位" in text
        assert "止损 11.16" in text
        assert "今日精选" in text
        assert "000001" in text and "平安银行" in text
        assert "多头趋势" in text
        assert "收盘跌破 20 日均线 9.50 元" in text

    def test_message_empty_holdings(self):
        brief = self._brief(holdings=[], picks=[])
        text = adv.format_push_message(brief)
        assert "当前无在仓记录" in text
        assert "今日暂无精选标的" in text
