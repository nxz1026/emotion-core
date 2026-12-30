"""个人波段助手展示层 / API / 推送单测（不连库）。"""

from __future__ import annotations

import io
import json
from datetime import date
from types import SimpleNamespace

from emotion_core.presentation import server
from emotion_core.services import advisor_service, notify

SAMPLE_BRIEF = {
    "trade_date": "2026-12-29",
    "market_temp": {
        "level": "warm",
        "label": "情绪活跃",
        "is_extreme_ice": False,
        "phase": "发酵",
        "summary": "市场情绪偏暖，可按趋势节奏参与。",
        "stats": {"limit_up_count": 69, "limit_down_count": 5, "max_limit_days": 4},
    },
    "picks": [
        {
            "code": "002439",
            "name": "启明星辰",
            "close": 19.36,
            "pct_chg": 3.5,
            "pct_chg_5d": 8.2,
            "strategies": ["多头趋势", "缩量回踩"],
            "strategy_keys": ["bull_trend", "shrink_pullback"],
            "strategy_count": 2,
            "score": 80.5,
            "why": "站上 20 日均线且缩量回踩企稳。",
            "risk": "注意控制仓位，跌破 -7% 止损。",
            "invalidation": "收盘跌破 17.50 元视为走坏。",
            "watch_zone": "18.50～19.20 元分批观察。",
            "source": "strategy_signal",
        }
    ],
    "picks_source": "strategy_signal",
    "holdings": [
        {
            "position_id": 7,
            "code": "600519",
            "name": "贵州茅台",
            "cost": 1500.0,
            "shares": 100,
            "entry_date": "2026-12-20",
            "current_price": 1560.0,
            "market_value": 156000.0,
            "pnl_pct": 0.04,
            "pnl_pct_display": 4.0,
            "pnl_amount": 6000.0,
            "action": "HOLD",
            "action_label": "继续持有",
            "needs_attention": False,
            "headline": "贵州茅台（600519）继续持有",
            "reasons": ["未触发止损或破位条件。"],
            "levels": {
                "stop_loss_price": 1395.0,
                "trailing_stop_price": None,
                "support_price": 1510.0,
                "support_label": "20日均线",
                "target_price": None,
            },
            "cpt_used": False,
            "note": "中线试仓",
        }
    ],
    "summary": {
        "holding_count": 1,
        "total_market_value": 156000.0,
        "total_cost_value": 150000.0,
        "total_pnl_amount": 6000.0,
        "total_pnl_pct_display": 4.0,
        "attention_count": 0,
    },
    "cpt_enabled": False,
}


def _make_handler(path: str, method: str = "GET", payload: dict | None = None):
    h = server.DashboardHandler.__new__(server.DashboardHandler)
    h.path = path
    h.command = method
    raw = json.dumps(payload).encode("utf-8") if payload is not None else b""
    h.headers = {"Content-Length": str(len(raw))} if payload is not None else {}
    h.rfile = io.BytesIO(raw)
    out: dict = {}

    def _send_json(data, status=200):
        out["data"] = data
        out["status"] = status

    h._send_json = _send_json
    h.send_response = lambda code: out.setdefault("http", code)
    h.send_header = lambda k, v: None
    h.end_headers = lambda: None
    h.wfile = io.BytesIO()
    return h, out


class TestAdvisorPage:
    def test_advisor_route_registered_and_renders(self, monkeypatch):
        assert "advisor" in server.ROUTES
        monkeypatch.setattr(server.snapshot, "available_dates", lambda: [date(2026, 12, 29)])
        monkeypatch.setattr(server.snapshot, "resolve_date", lambda x: date(2026, 12, 29))
        monkeypatch.setattr(advisor_service, "daily_brief", lambda d: SAMPLE_BRIEF)
        html = server.render_dashboard("advisor", date="2026-12-29", path="/advisor")
        assert "个人助手" in html
        assert "贵州茅台" in html
        assert "启明星辰" in html
        assert "我的持仓盯盘" in html
        assert "今日精选" in html
        assert "情绪活跃" in html
        assert "CPT 默认关闭" in html
        assert 'href="/emotion/advisor?date=2026-12-29"' in html


