"""测试根 conftest。

2026-12-15（Phase 1.1）：已移除未在生产主链路使用的 Rust 双实现与 arm64 `.so`，
全仓回归纯 Python 单一实现，不再需要按平台跳过测试模块。
"""

from __future__ import annotations

import pytest

from emotion_core.algorithms import alerts


@pytest.fixture(autouse=True)
def _silence_alert_records(monkeypatch):
    """★2026-12-17 隔离单测写生产告警库（根因：b2450a5 产出断言单测未隔离
    `alerts.record`，stub 出的 0 行表被 `mark_degraded` 当成真降级，六条 WARN
    直写生产 `emotion_core.alert` 表（id 42–48，0.687s 批量），门户天天复读。

    autouse 把写入口径打成 no-op：
    - `record` / `record_dedup` → 恒返回 None（未写库），调用方按「无 id」降级语义处理；
    - `_push` → 恒 False（webhook 不触网，notify 缺失语义同「未就位」）。
    本 fixture 在**最晚**注册（autouse conftest 先于模块 fixture 执行）⇒ 凡显式
    `monkeypatch` 过这三个符号的测试（如 `test_alerts.py` 的 `fake` fixture、
    `test_watchdog.py` 的 patch），其模块级 setattr 都发生在本 lambda 之后，
    会盖掉本桩——读接口（`pending` / `ack`）从未被本 fixture 碰过，全仓不动。
    """

    monkeypatch.setattr(alerts, "record", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(alerts, "record_dedup", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(alerts, "_push", lambda *a, **k: False, raising=False)
