"""题材语义去重与聚合（Phase 4.2，纯算法无 IO）。

解决 Wind 概念标签碎片化导致单只股票在日报 ③ 题材表刷屏的问题：
- 无向量模型时：按成员股票 Jaccard 重叠度 >= jaccard_threshold 合并；
- 启用本机向量模型时：叠加概念名称向量余弦相似度 >= cosine_threshold 合并。
主标签取成员数最多、其次完整度最高者，其余折叠进 aliases。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def cluster_themes(
    groups: Sequence[Mapping[str, Any]],
    *,
    embeddings: Mapping[str, Sequence[float]] | None = None,
    jaccard_threshold: float = 0.8,
    cosine_threshold: float = 0.85,
) -> list[dict[str, Any]]:
    """将同质题材聚簇去重，返回按 (member_count, completeness) 降序的主题材列表。"""
    if not groups:
        return []

    ordered = sorted(
        groups,
        key=lambda g: (
            len(g.get("members") or ()),
            float(g.get("completeness") or 0.0),
            str(g.get("theme") or ""),
        ),
        reverse=True,
    )
    clusters: list[dict[str, Any]] = []
    emb_map = embeddings or {}

    for item in ordered:
        name = str(item.get("theme") or "").strip()
        if not name:
            continue
        members = {str(m) for m in (item.get("members") or ())}
        vec = emb_map.get(name)

        merged = False
        for cl in clusters:
            cl_members: set[str] = cl["members"]
            cl_name: str = cl["theme"]
            jac = _jaccard(members, cl_members)
            cos = 0.0
            if vec is not None and cl_name in emb_map:
                cos = _cosine_similarity(vec, emb_map[cl_name])
            if jac >= jaccard_threshold or cos >= cosine_threshold:
                cl["aliases"].append(name)
                cl["members"] = cl_members | members
                merged = True
                break

        if not merged:
            clusters.append(
                {
                    **dict(item),
                    "theme": name,
                    "members": set(members),
                    "aliases": [],
                }
            )

    return clusters
