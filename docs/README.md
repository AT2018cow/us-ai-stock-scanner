# Documentation Index (`docs/`)

This directory separates **active product/architecture contracts and current phase plans** from **completed historical handoffs and experiment protocols**.

For the local data and report layout, see the directory guides for [outputs](../outputs/README.md), [decision snapshots](../outputs/decisions/README.md), [reading reports](../outputs/reports/README.md), [archived scans](../outputs/scans/README.md), [cache](../cache/README.md), [input data](../data/README.md), and [tracked evidence](../evidence/README.md).

## 1. Active Product & Architecture Contracts

- [统一股票卡片与名单关系 · Goal 实施与验收方案](agent_specs/unified_stock_cards_and_list_roles_20270101.md) — 已完成独立审查及两项问题修复。榜外优先复核、跨栏往返、同日详报复用与日周榜解释，含四期历史验收样本。
- [v2.6.0 发布说明](releases/v2.6.0.md) — 统一股票卡片、榜外优先复核及旧 HTML 更新方式。
- [v2.5.1 发布说明](releases/v2.5.1.md) — 日报和周报多层折叠、旧 HTML 重新导出步骤。
- [v2.5.0 发布说明](releases/v2.5.0.md) — 60/120 日趋势、个股时间线、历史覆盖与升级步骤。
- [Trend Review 长周期分析 · 两个 Goal 实施与验收方案](agent_specs/trend_review_long_windows_20261231.md) — 60/120 日观察、行业与遗漏分析、个股评分变化与关键事件。
- [v2.4.0 发布说明](releases/v2.4.0.md) — 英文日报、5/20 日区间周报及历史归档升级。
- [Daily Snapshot 与 Trend Review 实施与验收记录](agent_specs/snapshot_and_trend_reports_20261231.md) — 英文点报告、区间报告及分阶段验收。
- [强势股发现与选股覆盖提升 · 三个 Goal 实施计划](agent_specs/momentum_watch_goals_20261229.md) · [Goal 1 研究与验收](momentum_watch_20261229/report.md) · [Goal 2 离线对照](momentum_watch_20261229/goal2/report.md) — 以 v2.2.0 为基线，分阶段规划观察栏、周度遗漏与行业分析、历史对照及有条件的正式策略调整。
- [美股四时段选股能力补齐 Goal 与历史验收方案](agent_specs/us_equities_23h_historical_gap_closure_20261208.md) · [实施与历史验收记录](agent_specs/us_equities_23h_historical_gap_acceptance_20261208.md) — 涵盖开场跳空、分时段门槛、行业与走势、覆盖和池外 Top-15 净贡献。
- [美股 23 小时选股、报告与回测实施方案](agent_specs/us_equities_23h_implementation_and_validation_20261207.md) · [研究版交接](agent_specs/us_equities_23h_handoff_20261207.md) · [运行与恢复手册](us_equities_23h_operations.md) · [实施进度与复现证据](agent_specs/us_equities_23h_progress_20261207.md)。涵盖四个交易时段的全市场新股发现、时点 Top-15、下行研究、报告及按行情源区分的历史验证。
- [v2.3.1 发布说明](releases/v2.3.1.md) — 强势股观察前置，默认展示 15 只。
- [v2.3.0 发布说明](releases/v2.3.0.md) — 强势股观察、周度遗漏审计、离线对照及旧报告升级。
- [v2.2.0 发布说明](releases/v2.2.0.md) — 首页自动推荐、一次保存采集参数、开场跳空回放和升级用法。
- [v2.1.0 发布说明](releases/v2.1.0.md) — 四时段研究功能、升级兼容性、已验证范围和发布前修复。
- [v2.1.0 发版前专项代码审查](code_review_20261208/README.md) — 四项 P2、两项 P3 的复现证据与修复回归。

- [七项改进 Goal](review_workflow_goal_20261202.md) · [使用与验收](review_workflow_acceptance_20261202.md) · [研究依据及逐日对照](review_workflow_proposal_20261202.md)。涵盖默认入口、报告阅读、判断归因、发现视图、个人研究和高级比较。

- [中短线人工交易辅助实施与验收方案](agent_specs/swing_trading_implementation_and_validation_20261124.md) — 六个改进与五项能力的交付映射、代码入口、测试、冻结回放及前瞻验收。

