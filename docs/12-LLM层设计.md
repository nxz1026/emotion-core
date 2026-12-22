# 12 · LLM 层设计

- 日期：2026-09-26
- 前置：`v0.1-plan-frozen` · `docs/03`（R1/R2 需求）
- 目标：**让项目任何需要用 LLM 的地方可以填入 prompt，输出信息**；复用 Agnes
- 原则：**默认关闭**，主链不依赖 LLM

---

## 1. 设计原则

| 原则 | 说明 |
|---|---|
| **抽象** | 定义 `LLMClient` 接口，任何 LLM 实现都实现这个接口 |
| **可插拔** | Agnes 是可插拔的实现之一，未来可换其他 LLM |
| **默认关闭** | 主链不依赖 LLM；LLM 层是可选的 |
| **prompt 模板化** | prompt 可填入、可版本化、可测试 |
| **可复用** | 直接复用 Agnes（lkl 的 `agnes-3.0-flash`） |

---

## 2. 架构

```
┌─────────────────────────────────────────────────┐
│  使用场景（调用方）                               │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐         │
│  │ 市场情绪  │ │ 推荐解释  │ │ 报告生成  │ ...     │
│  └────┬─────┘ └────┬─────┘ └────┬─────┘         │
│       └─────────────┼─────────────┘               │
│                     ↓                             │
│  ┌─────────────────────────────────────┐         │
│  │  LLM 抽象层 (llm/base.py)           │         │
│  │  LLMClient.complete(prompt) -> str   │         │
│  └─────────────────┬───────────────────┘         │
│                    ↓                             │
│  ┌─────────────────────────────────────┐         │
│  │  Agnes 实现 (llm/agnes.py)          │         │
│  │  AgnesClient(LLMClient)             │         │
│  │  复用 agnes-3.0-flash               │         │
│  └─────────────────────────────────────┘         │
└─────────────────────────────────────────────────┘
```

---

## 3. 抽象层：`llm/base.py`

⚠️ 2026-10-07：本章原先内嵌 45 行 `LLMClient` / `NullClient` 源码。
**文档里抄一份代码必然过期**——下面的接口签名是契约，实现请直接读源文件。

```python
# src/emotion_core/llm/base.py
class LLMClient(Protocol):
    def complete(self, prompt: str, *, system: str | None = None,
                 temperature: float = 0.0, max_tokens: int = 2048) -> str: ...

class LLMNotEnabledError(RuntimeError): ...      # 主链捕获后跳过 LLM 增强
class NullClient:                                  # 默认实现，未启用时抛上面那个错
    def complete(self, prompt: str, **kwargs) -> str: ...

def get_client(profile: str | None = None) -> LLMClient: ...
```

**关键**：
- `LLMClient` 是 **Protocol**（结构化子类型），任何实现 `complete()` 的对象都合法；
- `NullClient` 是默认实现，`get_client()` 在未启用时返回它；
- 主链捕获 `LLMNotEnabledError` 并跳过 LLM 增强——**主链不依赖 LLM**。

---

## 4. Agnes 实现：`llm/agnes.py`

⚠️ 2026-10-07：本章原内嵌 33 行 `AgnesClient` 草图，**已与代码不符**——
真实实现已是**多 profile 链**，不再是「一个 AgnesClient 读 AGNES_API_KEY」的单体。
实现请读 src/emotion_core/llm/agnes.py。

| 事实 | 值 | 出处 |
|---|---|---|
| profile 表 | `LLM_PROFILES`（default / agnes / …，每档带 model/base_url/timeout…） | `agnes.py` |
| 密钥来源（按优先级） | 环境变量 → `~/.llmkey` / `.secrets/llmkey` → `~/.env` | `resolve_key()` / `LLM_KEY_FILES` / `LLM_ENV_FILES` |
| 各 profile 的密钥环境变量名 | `LLM_PROFILE_KEY_ENV = {"agnes": "AGNES_API_KEY", ...}` | `agnes.py` |
| 通用密钥环境变量 | `LKL_LLM_API_KEY` | `LLM_KEY_ENV` |
| 参数装配 | `LLMParams` / `resolve_params(profile)` | `agnes.py` |
| 返回值清洗 | `strip_fence()` 去掉模型偶发的 ``` 围栏 | `agnes.py` |
| 未配置密钥 | 抛 `LLMNotConfigured` | `agnes.py` |

**真实的启用开关是 `LKL_LLM_ENABLED` 环境变量**（`services/llm.py` 读它，取值
`1`/`true`/`yes` 之一才算开）。`CONFIG.LLM_PROFILE` 只是**代码内**的默认值
（`None`=关、`"agnes"`=开），**不是环境变量** —— 本文档此前把它写成
「设 `LLM_PROFILE=agnes` 启用」是错的，已更正。

---

## 5. Prompt 模板：`llm/prompts/`

**每个使用场景一个 prompt 模板**，模板可填入变量、可版本化、可测试。

### 5.1 市场情绪解读（`emotion.md`）

```markdown
你是 A 股市场情绪分析助手。请用通俗语言描述当前市场情绪。

