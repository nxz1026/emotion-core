"""A 股板制与涨跌停价 —— 本仓唯一实现（整数分运算）。

2026-12-15（Phase 1.2）：Emotion-CPT 已退役，将原转发层收回本仓自包含实现，
保持逐分等价（`tests/caliber/test_price_unique_impl.py` 守护全仓唯一实现）。

判定顺序即口径（不可更改）：
1. 创业板 300/301、科创板 688/689 → 20%（ST 也是 20%）
2. 北交所 920/8/4（含 `bj` 前缀）→ 30%（ST 也是 30%）
3. 主板 ST → 5%
4. 其余 → 10%
"""

from __future__ import annotations

from typing import Final

BOARD_PCT_MAIN: Final[float] = 10.0
BOARD_PCT_GROWTH: Final[float] = 20.0
BOARD_PCT_BSE: Final[float] = 30.0
BOARD_PCT_ST: Final[float] = 5.0

SHARES_PER_LOT: Final[int] = 100

_GROWTH_PREFIXES: Final[tuple[str, ...]] = ("300", "301", "688", "689")
_BSE_PREFIXES: Final[tuple[str, ...]] = ("920", "8", "4")
_MAIN_PREFIXES: Final[tuple[str, ...]] = ("600", "601", "603", "605", "000", "001", "002", "003")

_PCT_MILLI_MAIN: Final[int] = 100
_PCT_MILLI_GROWTH: Final[int] = 200
_PCT_MILLI_BSE: Final[int] = 300


def is_st_name(name: str | None) -> bool:
    """名字里带 ST 即为 ST。"""
    if not name:
        return False
    return "ST" in name.upper()


def is_main_board(code: str) -> bool:
    """是否为沪深主板。"""
    return code.strip().startswith(_MAIN_PREFIXES)


def board_of(code: str, *, name: str | None = None) -> str:
    """板块名枚举：``main`` / ``growth`` / ``bse`` / ``st_main`` / ``st_growth``。"""
    code = code.strip()
    if code.startswith("bj"):
        code = code[2:]
    st = is_st_name(name)
    if code.startswith(_GROWTH_PREFIXES):
        return "st_growth" if st else "growth"
    if code.startswith(_BSE_PREFIXES):
        return "bse"
    if st:
        return "st_main"
    return "main"


def board_pct_limit(code: str, *, name: str | None = None) -> float:
    """涨跌停幅度（百分比）。"""
    board = board_of(code, name=name)
    if board == "st_main":
        return BOARD_PCT_ST
    if board in ("growth", "st_growth"):
        return BOARD_PCT_GROWTH
    if board == "bse":
        return BOARD_PCT_BSE
    return BOARD_PCT_MAIN


def board_pct_milli(code: str) -> int:
    """涨跌幅千分比（主板 100，创业/科创 200，北交所 300；不含 ST）。"""
    code = code.strip()
    if code.startswith("bj"):
        return _PCT_MILLI_BSE
    if code.startswith(("30", "68")):
        return _PCT_MILLI_GROWTH
    if code.startswith(("4", "8", "92")):
        return _PCT_MILLI_BSE
    return _PCT_MILLI_MAIN


def pct_milli_for(code: str, *, name: str | None = None) -> int:
    """ST 感知的涨跌幅千分比。"""
    if name is not None and is_st_name(name):
        pct = board_pct_limit(code, name=name)
        return int(round(pct * 10))
    return board_pct_milli(code)


def limit_up_price_cents(
    pre_close_cents: int, code: str, *, pct_milli: int | None = None
) -> int:
    """涨停价（分）。四舍五入与 SQL ``(x*pct + 50)/100`` 一致。"""
    pct = board_pct_milli(code) if pct_milli is None else pct_milli
    return (pre_close_cents * (1000 + pct) + 500) // 1000


def limit_down_price_cents(
    pre_close_cents: int, code: str, *, pct_milli: int | None = None
) -> int:
    """跌停价（分）。"""
    pct = board_pct_milli(code) if pct_milli is None else pct_milli
    return (pre_close_cents * (1000 - pct) + 500) // 1000


def is_limit_up(
    close_cents: int,
    pre_close_cents: int,
    code: str,
    *,
    name: str | None = None,
    pct_milli: int | None = None,
) -> bool:
    """是否涨停（精确等于涨停价）。"""
    pct = pct_milli if pct_milli is not None else pct_milli_for(code, name=name)
    return close_cents == limit_up_price_cents(pre_close_cents, code, pct_milli=pct)


def is_limit_down(
    close_cents: int,
    pre_close_cents: int,
    code: str,
    *,
    name: str | None = None,
    pct_milli: int | None = None,
) -> bool:
    """是否跌停（精确等于跌停价）。"""
    pct = pct_milli if pct_milli is not None else pct_milli_for(code, name=name)
    return close_cents == limit_down_price_cents(pre_close_cents, code, pct_milli=pct)


def limit_up_price(code: str, pre_close: float, *, name: str | None = None) -> float | None:
    """涨停价（元）；``pre_close`` 缺失或 ≤0 返回 ``None``。"""
    if pre_close is None or pre_close <= 0:
        return None
    pct_milli = pct_milli_for(code, name=name)
    cents = limit_up_price_cents(int(round(pre_close * 100)), code, pct_milli=pct_milli)
    return cents / 100


__all__ = (
    "BOARD_PCT_BSE",
    "BOARD_PCT_GROWTH",
    "BOARD_PCT_MAIN",
    "BOARD_PCT_ST",
    "SHARES_PER_LOT",
    "board_of",
    "board_pct_limit",
    "board_pct_milli",
    "is_limit_down",
    "is_limit_up",
    "is_main_board",
    "is_st_name",
    "limit_down_price_cents",
    "limit_up_price",
    "limit_up_price_cents",
    "pct_milli_for",
)