- `product_direction_low_frequency_manual_selection.md` — Product north star: low-frequency, human-decision-support stock selection (`Company Quality × Entry Quality → Action List → Detailed Report`).
- `mvp_design_low_frequency_manual_selection.md` — Canonical MVP v1 architecture, `StockDecision` contract, and validation invariants.
- `general_purpose_discovery_and_quality_v2_design.md` — Market-agnostic three-source discovery (`us_core`, `thematic`, `manual`) and business-model-aware Quality v2 design contract.
- `mvp_v2_completion_and_handoff_20261015.md` — **Canonical MVP v2 (M0–M5) completion & internal work-tracking handoff**: PR ledger, data/accounting fixes, `H1-Quality` / `H2-Entry` / `H3-Action` formulas, Report v2 architecture, and M4 dual-track validation results.
- `next_phase_v1_failure_attribution_and_v2_research_plan_20261014.md` — M0–M5 research & validation roadmap (completed 2026-10-15).
- `agent_specs/` — **Parallel-track engineering specs & execution-agent contracts**:
  - `00_parallel_tracks_and_view_ir_contract.md` — Intermediate Presentation IR (`view_model.py`) contract and zero-conflict file boundaries.
  - `track_a_report_readability_v2_spec.md` — Spec for Track A (Report Readability v2 & `view_model.py`).
  - `track_b_m1_data_scope_and_silent_gates_spec.md` — Spec for Track B (M1 Share-Scope Separation & Entry Silent-Gate Completeness).
  - `track_b_m2_failure_attribution_and_metric_audit_spec.md` — Spec for Phase M2 (Systematic v1 Selection Failure Attribution & Metric Validity Audit).
  - `track_b_m3_selection_v2_candidates_spec.md` — Spec for Phase M3 (Pre-Registered Quality/Entry/Action v2 Candidates & Non-Return Preflight).
  - `track_b_m4_paired_validation_and_promotion_gate_spec.md` — Spec for Phase M4 (Dual-Track Paired Validation & Promotion Gate).
  - `daily_cron_scan_and_ttl_spec.md` — Spec for Single-Responsibility Cron Orchestrator (`scripts/run_daily_cron.py` vs `scripts/refresh_sec_cache.py`) & Two-Tier Freshness TTL.
  - `report_review_optimizations_spec.md` — Spec for Pre-Earnings Window Warning + Priority Penalty, 60d/SMA200 Extension Score Deduction, Reverse-Split Share Discontinuity Guard & Pool/Concentration Disclosure.
  - `nonoperating_gain_defense_spec.md` — Spec for Three-Layer Non-Operating Investment Gain & Tax Distortion Defense (`GOOG`, `ZM`, `NTNX`, `AMZN`, `WDC`, `SHOP`, `SNPS`).
  - `watchlist_refresh_safe_merge_spec.md` — Spec for Safe Additive Watchlist Refresh Merge & Manual/Smallcap Protection (preserve `SRC:*`, `ai_smallcap`, `enabled=0`; auto-archive snapshots).
  - `net_interest_income_exemption_spec.md` — Spec for Net Interest Income Deduction in the Non-Operating Margin Gap (`PLTR` exemption).
  - `watchlist_cik_hygiene_spec.md` — Spec for Automatic CIK-Based Ticker Rename Migration & Delisting Hygiene (`reconcile_watchlist_corporate_actions`).
  - `nonoperating_gain_followup_spec.md` — Spec for the Non-Operating Gain Defense Follow-up tickets (`P1-1`, `P1-3`, `P2-1..P2-4`).
  - `test_cache_isolation_spec.md` — Spec for Test Cache Isolation (unit tests must never write the real `cache/`; tests-only PR).
  - `regime_extension_replay_spec.md` — Spec for Forward-Drawdown Attribution (Route A) & 2022 Tech Bear Replay (Route B) — `scripts/run_extended_replay_evaluation.py`.
  - `growth_compounder_offense_validation_spec.md` — Spec for pre-registered Bull-Market Offense & Slow-Growth De-Crowding Validation (`C1`/`C2`/`C3` vs Gates G1–G4).
  - `report_growth_compounder_offense_track_spec.md` — Spec for Report Layout v2 `Growth Compounder Leaders (Bull Offense Track)` section (dedup vs Secondary Radar + drawdown caveat).
  - `regime_indicator_validation_spec.md` — Spec for E4a Trailing Regime-Indicator Separation Audit (`R0`/`R1`/`R2`; `S0`/`T1`/`T2`/`T3` gates; executed 2026-10-18, verdict `NO-GO`).
  - [做空研究 v1 实施与验证规范](agent_specs/short_research_v1_implementation_and_validation_spec.md) — 沿用扫描入口，定义第四张并行清单及其与 Action List 的关系、同日快照、冻结回测和独立验收。
  - [做空研究 v1 独立验收](short_research_v1/independent_acceptance_20261122.md) — 冻结结果复算、扫描与快照复验、阻断项及修复验收条件。