## 输入
- 情绪阶段：{phase}
- 涨停家数：{limit_up_count}
- 炸板数：{bomb_count}
- 连板高度：{max_height}
- 生态评级：{ecosystem_rating}

## 要求
1. 用通俗语言，不用术语（如"发酵期"要翻译成"上升期"）
2. 3 句话以内
3. 不要给买卖建议
```

### 5.2 推荐解释（`recommendation.md`）

```markdown
你是 A 股推荐解释助手。请解释为什么推荐这只股票。

## 输入
- 代码：{code}
- 连板数：{cont_days}
- 是否换手板：{is_exchange}
- 满足条件：{conditions}
- 历史样本：N={sample_size}

## 要求
1. 用通俗语言解释"为什么是它"
2. 给出历史样本的胜率（带 N）
3. 明确标注"统计参考，非投资建议"
```

### 5.3 报告生成（`report.md`）

```markdown
你是 A 股日报生成助手。请根据以下数据生成日报。

## 输入
{report_data}

## 要求
1. 生成 13 段日报（⓪~⑫）
2. 每段用通俗语言
3. 数据准确，不要编造
```

---

## 6. 使用场景

| 场景 | prompt 模板 | 调用方 | 默认 |
|---|---|---|---|
| **市场情绪解读** | `emotion.md` | 直观层 | 关 |
| **推荐解释** | `recommendation.md` | 直观层 | 关 |
| **报告生成** | `report.md` | 直观层 | 关 |
| **个股诊断** | `stock.md` | `/stock/<code>` | 关 |
| **策略观察** | `llm/strategies/*.yaml`（15 个） | 编排层 | 关 |

**所有场景默认关闭**。前 4 个场景的启用方式：设置环境变量 **`LKL_LLM_ENABLED=1`**
（⚠️ 2026-10-07 更正——此前写「`LLM_PROFILE=agnes`」，但 `LLM_PROFILE` 是 `CONFIG`
的代码内默认值、**不从环境变量读**；真正的总闸是 `services/llm.py` 读
`LKL_LLM_ENABLED`，取值 `1`/`true`/`yes`）。

**策略观察例外**：它多一道独立门 `EC_STRATEGY_ENABLED`（见 §6.1），
`LLM_PROFILE` 只决定用哪个后端，不决定开关。

### 6.1 策略观察子系统（DSA 移植）

移植自 `daily_stock_analysis`（MIT，见 docs/archive-lkl/adr/0003-m9-dsa-integration.md），
只搬模块思想、不合并仓库，因此**无运行时依赖**。

```
src/emotion_core/services/strategy/
├── context.py    67 行   组装个股上下文（行情/涨停/情绪）注入 prompt
├── loader.py    125 行   纯 stdlib YAML 子集加载器 → Skill 数据类
├── runner.py    250 行   主流程：门控 → 加载技能 → 建票池 → 调 LLM → 落库
└── universe.py   66 行   当日票池（ZT/ZB，排除跌停）

src/emotion_core/llm/strategies/*.yaml    15 个策略
```

15 个策略：`bottom_volume` `box_oscillation` `bull_trend` `chan_theory` `dragon_head`
`emotion_cycle` `event_driven` `expectation_repricing` `growth_quality` `hot_theme`
`ma_golden_cross` `one_yang_three_yin` `shrink_pullback` `volume_breakout` `wave_theory`

> ⚠️ 每个 YAML 首行是 MIT 出处署名，**不得删除**（删掉即违反 DSA 的 MIT 许可）：
> `# Ported from daily_stock_analysis (MIT, Copyright (c) 2026 ZhuLinsen), adapted to lkl data context`

**两道门，缺一不可**（`runner.py:run_for_date`）：

| 次序 | 位置 | 条件 | 关闭时行为 |
|---|---|---|---|
| 1 | `runner.py:98` | `CONFIG.STRATEGY_ENABLED` ← `EC_STRATEGY_ENABLED` | 打一条 `策略观察已关闭` 后返回 0 |
| 2 | `runner.py:105` | `STRATEGY_DIR` 解析出的技能非空 **且** 票池非空 | 打一条 `skills=N codes=M, 跳过` 后返回 0 |

**`STRATEGY_DIR` 锚点契约**（`runner.py:22`）：

```python
STRATEGY_DIR = Path(__file__).resolve().parents[2] / "llm" / "strategies"
#                                        ^^^^^^^^^^ 必须是包根 emotion_core
```

`runner.py` 位于 `emotion_core/services/strategy/`，往上数三层（`strategy` → `services`
→ `emotion_core`）才是包根，故用 `parents[2]`。历史上误写成 `parents[3]`（旧 LKL 布局的层级），
解析到不存在的 `src/llm/strategies`；而 `load_strategies()` 对不存在的目录
`glob("*.yaml")` **返回空列表且不抛异常**，于是直接掉进第 2 道门的「跳过」分支 ——
15 个策略一个不跑、不落库、无告警，是典型的静默失败。
回归锁在 tests/unit/test_strategy_runner.py（21 项断言）。

**配额、限流与去重**（`runner.py`，2026-09-30 修复）：

| 事项 | 旧行为 | 现行为 |
|---|---|---|
| 配额分配 | `for skill: for code:`，上限判在内层 → 首个策略独吞 `STRATEGY_MAX_LLM` 全部名额（实测 15 策略 × 68 只 = 1020 组合里只有 `bottom_volume` 跑过，落库 18 行全是它；该 68 只系票池尚未按 `pool_type` 收窄时的口径） | Latin 方阵轮转（`_plan_pairs`）：前 `len(codes)` 次调用就覆盖到**每一只票**，每轮内票序不变（自选优先），每个策略每轮各轮到一次 |
| 429 限流 | agnes 单后端时 `llm_backend._chat_locked` 传入的 `allow_status_retry=len(chain) > 1` 为假，客户端自带 `max_retry` 对 429 不生效；且失败照样扣配额（实测 50 次里 32 次 429）。**客户端层 2026-10-29 才真正修好**（见下 ⚠️） | 调用侧定速 + 429/5xx 指数退避；**失败不占配额**；连续失败超阈值熔断。客户端 429 退避 2026-10-29 起**对单后端 agnes 也无条件生效**：指数退避 + 抖动，步长 20s/上限 120s（env `EC_LLM_BACKOFF_BASE_SECONDS` / `EC_LLM_BACKOFF_MAX_SECONDS`），agnes 默认 `max_retry` 2→5（env `EC_LLM_MAX_RETRY`）。根因：agnes 账号 RPM≈1/分钟（2026-10-28 实测） |
| 去重 | 查询用 `sha256(prompt 文本)`、入库用 `sha256(strategy:code:date)`，两者永不相等 → `_existing()` 恒 False，每次重跑全量重打 LLM | 两侧同源，均取 prompt 文本摘要（`_signal_row` 直接用调用侧算好的值） |

调用侧旋钮（**模块级常量，刻意不进 `utils/config.py` 的 `Config`**）：

> ⚠️ `config_hash()` 哈希 `asdict(CONFIG)` 的**全字段**，往 `Config` 里加键会让
> `pipeline_state` / `signal` / `eval_result` 的策略指纹平白换代
> （同 `theme_service.py:31`、`notify.py:31` 的告警）。这些旋钮因此住在
> `services/strategy/*.py` 顶部，env 同名覆盖，不动指纹。

| 键 | 默认 | 声明处 | 含义 |
|---|---|---|---|
| `EC_STRATEGY_CALL_INTERVAL` | `1.5` | `runner.py` | 相邻两次 LLM 调用的最小间隔（秒） |
| `EC_STRATEGY_MAX_ATTEMPTS` | `3` | `runner.py` | 单个组合的最大尝试次数（含首次） |
| `EC_STRATEGY_RETRY_BASE_DELAY` | `2.0` | `runner.py` | 退避基数，第 n 次重试等待 `base × 2^(n-1)` 秒 |
| `EC_STRATEGY_MAX_CONSECUTIVE_FAILURES` | `8` | `runner.py` | 连续失败达此数即熔断，其余组合记 `连续调用失败熔断` |
| `EC_STRATEGY_RETRY_DELAY` | `10.0` | `runner.py` | 主循环后的失败补跑轮之前的等待秒数（2026-10-09 新增） |
| `EC_STRATEGY_TIME_BUDGET` | `12600` | `runner.py` | 单轮墙钟预算（秒，3.5h）。耗尽即停止发起新调用、剩余组合记 `达到时间预算上限` 并**正常退出 0**（2026-10-29 新增，见下） |

`skipped` 里可区分 `达到LLM调用上限` / `连续调用失败熔断` / `LLM调用失败:<原因>` /
`返回不符合输出契约` / `no_bar_today` / `达到时间预算上限` / `收到停止信号`。

汇总日志形如 `策略观察 2026-09-29: 调用 50, 入库 18, 失败 3, 跳过 1002, 快照 ...`。
2026-10-09 起汇总行还带**跳过原因分布**（`runner.py::_reason_distribution`，按次数降序）
——此前「为什么只跑了 4 只票」在 DB 与日志里都不可见。

**失败补跑与局部补跑**（2026-10-09 新增）：`run_for_date()` 主循环之后自动补跑一轮 ——
本轮 LLM 失败 / 输出契约失败的 `(skill, code)`，在配额与熔断有余量时按
`RETRY_ROUND_DELAY`（env `EC_STRATEGY_RETRY_DELAY`，默认 10s）重跑。历史缺口用
`--codes`（见下）局部补跑，它走 `filter_codes()`：`BOARD_PREFIXES` 板块前缀过滤 +
`zfill(6)` + 保序去重、**不截断**。
⚠️ 局部补跑必须让快照合并：`_snapshot(..., merge=explicit_codes)` 按 `(code, strategy)`
把新结果与旧快照合并，否则会把当日完整快照（其余 code 的 items 与 skipped 分布）冲掉。
⚠️ `strategy_signal` 的唯一键是 `(trade_date, code, strategy, prompt_hash)`：prompt_hash
变化后重跑同一 `(code, strategy)` 会**追加新版本行**（不是 upsert），补跑后要查重复组并清理
（2026-10-09 实测补 `000420` 一次产生 14 条重复行）。

**配额与超时**（2026-10-09 用户拍板）：`CONFIG.STRATEGY_MAX_LLM`（`utils/config.py`，env
`EC_STRATEGY_MAX_LLM`）默认 `50` → **`300`**（20 只 × 15 策略；实测每次 LLM 调用约 7.2s
⇒ 300 次约 36min）。因此 `emotion-core-strategy.service` 的 `TimeoutStartSec` 由 `3600`
抬到 **`14400`（4h）** —— oneshot 跑到一半被 systemd 杀掉不会留任何告警，**再抬配额必须同步抬该超时**。
> ⚠️ **当前实际默认是 200，不是 300**（2026-10-29 因 agnes RPM≈1/min 下调，见下方注）。

> ⚠️ 2026-10-29 再抬：`7200` 是照「7.2s/次」估的，而上游延迟劣化后实测**每轮 233 次调用就撞满 2h**
> （间隔中位 23.5s、p90 60s）⇒ 300 次配额永远跑不完，每天一次 `Result=timeout` 的假故障。
> 按 p90 估 300×(60+1.5) ≈ 5.1h，取 4h 覆盖中位/尾部主要区间（连续失败 8 次会熔断，不会真跑满 5h）。
> 2026-10-29 同批（根因见上 §429 限流）：agnes 账号被 RPM≈1/分钟限速，故 `STRATEGY_MAX_LLM`
> 默认 **300 → 200**（`utils/config.py`，env `EC_STRATEGY_MAX_LLM` 可覆盖）。按 ~1/min 估 200 次 ≈ 3.3h，
> 可塞进 4h 窗口；再配合客户端 429 退避（见上），一轮能跑完而非每天 timeout。

> ⚠️ 2026-10-29 二次修复（抬超时治不了本）：`TimeoutStartSec` 只是**外部**超时，
> 它杀掉进程时收尾逻辑（落库尾巴 / 快照 / WATCH 推送）根本没跑；且 4h 窗口装不下
> 225 组 × 60s ≈ 3.75h + 退避。故改为**进程内墙钟预算** `EC_STRATEGY_TIME_BUDGET`
> （默认 12600s = 3.5h）+ `SIGTERM` 优雅停止（详见上节「墙钟预算与优雅停止」）。
> `TimeoutStartSec=14400` 保留作为兜底，正常路径不再触及；配额外还要看**覆盖度**：
> 旧代码优先遍历下配额 300 也只覆盖前排票，现按 Latin 方阵轮转，前 `len(codes)` 次调用
> 即覆盖每只票。判「一轮是否健康」看日志 summary 的「入库 / 跳过」与 DB 的
> `count(distinct code)`，不是只看 exit code。

**按批落库 / 断点续跑**（2026-10-28 事故后加）：上游 apihub 当天延迟劣化 5~15 倍
（调用间隔中位 4.0s → 23.5s，p90 60s），一轮 2h 只发出 233 次调用就被
`TimeoutStartSec` TERM。旧实现只在主循环**结束后**一次性 `_save_batch` ⇒
**233 次调用全部作废，当日 `strategy_signal` 零行、`reports/strategy_<date>.json` 也没生成**。
现在每 `FLUSH_EVERY` 条成功信号（env `EC_STRATEGY_FLUSH_EVERY`，默认 20）就 UPSERT 一次，
主循环与失败补跑两条路径都接，收尾再补尾巴；`items` 仍全量保留供快照与 WATCH 推送。
落库失败只 `log.warning` 不中断整轮，条目留在待落库队列里下次重试（UPSERT 幂等）。
⇒ **中断后重跑是增量的**：`_existing(prompt_hash)` 会跳过已落库的 `(code, strategy)` 组合。
排查入口：日志里 `策略信号落库 N 条（累计 M 条 / 已调用 K 次）` 每批一行。

**墙钟预算与优雅停止**（2026-10-29 事故后加）：按批落库保住了「已跑出的那部分」，
但 10-29 又暴露两个剩下的洞 —— ①预算只由 systemd 的外部超时管，跑到 4h 才被 TERM，
**收尾逻辑（落库尾巴、快照、WATCH 推送）根本来不及跑**；②`for code: for skill:` 代码优先，
配额/墙钟一断，后排票零信号（10-29 那轮跑满 1h 只覆盖 15 只票里的 3 只）。

- `TIME_BUDGET`（env `EC_STRATEGY_TIME_BUDGET`，默认 `12600` = 3.5h）：`run_for_date`
  用 `time.monotonic()` 记起点，每次迭代最前判 `_budget_exhausted(started)`；耗尽即把
  剩余 `(skill, code)` 批量记 `skipped: 达到时间预算上限` 并 `break`，**照常收尾、返回 0**。
  3.5h 是给 `TimeoutStartSec=14400`（4h）留 30min 收尾余量 —— 服务端该超时仍在，
  只是不再有机会真的用满。
- 信号：`orchestration/strategy.py::_install_stop_handler()` 把 `SIGTERM`/`SIGINT` 接到
  `runner.request_stop()`（置 `_STOP_REQUESTED`），主循环与失败补跑轮各自判
  `stop_requested()`，剩下组合记 `收到停止信号` 后 `break`。**不再有「跑到一半被杀」的路径**：
  已成功的信号已按批落库，尾巴 flush + 快照照常执行完再返回 0。
- 遍历改 `_plan_pairs()`（Latin 方阵）：`plan[round * len(codes) + i] = skills[(i + round) % len(skills)]`。
  四条性质（单测 `TestRoundRobinPlan` 锁死）：前 `len(codes)` 次覆盖每只票；每轮每策略各一次；
  每个组合恰好一次；**每轮内票序不变** ⇒ `universe.py` 的「自选永远先于热门池」承诺不变。
  事故回归锁：15 票 × 15 策略、配额 15 ⇒ 15 只票各拿到 1 个策略（旧实现只覆盖第 1 只）。

**候选池口径**（`universe.py`，2026-10-09 改，用户拍板「覆盖手动输入和热门池就可以」）：
`build_universe` = **手动自选 `watchlist`（`ORDER BY code`，优先）+ 当日热门池 `hot_rank`
前 `STRATEGY_HOT_N` 条（默认 20，`ORDER BY rank, code`）**，**不再读 `limit_pool_em`**
（涨停/炸板池与热门池高度重叠；且它混含 `ZT`/`ZB`/`DT`，按它收窄还要维护
`OBSERVED_POOL_TYPES` —— 该常量与旋钮 `EC_STRATEGY_POOL_TYPES` 已随本次改动删除）。

> **2026-12-21 拍板：候选池跑 Top 10。** 部署 env（`deploy/env/emotion-core.env`，gitignored）
> 设 `EC_STRATEGY_MAX_UNIVERSE=10`：候选池 = `watchlist` + `hot_rank` 前 10（`STRATEGY_HOT_N`
> 不变，仅总上限截断到 10）。15 策略 × 10 只 = **150 组合 < 默认配额 200**，全覆盖、不撞
> `STRATEGY_MAX_LLM` 顶（此前 18 只 × 15 = 270 组合，200 配额每轮漏 70 组）。同时 eod 单元
> `EC_LLM_MODEL` 由 agnes 切 **`nvidia-free`**（本机 New API 网关，实测 ~3s/次，2026-12-21 补跑
> 22:36–23:35 共 200 次调用 / 入库 173 / BUY 30、WATCH 96、PASS 47，退出码 0；27 组输出契约
> 解析失败、10 组触配额顶，快照 `var/strategy_reports/strategy_2026-12-21.json`）。注意
> `STRATEGY_MAX_UNIVERSE` 是 CONFIG 字段，改值会让 `config_hash()` 换代（新信号带新指纹，
> 历史行不动）。

票池仍会被 `STRATEGY_MAX_UNIVERSE`（默认 80；2026-12-21 起部署值 **10**）截断，**截断后的顺序就是 LLM 配额的归属顺序**，
所以两条查询都强制 `ORDER BY`：缺了它，同一交易日重跑会得到不同票池，「跑过哪些组合」不可
复现。排序主键取 `code`（自选）与 `rank, code`（热门）而非连板高度，是可复现性优先。
（历史提示：若日后重新引入 `limit_pool_em`，注意 `DT` 行的 `first_seal` 存的是**空串而非
NULL**，排序需写 `NULLIF(first_seal,'')`，否则空串比 `'092500'` 小、跌停股会被排到最前。）

**调度**：`Emotion-CPT/src/emotion_cpt/deploy/systemd/emotion-core-strategy.{service,timer}`（由 `Emotion-CPT/scripts/install_units.sh` 安装），工作日 **18:15** `Asia/Shanghai`
（2026-10-25 从 17:50 挪开：与 crontab 的因子重算同分钟起跑；2026-10-29 同步修正 timer 的 Description）
（`Persistent=true`，在 `emotion-core-daily.timer` 之后）。手工补跑：

```bash
sudo -n systemctl start emotion-core-strategy.service   # systemd 重启/启动一律 sudo -n，见 docs/06 §3.4
# 或
PYTHONPATH=src .venv/bin/python -m emotion_core.orchestration.strategy --date 2026-09-29
# 或局部补跑（绕过候选池，只跑指定 code；快照自动 merge，见上）：
PYTHONPATH=src .venv/bin/python -m emotion_core.orchestration.strategy --date 2026-10-08 --codes 600825
```

**输出**：只写 `strategy_signal` 表，主链不读它 —— 策略观察是旁路观察，不参与信号生成。

---

## 7. 与主链的关系

```
主链（默认）
  ↓
LLM 层（可选）
  ↓ 如果启用
Agnes
```

**主链不依赖 LLM**。LLM 层是**增强**：
- 默认关闭时，主链用模板/规则生成文本
- 启用 LLM 后，主链用 LLM 生成更自然的文本

**示例**（市场情绪解读）：
- 默认：`"今天市场在上升期，历史上这种状态下信号次日平均高开 3.1%"`
- LLM 启用：`"今天市场情绪偏暖，涨停 50 只但炸板 5 只，说明封板力度一般。历史上类似状态下，信号次日平均高开 3.1%，但样本只有 150 个，仅供参考。"`

---

## 8. 待确认

| # | 问题 | 我的建议 |
|---|---|---|
| **L1** | LLM 抽象层用 `LLMClient` Protocol + `NullClient` 默认？ | **确认** |
| **L2** | Agnes 复用 lkl 的 `agnes-3.0-flash` + `AGNES_API_KEY`？ | **确认** |
| **L3** | 5 个使用场景（情绪/推荐/报告/个股/策略）？ | **确认** |
| **L4** | 默认关闭，`LKL_LLM_ENABLED=1` 启用？ | **确认**（2026-10-07 更正：原文写的 `LLM_PROFILE=agnes` 不是环境变量） |
| **L5** | LLM 层是**增强**（主链不依赖）？ | **确认** |
