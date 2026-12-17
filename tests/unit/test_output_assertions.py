"""Phase 1.3 产出断言单测：未抛异常但产出为空/部分失败时标 DEGRADED。"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pandas as pd

from emotion_core.orchestration import daily


def test_assert_step_output_basic_partial_failure() -> None:
    reason = daily._assert_step_output(
        "basic", date(2026, 12, 15), "spot=5000 list_date=FAILED(timeout) industry=3"
    )
    assert reason is not None
    assert "basic" in reason


def test_assert_step_output_theme_zero() -> None:
    reason = daily._assert_step_output("theme", date(2026, 12, 15), "题材组=0")
    assert reason is not None
    assert "0 组题材" in reason


def test_assert_step_output_ladder_zero() -> None:
    reason = daily._assert_step_output("ladder", date(2026, 12, 15), "候选=0")
    assert reason is not None
    assert "0 条梯队" in reason


def test_assert_step_output_table_min_rows_triggers_degraded() -> None:
    with patch("emotion_core.utils.db.query_df", return_value=pd.DataFrame({"n": [0]})):
        reason = daily._assert_step_output("derive", date(2026, 12, 15), "")
    assert reason is not None
    assert "derived_bar" in reason


def test_assert_step_output_table_min_rows_passes() -> None:
    with patch("emotion_core.utils.db.query_df", return_value=pd.DataFrame({"n": [5000]})):
        reason = daily._assert_step_output("derive", date(2026, 12, 15), "")
    assert reason is None


def test_run_daily_from_step_skips_table_assertions() -> None:
    """断点续跑时不再对历史日查表，避免「当日 0 行」误报 DEGRADED。"""
    degraded_calls: list[tuple[str, date, str]] = []
    done_calls: list[str] = []

    with (
        patch.object(daily, "_trading_day_guard", return_value=True),
        patch.object(daily, "_pre_close_guard", return_value=False),
        patch.object(daily, "STEPS", [("derive", "推导"), ("theme", "题材")]),
        patch.object(daily, "_run_step", return_value="题材组=3"),
        patch.object(daily.pipeline, "mark_running"),
        patch.object(daily.pipeline, "mark_done", side_effect=lambda s, *_: done_calls.append(s)),
        patch.object(
            daily.pipeline,
            "mark_degraded",
            side_effect=lambda s, d, r: degraded_calls.append((s, d, r)),
        ),
        # 模拟历史日查表 0 行：如果断言没被跳过，derive 会误报降级
        patch.object(daily, "_check_table_output", return_value="derived_bar 当日仅 0 行（预期 >= 100）"),
    ):
        rc = daily.run_daily(date(2026, 12, 15), from_step="theme")

    assert rc == 0
    assert not degraded_calls
    assert done_calls == ["theme"]


def test_run_daily_full_run_still_asserts_outputs() -> None:
    """整轮（from_step=None）仍然执行全部产出断言。"""
    degraded_calls: list[tuple[str, date, str]] = []

    with (
        patch.object(daily, "_trading_day_guard", return_value=True),
        patch.object(daily, "_pre_close_guard", return_value=False),
        patch.object(daily, "STEPS", [("theme", "题材")]),
        patch.object(daily, "_run_step", return_value="题材组=0"),
        patch.object(daily.pipeline, "mark_running"),
        patch.object(daily.pipeline, "mark_done"),
        patch.object(
            daily.pipeline,
            "mark_degraded",
            side_effect=lambda s, d, r: degraded_calls.append((s, d, r)),
        ),
    ):
        rc = daily.run_daily(date(2026, 12, 15))

    assert rc == 0
    assert len(degraded_calls) == 1
    assert degraded_calls[0][0] == "theme"


def test_run_daily_marks_degraded_on_zero_theme() -> None:
    degraded_calls: list[tuple[str, date, str]] = []
    done_calls: list[str] = []

    with (
        patch.object(daily, "_trading_day_guard", return_value=True),
        patch.object(daily, "_pre_close_guard", return_value=False),
        patch.object(daily, "STEPS", [("theme", "题材")]),
        patch.object(daily, "_run_step", return_value="题材组=0"),
        patch.object(daily.pipeline, "mark_running"),
        patch.object(daily.pipeline, "mark_done", side_effect=lambda s, *_: done_calls.append(s)),
        patch.object(
            daily.pipeline,
            "mark_degraded",
            side_effect=lambda s, d, r: degraded_calls.append((s, d, r)),
        ),
    ):
        rc = daily.run_daily(date(2026, 12, 15))

    assert rc == 0
    assert not done_calls
    assert len(degraded_calls) == 1
    assert degraded_calls[0][0] == "theme"
