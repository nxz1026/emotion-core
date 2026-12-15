"""建表 DDL（幂等）。emotion-core 数据层 schema。

**39 张表**（2026-12-15 按 `len(DDL)` 实测，含 Phase 4 新增的 `market_day_embedding` / `trigger_assessment`），按新项目需求设计（基于 lkl schema，去掉迁移逻辑）。
新库直接建最新 schema，不需要 _MIGRATIONS。

表清单（以 `DDL` 字典的键为准）：
- 行情：`stock_basic` `daily_bar`
- 判据：`derived_bar` `limit_pool_em`
- 市场：`market_stat` `promotion_day` `ladder_day` `trade_calendar`
- 信号：`signal` `signal_outcome` `strategy_signal`
- 盘中：`trigger_log`（ADR 0003，盘中触发台账 + 收盘结算）
- 交易：`position` `trade_event` `holding_decision`（R3 持仓决策快照，见 docs/17）
- 报告：`review_report` `eval_result`
- 题材：`theme_tag` `theme_group` `theme_spot`
- 运维：`alert` `llm_call_log` `ingest_progress` `hot_rank` `pipeline_state`
  `data_revision` `watchlist` `ops_raw_manifest`（Wind 原始响应 JSON）
  `ops_quota_ledger`（Wind 调用记账）
- 参考数据：`ref_limit_rule`（涨跌幅制度）`ref_security_status`（ST/*ST 历史）
  `ref_dividend`（除权除息日）`ref_rs`（相对强弱）`ref_limit_state`（Wind 逐日涨跌停名单）
  `ref_security_status_event`/`ref_security_status_window`（ST 批量枚举的原始事件与窗口进度）

注：生产 `emotion_core` 库的 `public` schema 实测 **41 张** = 31 张本仓 DDL +
CPT（Chan_Pattern_Trader）共用的 10 张 `cpt_*`。**这不是矛盾**：「本仓定义几张」
与「库里现有几张」是两个事实。2026-10-13 已补建先前漏建的 6 张（`ref_*` 4 + `ops_*` 2）
—— `create_all` 在本仓 `src` 里**无调用方**，新增表后必须**手动跑一次**，
否则 DDL 与库内静默漂移。
"""

from __future__ import annotations

