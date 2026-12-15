"""Phase 3 单测：LLM 策略观察台双口径收益评估与淘汰门禁。"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from emotion_core.lab import metrics, strategy_score


def test_caliber_a_normal_fill_and_one_word_skip() -> None:
    # 正常 T+1 开盘买、T+3 开盘卖
    r = metrics.caliber_a_ret(
        code="000001",
        base_close=10.0,
        t1_open=10.2,
        t1_low=10.0,
        t1_close=10.5,
        t1_volume=10000,
        exit_open=11.22,
    )
    assert r["filled"] is True
    assert r["rolled"] is False
    # (11.22 / 10.2 - 1 - 0.0015) * 100 = 9.85
    assert r["ret_pct"] == pytest.approx(9.85, abs=0.02)

    # T+1 一字涨停封死买不进
    r_ow = metrics.caliber_a_ret(
        code="000001",
        base_close=10.0,
        t1_open=11.0,
        t1_low=11.0,
        t1_close=11.0,
        t1_volume=1000,
        exit_open=12.0,
    )
    assert r_ow["filled"] is False
    assert r_ow["ret_pct"] == 0.0


def test_score_strategy_rows_and_disable_recommendation() -> None:
    rows = []
    for i in range(55):
        rows.append(
            {
                "d0": date(2026, 10, 1 + (i % 20)),
                "code": f"000{i:03d}",
                "strategy": "demo_bad",
                "score": 85 if i < 20 else 70,
                "model": "agnes",
                "close": 10.0,
                "n1_open": 10.0,
                "n1_high": 10.5,
                "n1_low": 9.8,
                "n1_close": 9.9,
                "n1_volume": 5000,
                "n2_open": 9.8,
                "n2_close": 9.7,
                "n3_open": 9.5,
                "n3_close": 9.4,
                "n4_open": 9.4,
                "n4_close": 9.3,
                "n5_open": 9.2,
                "n5_close": 9.1,
                "n6_open": 9.0,
            }
        )
    df = pd.DataFrame(rows)
    sc = strategy_score.score_strategy_rows(df, caliber="a")
    summary = strategy_score.summarize_strategy(
        sc,
        strategy="demo_bad",
        caliber="a",
        window=(date(2026, 10, 1), date(2026, 10, 31)),
    )
    assert summary["variant_id"] == "strat:demo_bad:caliber_a"
    assert summary["n"] == 55
    assert summary["expectancy"] < 0
    assert summary["recommend_disable"] is True
    assert "t1" in summary["detail"]["horizons"]
    assert "t5" in summary["detail"]["horizons"]
