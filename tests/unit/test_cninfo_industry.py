"""巨潮行业分类源：单只解析、缺列/空响应分层、批量跳过失败。全程不联网。"""

from __future__ import annotations

import json
import time

import pandas as pd
import pytest

from emotion_core.data.providers import cninfo_industry as ci


@pytest.fixture(autouse=True)
def _isolated_neg_cache(tmp_path, monkeypatch):
    """负缓存指到 tmp：测试互不污染，也不写真实 var/。"""
    monkeypatch.setattr(ci, "_NEG_CACHE_PATH", tmp_path / "neg.json")


def _profile(industry: object) -> pd.DataFrame:
    return pd.DataFrame({"A股代码": ["600519"], "所属行业": [industry]})


def test_fetch_industry_returns_stripped_value(monkeypatch):
    monkeypatch.setattr(
        ci.ak, "stock_profile_cninfo", lambda symbol: _profile("  酒、饮料和精制茶制造业 ")
    )
    assert ci.fetch_industry("600519") == "酒、饮料和精制茶制造业"


def test_fetch_industry_blank_and_nan_return_none(monkeypatch):
    monkeypatch.setattr(ci.ak, "stock_profile_cninfo", lambda symbol: _profile("   "))
    assert ci.fetch_industry("600519") is None

    monkeypatch.setattr(ci.ak, "stock_profile_cninfo", lambda symbol: _profile(float("nan")))
    assert ci.fetch_industry("600519") is None


def test_fetch_industry_missing_column_is_data_error(monkeypatch):
    monkeypatch.setattr(
        ci.ak, "stock_profile_cninfo", lambda symbol: pd.DataFrame({"A股代码": ["600519"]})
    )
    try:
        ci.fetch_industry("600519")
    except ci.DataError as exc:
        assert "缺列" in str(exc)
    else:
        raise AssertionError("协议变化必须抛 DataError，不能静默返回 None")


def test_fetch_industry_empty_frame_is_fetch_error(monkeypatch):
    monkeypatch.setattr(ci, "_FETCH_RETRY", 1)  # 免掉指数退避的 4 秒
    monkeypatch.setattr(ci.ak, "stock_profile_cninfo", lambda symbol: pd.DataFrame())
    try:
        ci.fetch_industry("600519")
    except ci.FetchError as exc:
        assert "空响应" in str(exc)
    else:
        raise AssertionError("空响应是可重试网络故障，应抛 FetchError")


def test_fetch_industry_map_skips_failures_without_raising(monkeypatch):
    monkeypatch.setattr(ci, "_FETCH_RETRY", 1)

    def fake(symbol: str) -> str | None:
        if symbol == "000002":
            raise RuntimeError("boom")
        return f"行业-{symbol}"

    monkeypatch.setattr(ci, "fetch_industry", fake)

    out = ci.fetch_industry_map(["600519", "000002", "300750"], workers=2, progress_every=0)
    assert out == {"600519": "行业-600519", "300750": "行业-300750"}
    assert "000002" not in out, "单只失败只跳过，不中断整轮"


def test_fetch_industry_map_all_fail_returns_empty(monkeypatch):
    def boom(symbol: str) -> str | None:
        raise RuntimeError("network down")

    monkeypatch.setattr(ci, "fetch_industry", boom)
    assert ci.fetch_industry_map(["600519"], workers=1, progress_every=0) == {}


def test_fetch_industry_map_neg_cache_skips_dead_codes(monkeypatch):
    monkeypatch.setattr(ci, "_FETCH_RETRY", 1)
    calls: list[str] = []

    def fake(symbol: str) -> str | None:
        calls.append(symbol)
        if symbol == "000002":
            raise ci.FetchError("巨潮公司概况空响应: 000002", ValueError("records=0"))
        return f"行业-{symbol}"

    monkeypatch.setattr(ci, "fetch_industry", fake)

    first = ci.fetch_industry_map(["600519", "000002", "300750"], workers=2, progress_every=0)
    assert first == {"600519": "行业-600519", "300750": "行业-300750"}
    second = ci.fetch_industry_map(["600519", "000002", "300750"], workers=2, progress_every=0)
    assert second == first
    assert calls.count("000002") == 1, "确证空响应的代码第二轮必须走负缓存，不再请求"


def test_fetch_industry_map_neg_cache_expires(monkeypatch, tmp_path):
    monkeypatch.setattr(ci, "_FETCH_RETRY", 1)
    stale = time.time() - 8 * 86400  # 超过 7 天 TTL
    (tmp_path / "neg.json").write_text(json.dumps({"000002": stale}), encoding="utf-8")
    monkeypatch.setattr(ci, "fetch_industry", lambda symbol: f"行业-{symbol}")

    assert ci.fetch_industry_map(["000002"], workers=1, progress_every=0) == {
        "000002": "行业-000002"
    }, "过期负缓存必须重新请求"
