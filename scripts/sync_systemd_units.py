"""systemd 单元真相源对账脚本（Phase 1.2）。

真相源：`deploy/systemd/emotion-*.{service,timer}`。
用法：
    python scripts/sync_systemd_units.py --check
    python scripts/sync_systemd_units.py --check --etc-dir /etc/systemd/system
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_UNIT_DIR = REPO_ROOT / "deploy" / "systemd"
DEFAULT_ETC_DIR = Path("/etc/systemd/system")


def compare_units(unit_dir: Path, etc_dir: Path) -> list[str]:
    """逐字节对比仓内 deploy/systemd 与线上 /etc/systemd/system。返回差异列表。"""
    diffs: list[str] = []
    if not unit_dir.is_dir():
        return [f"仓内目录不存在: {unit_dir}"]
    if not etc_dir.is_dir():
        return [f"系统目录不存在: {etc_dir}"]

    repo_units = sorted(list(unit_dir.glob("*.service")) + list(unit_dir.glob("*.timer")))
    if not repo_units:
        return [f"仓内无 unit 文件: {unit_dir}"]

    for src in repo_units:
        dst = etc_dir / src.name
        if not dst.exists():
            diffs.append(f"线上缺失: {dst}")
            continue
        if src.read_bytes() != dst.read_bytes():
            diffs.append(f"内容漂移: {src.name} (deploy/systemd vs {etc_dir})")
    return diffs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对账 deploy/systemd 与 /etc/systemd/system")
    parser.add_argument("--check", action="store_true", help="只读检查，有差异返回退出码 1")
    parser.add_argument("--unit-dir", type=Path, default=DEFAULT_UNIT_DIR)
    parser.add_argument("--etc-dir", type=Path, default=DEFAULT_ETC_DIR)
    args = parser.parse_args(argv)

    diffs = compare_units(args.unit_dir, args.etc_dir)
    if diffs:
        for d in diffs:
            print(f"[DIFF] {d}", file=sys.stderr)
        return 1 if args.check else 0
    print(f"[OK] {args.unit_dir} 与 {args.etc_dir} 逐字节一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