DDL: dict[str, str] = {
    "stock_basic": """
        CREATE TABLE IF NOT EXISTS stock_basic (
            code         text PRIMARY KEY,
            name         text NOT NULL,
            list_date    date,
            market       text,
            is_st        boolean NOT NULL DEFAULT false,
            industry     text,
            market_cap   double precision,
            in_market    boolean NOT NULL DEFAULT true,
            float_shares double precision,
            first_bar_date date,
            updated_at   timestamptz NOT NULL DEFAULT now()
        )""",
    "daily_bar": """
        CREATE TABLE IF NOT EXISTS daily_bar (
            code          text NOT NULL,
            date          date NOT NULL,
            open          numeric(12,3),
            high          numeric(12,3),
            low           numeric(12,3),
            close         numeric(12,3),
            pre_close     numeric(12,3),
            volume        double precision,
            amount        double precision,
            turnover_rate numeric(8,4),
            PRIMARY KEY (code, date)
        )""",
    "derived_bar": """
        CREATE TABLE IF NOT EXISTS derived_bar (
            code          text NOT NULL,
            date          date NOT NULL,
            is_limit_up   boolean NOT NULL DEFAULT false,
            touched_limit boolean NOT NULL DEFAULT false,
            is_bomb       boolean NOT NULL DEFAULT false,
            is_one_word   boolean NOT NULL DEFAULT false,
            is_exchange   boolean NOT NULL DEFAULT false,
            is_limit_down boolean NOT NULL DEFAULT false,
            cont_days     integer NOT NULL DEFAULT 0,
            amplitude     numeric(8,4),
            PRIMARY KEY (code, date)
        )""",
    "limit_pool_em": """
        CREATE TABLE IF NOT EXISTS limit_pool_em (
            date          date NOT NULL,
            code          text NOT NULL,
            pool_type     text NOT NULL DEFAULT 'ZT',
            name          text,
            cont_days_em  integer,
            bomb_times    integer,
            first_seal    text,
            last_seal     text,
            turnover_rate numeric(8,4),
            PRIMARY KEY (date, code, pool_type)
        )""",
    "market_stat": """
        CREATE TABLE IF NOT EXISTS market_stat (
            date             date PRIMARY KEY,
            limit_up_count   integer,
            bomb_rate        numeric(6,4),
            zt_performance   numeric(8,4),
            max_limit_days   integer,
            limit_down_count integer,
            phase            text,
            buy_window       text,
            force_liquidate  boolean NOT NULL DEFAULT false,
            reason           text,
            top_amplitude    numeric(8,4),
            top_broke        boolean,
            bomb_threshold   numeric(6,4),
            has_candidate    boolean NOT NULL DEFAULT false,
            neg_feedback     integer NOT NULL DEFAULT 0,
            diverge          boolean NOT NULL DEFAULT false,
            zt_performance_mean       numeric(8,4),
            zt_performance_median numeric(8,4),
            tradable_max_days     integer,
            oneword_ratio         numeric(6,4),
            accelerate            boolean NOT NULL DEFAULT false,
            accel_reason          text,
            phase_inherited       boolean,
            dragon_env            text,
            dragon_env_reasons    jsonb,
            dragon_env_risks      jsonb
        )""",
    "promotion_day": """
        CREATE TABLE IF NOT EXISTS promotion_day (
            date             date NOT NULL,
            layer            text NOT NULL,
            promote_from     integer,
            promote_nominal  integer,
            promote_exchange integer,
            rate_nominal     numeric(6,4),
            rate_exchange    numeric(6,4),
            divergence       numeric(6,4),
            fail_perf        numeric(8,4),
            PRIMARY KEY (date, layer)
        )""",
    "ladder_day": """
        CREATE TABLE IF NOT EXISTS ladder_day (
            date               date NOT NULL,
            code               text NOT NULL,
            cont_days          integer NOT NULL,
            is_exchange        boolean NOT NULL DEFAULT false,
            is_top             boolean NOT NULL DEFAULT false,
            is_sole_top        boolean NOT NULL DEFAULT false,
            y_top_group_count  integer,
            y_top_survivor_count integer,
            is_suspended       boolean NOT NULL DEFAULT false,
            PRIMARY KEY (date, code)
        )""",
    "signal": """
        CREATE TABLE IF NOT EXISTS signal (
            id             bigserial PRIMARY KEY,
            confirm_date   date NOT NULL,
            code           text NOT NULL,
            action         text NOT NULL,
            reason         text,
            buy_window     text,
            checklist      jsonb,
            status         text NOT NULL DEFAULT 'SUGGESTED',
            feedback_price numeric(12,3),
            feedback_date  date,
            strategy_version text,
            source         text,
            config_hash    text,
            created_at     timestamptz NOT NULL DEFAULT now(),
            UNIQUE (confirm_date, code, action)
        )""",
    "signal_outcome": """
        CREATE TABLE IF NOT EXISTS signal_outcome (
            confirm_date   date NOT NULL,
            code           text NOT NULL,
            action         text NOT NULL,
            entry_proxy    numeric(12,3),
            t1_gap         numeric(8,2),
            t1_promote     boolean,
            t1_close_ret   numeric(8,2),
            max_up5        numeric(8,2),
            max_dd5        numeric(8,2),
            t5_close_ret   numeric(8,2),
            rule_ret_a     numeric(8,2),
            rule_ret_d     numeric(8,2),
            complete       boolean NOT NULL DEFAULT false,
            updated_at     timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (confirm_date, code, action)
        )""",
    "hot_rank": """
        CREATE TABLE IF NOT EXISTS hot_rank (
            date  date NOT NULL,
            code  text NOT NULL,
            rank  integer,
            PRIMARY KEY (date, code)
        )""",
    "position": """
        CREATE TABLE IF NOT EXISTS position (
            id          bigserial PRIMARY KEY,
            code        text NOT NULL,
            entry_date  date NOT NULL,
            entry_price numeric(12,3) NOT NULL,
            shares      integer NOT NULL,
            status      text NOT NULL DEFAULT 'OPEN',
            note        text,
            closed_date date,
            close_price numeric(12,3)
        )""",
    "review_report": """
        CREATE TABLE IF NOT EXISTS review_report (
            date       date PRIMARY KEY,
            markdown   text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )""",
    "eval_result": """
        CREATE TABLE IF NOT EXISTS eval_result (
            id         bigserial PRIMARY KEY,
            name       text NOT NULL,
            start_date date,
            end_date   date,
            params     jsonb,
            result     jsonb,
            config_hash text,
            created_at timestamptz NOT NULL DEFAULT now()
        )""",
    "llm_call_log": """
        CREATE TABLE IF NOT EXISTS llm_call_log (
            id                bigserial PRIMARY KEY,
            ts                timestamptz NOT NULL DEFAULT now(),
            profile           text,
            model             text,
            purpose           text,
            prompt_tokens     integer,
            completion_tokens integer,
            latency_ms        integer,
            cost_est          numeric(12,6),
            status            text
        )""",
    "ingest_progress": """
        CREATE TABLE IF NOT EXISTS ingest_progress (
            task    text NOT NULL,
            code    text NOT NULL,
            done_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (task, code)
        )""",
    "theme_tag": """
        CREATE TABLE IF NOT EXISTS theme_tag (
            date             date NOT NULL,
            code             text NOT NULL,
            primary_theme    text,
            secondary_themes text[],
            catalyst         text,
            catalyst_source  text,
            evidence_date    date,
            role             text,
            confidence       numeric(4,3),
            source           text NOT NULL DEFAULT 'wind',
            reviewed         boolean NOT NULL DEFAULT false,
            PRIMARY KEY (date, code)
        )""",
    "theme_group": """
        CREATE TABLE IF NOT EXISTS theme_group (
            date              date NOT NULL,
            theme             text NOT NULL,
            highest_board     integer,
            top_code          text,
            mid_count         integer,
            low_count         integer,
            first_board_count integer NOT NULL DEFAULT 0,
            completeness      numeric(5,1),
            status             text,
            member_count      integer,
            PRIMARY KEY (date, theme)
        )""",
    "theme_spot": """
        CREATE TABLE IF NOT EXISTS theme_spot (
            date         date NOT NULL,
            node         text NOT NULL,
            theme        text,
            member_count integer,
            pct_chg      numeric(8,2),
            amount       numeric(20,2),
            leading_code text,
            leading_name text,
            source       text NOT NULL DEFAULT 'sina_concept',
            PRIMARY KEY (date, node)
        )""",
    # ADR 0003 §D2：盘中触发台账（常驻采集器写；--settle 收盘回填结算列）。
    # 与 CPT 的 `intraday_seal_snapshot` 分工：那张归 CPT（只存封板结论），
    # 这张归本仓（存本仓判据算出的触发 + 事后结算）。两张表都由建表方手工初始化。
    "trigger_log": """
        CREATE TABLE IF NOT EXISTS trigger_log (
            date           date     NOT NULL,
            code           text     NOT NULL,
            name           text,
            first_seal_ts  time,
            trigger_price  numeric(12,2),
            seal_bid1_vol  bigint,
            broke          boolean,
            broke_ts       time,
            closed_sealed  boolean,
            prev_days      integer,
            entry_px       numeric(12,2),
            exit_px        numeric(12,2),
            rolled         boolean,
            ret_pct        numeric(8,3),
            settled_at     timestamp,
            seal_to_vol_ratio numeric(8,4),
            reopen_after_trigger boolean,
            PRIMARY KEY (date, code)
        )""",
    # Phase 4.1：每日情绪快照向量（本机向量模型，严格 PIT 检索）
    "market_day_embedding": """
        CREATE TABLE IF NOT EXISTS market_day_embedding (
            trade_date   date PRIMARY KEY,
            model        text NOT NULL,
            text_digest  text NOT NULL,
            embedding    jsonb NOT NULL,
            created_at   timestamptz NOT NULL DEFAULT now()
        )""",
    # Phase 4.4：盘中首板炸板风控影子评估（本机决策模型，只记录不拦截）
    "trigger_assessment": """
        CREATE TABLE IF NOT EXISTS trigger_assessment (
            date         date NOT NULL,
            code         text NOT NULL,
            model        text NOT NULL,
            stance       text NOT NULL,
            confidence   numeric(4,3),
            rationale    text,
            risks        jsonb NOT NULL DEFAULT '[]'::jsonb,
            assessed_at  timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (date, code, model)
        )""",
    "strategy_signal": """
        CREATE TABLE IF NOT EXISTS strategy_signal (
            trade_date   date NOT NULL,
            code         text NOT NULL,
            strategy     text NOT NULL,
            prompt_hash  text NOT NULL,
            name         text,
            action       text NOT NULL CHECK (action IN ('BUY', 'WATCH', 'PASS')),
            score        integer NOT NULL CHECK (score BETWEEN 0 AND 100),
            confidence   numeric(4,3) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
            reason       text NOT NULL,
            evidence     jsonb NOT NULL DEFAULT '{}'::jsonb,
            model        text,
            created_at   timestamptz NOT NULL DEFAULT now(),
            UNIQUE (trade_date, code, strategy, prompt_hash)
        )""",
    "pipeline_state": """
        CREATE TABLE IF NOT EXISTS pipeline_state (
            step text PRIMARY KEY,
            status text NOT NULL,
            for_date date,
            detail text,
            started_at timestamptz,
            finished_at timestamptz,
            exit_code integer,
            config_hash text
        )""",
    "trade_event": """
        CREATE TABLE IF NOT EXISTS trade_event (
            id bigserial PRIMARY KEY,
            user_name text,
            for_date date NOT NULL,
            action text NOT NULL,
            code text,
            status text NOT NULL,
            detail text,
            created_at timestamptz NOT NULL DEFAULT now()
        )""",
    "alert": """
        CREATE TABLE IF NOT EXISTS alert (
            id bigserial PRIMARY KEY,
            level text NOT NULL,
            source text NOT NULL,
            detail text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            acked_at timestamptz
        )""",
    "watchlist": """
        CREATE TABLE IF NOT EXISTS watchlist (
            code text PRIMARY KEY,
            name text,
            added_at date NOT NULL DEFAULT CURRENT_DATE,
            note text
        )""",
    "data_revision": """
        CREATE TABLE IF NOT EXISTS data_revision (
            id bigserial PRIMARY KEY,
            table_name text NOT NULL,
            trade_date date NOT NULL,
            detail text,
            created_at timestamptz NOT NULL DEFAULT now()
        )""",
    "trade_calendar": """
        CREATE TABLE IF NOT EXISTS trade_calendar (
            date date PRIMARY KEY,
            is_open boolean NOT NULL,
            source text NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        )""",
    "ref_limit_rule": """
        CREATE TABLE IF NOT EXISTS ref_limit_rule (
            id           bigserial PRIMARY KEY,
            market       text NOT NULL,
            board        text NOT NULL,
            rule_type    text NOT NULL DEFAULT 'limit_pct',
            limit_pct    numeric(5,2) NOT NULL,
            effective_from date NOT NULL,
            effective_to   date,
            note         text,
            source       text NOT NULL DEFAULT 'wind',
            UNIQUE (market, board, effective_from)
        )""",
    "ref_security_status": """
        CREATE TABLE IF NOT EXISTS ref_security_status(
            id           bigserial PRIMARY KEY,
            code         text NOT NULL,
            status       text NOT NULL,
            effective_from date NOT NULL,
            effective_to   date,
            reason       text,
            source       text NOT NULL DEFAULT 'wind',
            UNIQUE (code, status, effective_from)
        )""",
    "ops_raw_manifest": """
        CREATE TABLE IF NOT EXISTS ops_raw_manifest(
            id           bigserial PRIMARY KEY,
            ts           timestamptz NOT NULL DEFAULT now(),
            server_type  text NOT NULL,
            tool_name    text NOT NULL,
            params       jsonb NOT NULL,
            raw_response jsonb NOT NULL,
            elapsed_ms   integer,
            ok           boolean NOT NULL DEFAULT true,
            code         text
        )""",
    "ops_quota_ledger": """
        CREATE TABLE IF NOT EXISTS ops_quota_ledger(
            id           bigserial PRIMARY KEY,
            ts           timestamptz NOT NULL DEFAULT now(),
            server_type  text NOT NULL,
            tool_name    text NOT NULL,
            params_hash  text,
            ok           boolean NOT NULL,
            code         text,
            elapsed_ms   integer,
            cost_units   integer NOT NULL DEFAULT 1
        )""",
    "ref_dividend": """
        CREATE TABLE IF NOT EXISTS ref_dividend(
            id           bigserial PRIMARY KEY,
            code         text NOT NULL,
            record_date  date NOT NULL,
            ex_date      date,
            dividend     numeric(10,4),
            bonus_shares numeric(10,4),
            rights_issue numeric(10,4),
            source       text NOT NULL DEFAULT 'wind',
            UNIQUE (code, record_date)
        )""",
    "ref_rs": """
        CREATE TABLE IF NOT EXISTS ref_rs(
            id           bigserial PRIMARY KEY,
            code         text NOT NULL,
            as_of_date   date NOT NULL,
            rs_20d       double precision,
            rs_60d       double precision,
            rs_rank      integer,
            benchmark    text NOT NULL DEFAULT '000300',
            UNIQUE (code, as_of_date, benchmark)
        )""",
    "ref_security_status_event": """
        CREATE TABLE IF NOT EXISTS ref_security_status_event(
            code        text NOT NULL,
            date        date NOT NULL,
            kind        text NOT NULL,
            status      text,
            reason      text,
            source      text NOT NULL DEFAULT 'wind',
            fetched_at  timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (code, date, kind)
        )""",
    "ref_security_status_window": """
        CREATE TABLE IF NOT EXISTS ref_security_status_window(
            kind        text NOT NULL,
            start_date  date NOT NULL,
            end_date    date NOT NULL,
            status      text NOT NULL,
            n_events    integer NOT NULL DEFAULT 0,
            calls       integer NOT NULL DEFAULT 0,
            note        text,
            fetched_at  timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (kind, start_date, end_date)
        )""",
    "ref_limit_state": """
        CREATE TABLE IF NOT EXISTS ref_limit_state(
            date       date NOT NULL,
            code       text NOT NULL,
            direction  text NOT NULL CHECK (direction IN ('up', 'down')),
            source     text NOT NULL DEFAULT 'wind',
            fetched_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (date, code, direction)
        )""",
    "ref_limit_state_run": """
        CREATE TABLE IF NOT EXISTS ref_limit_state_run(
            date        date NOT NULL,
            direction   text NOT NULL CHECK (direction IN ('up', 'down')),
            status      text NOT NULL,
            n_wind      integer,
            n_self      integer,
            n_only_wind integer,
            n_only_self integer,
            calls       integer,
            retries     integer NOT NULL DEFAULT 0,
            note        text,
            fetched_at  timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (date, direction)
        )""",
    "holding_decision": """
        CREATE TABLE IF NOT EXISTS holding_decision (
            id               bigserial PRIMARY KEY,
            trade_date       date        NOT NULL,
            code             text        NOT NULL,
            -- 输入快照（成本/数量可空 = 只做「未持仓」评估）
            cost_price       numeric(12,3),
            shares           integer,
            -- 市况
            market_price     numeric(12,3),
            pnl_pct          double precision,
            -- 结论
            action           text        NOT NULL
                             CHECK (action IN ('ADD','HOLD','TRIM','EXIT')),
            action_label     text        NOT NULL,
            sizing_method    text        NOT NULL,
            suggested_shares integer,
            position_pct     double precision,
            suggested_amount numeric(18,2),
            -- 价位（全部 raw 域，不复权）
            buy_reference    numeric(12,3),
            stop_price       numeric(12,3),
            target_price     numeric(12,3),
            price_basis      text        NOT NULL,
            -- 结构化明细
            ladder           jsonb       NOT NULL DEFAULT '[]'::jsonb,
            reasons          jsonb       NOT NULL DEFAULT '[]'::jsonb,
            facts            jsonb       NOT NULL DEFAULT '{}'::jsonb,
            inputs           jsonb       NOT NULL DEFAULT '{}'::jsonb,
            -- R4 sizing 参数化：用户实际传入的 risk_pct/liq_pct/max_position_pct（越界则回落默认）
            sizing_params    jsonb       NOT NULL DEFAULT '{}'::jsonb,
            cpt_status       text,
            created_at       timestamptz NOT NULL DEFAULT now(),
            UNIQUE (trade_date, code)
        )""",
}

