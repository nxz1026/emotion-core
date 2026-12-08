"""盘中封板采集（CPT 退役移植）单元测试。

无 DB / 无网络：
- 口径 parity —— 与上游真源 ``emotion_cpt.structure.intraday_rules`` 逐函数对账
  （真源不在则跳过）；
- 候选筛选 —— 20%/30% 板、ST 5% 板、新股负距离的边界；
- 看板聚合与写库参数形状。
"""

from __future__ import annotations

from datetime import datetime, UTC

import pytest

from emotion_core.intraday_collect import analysis, probe, rules, store

#: (code, name, last, prev_close)
SAMPLES = [
    ("600000", "浦发银行", 10.20, 10.00),
    ("600001", "ST 测试", 10.45, 10.00),
    ("300750", "宁德时代", 11.80, 10.00),
    ("688981", "中芯国际", 11.90, 10.00),
    ("920296", "北交测试", 36.30, 11.50),
]


def test_rules_parity_with_emotion_cpt() -> None:
    upstream = pytest.importorskip("emotion_cpt.structure.intraday_rules")
    for code, name, last, prev_close in SAMPLES:
        assert rules.limit_up_price(code, prev_close, name=name) == upstream.limit_up_price(
            code, prev_close, name=name
        )
        assert rules.is_main_board(code) == upstream.is_main_board(code)
        assert rules.is_st_name(name) == upstream.is_st_name(name)
        mine = rules.seal_strength(
            code, last=last, pre_close=prev_close, bid1_vol=123_456.0, name=name
        )
        theirs = upstream.seal_strength(
            code, last=last, pre_close=prev_close, bid1_vol=123_456.0, name=name
        )
        assert mine == theirs, (code, name, mine, theirs)


def test_pick_candidates_boundaries() -> None:
    rank = [
        # 主板 10%：涨停 11.00，现价 10.98 → 距离 0.18% ✓
        {"code": "600000", "name": "浦发银行", "last": 10.98, "prev_close": 10.00},
        # 创业板 20%：涨停 12.00，现价 11.95 → 0.42% ✓
        {"code": "300750", "name": "宁德时代", "last": 11.95, "prev_close": 10.00},
        # 创业板 20%：现价 11.90 → 0.83% ✗
        {"code": "300751", "name": "迈为股份", "last": 11.90, "prev_close": 10.00},
        # ST 5%：涨停 10.50，现价 10.45 → 0.48% ✓ 且标 st
        {"code": "600001", "name": "ST 测试", "last": 10.45, "prev_close": 10.00},
        # 北交所新股：现价高于 30% 涨停价 → 负距离必须排除
        {"code": "920296", "name": "北交测试", "last": 36.30, "prev_close": 11.50},
    ]
    picked = probe.pick_candidates(rank, limit=10)
    codes = [p["code"] for p in picked]
    assert codes == ["600000", "300750", "600001"], codes
    by_code = {p["code"]: p for p in picked}
    assert by_code["600001"]["board"] == "st"
    assert by_code["600000"]["limit_price"] == pytest.approx(11.0)
    assert 920296 not in [int(c) for c in codes]

    main_only = probe.pick_candidates(rank, limit=10, main_board_only=True)
    assert [p["code"] for p in main_only] == ["600000", "600001"]


def test_seal_board_and_health() -> None:
    snapshot = {
        "candidates": [
            {"code": "600000", "name": "浦发银行", "distance_pct": 0.18},
            {"code": "300750", "name": "宁德时代", "distance_pct": 0.50},
            {"code": "600001", "name": "ST 测试", "distance_pct": 0.48},
        ],
        "quotes": {
            "600000": {"last": 11.0, "prev_close": 10.0, "bid1_vol": 5_000_000.0},
            "300750": {"last": 11.94, "prev_close": 10.0, "bid1_vol": 2_000_000.0},
            "600001": {"last": 10.45, "prev_close": 10.0, "bid1_vol": 800_000.0},
        },
        "sealed": [
            {"code": "600000", "name": "浦发银行", "distance_pct": 0.0, "bid1_lots": 50000.0},
            {"code": "300750", "name": "宁德时代", "distance_pct": 0.06, "bid1_lots": 20000.0},
        ],
    }
    board = analysis.seal_board(snapshot)
    assert board["counts"] == {"sealed": 2, "approaching": 1, "unavailable": 0, "candidates": 3}
    assert [r["code"] for r in board["sealed"]] == ["600000", "300750"]
    assert board["median_bid_lots"] == pytest.approx(35000.0)

    health = analysis.board_health(board)
    assert health["label"] == "偏薄"
    assert health["board_strength"] == pytest.approx(0.7)


class FakeCursor:
    def __init__(self, sink: list) -> None:
        self.sink = sink

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def executemany(self, sql: str, params: list) -> None:
        self.sink.append((sql, params))


class FakeConn:
    def __init__(self) -> None:
        self.sink: list = []

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.sink)


def test_insert_seal_snapshot_rows() -> None:
    conn = FakeConn()
    at = datetime(2026, 12, 8, 6, 58, tzinfo=UTC)
    rows = [
        {"code": "600000", "sealed": True, "bid1_lots": 50000.0, "limit_price": 11.0,
         "price": 11.0, "prev_close": 10.0, "distance_pct": 0.0, "is_st": False},
        {"code": "300750", "sealed": False, "price": 11.94, "prev_close": 10.0,
         "distance_pct": 0.5, "is_st": False},
    ]
    written = store.insert_seal_snapshot(conn, rows, at=at)
    assert written == 2
    sql, params = conn.sink[0]
    assert "public.intraday_seal_snapshot" in sql
    assert params[0][:3] == (at, "600000", True)
    assert len(params[1]) == 9
    assert params[1][3:6] == (None, None, 11.94)
