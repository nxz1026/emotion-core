"""测试根 conftest。

2026-12-15（Phase 1.1）：已移除未在生产主链路使用的 Rust 双实现与 arm64 `.so`，
全仓回归纯 Python 单一实现，不再需要按平台跳过测试模块。
"""

from __future__ import annotations