_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_daily_bar_date ON daily_bar (date)",
    "CREATE INDEX IF NOT EXISTS idx_derived_bar_date ON derived_bar (date)",
    "CREATE INDEX IF NOT EXISTS idx_derived_bar_limit ON derived_bar (date, is_limit_up)",
    "CREATE INDEX IF NOT EXISTS idx_ladder_day_date ON ladder_day (date)",
    "CREATE INDEX IF NOT EXISTS idx_signal_date ON signal (confirm_date)",
    "CREATE INDEX IF NOT EXISTS idx_trigger_log_date ON trigger_log (date)",
    "CREATE INDEX IF NOT EXISTS idx_theme_group_date ON theme_group (date)",
    "CREATE INDEX IF NOT EXISTS idx_theme_spot_date ON theme_spot (date)",
    "CREATE INDEX IF NOT EXISTS idx_strategy_signal_date ON strategy_signal (trade_date)",
    "CREATE INDEX IF NOT EXISTS idx_strategy_signal_strategy ON strategy_signal (strategy)",
    "CREATE UNIQUE INDEX IF NOT EXISTS position_open_code_uk"
    " ON position (code) WHERE status = 'OPEN'",
    "CREATE INDEX IF NOT EXISTS idx_ref_limit_rule_market ON ref_limit_rule (market, board)",
    "CREATE INDEX IF NOT EXISTS idx_ref_security_status_code ON ref_security_status (code)",
    "CREATE INDEX IF NOT EXISTS idx_ref_security_status_event_code"
    " ON ref_security_status_event (code, date)",
    "CREATE INDEX IF NOT EXISTS idx_ops_raw_manifest_ts ON ops_raw_manifest (ts)",
    "CREATE INDEX IF NOT EXISTS idx_ops_quota_ledger_ts ON ops_quota_ledger (ts)",
    "CREATE INDEX IF NOT EXISTS idx_ref_dividend_code ON ref_dividend (code)",
    "CREATE INDEX IF NOT EXISTS idx_ref_rs_code_date ON ref_rs (code, as_of_date)",
    "CREATE INDEX IF NOT EXISTS idx_holding_decision_code_date"
    " ON holding_decision (code, trade_date DESC)",
    "CREATE INDEX IF NOT EXISTS idx_ref_limit_state_code ON ref_limit_state (code, date)",
)


def create_all(conn) -> int:
    """在给定连接上建全部表+索引（幂等），返回表数。"""
    with conn.cursor() as cur:
        for stmt in [*DDL.values(), *_INDEXES]:
            cur.execute(stmt)
    return len(DDL)
