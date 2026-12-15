"""DSA 策略观察运行器：独立调用 LLM，结果只写 strategy_signal。

Native emotion-core implementation.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from emotion_core.services import notify
from emotion_core.utils.config import CONFIG
from emotion_core.utils.db import query_df

from .context import build_stock_context
from .loader import Skill, load_strategies
from .universe import build_universe, filter_codes, tradable_codes

log = logging.getLogger(__name__)

STRATEGY_DIR = Path(__file__).resolve().parents[2] / "llm" / "strategies"

# R67-3 第二层硬闸门缓存：当日可交易代码集（含「当日无 bar」的语义，即空集也缓存）。
_TRADABLE_CACHE: dict[date, frozenset[str]] = {}

# ── 调用侧定速 / 退避 / 熔断旋钮 ───────────────────────────────
# 刻意放模块级常量而非 utils/config.py 的 Config：config_hash() 哈希
# asdict(CONFIG) 的全字段，往 Config 里加键会让 pipeline_state / signal /
# eval_result 的策略指纹平白换代。env 同名 EC_STRATEGY_* 可覆盖。
# 注：llm_backend._post 已对 429（限速）做指数退避重试（见该文件 _post，
# 无论回退链长度都会重试 429），故调用侧**不再二次叠加 429 重试**——
# 此前调用侧又重试 3 次、每次客户端再试 6 次 ⇒ 单只票失败要撞 18 次 429。
# 调用侧只负责客户端不会重试的 5xx（单后端链 allow_status_retry=False）。
CALL_INTERVAL: float = float(os.environ.get("EC_STRATEGY_CALL_INTERVAL", "1.5"))
MAX_ATTEMPTS: int = int(os.environ.get("EC_STRATEGY_MAX_ATTEMPTS", "3"))
RETRY_BASE_DELAY: float = float(os.environ.get("EC_STRATEGY_RETRY_BASE_DELAY", "2.0"))
#: 调用侧退避上限（防 RETRY_BASE_DELAY 被误调大后单次退避失控）。
BACKOFF_CAP: float = float(os.environ.get("EC_STRATEGY_RETRY_BACKOFF_CAP", "60.0"))
# 2026-10-09 日志巡检 D：主循环结束后的「失败补跑」退避基数与轮间隔。
# 瞬时故障（尤其限流）在第一轮退避后往往需要更长冷却，故补跑用更大的基数。
RETRY_ROUND_DELAY: float = float(os.environ.get("EC_STRATEGY_RETRY_DELAY", "10.0"))
MAX_CONSECUTIVE_FAILURES: int = int(os.environ.get("EC_STRATEGY_MAX_CONSECUTIVE_FAILURES", "8"))
# 全局限流冷却（秒）：收到 429 后到该时刻前不再发起**新组合**的调用，
# 让上游配额窗口恢复，避免「这只撞 429 → 下只立刻又撞」的连续轰炸
# （2026-10-30 实测一轮 99 次 429，绝大多数是上一只失败后紧接的下一只）。
RATE_LIMIT_COOLDOWN: float = float(os.environ.get("EC_STRATEGY_RATE_LIMIT_COOLDOWN", "60.0"))
# 按批落库条数。2026-10-28：上游延迟劣化 5~15 倍，systemd 2h 超时 TERM，
# 而旧实现只在循环结束后一次性 _save_batch ⇒ 233 次 LLM 调用全部作废，当日
# 零信号、无快照。现在每 N 条成功信号 UPSERT 一次；中断后重跑靠
# _existing(prompt_hash) 跳过已落库组合，天然增量。
FLUSH_EVERY: int = int(os.environ.get("EC_STRATEGY_FLUSH_EVERY", "20"))
# 墙钟预算：一轮策略观察允许消耗的墙钟秒数。2026-10-29：上游 apihub/agnes
# 延迟劣化后（调用间隔中位 23.5s、p90 60s），一整轮 225 组要 ~3.75h，
# 而 systemd 单元的 TimeoutStartSec 是 4h —— 中间只有 15min 余量，一旦上游再慢
# 一点就是「跑到一半被 TERM ⇒ Result=timeout ⇒ 门户报单元失败」。
#
# 这里给循环加一道**墙钟闸门**：超过预算就不再发起新的 LLM 调用，剩余组合记
# skipped（reason=达到时间预算上限），然后**正常退出 0**。这样
#   ① systemd 看到 Result=success，门户不再报假故障；
#   ② 已经跑出来的信号全部落库（按批落库），快照也照常写。
# 预算默认 12600s = 3.5h，比单元的 TimeoutStartSec(4h) 留 30min 余量给
# 收尾（落库 + 写快照 + 推送），保证一定在 systemd 掐死之前自己走完。
TIME_BUDGET: float = float(os.environ.get("EC_STRATEGY_TIME_BUDGET", "12600"))

# ── 优雅停止（systemd SIGTERM）────────────────────────────────
# 2026-10-29：systemd TimeoutStartSec 到点会发 SIGTERM 直接掐死进程，尾部
# 未满 FLUSH_EVERY 的信号全丢。CLI 装 SIGTERM 处理器 → 置这里的标记 →
# 主循环/补跑轮在下一个组合前看到标记就停下，走正常的「落库 + 写快照 + 退出 0」
# 收尾路径（数据保住，退出码也干净）。
_STOP_REQUESTED = threading.Event()

#: 限流冷却截止时刻（单调钟）。由 ``_note_rate_limited`` 写、``_wait_cooldown`` 读。
_COOLDOWN_UNTIL: float = 0.0


class _BudgetExhausted(Exception):
    """墙钟预算不足以完成下一次 LLM 调用（含退避/冷却等待）。

    在 ``_chat_with_retry`` 里抛出，由主循环/补跑轮捕获后把剩余组合记 skipped 并
    正常收尾（退出 0），而不是被 systemd TimeoutStartSec 掐成 Result=timeout。
    """


def request_stop() -> None:
    """请求当前这轮策略观察尽快收尾（SIGTERM 处理器调用）。"""
    _STOP_REQUESTED.set()


def stop_requested() -> bool:
    """是否已收到收尾请求。"""
    return _STOP_REQUESTED.is_set()


def _budget_exhausted(started: float) -> bool:
    """墙钟预算是否用尽（用单调钟，避免 wall clock 被调整影响判断）。"""
    return time.monotonic() - started >= TIME_BUDGET


def _note_rate_limited(delay: float) -> None:
    """记下「距下次可调用还需冷却 delay 秒」（单调钟，取最远那次）。"""
    global _COOLDOWN_UNTIL
    _COOLDOWN_UNTIL = max(_COOLDOWN_UNTIL, time.monotonic() + delay)


def _wait_cooldown(deadline: float | None) -> bool:
    """等到限流冷却结束；若等待会越过 ``deadline`` 则返回 False（预算不够，放弃本次调用）。

    返回 True 表示可以发调用；False 表示预算已撑不起这次冷却，调用方应跳过剩余组合。
    """
    wait = _COOLDOWN_UNTIL - time.monotonic()
    if wait <= 0:
        return True
    if deadline is not None and time.monotonic() + wait > deadline:
        return False
    time.sleep(wait)
    return True


def _plan_pairs(codes: list[str], skills: list[Skill]) -> list[tuple[Skill, str]]:
    """轮转遍历（Latin 方阵）：第 r 轮里第 i 只票配第 ``(i + r) % S`` 个策略。

    两种朴素顺序各有各的坑：
    - 纯代码优先（``for code: for skill:``）：配额/墙钟不够时，排在后面的票
      **一条信号都拿不到** —— 2026-10-29 实测一轮 225 组只覆盖了前 3 只票。
    - 纯策略优先（``for skill: for code:``）：首个策略独吞配额，其余策略一次
      都轮不到（2026-09-30 事故，回归锁在 TestStrategyRotation）。

    轮转遍历两条都满足：
    - 前 ``len(codes)`` 次调用覆盖**每一只票**（广度优先）；
    - 同一批里每个策略也各轮到一次（深度不被饿死）；
    - 每个 ``(code, skill)`` 组合恰好出现一次，不重复调用；
    - 票的优先级顺序（自选在前、热门池在后）在**每一轮内**保持不变 ⇒ 自选票
      拿到第一条信号永远早于热门池票。
    """
    plan: list[tuple[Skill, str]] = []
    if not codes or not skills:
        return plan
    n_skills = len(skills)
    for round_index in range(n_skills):
        for code_index, code in enumerate(codes):
            plan.append((skills[(code_index + round_index) % n_skills], code))
    return plan


_CONTRACT = (
    '只输出 JSON：{"action":"BUY|WATCH|PASS","score":0-100,'
    '"confidence":0-1,"reason":"≤80字中文","evidence":{"k1":"v1"}}。'
)
_COLS = [
    "trade_date",
    "code",
    "strategy",
    "prompt_hash",
    "name",
    "action",
    "score",
    "confidence",
    "reason",
    "evidence",
    "model",
]


def _existing(trade_date: date, code: str, strategy: str, prompt_hash: str) -> bool:
    frame = query_df(
        "SELECT 1 FROM strategy_signal WHERE trade_date=%s AND code=%s "
        "AND strategy=%s AND prompt_hash=%s LIMIT 1",
        (trade_date, code, strategy, prompt_hash),
    )
    return not frame.empty


def _has_tradable_bar(trade_date: date, code: str) -> bool:
    """R67-3 第二层硬闸门：该票当日是否有真实行情（``daily_bar.volume > 0``）。

    按日缓存全市场可交易代码集（``universe.tradable_codes`` 一次查库）：主循环
    约 170 code × 15 策略，若逐组合查库会退化成数千次往返。

    事故背景：2026-10-13 ``strategy_signal`` 里有一条 600825
    ``expectation_repricing`` **BUY** score 92 confidence 0.85，而该票
    10-13/10-14/10-15 连续停牌（SinaProvider 实测只回 3 行）。即使 LLM 仍返回
    BUY，也不许落库——写 PASS 会污染「该票当日无判断」语义，故直接进 skipped。
    """
    if trade_date not in _TRADABLE_CACHE:
        _TRADABLE_CACHE[trade_date] = frozenset(tradable_codes(trade_date))
    return code in _TRADABLE_CACHE[trade_date]


def _retryable(exc: Exception) -> bool:
    """只在调用侧兜底重试「客户端不会自动重试」的瞬时故障：

    - 5xx：单后端链下 ``llm_backend._post`` 的 ``allow_status_retry=False`` 不会重试；
    - 超时 / 传输错误：同上，客户端只对链长>1 回退重试。
    429（限速）**不在此重试** —— 客户端已按指数退避 + Retry-After 重过，调用侧再叠
    会把单只票的尝试次数乘到 18，纯浪费配额。其它 Python 异常（如 ValueError、JSON
    解析失败）一律不重试（与迁移前语义一致）。
    """
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return False


def _chat_with_retry(
    client: Any,
    messages: list[dict],
    base_delay: float | None = None,
    deadline: float | None = None,
) -> Any:
    """调用 LLM，对 5xx 做受墙钟预算约束的指数退避。

    ``base_delay`` 为 ``None`` 时用 ``RETRY_BASE_DELAY``；失败补跑一轮传入更长的
    ``RETRY_ROUND_DELAY``（2026-10-09 日志巡检 D）。

    ``deadline``（单调钟）为这轮策略观察的墙钟预算截止时刻：任何「等待」——
    限流冷却或退避——若会越过 deadline 就抛出 ``_BudgetExhausted``，让调用方把
    剩余组合记 skipped 并正常收尾，绝不被 systemd TimeoutStartSec 掐成
    Result=timeout。
    """
    attempts = max(1, MAX_ATTEMPTS)
    delay_base = RETRY_BASE_DELAY if base_delay is None else base_delay
    last: Exception | None = None
    for attempt in range(attempts):
        # 调用前先让限流冷却（若有），越界则放弃。
        if deadline is not None and not _wait_cooldown(deadline):
            raise _BudgetExhausted()
        try:
            return client.chat(messages, purpose="strategy", json_mode=True)
        except Exception as exc:
            last = exc
            retryable = _retryable(exc)
            if attempt + 1 >= attempts or not retryable:
                # 429 已记冷却：下一只票在冷却窗口恢复前不会立刻再撞。
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                    _note_rate_limited(RATE_LIMIT_COOLDOWN)
                raise
            delay = min(delay_base * (2**attempt), BACKOFF_CAP)
            if deadline is not None and time.monotonic() + delay > deadline:
                raise _BudgetExhausted() from None
            log.warning(
                "策略 LLM 调用失败，%.1fs 后重试（%d/%d）：%s", delay, attempt + 1, attempts, exc
            )
            time.sleep(delay)
    assert last is not None
    raise last


def _parse(text: str) -> dict | None:
    try:
        value = json.loads(text.strip())
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict) or value.get("action") not in {"BUY", "WATCH", "PASS"}:
        return None
    score, confidence, reason, evidence = (
        value.get(key) for key in ("score", "confidence", "reason", "evidence")
    )
    if isinstance(score, bool):
        return None
    if isinstance(score, float):
        if not score.is_integer():
            return None
        score = int(score)
    elif not isinstance(score, int):
        return None
    if not 0 <= score <= 100:
        return None
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not 0 <= confidence <= 1
    ):
        return None
    if not isinstance(reason, str) or len(reason) > 80 or not isinstance(evidence, dict):
        return None
    return {
        "action": value["action"],
        "score": score,
        "confidence": confidence,
        "reason": reason,
        "evidence": evidence,
    }


def _prompt(skill: Skill, code: str, context: str) -> tuple[list[dict], str]:
    text = (
        f"策略：{skill.display_name}（{skill.name}）\n{skill.instructions}\n股票：{code}\n{context}"
    )
    messages = [{"role": "system", "content": _CONTRACT}, {"role": "user", "content": text}]
    return messages, text


def _prepare_call(trade_date: date, skill: Skill, code: str) -> tuple[list[dict], str]:
    """为一个 ``(skill, code)`` 组合建上下文与 prompt，返回 (messages, prompt_hash)。

    抛出的异常由调用方转成 skipped 原因（首轮为「上下文构建失败」，补跑轮
    只记日志、保留首轮 skipped）。
    """
    context = build_stock_context(trade_date, code)
    messages, prompt = _prompt(skill, code, context)
    return messages, hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _drop_skipped(skipped: list[dict], strategy: str, code: str) -> None:
    """补跑成功后移除首轮为该组合留下的 skipped 记录（「仍失败保持 skipped」）。"""
    for index in range(len(skipped) - 1, -1, -1):
        entry = skipped[index]
        if entry.get("strategy") == strategy and entry.get("code") == code:
            del skipped[index]
            return


def _reason_distribution(skipped: list[dict]) -> str:
    """把 skipped 的原因按**基数**聚合，按次数降序，供汇总行可观测。

    原因形如 ``"LLM调用失败:429 ..."`` / ``"上下文构建失败:..."``，取冒号前的
    基数归组（否则每个异常文本各自成一类，看不出分布）。
    """
    counts = Counter(str(entry.get("reason", "")).split(":", 1)[0] for entry in skipped)
    return ", ".join(f"{reason} {count}" for reason, count in counts.most_common()) or "无"


def _pair_key(entry: dict) -> tuple[str, str]:
    """快照条目的组合键 ``(code, strategy)``。"""
    return (str(entry.get("code", "")), str(entry.get("strategy", "")))


def _merge_snapshot(
    output: Path, items: list[dict], skipped: list[dict]
) -> tuple[list[dict], list[dict]]:
    """把旧快照里本次没跑到的组合并回来（``--codes`` 补跑专用）。

    补跑是**局部**运行：它只知道本次那几个 code 的结果。若直接覆盖
    ``reports/strategy_<date>.json``，当日其余 code 的 items 与 skipped
    分布（配额截断、上游失败的分布）就一起没了。这里以 ``(code, strategy)``
    为键：本次跑到的组合（无论成功还是仍失败）以本次为准，其余原样保留。

    读不出旧快照（缺文件 / 坏 JSON）时按「没有旧快照」处理，不抛。
    """
    try:
        old = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return items, skipped
    if not isinstance(old, dict):
        return items, skipped
    fresh = {_pair_key(entry) for entry in [*items, *skipped]}
    old_items = [it for it in old.get("items", []) if _pair_key(it) not in fresh]
    old_skipped = [entry for entry in old.get("skipped", []) if _pair_key(entry) not in fresh]
    return old_items + items, old_skipped + skipped


def _snapshot(
    trade_date: date, items: list[dict], skipped: list[dict], *, merge: bool = False
) -> Path:
    """写策略快照 JSON 到 reports/strategy_<date>.json。

    ``merge=True``（显式 ``codes`` 补跑）时先与旧快照合并，见
    :func:`_merge_snapshot`；日更（``codes=None``）仍是整日覆盖写。
    """
    reports_dir = Path(CONFIG.STRATEGY_REPORTS_DIR)
    reports_dir.mkdir(parents=True, exist_ok=True)
    output = reports_dir / f"strategy_{trade_date.isoformat()}.json"
    if merge:
        items, skipped = _merge_snapshot(output, items, skipped)
    payload = {
        "date": trade_date.isoformat(),
        "generated_at": datetime.now(UTC).isoformat(),
        "strategy_version": CONFIG.STRATEGY_VERSION,
        "items": sorted(items, key=lambda x: x["score"], reverse=True),
        "skipped": skipped,
    }
    temp = output.with_suffix(output.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(output)
    return output


def _stock_name(code: str) -> str | None:
    frame = query_df("SELECT name FROM stock_basic WHERE code=%s LIMIT 1", (code,))
    if frame.empty:
        return None
    value = frame.iloc[0].get("name")
    return str(value) if value is not None else None


def _item(skill: Skill, code: str, parsed: dict, reply: Any, prompt_hash: str) -> dict:
    """组装一条待入库信号（首轮与补跑轮同构）。"""
    return {
        "strategy": skill.name,
        "code": code,
        "stock_name": _stock_name(code),
        "name": skill.display_name,
        **parsed,
        "model": reply.model,
        "prompt_hash": prompt_hash,
    }


def _skip_rest(skipped: list[dict], rest: list[tuple[Skill, str]], reason: str) -> None:
    """把未跑的组合批量记为 skipped（预算用尽 / 收到停止信号时用）。"""
    for skill, code in rest:
        skipped.append({"strategy": skill.name, "code": code, "reason": reason})


class _LocalDecisionStrategyClient:
    """Phase 4.3：将本机决策模型（EMOTION_DECISION_*）适配为策略观察台 chat 客户端。"""

    def __init__(self, decision_client: Any, max_tokens: int) -> None:
        self._dc = decision_client
        self._max_tokens = max_tokens

    def chat(
        self, messages: list[dict], purpose: str = "strategy", json_mode: bool = False
    ) -> Any:
        from types import SimpleNamespace

        headers = {"Content-Type": "application/json"}
        if self._dc.api_key:
            headers["Authorization"] = f"Bearer {self._dc.api_key}"
        payload: dict[str, Any] = {
            "model": self._dc.model,
            "temperature": 0.0,
            "max_tokens": self._max_tokens,
            "messages": messages,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        resp = httpx.post(
            f"{self._dc.base_url}/chat/completions",
            headers=headers,
            json=payload,
            timeout=self._dc.timeout,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip()
        return SimpleNamespace(text=content, model=f"local:{self._dc.model}")


def _build_strategy_client() -> Any:
    """按环境变量选择本机决策模型或默认 LLMClient（fail-soft 回退）。"""
    from emotion_core.services.llm_backend import LLMClient

    use_local = os.environ.get("EC_STRATEGY_USE_LOCAL_DECISION", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if use_local:
        try:
            from emotion_core.llm.decision import DecisionClient

            dc = DecisionClient()
            log.info("strategy: 启用本机决策模型 local:%s", dc.model)
            return _LocalDecisionStrategyClient(dc, CONFIG.STRATEGY_MAX_TOKENS)
        except Exception as exc:  # noqa: BLE001
            log.warning("strategy: 本机决策模型不可用，回退默认 LLMClient：%s", exc)
    return LLMClient(CONFIG.STRATEGY_PROFILE, max_tokens=CONFIG.STRATEGY_MAX_TOKENS)


def run_for_date(trade_date: date, codes: list[str] | None = None) -> int:
    """执行当日策略观察；关闭时零成本返回 0。

    2026-10-09 日志巡检 D：显式传 ``codes`` 时跳过 ``build_universe``，直接
    以该清单为候选（仍按 ``BOARD_PREFIXES`` 过滤、zfill(6)、去重），用于
    补跑历史缺口；``codes=None`` 才走「手动自选 + 热门池」。

    主循环结束后自动补跑一轮：把本轮 LLM 失败 / 输出契约解析失败的
    ``(skill, code)`` 收集起来，配额与熔断仍有空间时以更长的退避
    （``RETRY_ROUND_DELAY``）重跑；成功则正常入库并计入配额，仍失败保持
    首轮的 skipped 记录。
    """
    if not CONFIG.STRATEGY_ENABLED:
        log.info("策略观察已关闭：%s", trade_date)
        return 0

    disabled = {
        x.strip()
        for x in os.environ.get("EC_STRATEGY_DISABLED", "").split(",")
        if x.strip()
    }
    skills = [s for s in load_strategies(STRATEGY_DIR) if s.enabled and s.name not in disabled]
    if disabled:
        log.info("strategy: EC_STRATEGY_DISABLED 跳过 %s", sorted(disabled))
    explicit_codes = codes is not None
    if codes is None:
        codes = build_universe(trade_date)
    else:
        codes = filter_codes(codes)

    if not skills or not codes:
        log.info("策略观察 %s: skills=%d codes=%d, 跳过", trade_date, len(skills), len(codes))
        _snapshot(trade_date, [], [], merge=explicit_codes)
        return 0

    client = _build_strategy_client()

    items, skipped, calls = [], [], 0
    unflushed: list[dict] = []  # 已成功但还没落库的信号（按 FLUSH_EVERY 批量落）
    failed_attempts = 0  # 仅用于调用间定速；最终「失败」按 skipped 统计
    consecutive_failures = 0
    retry_pairs: list[tuple[Skill, str]] = []
    # 轮转遍历（Latin 方阵）：见 _plan_pairs 的说明——每票至少轮到 1 个策略，
    # 且同一批里每个策略都轮得到。
    pairs = _plan_pairs(codes, skills)
    # 每次运行重新计时限流冷却（冷却只应在「同一轮内」跨组合生效，不该跨运行泄漏：
    # 否则上一次运行记下的 _COOLDOWN_UNTIL 会让下一次运行的第一次调用凭空等待）。
    global _COOLDOWN_UNTIL
    _COOLDOWN_UNTIL = 0.0
    started = time.monotonic()
    deadline = started + TIME_BUDGET
    for index, (skill, code) in enumerate(pairs):
        # 优雅停止：SIGTERM 后不再发起新的 LLM 调用，剩余组合记 skipped，
        # 走正常收尾路径（落库 + 写快照 + 退出 0）。
        if stop_requested():
            _skip_rest(skipped, pairs[index:], "收到停止信号")
            log.warning(
                "策略观察 %s: 收到停止信号，剩余 %d 组不再调用", trade_date, len(pairs) - index
            )
            break
        # 墙钟预算：耗尽即收尾（而不是被 systemd TimeoutStartSec 掐成 Result=timeout）。
        if _budget_exhausted(started):
            _skip_rest(skipped, pairs[index:], "达到时间预算上限")
            log.warning(
                "策略观察 %s: 墙钟预算 %.0fs 用尽，剩余 %d 组不再调用",
                trade_date,
                TIME_BUDGET,
                len(pairs) - index,
            )
            break
        if calls >= CONFIG.STRATEGY_MAX_LLM:
            skipped.append({"strategy": skill.name, "code": code, "reason": "达到LLM调用上限"})
            continue
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            skipped.append({"strategy": skill.name, "code": code, "reason": "连续调用失败熔断"})
            continue
        try:
            messages, prompt_hash = _prepare_call(trade_date, skill, code)
        except Exception as exc:
            skipped.append(
                {"strategy": skill.name, "code": code, "reason": f"上下文构建失败:{str(exc)[:80]}"}
            )
            continue
        if _existing(trade_date, code, skill.name, prompt_hash):
            continue
        if calls or failed_attempts:  # 调用间定速，避免触发上游限流
            # 定速等待也会越过预算 ⇒ 直接收尾（与 _chat_with_retry 内的判据一致）。
            if deadline is not None and time.monotonic() + CALL_INTERVAL > deadline:
                _skip_rest(skipped, pairs[index:], "达到时间预算上限")
                log.warning(
                    "策略观察 %s: 墙钟预算 %.0fs 用尽，剩余 %d 组不再调用",
                    trade_date,
                    TIME_BUDGET,
                    len(pairs) - index,
                )
                break
            time.sleep(CALL_INTERVAL)
        try:
            reply = _chat_with_retry(client, messages, deadline=deadline)
        except _BudgetExhausted:
            _skip_rest(skipped, pairs[index:], "达到时间预算上限")
            log.warning(
                "策略观察 %s: 墙钟预算 %.0fs 用尽（含退避/冷却等待），剩余 %d 组不再调用",
                trade_date,
                TIME_BUDGET,
                len(pairs) - index,
            )
            break
        except Exception as exc:
            failed_attempts += 1
            consecutive_failures += 1
            reason = f"LLM调用失败:{str(exc)[:100]}"
            log.warning("策略 LLM 调用失败：%s/%s：%s", skill.name, code, exc)
            skipped.append({"strategy": skill.name, "code": code, "reason": reason})
            retry_pairs.append((skill, code))  # 失败不占配额，留待补跑
            continue
        calls += 1  # 只有成功的调用才计入配额
        consecutive_failures = 0
        parsed = _parse(reply.text)
        if parsed is None:
            log.warning("策略解析失败：%s/%s", skill.name, code)
            skipped.append({"strategy": skill.name, "code": code, "reason": "返回不符合输出契约"})
            retry_pairs.append((skill, code))
            continue
        # R67-3 第二层硬闸门：当日停牌/无行情的票，即使 LLM 给 BUY/WATCH 也不落库。
        if not _has_tradable_bar(trade_date, code):
            log.warning(
                "策略信号丢弃（当日无行情）：%s/%s action=%s",
                skill.name,
                code,
                parsed.get("action"),
            )
            skipped.append({"strategy": skill.name, "code": code, "reason": "no_bar_today"})
            continue
        item = _item(skill, code, parsed, reply, prompt_hash)
        items.append(item)
        unflushed.append(item)
        if len(unflushed) >= FLUSH_EVERY:
            _flush_signals(trade_date, unflushed, calls=calls, total=len(items))

    # ── 失败补跑（2026-10-09 日志巡检 D）─────────────────────────────
    # 仅在「有可补组合 + 配额未满 + 熔断未开」时执行；已入库组合不重复。
    if (
        retry_pairs
        and calls < CONFIG.STRATEGY_MAX_LLM
        and consecutive_failures < MAX_CONSECUTIVE_FAILURES
    ):
        log.info(
            "策略观察 %s: 失败补跑 %d 组（退避基数 %.1fs）",
            trade_date,
            len(retry_pairs),
            RETRY_ROUND_DELAY,
        )
        time.sleep(RETRY_ROUND_DELAY)
        for skill, code in retry_pairs:
            if stop_requested():
                log.warning("策略观察 %s: 收到停止信号，失败补跑提前结束", trade_date)
                break
            if _budget_exhausted(started):
                log.warning("策略观察 %s: 墙钟预算用尽，失败补跑提前结束", trade_date)
                break
            if calls >= CONFIG.STRATEGY_MAX_LLM:
                log.info("策略观察 %s: 配额已满，失败补跑提前结束", trade_date)
                break
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                log.warning("策略观察 %s: 连续失败熔断，失败补跑提前结束", trade_date)
                break
            try:
                messages, prompt_hash = _prepare_call(trade_date, skill, code)
            except Exception as exc:
                log.warning("策略补跑上下文构建失败：%s/%s：%s", skill.name, code, exc)
                continue
            if _existing(trade_date, code, skill.name, prompt_hash):
                _drop_skipped(skipped, skill.name, code)
                continue
            time.sleep(CALL_INTERVAL)
            try:
                reply = _chat_with_retry(
                    client, messages, base_delay=RETRY_ROUND_DELAY, deadline=deadline
                )
            except _BudgetExhausted:
                log.warning("策略观察 %s: 墙钟预算用尽，失败补跑提前结束", trade_date)
                break
            except Exception as exc:
                failed_attempts += 1
                consecutive_failures += 1
                log.warning("策略补跑仍失败：%s/%s：%s", skill.name, code, exc)
                continue  # 首轮 skipped 保留
            calls += 1
            consecutive_failures = 0
            parsed = _parse(reply.text)
            if parsed is None:
                log.warning("策略补跑解析仍失败：%s/%s", skill.name, code)
                continue  # 首轮 skipped 保留
            # R67-3 第二层硬闸门（补跑路径同主循环：显式 --codes 名单不过第一层）。
            if not _has_tradable_bar(trade_date, code):
                log.warning(
                    "策略信号丢弃（当日无行情）：%s/%s action=%s",
                    skill.name,
                    code,
                    parsed.get("action"),
                )
                _drop_skipped(skipped, skill.name, code)  # 先移除首轮失败记录
                skipped.append({"strategy": skill.name, "code": code, "reason": "no_bar_today"})
                continue
            item = _item(skill, code, parsed, reply, prompt_hash)
            items.append(item)
            unflushed.append(item)
            if len(unflushed) >= FLUSH_EVERY:
                _flush_signals(trade_date, unflushed, calls=calls, total=len(items))
            _drop_skipped(skipped, skill.name, code)

    # 收尾落库：不足一批的尾巴（前面已按 FLUSH_EVERY 落过的不重复写）
    _flush_signals(trade_date, unflushed, calls=calls, total=len(items))

    # R67-4：WATCH 信号即时推飞书（按 code 聚合、best-effort 不抛）。放在
    # `_save_batch` **调用处**之后而非函数内部，保持「落库」与「推送」分离。
    watch_items = [it for it in items if it.get("action") == "WATCH"]
    if watch_items:
        notify.push_watch_signals(watch_items, trade_date)

    # 「失败」= 最终仍未覆盖的 LLM/契约失败组合（补跑成功者已移出 skipped）。
    failed = sum(
        1
        for entry in skipped
        if str(entry["reason"]).startswith(("LLM调用失败", "返回不符合输出契约"))
    )
    snap_path = _snapshot(trade_date, items, skipped, merge=explicit_codes)
    log.info(
        "策略观察 %s: 调用 %d, 入库 %d, 失败 %d, 跳过 %d（%s）, 快照 %s",
        trade_date,
        calls,
        len(items),
        failed,
        len(skipped),
        _reason_distribution(skipped),
        snap_path,
    )
    return len(items)


def _signal_row(trade_date: date, it: dict) -> tuple:
    """构造 strategy_signal 一行。

    prompt_hash 直接取自调用侧（sha256(prompt 文本)），与 `_existing` 去重
    同源；入库另算一套 sha256(strategy:code:date) 会让去重恒不命中。
    """
    return (
        trade_date,
        it["code"],
        it["strategy"],
        it["prompt_hash"],
        it.get("name", ""),
        it["action"],
        it["score"],
        it["confidence"],
        it.get("reason", ""),
        json.dumps(it.get("evidence", {}), ensure_ascii=False),
        it.get("model", ""),
    )


def _flush_signals(trade_date: date, pending: list[dict], *, calls: int, total: int) -> None:
    """把已完成的信号立刻 UPSERT 落库（按批 checkpoint）。

    落库失败**不中断整轮**：条目留在 pending 里等下一次 flush 重试（UPSERT
    幂等），最坏情况由收尾那次兜住。
    """
    if not pending:
        return
    try:
        saved = _save_batch(trade_date, pending)
    except Exception as exc:  # noqa: BLE001 — 单次落库失败不该毁掉整轮
        log.warning("策略信号落库失败（保留 %d 条待重试）：%s", len(pending), exc)
        return
    log.info("策略信号落库 %d 条（累计 %d 条 / 已调用 %d 次）", saved, total, calls)
    pending.clear()


def _save_batch(trade_date: date, items: list[dict]) -> int:
    """批量 UPSERT 策略信号到 strategy_signal。"""
    rows = [_signal_row(trade_date, it) for it in items]
    # Use individual upserts via execute
    sql = (
        "INSERT INTO strategy_signal (trade_date,code,strategy,prompt_hash,name,"
        "action,score,confidence,reason,evidence,model) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (trade_date,code,strategy,prompt_hash) DO UPDATE SET "
        "action=EXCLUDED.action, score=EXCLUDED.score, confidence=EXCLUDED.confidence,"
        "reason=EXCLUDED.reason, evidence=EXCLUDED.evidence, model=EXCLUDED.model,"
        "created_at=now()"
    )
    from emotion_core.utils.db import execute

    for row in rows:
        execute(sql, row)
    return len(rows)
