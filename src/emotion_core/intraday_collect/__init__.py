"""盘中封板采集（CPT 退役后由 emotion-core 自采）。

原实现位于 Chan_Pattern_Trader（scripts/intraday_collectd.py），2026-12-08 按
方案 C 整体移植：采集五档 → 判定封板 → 写 public.intraday_seal_snapshot。
判据不在这里重算 —— 本包是采集侧唯一实现，emotion-core 的触发判据照旧读表。
"""

from emotion_core.intraday_collect.analysis import board_health, seal_board
from emotion_core.intraday_collect.probe import (
    IntradayCollector,
    IntradayError,
    fetch_limit_rank,
    pick_candidates,
)
from emotion_core.intraday_collect.rules import (
    is_main_board,
    is_st_name,
    limit_up_price,
    seal_strength,
)
from emotion_core.intraday_collect.store import insert_seal_snapshot

__all__ = [
    "IntradayCollector",
    "IntradayError",
    "board_health",
    "fetch_limit_rank",
    "insert_seal_snapshot",
    "is_main_board",
    "is_st_name",
    "limit_up_price",
    "pick_candidates",
    "seal_board",
    "seal_strength",
]