- 配置地图与命名约定：`../configs/README.md` — `production` / `risk_off` / `risk_on` 档案、快照身份与路径、变更纪律。

## 2. Active Policy & Operational Specs

- [中短线选股与复核手册](swing_trading_user_guide.md) — 报告首页、个人笔记与提醒、发布排查、次日开盘复核和前向台账。

- [2026-12-04 本地数据盘点与项目迁移指南](project_migration_and_data_inventory_20261204.md) — 全仓库空间盘点、Git 跟踪边界、必须手动迁移的本地状态（`.env`、`data/watchlist_history/`、`outputs/decisions/`、浏览器笔记）、缓存取舍与新环境重建清单。

- [2026-11-06 本轮修改与使用影响](changes_and_usage_20261106.md) — 统一说明日常命令、收盘门禁、SIP/IEX、旧快照/缓存、报告变化及研究工具兼容性。
- `company_quality_v1_policy.md` — Pre-registered Company Quality v1 components, thresholds, and coverage rules.
- `entry_quality_v1_policy.md` — Pre-registered Entry Quality v1 states and readiness rules.
- `mvp_candidate_universe_provenance.md` — Candidate universe provenance and `universe_exclusions.jsonl` contract.
- `general_discovery_implementation.md` — Multi-source discovery implementation specification.
- `mvp_full_scan_acceptance.md` — Full-scan execution and validator acceptance contract.
- `sec_edgartools_live_fallback.md` — Exact-filing EdgarTools fallback specification for live SEC gaps.
- `research_evidence_workflow.md` — Append-only `evidence-observations` branch workflow and SHA256 pinning rules.
- `intraday_watch.md` — 盘中观测（只读）：监控范围、数据与告警、临时 Entry 影子、安全边界与操作手册（工具条目见 README §13.23）。
- `identity_version_consistency/design_v0.md` — P0 financial-data identity, L0/L1/L2 provenance hashes, and `UNCOMPARABLE` audit state specification.
- `business_model_quality_v0/` — 11-company cross-business-model accounting semantics research and entry diagnostics.

## 3. Current Baseline Reviews & Decisions

