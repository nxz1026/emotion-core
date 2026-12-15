"""LLM 策略观察台统一收益评估（Phase 3）。

将 `strategy_signal`（15 个 LLM 策略）纳入 Lab 同一套收益与门禁体系：
- 口径 A（通用可执行，全 15 策略）：T+1 开盘买入，T+3 开盘卖出为主指标（附 T+1/T+5 切片），
  排除一字涨停买不进与零量，扣双边 0.15% 费率；
- 口径 B（打板口径，复用 `metrics.caliber_b_ret`）：适用于短线打板类策略
  （`dragon_head` / `emotion_cycle` / `hot_theme`），与 `baseline_mainline` 同口径对照。

结果落入 `lab.lab_variant` / `lab.lab_score` / `lab.lab_outcome`，支持按策略淘汰门禁。

CLI 用法：
    python -m emotion_core.lab.strategy_score --persist
    python -m emotion_core.lab.strategy_score --dry-run
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from typing import Any

import pandas as pd

from emotion_core.lab import db as labdb
from emotion_core.lab import metrics
from emotion_core.lab.score import _INSERT_OUTCOME, _INSERT_SCORE, _INSERT_VARIANT

log = logging.getLogger(__name__)

CALIBER_B_STRATEGIES: frozenset[str] = frozenset({"dragon_head", "emotion_cycle", "hot_theme"})
DISABLE_MIN_N: int = 50
HIGH_SCORE_THRESHOLD: int = 80

_FETCH_SQL = """
WITH sig AS (
    SELECT DISTINCT ON (trade_date, code, strategy)
        trade_date AS d0,
        code,
        strategy,
        score,
        confidence,
        model
    FROM strategy_signal
    WHERE action = 'BUY'
      AND trade_date BETWEEN %s AND %s
    ORDER BY trade_date, code, strategy, created_at DESC
),
bars AS (
    SELECT
        code,
        date AS d0,
        close,
        LEAD(open, 1)   OVER w AS n1_open,
        LEAD(high, 1)   OVER w AS n1_high,
        LEAD(low, 1)    OVER w AS n1_low,
        LEAD(close, 1)  OVER w AS n1_close,
        LEAD(volume, 1) OVER w AS n1_volume,
        LEAD(open, 2)   OVER w AS n2_open,
        LEAD(close, 2)  OVER w AS n2_close,
        LEAD(open, 3)   OVER w AS n3_open,
        LEAD(close, 3)  OVER w AS n3_close,
        LEAD(open, 4)   OVER w AS n4_open,
        LEAD(close, 4)  OVER w AS n4_close,
        LEAD(open, 5)   OVER w AS n5_open,
        LEAD(close, 5)  OVER w AS n5_close,
        LEAD(open, 6)   OVER w AS n6_open
    FROM daily_bar
    WHERE code IN (SELECT DISTINCT code FROM sig)
      AND date >= %s
    WINDOW w AS (PARTITION BY code ORDER BY date)
)
SELECT s.*, b.close,
       b.n1_open, b.n1_high, b.n1_low, b.n1_close, b.n1_volume,
       b.n2_open, b.n2_close, b.n3_open, b.n3_close,
       b.n4_open, b.n4_close, b.n5_open, b.n5_close, b.n6_open
