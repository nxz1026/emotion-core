"""Phase 2 单测：个人交易反馈闭环与盘中首板滚动战绩统计。"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest

from emotion_core.services import feedback_service, trigger_stats


def test_compute_trigger_stats_metrics_and_buckets() -> None:
    df = pd.DataFrame(
        [
            {
                "date": date(2026, 11, 2),
                "code": "000001",
                "closed_sealed": True,
                "ret_pct": 3.0,
                "seal_to_vol_ratio": 0.3,
                "reopen_after_trigger": True,
            },
            {
                "date": date(2026, 11, 2),
                "code": "000002",
                "closed_sealed": False,
                "ret_pct": -5.0,
                "seal_to_vol_ratio": 0.4,
                "reopen_after_trigger": True,
            },
            {
                "date": date(2026, 11, 3),
                "code": "000003",
                "closed_sealed": True,
                "ret_pct": 4.0,
                "seal_to_vol_ratio": 2.5,
                "reopen_after_trigger": False,
            },
        ]
    )
    with patch.object(trigger_stats, "query_df", return_value=df):
        st = trigger_stats.compute_trigger_stats(as_of=date(2026, 11, 3))

    assert st["settled"] == 3
    assert st["days"] == 2
    assert st["seal_rate"] == 66.7
    assert st["avg_ret"] == pytest.approx(0.667, abs=1e-3)
    assert len(st["queue_buckets"]) == 2
    md = trigger_stats.render_trigger_card_md(st)
    assert "盘中首板（Owner 层观测" in md
    assert "66.7%" in md


def test_record_trade_feedback_validation_and_insert() -> None:
    calls: list[tuple] = []
    with patch.object(feedback_service, "execute", side_effect=lambda sql, p: calls.append(p)):
        res = feedback_service.record_trade_feedback(
            for_date=date(2026, 12, 15),
            code="603370",
            decision="adopt",
            source_type="trigger",
            fill_price=15.20,
            shares=1000,
        )
    assert res["ok"] is True
    assert res["decision"] == "ADOPT"
    assert len(calls) == 1
    assert calls[0][2] == "ADOPT"
    assert calls[0][3] == "603370"

    with pytest.raises(ValueError):
        feedback_service.record_trade_feedback(
            for_date=date(2026, 12, 15), code="603370", decision="HOLD"
        )


def test_weekly_comparison_and_render() -> None:
    ev_df = pd.DataFrame(
        [
            {
                "for_date": date(2026, 12, 10),
                "action": "ADOPT",
                "code": "000001",
                "status": "trigger",
                "detail": '{"fill_price": 10.0}',
            },
            {
                "for_date": date(2026, 12, 11),
                "action": "SKIP",
                "code": "000002",
                "status": "trigger",
                "detail": '{"skip_reason": "排不上队"}',
            },
        ]
    )
    trig_df = pd.DataFrame(
        [
            {"date": date(2026, 12, 10), "code": "000001", "ret_pct": 2.5},
            {"date": date(2026, 12, 11), "code": "000002", "ret_pct": -1.5},
        ]
    )
    with (
        patch.object(feedback_service, "query_df", side_effect=[ev_df, trig_df]),
        patch.object(feedback_service, "_next_day_open_ret", side_effect=[3.0, -2.0]),
    ):
        comp = feedback_service.weekly_comparison(end_date=date(2026, 12, 15), days=7)

    assert comp["adopted_count"] == 1
    assert comp["skipped_count"] == 1
    assert comp["my_adopted"]["avg_ret"] == 3.0
    assert comp["my_skipped"]["avg_ret"] == -2.0
    assert comp["skip_reasons"] == {"排不上队": 1}
    md = feedback_service.render_weekly_comparison_md(comp)
    assert "周度交易反馈三列对比" in md
    assert "排不上队×1" in md