- [2026-12-07 增量代码审查](code_review_20261207/README.md) — 11 月 24 日后正式发布、离线报告与历史复现的四项可复现问题及验收条件。
- [2026-12-06 价值与回踩研究输入身份审查](value_pullback_input_identity_audit_20261206.md) — 冻结数据与快照缓存的复现边界、只读身份校验和证据恢复方案。
- [2026-11-25 中短线有界历史比较](swing_historical_bounded_20261125/README.md) — 11 个正式 SIP 日档的等待、结构退出和排序增量实验，含结算覆盖与独立复算。
- [2026-11-25 中短线七阶段整体验收](swing_acceptance_20261125/README.md) — 阶段签收、全量回归、旧归档复算、独立反例及前向验收条件。
- [2026-11-24 人工交易辅助审查](trading_decision_support_review_20261124.md) — 当前代码、生产快照和历史证据复核，以及发布时效、盘中数据、人工复核条件和前瞻验证的改进顺序。
- [2026-11-06 价值与回踩有界实验](value_pullback_optimization_20261106/README.md) — v4三个单因素的基线复现、长期/压力期比较、归因与快照对照；[已批准方案](agent_specs/value_and_pullback_optimization_spec.md)。
- [2026-11-06 五项审查问题修复](review_followup_20261106/report.md) — 修复120日合法标签误拒绝、提前收盘门禁、SIP缓存、配置续跑身份与外部CSV CLI；恢复受影响样本并重算验证。
- [2026-11-06 SIP收盘名单、IEX盘中来源与日期对齐](sip_eod_migration_20261106/report.md) — 正式生产切换、长期/压力期标签与全部受影响评估重算、全池726份决策及Top-15验收、断点恢复与哈希证据；迁移前冻结报告保留。
- [2026-10-18 代码审查与修复交接](code_review_and_repair_handoff_20261018.md) — 8 项缺陷、2 项结构建议、离线复现、DeepSeek 实施边界及 Codex 逐项验收契约（历史基线）。
- [2026-10-18 代码审查修复结果](code_review_repair_results_20261018.md) — R01–R08/A01/A02 实施记录；R03–R05 已完成 Codex 复验，完整测试 1188 项通过。
- `m0_baseline_review_20261014/` — **Phase M0 deliverable set**: `baseline_inventory.md`, `human_review_worksheet.csv` (18 stratified cases), `attention_failure_cases.md` (3 failure families + M1 correctness contract), and `review_gate.json`.
- `m2_v1_failure_attribution_20261015/` — **Phase M2 deliverable set**: 8-axis quantitative failure attribution across `snap62`, `snap510`, and 25,025 historical rows (`attention_failure_attribution.md`, `component_and_routing_diagnostics.csv`, `metric_and_routing_diagnostics.csv`, `v1_failure_casebook.csv`, `case_registry_frozen.json`, `report_evidence_parity_checks.json`, `hypothesis_backlog.md`, `SHA256SUMS`).
- `m3_candidate_preflight_20261015/` — **Phase M3 deliverable set**: Pre-registered `H1-Quality`, `H2-Entry`, `H3-Action`, and `v2_combined` non-return preflight and 38-case verification (`m3_preregistration_protocol.json`, `m3_preflight_comparison.csv`, `m3_casebook_verification.csv`, `m3_top15_diff_snap62_and_snap510.csv`, `m3_preflight_report.md`, `SHA256SUMS`).
- `m4_paired_validation_20261015/` — **Phase M4 deliverable set**: Dual-track validation (Human Utility + Paired Economics across `DEV_2023_2024`, unsealed `POST2024_HELD_OUT`, and `ALL_39_DATES`) and Gate G4/G5 decision artifact (`m4_human_utility_summary.csv`, `m4_paired_economic_summary.csv`, `m4_year_and_regime_splits.csv`, `m4_promotion_gate.json`, `m4_validation_report.md`, `SHA256SUMS`).
- `review_nonoperating_investment_gain_blind_spot_20261016.md` — Empirical audit of non-operating investment gains & tax distortions (`GOOG`, `AMZN`, `SHOP`, `WDC`, `SNPS`, plus `ZM`/`NTNX`) and the three-layer defense architecture.
- `review_nonoperating_gain_defense_followup_20261016.md` — Post-PR #90 (`517e757`) residual-issue list for the three-layer defense (companion to the audit above and `agent_specs/nonoperating_gain_defense_spec.md`): `SHOP`-class quarterly-spike hole, priority items P1-1–P1-3 (next round) and backlog P2-1–P2-4; nothing blocking.
- `drawdown_and_bear_replay_20261017/` — **Forward-Drawdown Attribution (Route A, 39 frozen dates) & 2022 Tech Bear Market Replay (Route B, 12 monthly dates)**: cohort economics, paired `v2` vs `v1` deltas, rank-tier returns, `SMA200` extension / entry-state / quality-grade crosscuts, and `<= -20%` severe-loss rates (`cohort_economics_by_regime.csv`, `paired_deltas_by_regime.csv`, `rank_tiers_by_regime.csv`, `entry_and_extension_crosscut.csv`, `report.md`, `SHA256SUMS`).
- `growth_compounder_offense_validation_20261017/` — **Bull-Market Offense & Slow-Growth De-Crowding Validation (`C1` / `C2` / `C3` across 51 dates, Gates G1–G4)**: paired economics vs `v2_baseline`, bull vs drawdown/2022-bear defense, top-5 contributor exclusion (`EX_TOP5_CONTRIBUTORS`), and `2026-10-15` live snapshot Top-15 comparison (`candidate_cohort_economics.csv`, `paired_deltas_vs_v2.csv`, `robustness_ex_top5_and_episodes.csv`, `snap_20261015_top15_comparison.csv`, `report.md`, `SHA256SUMS`).
- `regime_indicator_validation_20261017/` — **Trailing Regime-Indicator Separation Audit (E4a, pre-registered, verdict `NO-GO`)**: trailing-only `R0`/`R1`/`R2` regime labels plus pre-registered `S0`/`T1`/`T2`/`T3` separation tests on the merged 51-date frozen sample (39 base + 12 bear-2022; primary scope `ETF_SLICE`); no policy change proposed and no E4b ticket opened (`report.md`, `separation_summary.csv`, `per_date_regimes.csv`, `tier_by_regime.csv`, `SHA256SUMS`).
- `mvp_v1_strategy_audit_20261011.md` — Descriptive audit of the 2026-10-09 510-symbol v1 snapshot (`313c5ff`).
- `work_handoff_after_pr62_20261013.md` — Baseline summary after Generalized-v0 and PR #62 business-model audit.
- `mvp_v11_pr_a_final_decision_20261014.md` — Formal `NO-GO / KEEP V1` decision for the PR #70 v1.1 historical parameter study.

## 4. Historical Archive (`docs/archive/`)

- `docs/archive/handoffs/` — Earlier milestone handoffs (`work_handoff_after_pr8` through `pr47`, `next_conversation_prompt_20261013.md`).
- `docs/archive/experiments/` — Completed experiment protocols, runbooks (`mvp_v11_*_runbook.md`, `post_pr23/26/27/28`), and earlier refactoring reviews.
