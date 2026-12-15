"""个人交易反馈闭环服务（Phase 2.1）。

复用现有 `trade_event` 表记录「采纳（ADOPT）/ 跳过（SKIP）」及真实成交价/原因，
并按周输出「系统建议 vs 我的实际采纳 vs 跳过信号事后表现」三列对比。

CLI 用法：
    python -m emotion_core.services.feedback_service log \\
      --code 603370 --decision ADOPT --price 12.34 --source trigger
    python -m emotion_core.services.feedback_service weekly --days 7
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from typing import Any

from emotion_core.utils.dates import today_sh
from emotion_core.utils.db import execute, query_df

VALID_DECISIONS = frozenset({"ADOPT", "SKIP"})
VALID_SOURCES = frozenset({"mainline", "trigger", "strategy", "manual"})


def record_trade_feedback(
    *,
    for_date: date,
    code: str,
    decision: str,
    source_type: str = "mainline",
    fill_price: float | None = None,
    shares: int | None = None,
    skip_reason: str = "",
    note: str = "",
    user_name: str = "owner",
) -> dict[str, Any]:
    """写入一条个人交易反馈至 trade_event（不破坏原有表结构）。"""
    dec = decision.strip().upper()
    if dec not in VALID_DECISIONS:
        raise ValueError(f"decision 必须是 {sorted(VALID_DECISIONS)} 之一，收到 {decision!r}")
    src = source_type.strip().lower()
    if src not in VALID_SOURCES:
        raise ValueError(f"source_type 必须是 {sorted(VALID_SOURCES)} 之一，收到 {source_type!r}")
    clean_code = code.strip()
    if not clean_code:
        raise ValueError("code 不能为空")

    detail_obj: dict[str, Any] = {
        "source_type": src,
        "fill_price": fill_price,
        "shares": shares,
        "skip_reason": skip_reason.strip(),
        "note": note.strip(),
    }
    execute(
        """
        INSERT INTO trade_event (user_name, for_date, action, code, status, detail)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (
            user_name,
            for_date,
            dec,
            clean_code,
            src,
            json.dumps(detail_obj, ensure_ascii=False),
        ),
    )
    return {
        "ok": True,
        "user_name": user_name,
        "for_date": str(for_date),
        "code": clean_code,
        "decision": dec,
        "source_type": src,
        "detail": detail_obj,
    }


def _next_day_open_ret(for_date: date, code: str, fill_price: float | None) -> float | None:
    """计算 T+1 开盘卖（有 fill_price 按 fill_price，否则按 T 日收盘）的费后收益%。"""
    df = query_df(
        """
        SELECT date, open, close
        FROM daily_bar
        WHERE code = %s AND date >= %s
        ORDER BY date ASC
        LIMIT 2
        """,
        (code, for_date),
    )
    if len(df) < 2:
        return None
    entry = (
        fill_price
        if (fill_price is not None and fill_price > 0)
        else float(df.iloc[0]["close"])
    )
    exit_px = float(df.iloc[1]["open"])
    if entry <= 0 or exit_px <= 0:
        return None
    return round((exit_px / entry - 1.0) * 100.0 - 0.15, 3)