FROM sig s
LEFT JOIN bars b ON b.code = s.code AND b.d0 = s.d0
ORDER BY s.strategy, s.d0, s.code
"""


def _f(v: Any) -> float | None:
    if v is None or pd.isna(v):
        return None
    return float(v)


def score_strategy_rows(df: pd.DataFrame, *, caliber: str = "a") -> pd.DataFrame:
    """对单个策略的 BUY 信号 DataFrame 逐条算费后收益。"""
    out: list[dict[str, Any]] = []
    for r in df.itertuples(index=False):
        code = str(r.code)
        base_close = _f(r.close)
        if caliber == "b":
            res = metrics.caliber_b_ret(
                code=code,
                base_close=base_close,
                t1_high=_f(r.n1_high),
                t1_close=_f(r.n1_close),
                t1_volume=_f(r.n1_volume),
                t2_open=_f(r.n2_open),
                t2_close=_f(r.n2_close),
                t3_open=_f(r.n3_open),
            )
            extra: dict[str, Any] = {}
        else:
            # 主指标：T+1 开盘买 → T+3 开盘卖
            res = metrics.caliber_a_ret(
                code=code,
                base_close=base_close,
                t1_open=_f(r.n1_open),
                t1_low=_f(r.n1_low),
                t1_close=_f(r.n1_close),
                t1_volume=_f(r.n1_volume),
                exit_open=_f(r.n3_open),
                prev_close_before_exit=_f(r.n2_close),
                exit_close=_f(r.n3_close),
                roll_open=_f(r.n4_open),
            )
            r_t1 = metrics.caliber_a_ret(
                code=code,
                base_close=base_close,
                t1_open=_f(r.n1_open),
                t1_low=_f(r.n1_low),
                t1_close=_f(r.n1_close),
                t1_volume=_f(r.n1_volume),
                exit_open=_f(r.n2_open),
                prev_close_before_exit=_f(r.n1_close),
                exit_close=_f(r.n2_close),
                roll_open=_f(r.n3_open),
            )
            r_t5 = metrics.caliber_a_ret(
                code=code,
                base_close=base_close,
                t1_open=_f(r.n1_open),
                t1_low=_f(r.n1_low),
                t1_close=_f(r.n1_close),
                t1_volume=_f(r.n1_volume),
                exit_open=_f(r.n5_open),
                prev_close_before_exit=_f(r.n4_close),
                exit_close=_f(r.n5_close),
                roll_open=_f(r.n6_open),
            )
            extra = {"ret_t1": r_t1["ret_pct"], "ret_t5": r_t5["ret_pct"]}

        out.append(
            {
                "d0": r.d0,
                "code": code,
                "strategy": r.strategy,
                "score": int(r.score) if not pd.isna(r.score) else None,
                "model": getattr(r, "model", None),
                **res,
                **extra,
            }
        )
    return pd.DataFrame(out)


def summarize_strategy(
    scored: pd.DataFrame, *, strategy: str, caliber: str, window: tuple[date, date]
) -> dict[str, Any]:
    """汇总单个策略的整体统计、高分切片、分月切片与淘汰建议。"""
    recs = scored.to_dict("records")
    settled_recs = [r for r in recs if r.get("ret_pct") is not None and not pd.isna(r.get("ret_pct"))]
    per = metrics.per_signal(settled_recs)
    filled = metrics.per_signal(settled_recs, count_unfilled_as_zero=False)
    base = metrics.stats(per)
    filled_st = metrics.stats(filled)
    fill_rate = round(100.0 * len(filled) / base["n"], 1) if base["n"] else None

    slices: dict[str, dict[str, Any]] = {}
    if not scored.empty:
        ym = pd.to_datetime(scored["d0"]).dt.strftime("%Y-%m")
        for m, sub in scored.groupby(ym):
            slices[f"month:{m}"] = metrics.stats(metrics.per_signal(sub.to_dict("records")))
        if "score" in scored.columns:
            hi = scored[scored["score"].fillna(0) >= HIGH_SCORE_THRESHOLD]
            lo = scored[scored["score"].fillna(0) < HIGH_SCORE_THRESHOLD]
            if not hi.empty:
                slices["score:>=80"] = metrics.stats(metrics.per_signal(hi.to_dict("records")))
            if not lo.empty:
                slices["score:<80"] = metrics.stats(metrics.per_signal(lo.to_dict("records")))

    horizons: dict[str, Any] = {}
    if caliber == "a" and not scored.empty:
        horizons["t1"] = metrics.stats(scored["ret_t1"].tolist())
        horizons["t3"] = base
        horizons["t5"] = metrics.stats(scored["ret_t5"].tolist())

    hi_mean = slices.get("score:>=80", {}).get("mean")
    recommend_disable = bool(
        base["n"] >= DISABLE_MIN_N
        and base["mean"] is not None
        and base["mean"] < 0
        and (hi_mean is None or hi_mean < 0)
    )

    return {
        "variant_id": f"strat:{strategy}:caliber_{caliber}",
        "strategy": strategy,
        "caliber": caliber,
        "window_start": window[0],
        "window_end": window[1],
        "n": base["n"],
        "fill_rate": fill_rate,
        "expectancy": base["mean"],
        "median": base["median"],
        "win_rate": base["win_rate"],
        "lcb": base["lcb"],
        "worst": base["worst"],
        "sub_worst": metrics.worst_slice(slices),
        "recommend_disable": recommend_disable,
        "detail": {
            "all": base,
            "filled": filled_st,
            "horizons": horizons,
            "slices": slices,
            "recommend_disable": recommend_disable,
        },
    }


def run(
    start: date | None = None,
    end: date | None = None,
    *,
    persist: bool = False,
) -> list[dict[str, Any]]:
    """对 strategy_signal 全部策略跑双口径评估，可选落库 lab schema。"""
    bounds = labdb.query_df(
        "SELECT min(trade_date) AS s, max(trade_date) AS e FROM strategy_signal WHERE action='BUY'"
    )
    if bounds.empty or bounds.iloc[0]["s"] is None:
        log.info("strategy_signal 无 BUY 记录，跳过评估")
        return []
    start_d = start or date.fromisoformat(str(bounds.iloc[0]["s"]))
    end_d = end or date.fromisoformat(str(bounds.iloc[0]["e"]))

    df = labdb.query_df(_FETCH_SQL, (start_d, end_d, start_d))
    if df.empty:
        return []

    results: list[dict[str, Any]] = []
    scored_map: dict[str, pd.DataFrame] = {}

    for strat, sub in df.groupby("strategy"):
        strat_name = str(strat)
        calibers = ["a", "b"] if strat_name in CALIBER_B_STRATEGIES else ["a"]
        for cal in calibers:
            sc = score_strategy_rows(sub, caliber=cal)
            summary = summarize_strategy(
                sc, strategy=strat_name, caliber=cal, window=(start_d, end_d)
            )
            results.append(summary)
            scored_map[summary["variant_id"]] = sc

    results.sort(key=lambda r: (r["expectancy"] is not None, r["expectancy"] or -999), reverse=True)

    if persist:
        conn = labdb.connect_lab()
        try:
            for item in results:
                vid = item["variant_id"]
                status = "retired" if item["recommend_disable"] else "active"
                labdb.execute(
                    conn,
                    _INSERT_VARIANT,
                    (
                        vid,
                        json.dumps(
                            {
                                "source": "strategy_signal",
                                "strategy": item["strategy"],
                                "caliber": item["caliber"],
                            }
                        ),
                        status,
                        f"LLM 策略观察台 ({item['strategy']} / 口径{item['caliber'].upper()})",
                    ),
                )
                labdb.execute(
                    conn,
                    _INSERT_SCORE,
                    (
                        vid,
                        item["window_start"],
                        item["window_end"],
                        item["n"],
                        item["fill_rate"],
                        item["expectancy"],
                        item["median"],
                        item["win_rate"],
                        item["lcb"],
                        item["worst"],
                        item["sub_worst"],
                        len(results),
                        "full",
                        json.dumps(item["detail"], ensure_ascii=False, default=str),
                    ),
                )
                sc = scored_map[vid]
                for r in sc.to_dict("records"):
                    labdb.execute(
                        conn,
                        _INSERT_OUTCOME,
                        (
                            vid,
                            r.get("d0"),
                            r.get("code"),
                            r.get("entry_px"),
                            r.get("exit_px"),
                            r.get("ret_pct"),
                            r.get("filled"),
                            None,
                            None,
                            r.get("rolled"),
                        ),
                    )
            conn.commit()
            log.info("已写入 %d 条 LLM 策略评估到 lab.lab_score", len(results))
        finally:
            conn.close()

    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LLM 策略观察台双口径 Lab 评估")
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--persist", action="store_true")
    args = ap.parse_args(argv)

    start_d = date.fromisoformat(args.start) if args.start else None
    end_d = date.fromisoformat(args.end) if args.end else None
    rows = run(start=start_d, end=end_d, persist=args.persist)
    print(f"{'Variant':<34} {'n':>4} {'Fill%':>6} {'Exp%':>7} {'Win%':>6} {'LCB%':>7} {'Status'}")
    print("-" * 78)
    for r in rows:
        exp = f"{r['expectancy']:+.2f}" if r["expectancy"] is not None else "—"
        win = f"{r['win_rate']:.1f}" if r["win_rate"] is not None else "—"
        lcb = f"{r['lcb']:+.2f}" if r["lcb"] is not None else "—"
        fill = f"{r['fill_rate']:.1f}" if r["fill_rate"] is not None else "—"
        flag = "DISABLE?" if r["recommend_disable"] else ("LOW_N" if r["n"] < 30 else "OK")
        print(f"{r['variant_id']:<34} {r['n']:>4} {fill:>6} {exp:>7} {win:>6} {lcb:>7} {flag}")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(main(sys.argv[1:]))