class TestAdvisorApi:
    def test_get_brief_ok(self, monkeypatch):
        monkeypatch.setattr(advisor_service, "daily_brief", lambda d: SAMPLE_BRIEF)
        h, out = _make_handler("/api/advisor/brief?date=2026-12-29")
        h.do_GET()
        assert out["status"] == 200
        assert out["data"]["ok"] is True
        assert out["data"]["picks"][0]["name"] == "启明星辰"

    def test_get_brief_bad_date(self):
        h, out = _make_handler("/api/advisor/brief?date=not-a-date")
        h.do_GET()
        assert out["status"] == 400
        assert out["data"]["ok"] is False

    def test_post_create_position_ok(self, monkeypatch):
        monkeypatch.setattr(
            advisor_service,
            "create_holding",
            lambda **kw: {"id": 1, "code": kw["code"], "shares": kw["shares"]},
        )
        h, out = _make_handler(
            "/api/positions",
            method="POST",
            payload={"code": "600519", "entry_price": 1500, "shares": 100, "note": "test"},
        )
        h.do_POST()
        assert out["status"] == 200
        assert out["data"]["ok"] is True
        assert out["data"]["position"]["id"] == 1

    def test_post_create_position_invalid_returns_400(self, monkeypatch):
        def _boom(**kw):
            raise ValueError("code 必须是 6 位数字")

        monkeypatch.setattr(advisor_service, "create_holding", _boom)
        h, out = _make_handler(
            "/api/positions",
            method="POST",
            payload={"code": "ABC", "entry_price": 10, "shares": 100},
        )
        h.do_POST()
        assert out["status"] == 400
        assert out["data"]["ok"] is False

    def test_post_update_close_delete_positions(self, monkeypatch):
        monkeypatch.setattr(advisor_service, "edit_holding", lambda pid, **kw: pid == 7)
        monkeypatch.setattr(advisor_service, "close_holding", lambda pid, **kw: pid == 7)
        monkeypatch.setattr(advisor_service, "remove_holding", lambda pid: pid == 7)

        h1, o1 = _make_handler("/api/positions/update", "POST", {"id": 7, "entry_price": 1490})
        h1.do_POST()
        assert o1["status"] == 200 and o1["data"]["updated"] is True

        h2, o2 = _make_handler("/api/positions/close", "POST", {"id": 999, "close_price": 1600})
        h2.do_POST()
        assert o2["status"] == 404 and o2["data"]["closed"] is False

        h3, o3 = _make_handler("/api/positions/delete", "POST", {"id": 7})
        h3.do_POST()
        assert o3["status"] == 200 and o3["data"]["deleted"] is True


class TestAdvisorPush:
    def test_push_disabled_by_default(self, monkeypatch):
        monkeypatch.delenv("EMOTION_ADVISOR_PUSH", raising=False)
        assert notify.push_advisor_daily(date(2026, 12, 29)) is False

    def test_push_enabled_without_webhook_returns_false(self, monkeypatch):
        monkeypatch.setenv("EMOTION_ADVISOR_PUSH", "1")
        monkeypatch.delenv("EMOTION_ADVISOR_WEBHOOK_URL", raising=False)
        monkeypatch.delenv("EMOTION_LKL_WEBHOOK_URL", raising=False)
        monkeypatch.delenv("LKL_WEBHOOK_URL", raising=False)
        assert notify.push_advisor_daily(date(2026, 12, 29)) is False

    def test_push_enabled_sends_feishu(self, monkeypatch):
        monkeypatch.setenv("EMOTION_ADVISOR_PUSH", "1")
        monkeypatch.setenv("EMOTION_ADVISOR_WEBHOOK_URL", "https://open.feishu.cn/hook/test")
        monkeypatch.setattr(advisor_service, "daily_brief", lambda d: SAMPLE_BRIEF)
        sent: dict = {}

        import requests

        def _post(url, json=None, timeout=10):
            sent["url"] = url
            sent["json"] = json
            return SimpleNamespace(status_code=200, json=lambda: {"code": 0}, text='{"code":0}')

        monkeypatch.setattr(requests, "post", _post)
        assert notify.push_advisor_daily(date(2026, 12, 29)) is True
        assert sent["url"] == "https://open.feishu.cn/hook/test"
        assert sent["json"]["msg_type"] == "text"
        assert "启明星辰" in sent["json"]["content"]["text"]
        assert "贵州茅台" in sent["json"]["content"]["text"]