def weekly_comparison(end_date: date | None = None, days: int = 7) -> dict[str, Any]:
    """三列对比：系统建议（trigger_log）vs 我的实际采纳（ADOPT）vs 跳过（SKIP）。"""
    end_d = end_date or today_sh()
    start_d = end_d - timedelta(days=days - 1)

    events = query_df(
        """
        SELECT for_date, action, code, status, detail
        FROM trade_event
        WHERE for_date BETWEEN %s AND %s
          AND action IN ('ADOPT', 'SKIP')
        ORDER BY for_date, id
        """,
        (start_d, end_d),
    )

    trig = query_df(
        """
        SELECT date, code, ret_pct
        FROM trigger_log
        WHERE date BETWEEN %s AND %s AND ret_pct IS NOT NULL
        """,
        (start_d, end_d),
    )

    sys_rets = [float(v) for v in trig["ret_pct"].tolist()] if not trig.empty else []

    adopt_rets: list[float] = []
    skip_rets: list[float] = []
    skip_reasons: dict[str, int] = {}

    for r in events.itertuples(index=False):
        try:
            meta = json.loads(r.detail) if r.detail else {}
        except (TypeError, ValueError):
            meta = {}
        fill_px = meta.get("fill_price")
        ret = _next_day_open_ret(r.for_date, str(r.code), float(fill_px) if fill_px else None)
        if r.action == "ADOPT":
            if ret is not None:
                adopt_rets.append(ret)
        elif r.action == "SKIP":
            reason = str(meta.get("skip_reason") or "未填原因")
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
            if ret is not None:
                skip_rets.append(ret)

    def _agg(vals: list[float]) -> dict[str, Any]:
        if not vals:
            return {"n": 0, "avg_ret": None, "win_rate": None}
        return {
            "n": len(vals),
            "avg_ret": round(sum(vals) / len(vals), 3),
            "win_rate": round(100.0 * sum(1 for x in vals if x > 0) / len(vals), 1),
        }

    return {
        "start_date": str(start_d),
        "end_date": str(end_d),
        "system_trigger": _agg(sys_rets),
        "my_adopted": _agg(adopt_rets),
        "my_skipped": _agg(skip_rets),
        "adopted_count": int((events["action"] == "ADOPT").sum()) if not events.empty else 0,
        "skipped_count": int((events["action"] == "SKIP").sum()) if not events.empty else 0,
        "skip_reasons": skip_reasons,
    }


def render_weekly_comparison_md(comp: dict[str, Any]) -> str:
    """将三列对比渲染为简洁 Markdown 表。"""

    def _fmt(v: float | None) -> str:
        return f"{v:+.2f}%" if v is not None else "—"

    def _fmt_w(v: float | None) -> str:
        return f"{v:.1f}%" if v is not None else "—"

    s = comp["system_trigger"]
    a = comp["my_adopted"]
    k = comp["my_skipped"]
    lines = [
        f"### 周度交易反馈三列对比（{comp['start_date']} ~ {comp['end_date']}）",
        "",
        "| 维度 | 样本数 n | 均值收益(费后) | 胜率 |",
        "|---|---|---|---|",
        f"| 系统盘中首板触发 | {s['n']} | {_fmt(s['avg_ret'])} | {_fmt_w(s['win_rate'])} |",
        f"| 我的实际采纳 (ADOPT) | {a['n']} | {_fmt(a['avg_ret'])} | {_fmt_w(a['win_rate'])} |",
        f"| 我跳过的信号 (SKIP) | {k['n']} | {_fmt(k['avg_ret'])} | {_fmt_w(k['win_rate'])} |",
    ]
    if comp.get("skip_reasons"):
        reason_str = "、".join(f"{r}×{c}" for r, c in comp["skip_reasons"].items())
        lines.append("")
        lines.append(f"跳过原因分布：{reason_str}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="个人交易反馈闭环 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_log = sub.add_parser("log", help="记录一条采纳/跳过反馈")
    p_log.add_argument("--code", required=True)
    p_log.add_argument("--decision", required=True, choices=["ADOPT", "SKIP"])
    p_log.add_argument("--source", default="mainline", choices=sorted(VALID_SOURCES))
    p_log.add_argument("--date", dest="for_date", default=None)
    p_log.add_argument("--price", type=float, default=None)
    p_log.add_argument("--shares", type=int, default=None)
    p_log.add_argument("--skip-reason", default="")
    p_log.add_argument("--note", default="")

    p_wk = sub.add_parser("weekly", help="打印最近 N 天三列对比")
    p_wk.add_argument("--days", type=int, default=7)
    p_wk.add_argument("--end-date", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "log":
        d = date.fromisoformat(args.for_date) if args.for_date else today_sh()
        res = record_trade_feedback(
            for_date=d,
            code=args.code,
            decision=args.decision,
            source_type=args.source,
            fill_price=args.price,
            shares=args.shares,
            skip_reason=args.skip_reason,
            note=args.note,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.cmd == "weekly":
        end_d = date.fromisoformat(args.end_date) if args.end_date else today_sh()
        comp = weekly_comparison(end_date=end_d, days=args.days)
        print(render_weekly_comparison_md(comp))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
