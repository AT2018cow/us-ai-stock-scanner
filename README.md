# AI US Stock Research Scanner (Alpaca + SEC)

基于 Alpaca 行情/交易元数据与 SEC EDGAR 基本面数据，构建低频、可解释的美国上市公司人工选股研究工具。

**[v2.6.0 正式 SIP 阅读报告](docs/releases/v2.6.0.md)**。英文 **Daily Snapshot** 依次提供强势观察、正式日榜、榜外优先复核、补充研究与下行研究，点栏目、分组和股票即可逐层展开。**Trend Review** 默认对比最近 5 个交易日，可切换 20、60 或 120 日。长窗口汇总持续强势、行业变化和覆盖遗漏，并可展开 Company Timeline 核对个股评分和关键事件。展开 Official weekly review 查看正式周度名单。旧版 HTML 可通过 `.venv/bin/python scripts/export_reading_reports.py --include-history` 从既有归档更新。选股条件和定时任务不变。[报告手册](docs/swing_trading_user_guide.md) · [离线对照](docs/momentum_watch_20261229/goal2/report.md)

**多栏共用一份详报。** 同一股票可以有多个研究标签。点股票查看全池名次和本栏依据。榜外优先复核已满足正式优先复核条件，但未进入当日日榜。跨栏按钮可往返，禁用脚本时按提示的栏目和原始位次展开。旧 HTML 需重新导出，详见[阅读手册](docs/swing_trading_user_guide.md)。

**日常使用从报告首页开始。** 打开 `outputs/reports/index.html` 查看最近发布的正式收盘日期、上期以来的变化、专题及下行研究状态。选“跟踪与个人复核”延续已有判断，或选“发现新机会”查看同等名额下的新晋公司。输入任意股票代码可查询榜外原因和当期证据。[使用手册](docs/swing_trading_user_guide.md) · [阅读目录说明](outputs/reports/README.md)

**v1.3.0 增加中短线复核工具。** 正式名单可以检查时效和完整性，Markdown 日报、周报和详报补充 `Ready` 年龄及复核条件。可按需开启自选股跟踪、收盘形态、开盘卡和中线视图，并记录人工复核及纸面路径。[使用手册与报告字段](docs/swing_trading_user_guide.md)

> **当前运行状态（2026-10-15 MVP v2 已默认启用）：**
> - **生产配置默认输出 MVP v2**：生产入口为 `configs/config.production.json`（有效参数等同防守档 `config.risk_off.json`，档案身份为 `production`）；它与 `configs/config.risk_on.json`、`configs/config.strict_candidate.json` 均已默认设置 `"decision_policy_version": "v2", "report_layout_version": "v2"`。日常生成报告使用 `python scripts/run_daily_cron.py`。需要单独运行扫描阶段或覆盖策略版本时，见 §3.4 和 §7。详见下文 **「3.4.2 MVP v2 选股策略详解与使用方式」** 及内部交接台账 [docs/mvp_v2_completion_and_handoff_20261015.md](docs/mvp_v2_completion_and_handoff_20261015.md)。
> - **通用三源候选池发现（Opt-In）**：扫描器支持通过 `discovery_source_files` 接入独立的 **US Core Universe / Thematic Universe / Manual Research Universe** CSV（见 [docs/general_purpose_discovery_and_quality_v2_design.md](docs/general_purpose_discovery_and_quality_v2_design.md) 与 [docs/general_discovery_implementation.md](docs/general_discovery_implementation.md)）。

> **当前产品目标（北极星）：**
> **先找到值得拥有的公司，再判断现在是不是一个相对合理的买入时点。**
>
> 本项目不是自动量化交易系统。它不负责自动下单、账户持仓管理、自动调仓或高频交易；
> 它负责把较大的观察池压缩成少量（通常 5–15 只）值得人工深度研究的候选，并把“公司质量（Company Quality）”和“入场位置（Entry Quality）”
> 分开评估与解释。完整方向见
> [docs/product_direction_low_frequency_manual_selection.md](docs/product_direction_low_frequency_manual_selection.md)。

当前目标模型：

- **Company Quality**：基于 SEC 基本面、增长、盈利、自由现金流、利润率、资本效率、
  资产负债表、稀释、估值和业务相关性，回答“这家公司是否值得长期关注”。
- **Entry Quality**：基于趋势、SMA 结构、20d/60d momentum、pullback/breakout、
  成交量、距高点位置、相对 QQQ/行业强弱和市场 regime，回答“现在位置是否合理”。
- **Action State**：把两者组合成少量人工可读状态，例如 Entry Ready、Watch Pullback、
  Watch Breakout、Hold / Monitor、Avoid / Deteriorating。

**最终面向用户的核心产物是紧凑的 Daily / Weekly Action List，辅以 Detailed Report。**
Action List 用于快速决定“今天 / 本周该研究谁”；Detailed Report 用于解释完整财务、
估值、量价、风险、数据新鲜度、provenance 和状态变化原因。两者必须由同一套底层判断生成。

`Low-Value`、`Industry-Trend` 和 `Momentum` 是同一次扫描生成的并行研究清单。
`Research Pool` 是宽口径发现池。Action List 对通过价格和流动性预筛的完整候选池独立评估，
这些清单的成员身份只用作来源说明。各输出的用途与大盘过滤差异见[清单与 Action List](#52-清单与-action-list)。

项目默认只扫描本地 watchlist，不执行全市场无约束遍历。

原 account-NAV / staged live-pilot 路线已降级为历史研究和未来可选扩展，
不再是当前开发主线。当前优先级是：统一输出契约 → Company Quality →
Entry Quality → Action List + Detailed Report → prospective observation。

## 1. 核心能力

- Watchlist-only 扫描（候选池可控）
- SEC 基本面获取、缓存、财务指标与估值计算
- Alpaca 日线、趋势、动量、相对强弱和价格位置特征
- `low_value` / `industry_trend` / `momentum` / `research_pool` 兼容输出
- 硬过滤、打分、triage 和可解释诊断
- 网络 / freshness / provenance 诊断
- 历史回放与研究工具，用于验证机制而不是自动交易
- 目标输出：少量高质量人工复核候选，而不是高换手交易信号

## 2. 数据源

- Alpaca API：可交易资产、快照、日线
- SEC EDGAR：公司财报事实（companyfacts/submissions）
- ETF 持仓页面（watchlist 刷新脚本使用）

扫描主流程不依赖新闻打分。

## 3. 快速开始

| 想做的事 | 入口 |
| --- | --- |
| 阅读已有结果 | 用浏览器打开 `outputs/reports/index.html`。可直接选择交易日、阅读预算和自选股。 |
| 首次部署或生成今天的正式名单 | 完成 §3.1–3.2 后，美股收盘满 20 分钟运行 `.venv/bin/python scripts/run_daily_cron.py`。同一命令也可放入现有调度器。 |
| 研究阈值或排查运行 | “比较高级设置”可比较当期的名额、排序和现金空位。配置说明见 §6，历史重放见 §11。 |

### 3.1 初始化环境

```bash
cd <repo_root>
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -e .
```

可选安装方式：

```bash
pip install -r requirements.txt
PYTHONPATH=src python run_scan.py --help
```

### 3.2 配置 `.env`

必填：

```dotenv
ALPACA_API_ENDPOINT=
ALPACA_API_KEY=
ALPACA_API_SECRET=
SEC_USER_AGENT=ai-value-scanner your_email@example.com
```

可选：

```dotenv
ALPACA_DATA_ENDPOINT=https://data.alpaca.markets
ALPACA_FEED=iex
```

正式生产与`risk_off`配置使用`official_market_mode="sip_eod"`，覆盖上述通用feed设置：只读取收盘后的SIP历史日线，不请求付费实时SIP快照，须在美股收盘20分钟后运行。盘中请用`intraday_watch.py`，固定使用IEX并标注临时来源。SIP的美元成交额为全市场口径，不能与旧IEX门槛等价解释。迁移与重算记录见[说明](docs/sip_eod_migration_20261106/README.md)。

本轮全部修改及日常使用影响见[统一说明](docs/changes_and_usage_20261106.md)，包括运行时点、旧快照、缓存、失败处理和研究工具的使用变化。

### 3.3 刷新 watchlist（按需手工执行）

```bash
python scripts/refresh_ai_watchlist.py --config configs/config.production.json --output data/ai_watchlist.csv
```

### 3.4 运行扫描

仅运行扫描阶段时，默认读取生产配置并覆盖全量 watchlist。

```bash
python run_scan.py
```

### 3.4.0 每日定时任务（SEC 预热 + 全量扫描）

每日正式收盘任务从仓库根目录使用生产配置运行。已有定时任务的用户升级后可继续使用原命令。只要原执行时间在美股收盘至少 20 分钟后，就可以沿用。想持续查看夜盘、盘前等时段的异动，可另外配置四时段采集。调度时间、星期换算和 cron 示例见[每日正式扫描怎么定时](docs/swing_trading_user_guide.md#每日正式扫描怎么定时)。

```bash
.venv/bin/python scripts/run_daily_cron.py --config configs/config.production.json
```

- **Stage 1（SEC 预热）**：调用 `refresh_sec_cache.run_sec_prewarm(...)`，默认
  `--max-age-hours 4.0`。检查最新申报及财务事实，只有通过缓存校验的记录才计入预热成功。
- **Stage 2（全量 MVP v2 扫描）**：紧接着运行 `run_scan_with_status(...,
  allow_existing_decision_snapshot=True)`，Alpaca 行情强制 1 小时新鲜度
  （`--alpaca-ttl-sec`，默认 `3600`，即使前一晚跑过手工扫描也会重抓盘后
  SIP完整日线），并刷新 `outputs/decisions/latest_<style>.json` 指针。
- `--limit N` 烟雾测试与 `--skip-scan` 只跑 Stage 1。配置的 `max_symbols` 则执行 Stage 2
  并写入 `decision_samples/`。周末/非交易日重跑会
  保留已存在的同日期不可变快照。

运行成功后打开 `outputs/reports/index.html`，首页标明最近导出的正式收盘交易日。日报和周报可作为单个 HTML 文件分享，在卡片内展开 **Full Report · 股票代码** 阅读详报。若首页日期落后于预期，维护者可用下面的命令检查正式 SIP 名单及回执，默认为 `production`。

```bash
python scripts/decision_status.py
python scripts/decision_status.py --json
```

状态显示期望交易日、实际发布交易日与首次指针发布时间。盘中以昨日或之前最近一个完整交易日为准。收盘后的 SIP 等待窗口显示 `awaiting_sip`。窗口开放后，如果最新名单仍缺失或落后，命令返回非零；遇到正式运行失败会附上对应原因。盘中监控也会显示相同状态，显式选择的旧快照带历史标签。

定时任务在 `outputs/decisions/publication_attempts/<style>/<mode>/` 保存逐次 JSON 回执，包括预热结果、正式发布结果、开始和结束时间、策略版本、名单身份与 manifest 校验值。正式模式缺少 Alpaca 凭证时会记录失败并返回非零。新 SIP 快照在暂存目录校验通过后才取得正式路径，随后更新指针。回执分别记录 QQQ 缺少完整交易日、快照校验失败和指针写入失败。同日重跑沿用首次指针发布时间，旧指针没有记录时显示未知。读端验证报告与详情页的完整性及 SIP 来源。

预热回执分别统计可用缓存、财务证据不足（`incomplete`）、未映射证券（`unmapped`）及执行失败（`failed`），并在 `prewarm_issues` 记录受影响证券及原因。最新定期申报仅出现在非核心科目时，预热计为 `incomplete` 并在下一轮重新检查。财务证据不足和未映射证券允许当期正式报告在发布或复用成功时退出 `0`。如果执行失败仅来自个股补充财报的 `xbrl_unavailable` 异常，当期正式 SIP 报告通过发布校验后也退出 `0`，回执保留失败明细并标记 `prewarm_status=degraded`。主 SEC 抓取、写入、XBRL 事实转换异常、其他回退异常及无法解释的缓存校验失败仍返回非零。熔断和映射冲突会阻断扫描。单独预热仍对执行异常返回非零。

`scripts/refresh_sec_cache.py` 是纯 SEC 缓存预热脚本（只刷新
`cache/` 解析缓存，从不触发扫描、不写报告），适合手工单独预热：

```bash
python scripts/refresh_sec_cache.py --config configs/config.production.json
```

### 3.4.1 MVP Action List / Detailed Report

同一条 `run_scan.py` 命令现在会在保留所有 legacy CSV/report 的同时，额外生成
Quality × Entry 的 MVP 决策快照。完整扫描默认写入：

```text
outputs/decisions/
  YYYY-MM-DD/
    <strategy_style>/
      decisions.jsonl
      universe_exclusions.jsonl
      action_list.md
      weekly_review.md
      detailed/
        NVDA.md
        ...
      run_manifest.json
```

其中：

- `decisions.jsonl` 是唯一 canonical investment-decision artifact；
- `universe_exclusions.jsonl` 记录 watchlist 中未进入 decision universe 的每个符号及唯一 pre-decision exclusion reason；manifest 同时保存 discovery/decision/exclusion 漏斗、实际 market-data feed 与 price/dollar-volume 门槛；
- snapshot `decision_date` 绑定到实际市场 session（优先 QQQ market-as-of），不是扫描机器的 UTC 日历日期；
- `action_list.md` 是 Daily Action List，优先显示当前 `PRIORITY_REVIEW` 和状态变化；
- `weekly_review.md` 是较完整但仍 capped 的 Weekly Review List；
- 新生成的 v2 Markdown 日报和周报在页首说明并行清单和 Action List 的关系。大盘门槛触发时明确标记三张清单暂停；
- `detailed/*.md` 只解释同一个 `StockDecision`，不重新计算状态；
- 默认 attention cap 为 15，可用 `--decision-attention-cap` 调整；
- `--max-symbols` 的试运行会写到 `outputs/decision_samples/`，避免污染正式 prospective archive；
- 全量扫描通过快照校验后才更新 `outputs/decisions/latest_<strategy_style>.json`，其中保存最新一期日报、周报和 manifest 的相对路径；
- 同一日期、同一 style 的正式 snapshot 不会被覆盖（在 `scripts/run_daily_cron.py` 中启用 `allow_existing_decision_snapshot=True`，周末或同日重跑会自动保留既有不可变快照并跳过覆盖）；如需保留第二次独立运行，可显式指定新的
  `--decision-output-root`。

正式SIP模式下，决策快照或latest指针失败会使扫描失败并返回非零退出状态。
legacy CSV可能已经写出，不能仅凭CSV存在认定正式名单发布成功。旧快照和来源/版本
检查不会被自动覆盖；同日独立验证请使用新的`--decision-output-root`。

**复核条件与信号年龄。** 新正式快照在 `decisions.jsonl` 中冻结 `review_conditions`
和 `ready_age`。Markdown 日报和周报显示关键门检，详报列出观察值、阈值、余量、数据时点和原因。
例如 v2 的 B 级股票需要 Quality 分数至少 0.68、置信度至少 0.80，且已确认
`ENTRY_READY`、Entry 分数至少 0.80，才符合 `PRIORITY_REVIEW`。`[LIST Nd]` 仍表示
连续在日报上。Ready 年龄从收盘确认日计第 1 个交易日。前一交易日有同一证券、同 feed、同策略版本的
有效非 Ready 决策时，才可确认这轮 Ready 的起始日。遇到缺失、校验失败的归档或身份断点时显示“至少 N 个交易日”。当日行情证据缺失或过期时，Ready 年龄标为不可用。
旧归档未记录这些新字段，原文件保留。

**自选股。** 在扫描配置中可选填 `"review_watchlist_csv": "data/local_review_watchlist.csv"`，
并使用以下 UTF-8 CSV 格式。`added_at_utc` 需要带时区，`cik` 使用 SEC 公司标识。

```csv
symbol,cik,added_at_utc,reason
AAPL,0000320193,2026-11-23T15:00:00Z,跟踪自由现金流和入场结构
```

Markdown 日报和周报的 **Followed Stocks** 按 `symbol + cik` 匹配原决策。匹配成功时即使退榜也有详报链接，
并提示排名截断、S2 宽限、趋势损坏或评级下降。被排除时保留排除原因，缺数时标明缺少扫描记录。
发现同 CIK 的其他 ticker 只做提示。自选股不改变候选池、原排名或 Top-15。清单计算采用生成时已加入的
记录，输入哈希、前一有效交易日的跟踪依据和结果随快照归档。同日复用继续读已归档的结果。自选 CSV 无法读取或内容无效时，正式榜单照常发布，自选板块及 manifest 保留错误原因。填写 `reason` 时请考虑它会出现在报告里。

**前向观察台账。** 使用 `scripts/forward_observations.py import-receipts` 导入正式 SIP
回执，或在 cron 增加 `--forward-ledger outputs/forward/ledger.sqlite3` 自动采集。
台账保存原榜单顺序、榜外机会、人工复核和纸面路径，支持重复导入和追加修订。
命令、输入字段和结果口径见 [前向观察与纸面记录](docs/forward_observation_ledger.md)。

**收盘形态和开盘卡。** SIP 配置可选启用 `enable_swing_review`，在同一决策快照中
保存突破、回踩收复、价位、已知事件与周线证据。使用 `scripts/swing_review.py`
复算冻结日线，或从收盘计划和下一交易日可观察报价生成开盘卡。
规则与输入格式见 [收盘形态与开盘复核](docs/swing_setup_opening_review.md)。

**中线与财务覆盖。** SIP 配置可选启用 `enable_medium_review`，展示基于当时可知 SIC 的
同行强弱、完整周线与 60 日相对 QQQ。财务影子支持定期申报和同期同单位复核，并提供三源发现池审计。
配置和手算样本见 [财务覆盖、发现池与中线视图](docs/medium_term_coverage_review.md)。

等待确认、延迟入场、结构退出和排序增量由独立的 [阶段 7 纸面实验](docs/swing_experiment.md)
登记与评估。先冻结信号、对照和发布回执，再接入价格标签。历史诊断不修改正式名单或阈值。

Live Company Quality 对 SEC 数据采用保守完整性语义。Company Facts 仍是主数据源；
当最新 periodic accession 未被当前 core facts 覆盖时，生产路径只对**普通 USD 10-Q**
启用一个窄 EdgarTools exact-filing fallback。fallback 只接受 consolidated standard
`us-gaap` facts，并且 Revenue / Net Income / OCF 必须都能让现有 reconstruction
形成由该 accession 驱动的最新 rolling TTM，才会解除 latest-filing blocker。raw SEC
cache 不会被修改，Quality / Entry / Action 逻辑也不由 EdgarTools 重新实现。

20-F / 40-F、IFRS、非 USD、FX、custom-taxonomy-only 或无法形成当前 TTM 的情况继续
fail closed。币种判断绑定到 latest periodic accession，不再因为历史或附带 USD fact
而把 foreign issuer 误判成 USD-supported。实现边界、provenance 和真实数据验收要求见
[docs/sec_edgartools_live_fallback.md](docs/sec_edgartools_live_fallback.md)；此前的
[EdgarTools parity spike](docs/archive/experiments/sec_edgartools_parity_spike.md) 保留为历史诊断证据。

历史 integrated Action-state 诊断可基于 PR3 的 pre-strategy Entry dataset 运行：

```bash
python scripts/evaluate_action_states.py \
  --dataset outputs/entry_quality_dataset_risk_off.csv
```

该诊断是 retrospective evidence，不会自动修改 Quality / Entry 阈值。

首次真实数据验收建议使用一键入口，而不是手工拼接命令：

```bash
# 可重复实验，不占用正式 prospective archive
python scripts/run_mvp_full_scan.py

# 实验通过后，再显式创建正式不可变 snapshot
python scripts/run_mvp_full_scan.py --formal
```

该入口会先跑 unittest，再执行 full watchlist scan，并自动校验 canonical JSONL、
Action List、Weekly Review、Detailed Report、Action mapping 与 attention cap。
完整验收标准见
[docs/mvp_full_scan_acceptance.md](docs/mvp_full_scan_acceptance.md)。候选宇宙的三层语义、排除原因和外部实验提交规范见
[docs/mvp_candidate_universe_provenance.md](docs/mvp_candidate_universe_provenance.md)。

### 3.4.2 MVP v2 选股策略详解与使用方式

MVP v2 围绕 **“Company Quality v2 × Entry Quality v2 → Action & Priority v2 → Report Layout v2”** 对选股准确度、高增长龙头识别、买点结构过滤以及报告可读性进行了系统升级：

#### （1）Company Quality v2（基本面质量评估：回答“这家公司是否值得长期拥有”）
保持 6 大基本面维度加权框架（总分 `0.00–1.00`，`Grade A`: `score >= 0.72, confidence >= 0.80` 且无严重红旗；`Grade B`: `score >= 0.52, confidence >= 0.60`；`Grade C`: 其余已评级公司；`UNRATED`: 核心数据缺失/过期或金融/REIT 等特殊会计模型）：
1. **盈利与现金流转化（`profitability_cash`，权重 30%）**：
   - 考核指标：`net_margin`（净利率）、**`fcf_margin`（自由现金流率 `FCF / Revenue`，`>=15%` 满分，`>=8%` 良好，`<3%` 薄利润率预警）**、**`operating_margin`（营业利润率 `Adjusted EBIT / Revenue`，`>=20%` 满分，`>=12%` 良好）**、`ocf_to_net_income`（经营现金流/净利润转化率 `>=1.0x`）、以及 **符号感知的 `accrual_ratio`（应计比率）**。
   - **核心升级**：当 `accrual_ratio <= 0` 且 `OCF/NI >= 0.80` 时，说明公司经营现金流高于账面净利润（如 SaaS 递延收入预收款或高折旧现金牛），直接得满分 `1.0`，彻底消除了 v1 因取绝对值 `abs()` 把 `META / MSFT / CRM / EOG` 误判为财务弱项的缺陷。
2. **成长与稳定性（`growth_stability`，权重 20%）**：
   - 考核指标：TTM `revenue_yoy`（营收增速 `>=15%` 强劲）、`adjusted_net_income_yoy`（经调整净利增速 `>=15%` 强劲）、`operating_cash_flow_yoy`（经营现金流增速 `>=15%` 强劲）。
3. **资产负债表韧性（`balance_sheet`，权重 20%）**：
   - 考核指标：`net_debt_to_ebitda`（净负债/EBITDA `<=1.5x` 支持，`>4.0x` 预警）、`interest_coverage`（利息保障倍数 `>=4.0x` 支持，`<1.0x` 严重风险）、`current_ratio`（流动比率 `>=1.0x`）。
4. **股本稀释与资本纪律（`dilution`，权重 10%）**：
   - 考核指标：`shares_yoy`（同比股本变化 `<=3%` 支持，`>12%` 预警）。
   - **股本口径分离保障（M1）**：市值与估值倍数分母严格采用 SEC 时点普通股股本（`POINT_IN_TIME_SHARES_TAGS`），而同比稀释率分母严格采用同口径加权平均股本（`WEIGHTED_AVERAGE_SHARES_TAGS`），杜绝双层股权结构（如 `HEI`）跳变造成的虚假稀释。
   - **拆股/股本口径断裂保护（v2 新增）**：当 `shares_yoy < -30%` 或 `> +100%`（超出正常回购/增发区间，如 `AMCR` 1-for-5 反向拆股导致的 `-79.9%`），不再按字面打强/弱分，而是将 `dilution` 支柱中性化为 `0.50` 并挂 `shares_yoy_split_or_basis_discontinuity` 风险项，要求人工复核拆分调整后的每股同比口径；严重稀释一票否决仅保留有机区间 `0.15 < shares_yoy <= 1.00`。
5. **估值背景（`valuation_context`，权重 10%）**：
   - 考核指标：`fcf_yield`（自由现金流收益率 `>=2%` 支持）、`ps_hist_percentile` 与 `pe_hist_percentile`（自身历史分位）。
   - **核心升级**：对现金流健康（`fcf_yield >= 2%`）或高增长现金牛公司，将自身历史 P/S、P/E 分位得分保底为 `0.35`（不触发弱项红旗），避免长期慢牛与创历史新高的优质股被自身历史分位机械扣分。
6. **营运红旗（`operating_red_flags`，权重 10%）**：
   - 考核指标：`receivables_growth_gap`（应收增速 - 营收增速）与 `inventory_growth_gap`（存货增速 - 营收增速）。
   - **核心升级（高增长现金牛营运资本豁免）**：当公司处于高速扩张且回款健康（`revenue_yoy >= 25%` 且 `OCF/NI >= 0.80`）时，豁免期末时点应收/存货增速差扣分与一票否决项，使 `MU`、`NVDA`、`TER` 等高景气龙头不再因单季末备货/应收时间基准错配被误降为 B 级。
- **财报临近窗口预警（v2 新增，仅提示不扣分）**：当最新定期财报账龄进入 `70–400` 天区间（接近约 90 天财报周期尾声，如 `MSFT 78d`、`AMD 71d`、`FAST 91d`、`FDS 106d`），`build_company_quality_v2` 挂载 `pre_earnings_window_risk` 反方证据项并在报告中显示 **`[PRE-EARNINGS <age>d]`** 徽标，同时在 `PRIORITY_REVIEW` 联合排序中扣减 `0.06`（让财报刚落地 `<70d` 的同分标的排在前面）。该预警**不改变** `quality.score`、`confidence`、`grade`、`ENTRY_READY` / `PRIORITY_REVIEW` 状态。

#### （2）Entry Quality v2（量价买点评估：回答“现在是不是相对合理的入场位置”）
将候选股划分为 5 个清晰状态（`ENTRY_READY`, `WATCH_PULLBACK`, `WATCH_BREAKOUT`, `TREND_DAMAGED`, `INSUFFICIENT_DATA`），其中 **`ENTRY_READY` 必须同时满足 7 大买点门限**：
1. **行情新鲜度**：`market_data_age_days <= 3d`；
2. **长期趋势健康**：`price_to_sma200 >= 1.00` 且近 20 日低于 SMA200 天数 `<= 3`；
3. **中长期均线多头对齐（v2 新增）**：`sma50_to_sma200 = SMA50 / SMA200 >= 0.98`（过滤 50 日均线死叉在 200 日均线之下的假突破）；
4. **中期动量非负**：`return_60d >= 0.0%`；
5. **相对强度达标**：`relative_strength_60d_qqq >= -3.0%`（若市场处于防守/下跌 `regime="down"`，则要求 `RS60 >= +5.0%` 且 `return_20d >= 0.0%`）；
6. **短期买点带宽（不追高、不破位）**：`0.98 <= price_to_sma50 <= 1.08` 且 `-3.0% <= return_20d <= +12.0%`；
   - **回调死带闭合（v2 升级）**：凡是长期趋势、中期动量、相对强度与回撤全部健康，仅因短期偏热（`price_to_sma50 > 1.08` 或 `return_20d > +12.0%`）未进 `ENTRY_READY` 的强势股，统一归入 **`WATCH_PULLBACK`（等待回调至 SMA50 带宽）**，不再误入 `WATCH_BREAKOUT`。
7. **回撤与波动率受控**：距 52 周高点回撤 `drawdown_from_52w_high <= 22%`，60 日年化波动率 `volatility_60d <= 80%`。
   - **`WATCH_BREAKOUT` 蓄势 vs 滞后细分（v2 升级）**：将等待突破的标的显式区分为 `watch_breakout_near_consolidation`（站上 SMA200、均线对齐、60d 与 RS 接近就绪）与 `watch_breakout_lagging_structure`（趋势或相对强度明显滞后，扣减 `0.10` 分），且每一只非 `ENTRY_READY` 股票 100% 显式列出尚未达标的具体门限。
   - **中期过热扣分与徽标（v2 新增，状态不变）**：当 `price_to_sma200 > 1.35x`（`>1.45x` 加重）或 `return_60d > +35%`（`>+45%` 加重）时，`entry.score` 分别扣减 `0.06` / `0.10`（可叠加、有 `0` 分下限），并挂 `price_extended_above_sma200` / `return_60d_extended` 反方证据与 **`[EXTENDED ...]`** 徽标——如 60d 大涨 `+45%..+53%`、贴在 `1.43x..1.51x` SMA200 上方的 `CRM`、`MSFT`、`AMD` 不再拿到人为的 `1.00` 满分，在联合排序中排到未过热 setup（如 `KEYS`、`ADI`、`EXPE`）之后。`ENTRY_READY` / `PRIORITY_REVIEW` 状态本身保持不变；且这两项属于非阻塞性提示，不会把已通过的 SMA200/60d 门限翻转为 `FAIL_BLOCKER`。

#### （3）Action & Priority v2（行动状态路由与 Top-15 联合排序）
1. **高确信度 `Quality B + ENTRY_READY` 提拔**：当 `Quality B` 满足 `quality.score >= 0.68`、`confidence >= 0.80` 且处于高分买点 `ENTRY_READY (entry.score >= 0.80)` 时，直接提拔进入 **`PRIORITY_REVIEW`**，避免优质成长股因单一指标暂处 B 级上限而被埋没在 `HOLD_MONITOR`。
2. **`PRIORITY_REVIEW` 内部联合确信度排序**：
   $$\text{Joint Conviction Score} = 0.60 \times \text{Quality Score} + 0.40 \times \text{Entry Score} + 0.04 \times \mathbb{I}(\text{Quality Grade} == \text{A})$$
   兼顾基本面厚度与当下买点质量；携带 `pre_earnings_window_risk` 的标的在排序分上再扣减 `0.06`（`HOLD_MONITOR` 与其余状态分支同样适用该扣减）；在 `HOLD_MONITOR` 内部，将剩余 `ENTRY_READY` 标的排在趋势受损（`TREND_DAMAGED`）的 A 级股之前。
3. **Top-15 日频稳定化（`S2_confirm_1_2_safe`，policy `confirm_1_2_safe_v1`）**：进场保持 `N=1` 不延迟（当日 `PRIORITY_REVIEW` 即可入榜）；已在榜股票若今日仅软越界（不再是 `PRIORITY_REVIEW`、但昨日仍是），保留 1 个交易日作为 Grace 观察期（次日仍未恢复则自动移出）；若触发硬破位（`TREND_DAMAGED` / `INSUFFICIENT_DATA`、Quality `C/UNRATED`、`price_to_sma50 > 1.12` 或 `return_20d > 0.15`）则当日立即移出。空出的坑位由非在榜 `PRIORITY_REVIEW` 候选按 canonical priority 补齐。策略版本写入 `run_manifest.json` 的 `stability_policy_version`。

#### （4）MVP v2 的运行命令
1. **日常标准扫描（生产配置已默认启用 MVP v2 策略 + v2 折叠卡片式报告）**：
   ```bash
   python run_scan.py --config configs/config.production.json
   ```
   *(注：生产入口 `configs/config.production.json`（有效参数等同防守档 `config.risk_off.json`）、`configs/config.risk_on.json` 与 `configs/config.strict_candidate.json` 均已默认配置 `"decision_policy_version": "v2", "report_layout_version": "v2"`，并将交互式 Alpaca 缓存 TTL 设为 6 小时 `21600s`；每日定时任务 `scripts/run_daily_cron.py` 则在 Stage 2 自动采用 1 小时 `3600s` Alpaca 保鲜窗口)*
2. **离线将任意已有快照重渲染为 v2 折叠卡片式报告**：
   ```bash
   python scripts/render_snapshot_preview.py \
     --snapshot-dir outputs/decisions/YYYY-MM-DD/production \
     --output-dir outputs/preview_v2 \
     --recompute-v2
   ```
3. **盘中 + 稳定策略的临时报告（只读，不写官方快照）**：
   ```bash
   python scripts/render_intraday_preview.py
   ```
   默认读取 `outputs/decisions/latest_production.json` 指向的官方快照，用当前盘中价重算 Entry、Action 与 Priority，并套用 `S2_confirm_1_2_safe` 稳定策略；输出到 `outputs/preview_intraday_<YYYY-MM-DD>/`，包含 `action_list_v2.md`、`weekly_review_v2.md`、`detailed_v2/` 与 `preview_manifest.json`。该报告明确标注 `PROVISIONAL INTRADAY PREVIEW`，不会更新 `latest_production.json`。可指定 `--snapshot-dir`、`--output-dir`、`--cap`、`--top-candidates`。

#### （5）Report Layout v2（报告呈现层：警告徽标、池归属与集中度披露）
- **名单集中度总览行**：`action_list.md` 日期行正下方新增一行 `- **Pool & Concentration**: ...`，汇总候选池规模（如 `Pool (511 names)`）、Top-15 的 `watchlist_bucket` 分布（如 `ai_core 11/15, ai_peripheral 4/15`）与出现最多的来源 ETF（如 `Top ETFs: XLK (5), IGV (4)`），仅当快照携带 watchlist 来源元数据时渲染。
- **卡片警告徽标**：每只股票 `<summary>` 行尾直接追加徽标——`[PRE-EARNINGS 78d]`（财报临近窗口）、`[EXTENDED SMA200 1.47x, 60d +51.4%]`（中期过热）、`[SHARE-BASIS/SPLIT]`（拆股/股本口径断裂或加权平均股本兜底）。
- **在榜连续天数与 Grace 观察期标签**：卡片 `<summary>` 在 `#rank SYMBOL` 后显示 `[NEW]`（新进）或 `[LIST Nd]`（连续在榜 N 个交易日）；若今日处于软退场观察期，则显示 `[LIST Nd · GRACE 1/2]`，提示次日仍未恢复 `PRIORITY_REVIEW` 将自动移出 Top-15（report renderer revision `mvp_report_renderer_2026-11-06a`）。
- **池归属显示**：`- **Company**: ...` 行在有来源元数据时追加 `· **Pool**: \`ai_core\` (XLK, IGV)`。
- **`ENTRY_READY` 的过热备注**：买点门检查全部通过但存在中期过热时，`Entry Gate Check` 行显示为 `All 7 readiness gates passed (Warning: Extended SMA200 1.47x · 60d Ret +51.4%)`，各门限本身保持 `PASS` 不翻转。
- **Growth Compounder Leaders — Bull Offense Track（牛市进攻龙头栏）**：`action_list_v2.md` / `weekly_review_v2.md` 在 `Secondary Radar` 之前新增专区，列出 Top-15 防守短名单之外的真成长现金牛（Quality A/B 且 score ≥ 0.68、无 `nonoperating_gain_inflation`、`revenue_yoy ≥ 15%`、`ocf_to_net_income ≥ 0.80`、`entry.state ∈ {ENTRY_READY, WATCH_PULLBACK}` 且 `1.00 ≤ price_to_sma200 ≤ 1.60`、`relative_strength_60d_qqq ≥ 0`），至多 10 只，按 `quality.score + 0.5·clip(rev_yoy,0,1) + 0.5·clip(rs60,0,1) − 0.06·财报窗口` 排序；每行附 `[Full Report →]` 链接（详报文件随栏位自动生成），无合格标的时打印占位说明。该栏为纯呈现层增量，不改变任何生产排序与 Action State。
- **阅读顺序**：新版 Markdown 日报和周报先显示主名单及状态变化。进攻龙头、Secondary Radar、专题筛选和下行研究在 `Additional Research` 下按需展开。已有快照按生成时的渲染版本读取。

#### （6）Short Research v1（生产做空研究）

- **开关**：`configs/config.production.json` 使用 `enable_short_research: true`，正式扫描和现有 cron 默认生成做空研究清单。未设置该字段的配置使用 `false`。可在配置副本中设为 `false`，显式使用 `--report-layout-version v1` 的单次扫描也会关闭短名单。
- **兼容条件**：显式启用时必须同时满足 `official_market_mode="sip_eod"`、`report_layout_version="v2"`、`use_adjusted_quality_metrics=true`，且不得使用 `--max-symbols` 截断同行池；行情预筛门槛不得严于 §3.1 的 `price>=5` / `dollar_volume>=2M`。不匹配时短名单记为 `unavailable` 并记录理由码。
- **入口**：沿用现有 `python run_scan.py --config ...` 与 cron，不新增扫描命令或参数。短名单在旧三张清单和 Research Pool 分流之前，从同一次收盘 SIP 扫描的完整预筛截面独立计算；多头 Top-15、Action 状态、旧三张清单和 Research Pool 的成员与排序不受影响。
- **规则**：SIC 同行相对强弱（至少 4 家其他公司）→ 同行 P/E 分位/溢价（至少 5 家含目标）→ S0（弱于同行且低于 SMA50、20 日跌幅未超过 20%）→ S1（营收不增且 OCF 同比 <= -10%）→ S2（P/E 分位 >= 0.80 且溢价 >= 25%）。最多展示 5 只 `CONFIRMED`；`WATCH`、`NO_SIGNAL`、`INSUFFICIENT_DATA` 给计数和理由。金融/保险/多数 REIT（SIC 6000–6999）排除。
- **输出**：同一快照原子发布 `short_research.json`（权威记录）和 `short_candidates.csv`。Markdown 日报和周报在 **Downside Research（下行研究）** 折叠标题上显示候选数、`No candidates` 或 `Data unavailable`。展开后会说明下行研究独立于专题筛选，多头 Action List 单独选股和排序，并提供信号、借券证据和 CSV 入口。
- **生效会话**：已有的同日快照固定了生成时的开关。正式目录从下一次新会话生成短名单。同日试跑可使用独立的 `--decision-output-root`。
- **状态**：`disabled`（开关关闭，无短名单文件）、`ready`（1–5 只）、`no_candidates`（筛选完成但无 S2）、`unavailable`（输入、范围、计算或短名单报告生成失败）。`unavailable` 保留原因码和仅含表头的 CSV，多头报告继续发布。
- **借券**：默认 `UNKNOWN`；仅当来源、环境和观察时间可核对，且观察发生在信号日纽约收盘后、报告生成前、距生成不超过 24 小时时展示券商借券状态。历史回放全部 `UNKNOWN`；不新增券商请求，数量与费率留空。
- **历史评估**：内部可导入入口 `ai_value_scanner.research.short_research_v1.evaluate_frozen_short_research(dataset_root, output_root, scope="smoke"|"full")`，复用 `outputs/review_followup_20261106/datasets` 四套冻结 SIP 截面；证据与限制见 `docs/short_research_v1/evidence/`。

### 3.5 官方配置：生产策略与档案

**生产入口只有一个：`configs/config.production.json`**（每日 cron / 正式扫描 / 正式报告使用）。它当前使用**防守档 `risk_off` 的参数**，并以档案身份 `strategy_style="production"` 写入快照与指针：

- 快照：`outputs/decisions/<日期>/production/`
- 指针：`outputs/decisions/latest_production.json`
- 历史快照（2026-10-20 之前）仍在 `outputs/decisions/<日期>/risk_off/`，不回迁、不修改。

> 路径中的 `risk_off` / `production` 是**档案身份（provenance identity）**，不是市场状态判断。

| 名称 | 文件 | 身份 | 状态 |
|---|---|---|---|
| **生产策略 Production** | `configs/config.production.json` | `production` | ✅ 唯一生产入口 |
| 防守档档案 | `configs/config.risk_off.json` | `risk_off` | ✅ 生产选股与数据参数的模板 |
| 进攻档档案 | `configs/config.risk_on.json` | `risk_on` | 🧪 研究/观察，不在生产路径 |
| 候选配置 | `configs/config.strict_candidate.json` | — | 候选，不自动使用 |
| 历史配置 | `configs/archive/` | — | 已归档，不作为运行入口 |

- 进攻需求由报告内的 **Offense Track（Growth Compounder Leaders）** 卫星栏承载（见 `docs/growth_compounder_offense_validation_20261017/`）。
- 两风格观察协议与风格演化史（历史记录）：`docs/archive/experiments/two_style_observation_protocol.md`、`docs/archive/experiments/style_evolution_history.md`。
- 配置地图与完整命名约定：`configs/README.md`。

历史调参/实验配置已归档到 `configs/archive/`，不再作为日常运行入口。

当前维护两套调参空间：

- `configs/tuner.param_space.json`：通用参数搜索空间。
- `configs/tuner.param_space.3layer.json`：三层过滤专用参数搜索空间。

调参空间同时覆盖并行清单阈值与研究池参数，例如 `research_pool_min_score`。`research_pool_top_n` 会影响扫描输出规模；在历史回放中，回测层还会受 `--top-n` 约束。

### 3.6 定期调参（anchored OOS walk-forward）

入口：

```bash
python scripts/tune_parameters.py \
  --base-config configs/config.risk_off.json \
  --param-space configs/tuner.param_space.json \
  --search-mode auto \
  --max-candidates 36
```

默认行为：
- 默认按“过去 3 个完整自然年 + 当年 YTD”做分段回测（可用 `--windows` 覆盖）。
- 默认 `--selection-mode walk_forward`，按 anchored folds 做真正的时间隔离。例如 2026 年运行时：
  - 2023 选参 → 2024 held-out；
  - 2023+2024 选参 → 2025 held-out；
  - 2023+2024+2025 选参 → 2026 YTD held-out。
- 训练窗口中的 20/60/120d 前向标签会记录 `label_end_date`；凡标签终点跨入下一 held-out 窗口的事件都会从训练评分中 purge，避免仅按 `signal_date` 切年造成边界泄漏。
- `--selection-mode pooled` 仅保留作研究诊断；它会让所有窗口共同参与排序，因此禁止与 `--promote` 联用。
- 默认评估 `low_value`、`industry_trend`、`momentum`、`research_pool`，默认以 `low_value` 作为 `--primary-list-types`。
- 调参结果同时输出并行清单分层指标（`strict_*`）和研究池分层指标（`research_pool_*`）。
- 多目标打分包含收益、相对 QQQ 超额、胜率、波动/非重叠事件回撤诊断、覆盖率约束。这里的 drawdown 是抽样诊断，不是账户净值回撤。
- **默认只评估，不覆盖任何生产配置**。
- 只有显式传 `--promote` 才会写配置，而且一次 tuning run 只能写回其 `--base-config` 所属 style；最终候选必须由最后一个 held-out 窗口之前的数据选出，并通过该 held-out 窗口验证。

若只评估三张并行扫描清单，可通过 `--list-types low_value,industry_trend,momentum` 排除 `research_pool`。若要改变生产评价目标，可显式设置 `--primary-list-types`。

## 4. Watchlist 机制

### 4.1 运行时行为

- `run_scan.py` 只读取本地 `watchlist_csv_path`（默认 `data/ai_watchlist.csv`）
- 扫描前不会自动刷新 watchlist
- watchlist 缺失或为空时会直接报错并终止
- **ETF 只用于构建当前选股底单/watchlist，不是历史回测的数据依赖。** 不追踪、不重建历史 ETF 成分；walk-forward 的时间隔离针对参数选择和前向收益标签，不改变这一 universe 原则。
- **watchlist 刷新采用安全增量合并**（`merge_refreshed_watchlist`）：刷新 ETF 持仓时只更新/新增 ETF 成分股，`SRC:*` 来源标记行、`ai_smallcap` 层与用户 `enabled=0` 覆盖永不丢失；默认保留已从 ETF 前 N 大持仓中掉出的历史 ETF 行（如需清理显式使用 `--prune-dropped-etf-rows`）。刷新成功后自动归档快照到 `data/watchlist_history/`（`--no-archive` 可跳过，`--dry-run` 只打印不落盘）。
- **自动换码迁移与退市清理**（`reconcile_watchlist_corporate_actions`，基于 SEC CIK 终身编号）：刷新时自动把改名/换码公司迁移到新代码（如 `BITF → KEEL`、`EQR → VMRK`，保留 bucket/`etfs` 来源标记/`enabled`），并把已退市且无有效普通股替代代码的标的（如 `CYBR`、`WBD`）从 watchlist 与 `data/ai_smallcap_manual.csv` 中同步剔除；SEC 映射不可用或网络异常时打印警告并优雅跳过（绝不误删），`--no-reconcile-corporate-actions` 可显式关闭，`--manual-seed-csv` 指定手工种子文件。

### 4.2 CSV 字段规范

扫描端要求以下必填列：
- `symbol`
- `bucket`（`core_ai`/`ai_enabler`/`ai_peripheral`/`ai_smallcap`）
- `etf_count`
- `etfs`
- `enabled`

`updated_utc` 建议保留，但不是扫描必需列。

### 4.4 小盘研究层（`ai_smallcap` bucket）

ETF 持仓页内嵌数据实际只含前 ~25 大持仓，因此 ETF 并集天然漏掉未被重仓的小盘热门股（如 AMKR）。`ai_smallcap` 层用于补足这部分候选，主要流向 `research_pool`（宽口径研究池），也可进入三张清单（有独立的通道阈值与 triage 规则）。该通道为**辅线观察层**：扫描与研究池保留，但默认不进入交易计划候选（`--include-smallcap` 可恢复）。

构建入口（三源合并，已在 ETF 名单中的标的会被跳过，`SRC:` 前缀为来源标记，不计入 `etf_count`）：

```bash
python scripts/build_smallcap_universe.py --config configs/config.production.json
```

- `nasdaq`：Nasdaq Screener 全宇宙过滤（Technology 板块 AI 相关行业，或任意板块的 AI 电力行业 `Electric Utilities: Central`/`Power Generation`/`Electrical Products`；市值 `--market-cap-min/max` 默认 3 亿–800 亿 + 日成交量下限；公司注册地限美国及半导体盟友（爱尔兰/英国/台湾/荷兰/瑞士/德国/日韩/新加坡/以色列，中国除外），名称须过普通股过滤以剔除优先股/票据/权证），约数百只。
- `yahoo`：Yahoo `most_actives/day_gainers/day_losers` 热门榜，但**只保留同时通过 Nasdaq 行业筛的标的**（Yahoo 热榜无行业字段，不过滤会混入零售/meme 等非 AI 热门股）。
- `manual`：`data/ai_smallcap_manual.csv` 手工清单（`symbol,note` 两列），零依赖、可版本控制。

常用参数：`--sources nasdaq,yahoo,manual`、`--max-symbols 400`（默认上限）、`--offline`（仅用手工清单）、`--dry-run`（只打印不写盘）。每次执行会先清空旧 `ai_smallcap` 行再重建（幂等）；运行顺序建议：先 `refresh_ai_watchlist.py`，再本脚本，最后 `run_scan.py`。

### 4.3 默认 ETF 三池（来自 `configs/config.production.json`，各配置共享该清单）

- `watchlist_core_etfs`：`AIQ,BOTZ,ROBT,WTAI,SOXX,SMH,IRBO,ARKQ,IGV,IGM,FDN,PNQI,SOXQ,XSD,KOMP`
- `watchlist_enabler_etfs`：`DTCR,IFRA,XLI,XLU,NLR,URA,SKYY,CLOU,SRVR,GRID,CIBR,IHAK,BUG,PAVE,IGF,IXP`
- `watchlist_peripheral_etfs`：`XLB,VIS,ITA,IYT,ITB,PICK,COPX,VPU,XLRE,VNQ,FXR,IGE`

## 5. 扫描逻辑

### 5.1 6 阶段流程

`run_scan.py` 运行时会输出 `[1/6]` 到 `[6/6]`：
1. 加载 watchlist + 可交易标的
2. 拉取行情并计算价格维度指标
3. 拉取 SEC 基本面（含缓存）
4. 计算估值/历史估值分位/质量指标
5. 合并 watchlist 属性，执行三通道筛选与打分
6. 写出 CSV/JSON/Markdown，并打印控制台简表

### 5.2 清单与 Action List

| 输出 | 用途 | 和 Action List 的关系 |
| --- | --- | --- |
| **Action List** | 日常人工复核入口 | 从通过价格、流动性和数据准入的候选池计算 Company Quality 与 Entry Quality，并生成日报及周报 |
| **Low-Value** | 复核估值与财务质量 | 并行研究清单，入选记录可作个股来源说明 |
| **Industry-Trend** | 观察产业趋势与主题联动 | 并行研究清单，便于复核行业背景 |
| **Momentum** | 观察价格动量与强势走势 | 并行研究清单，便于复核量价结构 |
| **做空研究（生产默认开启）** | 从财务恶化、同行估值溢价和弱势走势发现下行研究候选 | 在同一次收盘 SIP 扫描中独立输出。日报、周报与 CSV 使用同一份快照，最多五只，单列借券证据 |

生产配置下，QQQ 收盘跌破200日均线时，Low-Value、Industry-Trend 和 Momentum 共用的门槛会让三张清单同时为空。Action List 此时按防御条件继续逐股评估。个股除通过常规入场检查外，还需满足过去60个交易日至少跑赢 QQQ 5个百分点、过去20个交易日收益非负，才可能标为 `ENTRY_READY`。启用后的做空研究按自己的入选条件独立评估。使用同日归档快照时，扫描报告也以其中的短名单状态和成员为准。

`Topic Screens（专题筛选）` 汇总旧三张清单的去重名单和数量，QQQ 门槛触发时标明 `Paused`。原有排序 CSV 路径可在扫描报告的 `Artifacts` 中查看，个股详报保留来源标签。`Research Pool` 另作宽口径发现池，保留 `theme_only` 等候选。日常先看 Action List，按需要展开辅助研究。

### 5.3 AI 关联度评分

`ai_link_score`（0~1）由四部分组成：
- `ai_etf_consensus_score`（权重 0.40）：`min(持有该股的主题 ETF 数 / 4, 1)`——机构共识度
- `ai_disclosure_score`（权重 0.35）：SEC submissions 文本（公司描述 + 最近 20 个申报的
  表格/描述/items）命中 5 组关键词（ai_compute / data_center / semiconductor /
  **power_grid（含 nuclear——电力/核能副主题由此得分）** / commercial_signal）的
  覆盖度与密度：`0.7 × 组覆盖率 + 0.3 × 词密度`
- `ai_market_link_score`（权重 0.15）：与 8 只基准 ETF（AIQ/BOTZ/SMH/SOXX/XLK/
  XLI/XLU/PAVE——刻意混合半导体/工业/公用/基建）收益中位数的**对称跟随度**：
  `1 − |个股收益 − 基准收益| / 容忍度`（20d 容忍 0.25、60d 容忍 0.40，权重 0.4/0.6）
- `ai_backlog_signal`（权重 0.10）：`min(最新季度 backlog / TTM 营收 / 0.2, 1)`

**market_link 的对称语义是设计意图而非缺陷**（2026-09-28 审计确认）：
引入于 `312a657`（2026-05-29，"联动强度"），此后未改动。它测的是"与 AI 复合体的
**相关性**"——方向归动量维度管（return_20d/60d 门槛与权重），深熊保护归 QQQ 熔断管
（2022 全年空仓已实证）。**分 regime 实证（2021-2026）**：market_link 的 IC 在
下跌市为 +0.04~+0.01（不显著为负）、全期 120d +0.046~+0.069（t=2.5~3.1）——
"奖励跟随下跌"未造成实际伤害；composite ai_link_score 在下跌市 IC +0.10~+0.13
（t=4.5~7.1）依然强正。**多主题引擎（docs/multi_theme_expansion.md）继承此对称语义。**

组件级 IC（v2 数据集，2021-2026）：etf_consensus 最强（120d +0.13~+0.15，t=11~13）；
backlog 弱正；**disclosure_score 60d IC ≈ -0.02（t=-1.85）**——申报文本里堆砌 AI 关键词
（"AI washing"）的公司轻微跑输。此观察仅记录，不据此改权重（权重扫描的教训：样本内
IC 改进未能在组合级样本外存活），观察期持续跟踪。

### 5.4 低估与质量口径（关键点）

- 估值：`ps`、`pe`、`ev_to_ebit`、`fcf_yield`
- 行业相对估值：`ps_percentile_in_sic`、`pe_percentile_in_sic`
- 个股历史估值分位：`ps_hist_percentile`、`pe_hist_percentile`
  - 基于"历史价格 + 历史 TTM 分母 + 历史股本"重建估值序列计算
  - 来源字段：`*_hist_percentile_source`、`*_hist_observation_count`
- 质量与稳健性：
  - 盈利/现金流（可切换 `use_adjusted_quality_metrics`、`use_ttm_metrics`）
  - 资产负债与现金化（如 `interest_coverage`、`net_debt_to_ebitda`、`ocf_to_net_income`）
  - 营运与稀释（如 `receivables_growth_gap`、`inventory_growth_gap`、`shares_yoy`）

### 5.5 指标清单与验证状态（2026-09-27）

全部指标的验证覆盖矩阵见 `outputs/metrics_coverage_matrix.md`。按计算路径分五类：

| 类别 | 指标 | 验证方式与结果 |
|---|---|---|
| SEC 流量（TTM 重建） | revenue、net_income、adjusted_net_income、operating_cash_flow、free_cash_flow、ebit、adjusted_ebit、interest_expense、depreciation_and_amortization、capex | 7 家族全总体不变量（680 公司）：I2（推导 vs 申报方自报离散值）**零不匹配**；运作窗口年度闭合违反率 0.19%（7 条，逐条归因为申报方自身数据现实）。覆盖率 65.7%~88.8%，其余公司按设计回退年报值（名单见 `ttm_population_validation_*_coverage.csv`） |
| SEC 存量（资产负债表） | shares_outstanding、total_debt、cash、receivables、inventory、current_assets/liabilities、net_debt | 总体自洽：market_cap=shares×price 中位比率 1.000 零偏离；net_debt=total_debt−cash 零偏差；股本另有专门修复（dei 合并/单位检测/陈旧置空） |
| 衍生比率 | net_margin、current_ratio、ocf_to_net_income、interest_coverage、net_debt_to_ebitda、ps/pe、fcf_yield、accrual_ratio、current_debt_ratio、SIC/历史分位 ×4、adv_participation、slippage、YoY ×5、growth_gap ×2 | 边界检查 + 越界抽样复算：越界行全部复算一致（合法极值公司，如疫情年 LUV OCF/NI=739） |
| 价格特征（Alpaca） | price、dollar_volume、return_20d/60d、volatility_60d、avg_dollar_volume_20d、drawdown_from_52w_high、range_position_52w、price_to_sma200、days_below_sma200 | 跨源逐位一致（26,116 对前向收益两次独立提取）、bars 完整性核查通过 |
| AI/主题启发式 | ai_link_score（=ETF 共识 0.40 + 披露 0.35 + 市场联动 0.15 + backlog 0.10）、watchlist_etf_count、expectation_proxy、cycle_proxy、fundamental_quality_score | 无会计恒等式；经验验证有最强排名力（IC t=5.7~6.0）。"有用性"已验证，无"记账对错"概念 |

### 5.6 两层 scored 过滤架构（2026-09-24 起，全部清单生效）

`filter_mode=scored`（默认）下，每张清单的过滤步骤分为两层：

- **硬门**：核心可交易性（价格/成交额/市值/watchlist/通道/SIC）+ 风格结构门槛
  （`production` 沿用 `risk_off` 的回撤/区间位置/价格相对 SMA200；`risk_on` 的站上
  SMA200/正动量；QQQ SMA200 熔断对所有清单生效）——未过即出局。
- **软评分**：其余全部阈值（估值/质量/动量细项）不再直接淘汰，改为对幸存者
  逐项判定通过/不通过，以 `soft_pass_rate` 计入 `composite_score`（权重见
  各通道 `score_weights.soft_pass_rate`）。

三张清单（low_value / industry_trend / momentum）与回测引擎使用同一
`partition_filter_steps` 分层（`apply_scored_or_hard_filters`），生产与回测口径一致。

`composite_score` = Σ(维度权重 × 横截面归一化分) + soft_pass_rate × 权重
− 0.2 × 高估惩罚 − 0.2 × 恶化惩罚。维度权重见各通道 `score_weights` /
`momentum_score_weights`（配置文件为权威值）。

## 6. 配置说明

默认扫描配置：`configs/config.production.json`（`run_scan.py` 默认读取该文件；`configs/config.risk_off.json` 为防守档档案；balanced 已归档）。

### 6.1 参数生效顺序与覆盖关系

1. `run_scan.py` CLI 参数先应用（例如 `--max-symbols` 会覆盖配置中的 `max_symbols`）。
2. 全局参数来自配置文件顶层（`ScanConfig` 顶层字段）。
3. 通道参数来自 `channel_profiles.<channel>`，会覆盖同名全局参数。
4. 未在配置中出现的字段，使用代码默认值（`ScanConfig` 默认值）。
5. 配置采用 fail-fast 校验：未知字段、错误类型、非法范围或交叉约束会在启动时直接报错；仅 `_theme_meta` / `_venture_meta` 等以下划线开头的文档元数据不会进入运行时配置。
6. `config.production.json` / `config.risk_off.json` / `config.risk_on.json` 通过顶层 `strategy_style` 显式声明档案身份（`production` / `risk_off` / `risk_on`）；扫描报告写入 `Strategy-Style:`，下游优先读取该字段，不再依赖文件名推断。

### 6.2 全局参数与阈值（以 `configs/config.production.json` 为基准参考）

说明：下表用于说明参数作用与调节方向；精确默认值以对应配置文件内容为准（`config.production.json` / `config.risk_off.json` / `config.risk_on.json` / `config.strict_candidate.json`；balanced 已归档）。

#### 6.2.1 运行、并发、缓存、限速

| 参数 | 默认值（production） | 作用 |
|---|---:|---|
| `config_schema_version` | `1` | 配置契约版本；缺省按 v1 兼容读取，显式出现未知版本会 fail-fast。 |
| `strategy_style` | `production` | 生产/档案身份（production/risk_on/risk_off）；主题、venture、校准配置可为 `null`。 |
| `max_symbols` | `null` | 扫描上限（`null` 表示扫描完整 watchlist）。 |
| `max_workers` | `8` | 并发线程数。 |
| `chunk_size` | `200` | 拉取数据的批处理大小。 |
| `request_timeout_sec` | `20` | HTTP 请求超时秒数。 |
| `alpaca_max_requests_per_sec` | `2.5` | Alpaca 限速上限。 |
| `sec_max_requests_per_sec` | `5.0` | SEC 限速上限。 |
| `alpaca_cache_enabled` | `true` | 是否启用 Alpaca 本地缓存。 |
| `alpaca_cache_ttl_assets_sec` | `21600` | `assets` 缓存 TTL（秒，默认 6 小时；`run_daily_cron.py` Stage 2 自动覆盖为 `3600` 秒）。 |
| `alpaca_cache_ttl_snapshots_sec` | `21600` | `snapshots` 缓存 TTL（秒，默认 6 小时；`run_daily_cron.py` Stage 2 自动覆盖为 `3600` 秒）。 |
| `alpaca_cache_ttl_bars_sec` | `21600` | `bars` 缓存 TTL（秒，默认 6 小时；`run_daily_cron.py` Stage 2 自动覆盖为 `3600` 秒）。网络失败使用过期缓存时不会刷新原文件 mtime；network JSON/Markdown 会记录 source、feed、市场数据 `data_asof`、最大 cache age、降级原因和 stale-fallback 标记。 |
| `cache_dir` | `cache` | 缓存目录（默认值来自代码）。 |
| `output_dir` | `outputs` | 输出目录（默认值来自代码）。 |

#### 6.2.2 Watchlist 与 AI 关联评分

| 参数 | 默认值（production） | 作用 |
|---|---:|---|
| `watchlist_csv_path` | `data/ai_watchlist.csv` | 扫描输入 watchlist 路径。 |
| `watchlist_fetch_timeout_sec` | `20` | watchlist 刷新脚本网络超时。 |
| `watchlist_core_etfs` | 15 个 ETF | 生成 `core_ai` 池的 ETF 源。 |
| `watchlist_enabler_etfs` | 16 个 ETF | 生成 `ai_enabler` 池的 ETF 源。 |
| `watchlist_peripheral_etfs` | 12 个 ETF | 生成 `ai_peripheral` 池的 ETF 源。 |
| `ai_link_benchmark_etfs` | 8 个 ETF | 计算 `ai_market_link_score` 的基准篮子。 |
| `ai_link_etf_count_saturation` | `4` | ETF 计数映射到 `ai_etf_consensus_score` 的饱和值。 |
| `ai_link_disclosure_keyword_cap` | `6` | 披露关键词计分上限。 |
| `ai_link_market_return_tolerance_20d` | `0.25` | 20 日收益与基准偏离容忍度。 |
| `ai_link_market_return_tolerance_60d` | `0.4` | 60 日收益与基准偏离容忍度。 |
| `ai_link_backlog_ratio_cap` | `0.2` | backlog 信号归一化上限。 |

#### 6.2.3 Universe 与流动性门槛

| 参数 | 默认值（production） | 作用 |
|---|---:|---|
| `enabled_exchanges` | `NYSE,NASDAQ,AMEX,ARCA,BATS` | 交易所白名单。 |
| `min_price` | `1.0` | 最低股价。 |
| `min_market_cap` | `300000000` | 最低市值。 |
| `max_market_cap` | `null` | 最高市值（`null` 为不限制）。 |
| `min_dollar_volume` | `2000000` | 当日最低成交额。 |
| `min_avg_dollar_volume_20d` | `null` | 20 日平均成交额下限（可选）。 |

#### 6.2.4 财务口径与正值开关

| 参数 | 默认值（production） | 作用 |
|---|---:|---|
| `use_ttm_metrics` | `true` | 优先使用 TTM 指标。 |
| `use_adjusted_quality_metrics` | `true` | 质量与盈利相关指标使用“调整后”口径。 |
| `nonrecurring_addback_revenue_cap` | `0.25` | 非经常损益回补上限（占营收比例上限）。 |
| `require_positive_revenue` | `true` | 收入必须为正。 |
| `require_positive_net_income` | `true` | 净利润必须为正。 |
| `require_positive_operating_cash_flow` | `true` | 经营现金流必须为正。 |
| `require_positive_free_cash_flow` | `true` | 自由现金流必须为正。 |
| `require_positive_ebit` | `true` | EBIT 必须为正。 |

#### 6.2.5 价值、质量与风险硬过滤阈值

下表为**全局值**（risk_off 基准）；通道可覆盖同名阈值（如 risk_off 的 `core_ai`
覆盖 `min_ps_discount=0.05`、`min_drawdown_from_52w_high=0.05`、`max_range_position_52w=0.82`、
`max_price_to_sma200=1.12` 等，精确值以配置文件为准）。scored 模式下除核心硬门与风格
结构门外，这些阈值作为软维度判定（通过/不通过计入 soft_pass_rate）。

| 参数 | 全局值（production） | 作用 |
|---|---:|---|
| `min_fundamental_quality_score` | `0.64` | 质量综合分下限。 |
| `min_revenue` | `10000000` | 收入下限。 |
| `min_net_income` | `10000000` | 净利润下限。 |
| `min_operating_cash_flow` | `0.0` | 经营现金流下限。 |
| `min_free_cash_flow` | `20000000` | 自由现金流下限。 |
| `min_ebit` | `0.0` | EBIT 下限。 |
| `min_net_margin` | `null` | 净利率下限（可选；core_ai 覆盖为 0.05）。 |
| `max_ps` / `max_pe` | `null` / `null` | 绝对 PS/PE 上限（可选）。 |
| `max_ev_to_ebit` | `32.0` | EV/EBIT 上限。 |
| `min_fcf_yield` | `0.005` | FCF Yield 下限。 |
| `min_ps_discount` | 全局无；core_ai `0.05`、ai_enabler `0.05`、ai_peripheral `0.01`、ai_smallcap `0.02` | 相对行业 PS 折价下限。 |
| `min_pe_discount` | 全局无；core_ai `0.02`、ai_enabler `0.02`、ai_peripheral `-0.05` | 相对行业 PE 折价下限。 |
| `max_ps_percentile_in_sic` | `0.6` | SIC 内 PS 分位上限。 |
| `max_pe_percentile_in_sic` | `0.6` | SIC 内 PE 分位上限。 |
| `own_history_valuation_window_days` | `720` | 历史估值分位回看窗口（天）。 |
| `max_ps_hist_percentile` | `0.6` | 个股历史 PS 分位上限。 |
| `max_pe_hist_percentile` | `0.6` | 个股历史 PE 分位上限。 |
| `min_revenue_yoy` | `-0.1` | 营收同比下限。 |
| `min_net_income_yoy` | `-0.25` | 净利润同比下限。 |
| `max_net_debt_to_ebitda` | `2.2` | 杠杆上限。 |
| `min_interest_coverage` | `4.5` | 利息覆盖倍数下限。 |
| `max_current_debt_ratio` | `0.75` | 流动负债占流动资产比上限。 |
| `min_current_ratio` | `1.0` | 流动比率下限。 |
| `min_ocf_to_net_income` | `0.7` | 现金利润匹配度下限。 |
| `max_accrual_ratio` | `0.22` | 应计比率上限。 |
| `max_receivables_growth_gap` | `0.4` | 应收增速相对营收增速的偏离上限。 |
| `max_inventory_growth_gap` | `0.65` | 存货增速相对营收增速的偏离上限。 |
| `max_shares_yoy` | `0.05` | 股本同比稀释上限。 |
| `min_expectation_proxy` | `-0.2` | 预期代理指标下限。 |
| `min_cycle_proxy` | `null` | 周期代理指标下限（可选）。 |

#### 6.2.6 价格行为与波动阈值

| 参数 | 全局值（production） | 作用 |
|---|---:|---|
| `price_lookback_days` | `420` | 价格特征计算回看天数。 |
| `min_drawdown_from_52w_high` | 全局无；core_ai `0.05`、ai_smallcap `0.05`（风格结构硬门） | 52 周高点回撤下限。 |
| `max_range_position_52w` | 全局无；core_ai `0.82`、ai_peripheral `0.95`（风格结构硬门） | 52 周区间位置上限。 |
| `max_price_to_sma200` | 全局无；core_ai `1.12`、ai_enabler `1.15`（风格结构硬门） | 价格/SMA200 上限。 |
| `min_days_below_sma200` | `5`（core_ai 等 `0`） | 连续低于 SMA200 的最少天数。 |
| `min_return_20d` / `min_return_60d` | `null` / `null`（core_ai `-0.1`/`-0.12`） | 20/60 日收益下限。 |
| `max_20d_return` | `0.12` | 20 日收益上限（防短期过热）。 |
| `max_60d_volatility` | `0.75`（core_ai `0.68`） | 60 日波动率上限。 |
| `min_drawdown_percentile` | 全局无；core_ai `0.2` | 回撤分位下限（横截面）。 |
| `min_avg_dollar_volume_20d_percentile` | 全局无；core_ai `0.2` | 流动性分位下限（横截面）。 |
| `max_60d_volatility_percentile` | 全局无；core_ai `0.8` | 波动率分位上限（横截面）。 |
| `benchmark_trend_filter_symbol` / `_sma_days` | `QQQ` / `200` | **主熔断**：QQQ 低于 SMA200 时全部清单无信号（2022 实证全年空仓）。 |

#### 6.2.7 可交易性、分散化、评分稳健性

| 参数 | 默认值（production） | 作用 |
|---|---:|---|
| `assumed_position_usd` | `250000` | 估算冲击成本的单票仓位。 |
| `max_adv_participation` | `0.05` | 交易参与度（仓位/ADV）上限。 |
| `max_estimated_slippage_bps` | `45.0` | 估算滑点上限。 |
| `max_per_sector_per_list` | `3` | 单行业在单清单中的上限。 |
| `max_per_watchlist_etf_source_per_list` | `null` | 单 ETF 来源上限（可选）。 |
| `score_winsor_lower_q` | `0.05` | 打分 winsor 下分位。 |
| `score_winsor_upper_q` | `0.95` | 打分 winsor 上分位。 |
| `score_penalty_overvaluation` | `0.2` | 高估惩罚系数。 |
| `score_penalty_deterioration` | `0.2` | 基本面恶化惩罚系数。 |
| `pe_cash_backing_haircut` | `1.0` | PE 系便宜信用按 OCF/NI 现金支撑度修剪的强度（0~1）。归一化后仅收缩中位以上（便宜侧）的 `pe_discount` / `pe_percentile_low` / `pe_hist_percentile_low` 信号：净利率被非经营收益（如投资浮盈）虚高 → OCF/NI 低 → PE 显得虚假便宜，其分数贡献按 `1 - 强度×(1-OCF/NI)` 折扣（OCF/NI 钳制在 0~1，缺失按 1 处理）。贵侧与缺失数据完全不受影响；`0` 恢复旧行为。 |

#### 6.2.8 覆盖率模式、去重与输出数量

| 参数 | 默认值（production） | 作用 |
|---|---:|---|
| `metric_hard_filter_coverage_mode` | `balanced` | 硬过滤覆盖率模式：`high_coverage_only` / `balanced` / `all_metrics`。 |
| `force_hard_filter_low_coverage_metrics` | `false` | 是否将低覆盖指标强制纳入硬过滤。 |
| `low_coverage_soft_score_weights` | `{current_debt_ratio_low:0.03, inventory_growth_gap_low:0.03}` | 低覆盖指标默认作为软约束时的加权。 |
| `require_channel_bucket_match` | `true` | 是否要求符号与通道 bucket 匹配。 |
| `enforce_unique_symbol_per_list` | `false` | 单清单跨通道是否去重。 |
| `enforce_unique_symbol_across_lists` | `false` | 三清单之间是否去重。 |
| `exclude_sic_codes` | `["6770"]` | 按 SIC 代码排除。 |
| `top_n_per_channel_low_value` | `10` | `low_value` 每通道输出上限。 |
| `top_n_per_channel_trend` | `10` | `industry_trend` 每通道输出上限。 |
| `top_n_per_channel_momentum` | `10` | `momentum` 每通道输出上限。 |
| `research_pool_top_n` | `50` | 宽口径研究候选池输出上限。 |
| `research_pool_min_score` | `2.0` | 宽口径研究候选池最低研究评分。 |
| `low_value_allowed_research_priorities` | `["research_now","watch_for_pullback"]` | `low_value` 主清单允许的研究优先级。 |
| `low_value_excluded_research_risks` | `["possible_value_trap","weak_ai_link","negative_momentum"]` | `low_value` 主清单排除的研究风险标签。 |
| `low_value_min_research_score` | `0.0` | `low_value` 主清单最低研究评分。 |

#### 6.2.9 `triage_rules` 分层规则（实盘权重的实证依据）

`low_value` 通过硬过滤与打分后应用 `triage_rules`，标记为 `keep/watch/drop`；
`momentum` 清单不打 triage，改用 `research_priority` 五层。实盘权重倍数
（依据 2021-2026 幸存者数据集的 120d 前向收益实证，详见
`docs/live_pilot_protocol.md` §3.1）：

| 来源 | 标签 | 判定语义 | 实盘权重 | 120d 实证（组合口径） |
|---|---|---|---|---|
| low_value | keep | composite ≥ 0.45~0.58 且 ps/pe 折价 ≥ 阈值（按通道） | 1.0x | risk_off +6.06%（胜率 73.5%）；risk_on +17.70% |
| low_value | watch | 仅一项达标 | 0.5x | risk_off +3.32%；risk_on +9.74% |
| low_value | drop | 双项均不达标（scored 架构下实际不触发，已记录为死层） | 0x | — |
| momentum | research_now | 动量+AI+估值全达标 | 1.0x | +13.08%（胜率 63.5%） |
| momentum | watch_for_pullback | 动量强但有追高风险 | 1.0x | +9.29%（胜率 75.5%） |
| momentum | theme_only | 仅有 AI 主题（最弱可买层） | 0.5x | +6.25%（胜率 73.6%） |
| momentum | avoid_for_now | AI 关联弱（research pool 语义） | 0.5x | +8.76% |
| momentum | left_side_watch | 左侧下跌接刀 | **0x 排除** | +1.05%（胜率 43.8%） |

注意：两档档案（`risk_off`/`risk_on`）共用同一 triage 阈值与 momentum 机器；风格分化由 low_value 的
硬门结构（`risk_off` 要求回撤深度，`risk_on` 要求站上 SMA200；生产入口 `production` 沿用 `risk_off`
结构）与评分权重承担。
`research_now`/`watch_for_pullback` 是最可信的两层；当前实证下
`avoid_for_now` 的"回避"语义面向 research pool，momentum 语境中表现中游。

### 6.3 通道参数（`channel_profiles.<channel>`）

每个通道（`core_ai`、`ai_enabler`、`ai_peripheral`、`ai_smallcap`）都可覆盖以下参数。
`ai_smallcap` 为小盘研究层专用通道（见 4.4）：`min_watchlist_etf_count` 为 `0`（来源标记不计入 ETF 数），
`min_ai_link_score` 较低（ETF 共识项天然为 0），趋势/动量成交额门槛为 1000 万美元；其成员自动获得
`ai_infrastructure_exposure` 研究标签（按 bucket 主题归属，而非 ETF 持仓推断）：

- 与全局同名的门槛：`min_ai_link_score`、`min_ps_discount`、`min_pe_discount`、`max_ps_percentile_in_sic`、`max_pe_percentile_in_sic`、`max_ev_to_ebit`、`min_fcf_yield`、`min_revenue_yoy`、`min_net_income_yoy`、`min_fundamental_quality_score`、`min_net_margin`、`min_avg_dollar_volume_20d`、`min_drawdown_from_52w_high`、`max_range_position_52w`、`max_price_to_sma200`、`min_days_below_sma200`、`min_return_20d`、`min_return_60d`、`max_20d_return`、`max_60d_volatility`、`min_drawdown_percentile`、`min_avg_dollar_volume_20d_percentile`、`max_60d_volatility_percentile`。
- 专业质量过滤：`max_net_debt_to_ebitda`、`min_interest_coverage`、`max_current_debt_ratio`、`min_current_ratio`、`min_ocf_to_net_income`、`max_accrual_ratio`、`max_receivables_growth_gap`、`max_inventory_growth_gap`、`max_shares_yoy`、`max_ps_hist_percentile`、`max_pe_hist_percentile`、`min_expectation_proxy`、`min_cycle_proxy`、`max_adv_participation`、`max_estimated_slippage_bps`。
- 低覆盖指标硬过滤开关：`hard_filter_current_debt_ratio`、`hard_filter_inventory_growth_gap`。
- 通道约束：`require_channel_bucket_match`、`min_watchlist_etf_count`。
- 打分权重：`score_weights`（`low_value` 使用）。

`industry_trend` 额外支持：
- `trend_min_watchlist_etf_count`
- `trend_min_return_60d`
- `trend_max_60d_volatility`
- `trend_min_avg_dollar_volume_20d`
- `trend_score_weights`

`momentum` 额外支持：
- `momentum_min_return_20d`
- `momentum_min_return_60d`
- `momentum_min_price_to_sma200`
- `momentum_max_drawdown_from_52w_high`
- `momentum_max_60d_volatility`
- `momentum_min_avg_dollar_volume_20d`
- `momentum_min_watchlist_etf_count`
- `momentum_score_weights`

### 6.4 阈值调节方向（如何改参数）

- 提高 `min_*`：更严格，入选数量通常减少。
- 降低 `min_*`：更宽松，入选数量通常增加。
- 降低 `max_*`：更严格，入选数量通常减少。
- 提高 `max_*`：更宽松，入选数量通常增加。
- 对 `_percentile` 参数：越接近 `0` 越严格（要求越便宜/更低波动分位）。
- 参数设为 `null`：关闭该条硬过滤。
- `metric_hard_filter_coverage_mode` 从 `high_coverage_only -> balanced -> all_metrics`：硬过滤覆盖指标逐步增加、淘汰会更严格。

### 6.5 配置示例（按通道覆盖）

```json
{
  "min_market_cap": 500000000.0,
  "max_ev_to_ebit": 35.0,
  "channel_profiles": {
    "core_ai": {
      "min_ai_link_score": 0.45,
      "max_ps_hist_percentile": 0.65,
      "trend_min_return_60d": -0.03
    },
    "ai_enabler": {
      "min_ai_link_score": 0.33,
      "min_ps_discount": 0.03,
      "momentum_min_return_20d": 0.035
    }
  }
}
```

上例中，`core_ai.max_ev_to_ebit` 若未显式指定，将继承全局 `max_ev_to_ebit=35.0`。

## 7. 运行参数

```bash
python run_scan.py --help
```

常用参数：
- `--config`：配置文件路径（默认 `configs/config.production.json`）
- `--max-symbols`：样本上限。例如 `python run_scan.py --max-symbols 100` 会在 watchlist 内按成交额截取，并写入单独的样本目录。
- `--output`：主结果 CSV 路径
- `--diagnostics-output`：过滤诊断输出基路径
- `--network-report-output`：网络诊断 JSON 路径
- `--report-output`：Markdown 详细报告路径

## 8. 输出文件

默认命名基准：
- `outputs/ai_value_scan_YYYYMMDDTHHMMSSZ_<scope>_ranked.csv`
- `<scope>` 为 `full` 或 `sample<max_symbols>`

基于主文件会生成：
- Low-Value 价值研究清单：`..._ranked.csv`
- Low-Value 分通道清单：`..._ranked_core_ai.csv`、`..._ranked_ai_enabler.csv`、`..._ranked_ai_peripheral.csv`
- Industry-Trend 辅助清单：`..._ranked_industry_trend.csv` 及其分通道文件
- Momentum 辅助清单：`..._ranked_momentum.csv` 及其分通道文件
- Research Pool 宽口径研究候选池：`..._ranked_research_pool.csv`
- 过滤诊断（按通道）：`..._ranked_diagnostics_<channel>.csv`
- 首因诊断（按通道）：`..._ranked_diagnostics_<channel>_first_fail.csv`
- 网络诊断：`..._ranked_network.json`
- Markdown 报告：`..._ranked_report.md`（报告头部含 `Config:` 行，下游工具据此识别风格）

实盘试点相关输出：
- 交易计划：`outputs/trade_plan_<UTC>.md` + `.csv`（由 `generate_trade_plan.py` 生成，
  含分层→权重图例、持仓明细、熔断器状态、基线预期）
- 数据质量周检：`outputs/ttm_population_validation*.md` + `*_coverage.csv`
  （680 家公司逐项覆盖矩阵）

控制台结束时会打印并行清单和研究池的入选简表。日常人工复核使用正式快照中的 `action_list.md` 及 `weekly_review.md`。

关键研究解释字段：
- `research_priority`：研究优先级，取值为 `research_now`、`watch_for_pullback`、`left_side_watch`、`theme_only`、`avoid_for_now`。
- `research_score`：研究评分，综合估值、质量、AI 关联、成长、动量和风险扣分。
- `research_tags`：正向标签，例如 `cheap_relative_to_history`、`cheap_relative_to_peers`、`cash_flow_value`、`quality_compounder`、`strong_ai_link`、`ai_infrastructure_exposure`、`momentum_breakout`。
- `research_risks`：风险标签，例如 `high_absolute_valuation`、`expensive_relative_to_peers`、`weak_growth`、`negative_momentum`、`possible_value_trap`。
- `research_summary`：基于上述字段生成的简短解释。

`..._ranked_research_pool.csv` 不经过三张并行扫描清单的完整硬过滤；它基于 watchlist、价格/流动性预筛和已计算指标生成，用于发现需要人工复核的潜在标的，不等同于买入清单。`theme_only` 表示主题或估值线索存在但质量、动量、AI 关联或风险标签仍不足以进入核心清单。

`left_side_watch`（左侧观察）：标的满足"便宜 + 高质量（quality ≥ 0.70）+ 营收/净利正增长 + AI 关联"但处于下跌趋势（`negative_momentum`）时不降级为 `theme_only`，而是在研究池中保留更高可见性并附带 `negative_momentum`、`possible_value_trap` 风险标签，供人工判断左侧介入时机。`negative_momentum` 仍在 `low_value_excluded_research_risks` 中，因此左侧观察标的不会进入 `low_value` 主清单（不自动买入）。

`max_accrual_ratio` 过滤只惩罚高正值应计（利润未转化为现金）；负应计（经营现金流显著超过净利润）是盈利质量好的信号，不会被剔除。

### 8.1 目录约定与每月整理

就地目录说明分别位于[输出目录](outputs/README.md)、[扫描归档](outputs/scans/README.md)、[决策快照](outputs/decisions/README.md)、[阅读报告](outputs/reports/README.md)、[数据缓存](cache/README.md)和[输入数据](data/README.md)。这些说明由 Git 跟踪，目录中的生成数据和报告继续保存在本地。

阅读入口固定在 `outputs/reports/index.html`。新交易日发布后自动加入首页，旧版升级时可从本机已有的正式生产 SIP 归档一次性补齐历史阅读页：

```bash
python scripts/export_reading_reports.py --include-history
```

**升级到 v2.6.0 后，旧 HTML 必须重新导出才能使用统一卡片和跨栏导航。** 已分享的单文件副本也需要替换。导出仅使用本地正式 SIP 快照，无需行情或 SEC 凭证。省略 `--include-history` 仅更新最新一期阅读页面，仍会读取此前的快照来形成 5、20、60 和 120 个交易日的窗口。历史不足会显示实际覆盖。无需新增周末任务。

| 想了解什么 | 在首页选择 | 文件与操作 |
|---|---|---|
| 今天先研究谁 | 阅读日报 | `daily.html` → Momentum Watch、Action List、Off-List Priority、Research Watch、Downside Research |
| 最近哪些名单发生变化 | 阅读周报 | `weekly.html` → 5 / 20 / 60 / 120 sessions，按每日名单比较 |
| 个股评分和关键事件 | 阅读周报 | 60D 或 120D → Company Timeline → 股票代码 |
| 正式周度名单 | 阅读周报 | 展开 Official weekly review，切换窗口不改变名单 |
| 复核一家公司 | 正式名单中的股票 | Full Report 或 `detailed/<SYMBOL>.html` → Scorecard, checks & original evidence |

英文 HTML 是阅读副本。原始 Markdown 和决策记录仍保留在 `outputs/decisions/`。查看榜龄、Ready 天数等历史信息时可查阅原始归档。若阅读页生成失败，批处理以 `reading_report_export_failed` 报错，首页保留上次成功发布的日期。可用该导出命令修复阅读页。个人结论、来源、等待条件和阅读预算保存在浏览器中，“我的研究”可单独备份或恢复。首页的历史报告链接打开已导出的 HTML 阅读副本。[复核方法和证据](docs/review_workflow_acceptance_20261202.md)

报告类产物按"是否入 Git + 是否被冻结文档引用"分层，整理时对号入座：

| 位置 | 内容 | 入 Git | 规则 |
|---|---|---|---|
| `outputs/reports/index.html`、`outputs/reports/history/` | **日常阅读目录**（首页、各期日报、周报及详报） | 否 | 打开首页即可浏览；复制时保留整个目录 |
| `outputs/decisions/<日期>/<风格>/` | **官方决策快照**（Action List / `detailed/` / `weekly_review.md` / `decisions.jsonl`） | 否 | 产品主输出；`latest_*.json` 指向当前快照；不要随意清理 |
| `outputs/scans/<YYYY-MM>/` | 日常扫描原始产物（`ai_value_scan_*`） | 否 | 每次 cron/扫描产生；**每月归档一次**（见下方命令） |
| `outputs/intraday/<日期>/` | 盘中监控留痕（`monitor_*.md`，由 `scripts/intraday_watch.py --save` 生成） | 否 | 只读监控输出；可整体清理 |
| `outputs/_archive_superseded_<日期>/` | 过期的一次性预览/实验目录 | 否 | 只移不删，保留可回溯性 |
| `outputs/historical_selection_*`、`m4_revalidation_*`、`mvp_v11_*`、`posthoc_62*` 等 | 被冻结文档/工具引用的数据集与证据 | 否 | "被引用工作区"，不要移动或删除 |
| `docs/<主题>_<日期>/` | 已提交的研究证据（`report.md` + 数据 + `SHA256SUMS`） | 是 | 新证据按此模式；索引见 `docs/README.md` |
| `docs/agent_specs/` | 工程工单与执行契约 | 是 | 被取代的移交至 `docs/archive/` |
| `.debug_logs/` | 本地调试日志 | 否 | 按月把旧文件移入 `_archive_<YYYYMM>/`；可整体清空 |

每月可把上一月的原始扫描产物按文件名归档。将示例中的月份设为要整理的 UTC 月份，保留正在使用的近期文件。已有同名归档时保留原文件。

```bash
scan_month=2026-10
for f in outputs/ai_value_scan_"${scan_month/-/}"*; do
  [ -f "$f" ] || continue
  mkdir -p "outputs/scans/$scan_month" && mv -n "$f" "outputs/scans/$scan_month/"
done
```

批处理继续把原始扫描产物写到 `outputs/` 根目录。历史回测如需读取已归档的扫描，可用 `--outputs-dir outputs/scans/<YYYY-MM>` 指定月份。

## 9. 运行日志与诊断

### 9.1 终端日志

扫描日志格式：`[HH:MM:SS][LEVEL][+elapsed] message`  
回测日志格式：`[scope HH:MM:SS +elapsed] message`

包含：
- 阶段进度（`[1/6]` ~ `[6/6]`）
- SEC 长阶段进度
- 分层过滤诊断（`base_hard` / `quality_or_theme_hard` / `valuation_hard`）
- 输出文件路径
- 结束时三张并行扫描清单按通道的入选股票汇总
- 结束时宽口径研究候选池汇总

### 9.2 网络诊断 JSON

按服务（`alpaca`、`sec`）统计：
- 请求量、状态码分布、重试、异常
- 限速等待次数/耗时
- 缓存命中（`cache_hits`/`cache_misses`）
- 汇总标记：`had_rate_limit_or_network_issue`
- 扫描上下文中的分层漏斗与首因集中度：
  - `scan_context.diagnostics_layer_summary`
  - `scan_context.first_fail_concentration_summary`

### 9.3 前置硬过滤分层

- `base_hard`：交易与可执行性基础门槛（价格/成交额/市值/watchlist/sic 等）
- `quality_or_theme_hard`：财务质量与主题关联门槛（盈利、现金流、杠杆、AI link 等）
- `valuation_hard`：估值与价量风格门槛（估值分位、折价、位置、波动等）

说明：
- 当前代码支持在 `channel_profiles.<channel>` 中覆写更多前置门槛（如 `require_positive_*`、`min_revenue`、`min_net_income`、`max_ps`、`max_pe`），用于拉开 `risk_on / risk_off` 的分流差异。

## 10. 缓存与限速

默认开启本地缓存（目录 `cache/`）：
- Alpaca：assets/snapshots/bars（TTL 可配置）
- SEC：ticker mapping、submissions、companyfacts

SEC 缓存采用**增量更新**机制：
- **submissions**（每个 ~176 KB）：每次扫描都重新拉取（`sec_cache_ttl_submissions_sec`，默认 0 = 始终刷新），作为变更检测器。全量 ~680 个公司约需 2.3 分钟。
- **companyfacts**（每个 ~4 MB，全量 1.9 GB）：只在 submissions 显示有新 filing 且 filing 日期晚于缓存写入时间时才重拉。对于无新 filing 的公司（通常 95%+），4 MB 的 facts 缓存直接命中，不产生网络请求。
- 无需手动删除 `cache/` 即可获取最新基本面数据。

相关参数：
- `alpaca_cache_enabled`
- `alpaca_cache_ttl_assets_sec`
- `alpaca_cache_ttl_snapshots_sec`
- `alpaca_cache_ttl_bars_sec`
- `alpaca_max_requests_per_sec`
- `sec_max_requests_per_sec`
- `sec_cache_ttl_submissions_sec`（默认 0 = 每次刷新）

## 11. 回测（可选）

入口：

```bash
python run_backtest.py --mode historical_replay --scan-config configs/config.risk_off.json
```

常用参数：
- `--mode historical_replay|existing_runs`
- `--outputs-dir`
- `--list-types low_value,industry_trend,momentum,research_pool`
- `--top-n`、`--per-channel-top-n`
- `--start-date`、`--end-date`、`--rebalance-frequency`
- `--replay-max-symbols`、`--replay-asset-status`
- `--entry-price-mode next_open|next_close`
- `--exit-price-mode close|open`
- `--watchlist-history-dir data/watchlist_history`
- `--watchlist-csv-path`：可选 fixed-current candidate pool 覆盖，仅用于需要冻结输入的可重复实验；默认仍读取 scan config 中的 `watchlist_csv_path`。
- `--allow-latest-watchlist-fallback`（默认关闭，避免无快照时引入前视）
- `--disclosure-lookback-days`
- `--enable-perturbation|--no-perturbation`
- `--theme-source rules_proxy|historical_news|latest_scan|zero`

默认输出（`outputs/backtest_<mode>_<UTC>_*`）：
- `*_signals.csv`
- `*_events.csv`
- `*_summary.csv`
- `*_benchmarks.csv`
- `*_segments.csv`
- `*_events_signal_diagnostics.csv`：每个再平衡日、清单、通道、过滤层的输入数、剩余数、剔除数和通过率。
- `*_events_signal_channel_summary.csv`：每个再平衡日、清单、通道的候选数、入选数、入选股票、首要失败原因和 near-miss 原因。
- `*_report.md`
- `*_report_network.json`

`*_events.csv` 中的 `event_status` 用于区分回测事件质量：
- `valid`：入选股票均可计算 forward return。
- `partial_valid`：部分入选股票可计算 forward return。
- `no_signal`：该再平衡日没有任何入选股票，通常表示筛选条件过严或候选池不足。
- `unpriced`：有入选股票，但无法取得有效 forward return，通常与价格数据缺失、窗口过短或退市处理有关。

`*_summary.csv` 和 `*_segments.csv` 会统计 `n_no_signal_events`、`n_unpriced_events`、`n_partial_valid_events`，用于区分“没有选出股票”和“选出股票但无法定价”。

### 11.1 E01 模块化重构基线

正式拆分 `scanner.py/backtest.py` 前，先按固定输入冻结 post-correctness 行为基线。完整协议见
[`docs/refactor_baseline_protocol.md`](docs/archive/experiments/refactor_baseline_protocol.md)。

基线不是重新调参，不允许 promote。核心做法：

1. 复制当前 `data/ai_watchlist.csv` 和 `data/watchlist_history/*.csv` 到 `outputs/` 下的冻结副本；
2. risk_off / risk_on 都用固定 `2023-01-01 → 2026-03-31`、monthly replay、相同冻结 universe；
3. 跑一个固定 seed / 4 candidates / no-perturbation 的 risk_off anchored walk-forward tuner smoke；
4. 用 `scripts/refactor_baseline.py capture` 生成 manifest（输入 hash、deterministic CSV hash、summary/signal contract、tuner folds、network provenance）；
5. 后续纯结构 PR 重跑相同实验，用 `scripts/refactor_baseline.py compare`。出现 `BASELINE_MISMATCH` 必须先解释，不能直接刷新 baseline。

为支持冻结输入，backtest/tuner 增加可选的 `--watchlist-csv-path` 和
`--watchlist-history-dir`。默认值不变，日常扫描/回测行为不受影响。

## 12. 参数调优（自动化）

调参输入：
- `configs/tuner.param_space.json`：参数轴定义（`path` + `values`）
- `configs/tuner.param_space.3layer.json`：三层过滤专用参数轴，覆盖流动性、通道级估值分位、通道级 FCF yield 和动量成交额门槛。

生产评价口径：
- `--list-types` 控制回测输出哪些清单。
- `--primary-list-types` 控制哪些清单参与候选参数评分和护栏判断，默认 `low_value`。
- `industry_trend`、`momentum`、`research_pool` 默认只作为辅助诊断，不决定生产参数是否通过。

核心约束参数：
- `--min-total-valid-events`：候选参数整体最少有效事件数。
- `--min-window-valid-events`：每个回测窗口最少有效事件数。
- `--coverage-ratio-floor`：有效事件数占总事件数的下限。
- `--min-strict-total-valid-events`：当同时评估 `research_pool` 时，三张并行扫描清单的最少有效事件数。
- `--strict-coverage-ratio-floor`：当同时评估 `research_pool` 时，三张并行扫描清单覆盖率下限。
- `--min-strict-avg-win-rate`：当同时评估 `research_pool` 时，三张并行扫描清单平均胜率下限。
- `--max-acceptable-drawdown`：最大可接受回撤，超过后候选失败。
- `--min-avg-return`：平均绝对收益下限，默认 `0.0`。
- `--min-avg-excess-vs-qqq`：平均相对 QQQ 超额收益下限，默认 `0.0`。
- `--min-avg-win-rate`：平均胜率下限，默认 `0.52`。
- `--min-positive-window-score-ratio`：综合得分为正的窗口比例下限，默认 `0.5`。
- `--min-positive-excess-window-ratio`：相对 QQQ 超额收益为正的窗口比例下限，默认 `0.5`。
- `--max-empty-window-ratio`：无有效信号窗口比例上限，默认 `0.25`。
- `--negative-return-penalty-weight`、`--negative-excess-penalty-weight`、`--low-win-rate-penalty-weight`、`--positive-window-penalty-weight`、`--positive-excess-window-penalty-weight`、`--empty-window-penalty-weight`：未达到收益、超额、胜率、正窗口比例、正超额窗口比例、空窗口比例要求时的惩罚权重。

调参输出（默认在 `outputs/`）：
- `tuning_<UTC>_results.csv`：每个候选参数组的评分与约束结果
- `tuning_<UTC>_report.md`：Top 候选与三配置选型说明
- `tuning_<UTC>_summary.json`：本次调参摘要（run id / picks / 文件路径）

`results.csv` 的关键分层字段：
- `strict_total_valid_events`、`strict_coverage_ratio`：三张并行扫描清单（`low_value`、`industry_trend`、`momentum`）的有效事件和覆盖率。
- `research_pool_total_valid_events`、`research_pool_coverage_ratio`、`research_pool_avg_excess_vs_qqq`：研究池的有效事件、覆盖率和相对 QQQ 超额。
- `coverage_ratio`、`avg_return`、`avg_excess_vs_qqq`：默认代表 `--primary-list-types` 指定的生产评价清单；当前默认是 `low_value`。

near-miss 诊断：
- `top_first_fail` 表示按过滤链顺序首次失败的条件。
- `top_near_miss` 表示“如果只放开这一个条件，本来可以通过其它条件”的主要瓶颈。
- 当 `top_first_fail` 和 `top_near_miss` 不一致时，应优先参考 `top_near_miss` 判断最值得调的阈值。

推荐运行频率：
- 生产扫描：可日内多次
- watchlist 刷新：每周一次（或ETF有明显变动时）
- 参数调优：每周一次或双周一次（与生产扫描解耦）

建议上线流程：
1. 先跑 `scripts/tune_parameters.py` 生成新参数。
2. 审阅 `tuning_*_report.md` 与 `tuning_*_results.csv`。
3. 使用新参数运行 `run_scan.py`，确认输出质量后再投入日常使用。

## 13. 工具脚本参考

### 13.1 `scripts/observation_scan.py` —— 双风格观察扫描（研究/历史工具）

研究/历史工具：依次运行 `risk_off` 与 `risk_on` 两个档案的完整扫描并输出对照摘要。
`risk_on` 不在生产路径（生产入口为 `config.production.json`）；该工具仅用于历史观察与研究。

```bash
# 标准（两风格全量扫描）
.venv/bin/python scripts/observation_scan.py

# 限制标的数（快速试验）
.venv/bin/python scripts/observation_scan.py --max-symbols 100

# 仅打印最近一次扫描的观察摘要（不重跑）
.venv/bin/python scripts/observation_scan.py --skip-scan
```

每次扫描自动归档 watchlist 快照到 `data/watchlist_history/`（用于 PIT 回测）。观察指标与审查触发条件见 `docs/archive/experiments/two_style_observation_protocol.md`。

### 13.2 `scripts/refresh_ai_watchlist.py` —— 刷新 ETF 持仓 watchlist

```bash
# 正式刷新（安全增量合并 + 自动归档快照）
python scripts/refresh_ai_watchlist.py --config configs/config.production.json --output data/ai_watchlist.csv

# 预演：抓取 + 合并统计 + 新增行预览，不写任何文件
python scripts/refresh_ai_watchlist.py --config configs/config.production.json --dry-run

# 显式清理已掉出 ETF 前 N 大持仓的历史 ETF 行（SRC:*/ai_smallcap/手工行仍保留）
python scripts/refresh_ai_watchlist.py --config configs/config.production.json --prune-dropped-etf-rows

# 跳过 CIK 自动换码/退市清理（默认开启）
python scripts/refresh_ai_watchlist.py --config configs/config.production.json --no-reconcile-corporate-actions
```

从 ETF 持仓页面抓取标的并集，并通过 `merge_refreshed_watchlist` **安全增量合并**进现有
`data/ai_watchlist.csv`：更新已有 ETF 持仓、新增新发现的成分股，同时严格保留 `SRC:MANUAL`
等 `SRC:*` 来源行、整个 `ai_smallcap` 层与用户 `enabled=0` 覆盖；`SRC:*` 标记不计入
`etf_count`。默认保留已掉出 ETF 持仓的历史纯 ETF 行（加法模式），仅 `--prune-dropped-etf-rows`
显式开启裁剪。若 ETF 抓取整体失败返回 0 行且现有文件非空，脚本打印警告并保持原文件不变。
非 `--dry-run` 且输出为 `cfg.watchlist_csv_path` 时，写盘后自动调用
`archive_watchlist_snapshot` 归档到 `data/watchlist_history/`（`--no-archive` 跳过）。

**CIK 自动换码迁移与退市清理（默认开启）**：合并后调用
`reconcile_watchlist_corporate_actions`——凡在 SEC `company_tickers.json` 中消失（换名/换码）
或 Alpaca 非 active 的标的，按其历史 CIK 查找新的有效普通股代码并自动迁移
（`old -> new`，保留 bucket、`SRC:*`、`enabled`；迁移落点若已存在则折叠合并 `etfs`）；
无有效替代代码的退市股剔除并打印 `reason`。同一报告的换码/退市会同步进
`data/ai_smallcap_manual.csv`（`--manual-seed-csv` 可指定路径；`--dry-run` 下不写盘），
避免未来的 smallcap 重建再次注入已退休代码。SEC 映射不可用（无 `SEC_USER_AGENT` 或网络
异常）时打印警告并优雅跳过；Alpaca 凭证不可用时仅按 SEC + 本地 `cache/` 历史映射对账。
运行顺序建议：refresh watchlist → smallcap builder → scan。

**建议刷新节奏**：每月一次（可固定在每月第一个周末）；3/6/9/12 月（指数季度重构于第三个周五之后生效）的那次顺延到重构后几天；增删 ETF 源、发现热门新股不在池中、或开启新的前瞻观察窗口之前，按需额外刷新。无需更频繁——ETF 成分为低频变动，频繁刷新只会积累重复快照；单次刷新约 20 秒，正式刷新前可先用 `--dry-run` 零写入预演。

### 13.3 `scripts/build_smallcap_universe.py` —— 构建小盘研究层

```bash
python scripts/build_smallcap_universe.py --config configs/config.production.json
```

合并 Nasdaq 筛选、Yahoo 热榜和 `data/ai_smallcap_manual.csv` 到 `ai_smallcap` bucket。幂等重建。运行顺序：refresh watchlist → smallcap builder → scan。

### 13.4 `scripts/tune_parameters.py` —— 参数调优

```bash
# 本地执行
python scripts/tune_parameters.py \
  --base-config configs/config.risk_off.json \
  --param-space configs/tuner.param_space.json \
  --max-candidates 36

# Modal 云并行执行（每候选一个容器，--executor modal）
python scripts/tune_parameters.py \
  --base-config configs/config.risk_on.json \
  --param-space configs/tuner.param_space.momentum.json \
  --max-candidates 80 --executor modal
```

详见 §12（参数调优）。`--executor modal` 需要已配置 Modal（见 `scripts/modal_executor.py`）。
默认不会覆盖生产配置；需要晋级时显式加 `--promote`，且只能写回与 `--base-config` 同一 style。
`--allow-latest-watchlist-fallback` 默认关闭；显式开启仅用于研究（会引入前视成分并打印警告）。

### 13.5 `scripts/calibrate_thresholds.py` —— 产出量校准

```bash
python scripts/calibrate_thresholds.py --base-config configs/config.risk_off.json
```

读取最近一次扫描的诊断文件，检查三张清单的行数是否落在目标区间（默认 8-15 行），生成 `conservative` / `production` / `aggressive` 三档配置文件。纯本地操作，不跑回测。

### 13.6 `scripts/modal_executor.py` —— Modal 云执行器

tune_parameters 的 `--executor modal` 选项的后端。每个候选在独立 Modal 容器内执行完整回测，评分逻辑在本地。需要 Modal Volume `ai-scanner-cache`（包含 SEC 缓存）和 `.env` 中的 API 密钥。

### 13.7 `scripts/phase4_validation.py` —— 体系级验证

```bash
.venv/bin/modal run scripts/phase4_validation.py
```

将全部生产配置在 Modal 三容器并行回放（`--executor` 的体系级版本），拉回 events/benchmarks/segments 用于组合分析。主要用于架构级验证（如两风格对比）。

### 13.8 `scripts/audit_gap12_regression.py` —— 财务口径回归审计

```bash
python scripts/audit_gap12_regression.py --config configs/config.risk_off.json
```

对比 baseline 与新版本的 gap-12 财务指标计算结果，用于验证数据管道变更后是否引入回归。

### 13.9 `scripts/build_due_diligence_cards.py` —— 尽调卡片

从最新扫描结果生成每只入选股票的尽调卡片（含风险标签、估值指标、AI 关联度等），输出为结构化格式。

### 13.10 `scripts/build_investment_list.py` —— 投资清单

从最新扫描结果生成最终投资清单（含综合风险标签），基于 Low-Value + Research Pool 合并输出。

### 13.11 `scripts/validate_small_scale.py` —— 小规模验证

```bash
python scripts/validate_small_scale.py --config configs/config.production.json --max-symbols 100
```

用少量标的快速验证扫描管线（引擎/配置/数据/输出列）是否正常，适合部署前冒烟。

### 13.12 `scripts/validate_ttm_population.py` —— 全总体数据质量门槛（周检）

```bash
.venv/bin/python scripts/validate_ttm_population.py
```

对 watchlist 全部 ~680 家公司验证 7 个流量家族（revenue/NI/OCF/capex/EBIT/D&A/利息）
的 TTM 重建：I1（4 季度之和=年报）+ I2（推导值 vs 申报方自报离散值）。PASS 条件：
I2=0 且运作窗口违反率 <1%。输出逐公司覆盖矩阵（`*_coverage.csv`，4,760 行）。
**实盘试点协议的周检门槛：连续 2 周 FAIL 暂停新开仓。**

### 13.13 `scripts/generate_trade_plan.py` —— 生成选股快速参考（兼容名 trade_plan）

```bash
.venv/bin/python scripts/generate_trade_plan.py --capital 100000
# 可选：--risk-on-alloc / --risk-off-alloc（观察镜头，非资金分割）
#       --max-position-pct 0.10 --max-positions-per-sleeve 10 --cash-buffer-pct 0.10
#       --include-smallcap（默认关闭：ai_smallcap 为辅线观察层，不进交易计划）
```

从最新双风格扫描生成供人工复核的快速参考摘要（`outputs/trade_plan_<UTC>.md/.csv`）；**两风格观察期工具，当前生产主路径不使用**。历史文件名 `trade_plan` 为兼容保留；脚本**不连接券商、不读取真实持仓、不生成订单、不自动交易**。参考摘要只接受带 `Config:` 头、时间戳可解析且足够新鲜的一对报告；默认要求最新报告 ≤12 小时、两风格时间差 ≤6 小时，拒绝用旧报告补位：
排序规则：low_value 与 momentum 的 composite 出自不同权重向量、量纲不可直接比较
（2026-10-02 中位数 sweep 后 momentum ~1.2-1.3 vs low_value ~0.6-0.8），袖珍选择按
**各清单内、按通道分组的百分位名次（list_pct）** 排序——最佳 keep 与最佳 momentum
并列 1.0 公平竞争，各清单内部排序质量（权重 sweep 优化的对象）保持不变；置信度取
标的两清单最高档（keep+momentum 双入选不会被代表行降档）。
分层→参考权重图例、双风格合并候选（置信度累加，单标的参考权重 ≤10%）、QQQ 熔断器状态、
基线预期（诚实数字含 t 值）。风格识别以报告头 `Config:` 行为准。
QQQ < SMA200 时按 live pilot 规则不生成“新开仓参考名单”，不能用 `--allow-no-breaker` 绕过。
只有熔断器数据不可用/陈旧（>4 天）时，才允许用 `--allow-no-breaker` 显式绕过数据可用性检查
（报告打标）；全部仓位触及单仓上限时，未部署部分保留现金并在报告中单独列示。

### 13.14 `scripts/ic_analysis.py` —— 截面 IC 分析

```bash
.venv/bin/python scripts/ic_analysis.py \
  --dataset outputs/weight_dataset_risk_off_v2.csv \
  --scan-config configs/config.risk_off.json
```

对幸存者数据集计算 composite 与各维度对前向收益的 Spearman IC（按日期聚合、t 检验、
分年/分状态/分维度）。用于诊断哪些维度有排名力。

### 13.15 `scripts/extract_weight_dataset.py` —— 幸存者数据集提取

```bash
.venv/bin/python scripts/extract_weight_dataset.py \
  --scan-config configs/config.risk_off.json --start-date 2021-01-01 \
  --output outputs/weight_dataset_risk_off_v2.csv
```

复用回测 PIT 基础设施，把每个再平衡日的全部硬门幸存者 + 完整指标 + 20/60/120d
前向收益落盘（约 5 万行）。是权重扫描与 IC 分析的输入。零 Modal 成本。
`--allow-latest-watchlist-fallback` 默认关闭（与回测一致）；显式开启仅用于研究，
产物元数据 `watchlist_source` 如实记录成分来源（含前视警告）。

### 13.16 `scripts/sweep_score_weights.py` —— score_weights 离线扫描

```bash
.venv/bin/python scripts/sweep_score_weights.py \
  --dataset outputs/weight_dataset_risk_off_v2.csv \
  --scan-config configs/config.risk_off.json --n-candidates 1000
```

预计算归一化矩阵后对权重候选做纯线代评分（train/valid 分割防过拟合）。
2026-09-26 结论为阴性（保留基线权重），脚本保留用于复验。

### 13.17 `scripts/apply_consensus_weights.py` / `watch_tuning_results.py`

- `apply_consensus_weights.py`：把权重扫描结论写入生产配置（含生效值验证）。
- `watch_tuning_results.py`：Modal 调参任务的结果看护（进程退出即备份产物，防丢失）。

### 13.18 多主题工具链（docs/multi_theme_expansion.md）

```bash
# ① 主题底单：抓取主题 ETF 持仓 + 影子体检（漏斗 autopsy，不动生产）
.venv/bin/python scripts/build_theme_universe.py            # 全部主题
.venv/bin/python scripts/build_theme_universe.py --theme nuclear

# ② 生成/重新生成主题扫描配置（configs/config.theme.<name>.json ×5）
.venv/bin/python scripts/generate_theme_configs.py

# ③ 运行主题扫描（与 AI 扫描完全同构：scored 架构、三清单、QQQ 熔断）
.venv/bin/python run_scan.py --config configs/config.theme.nuclear.json
```

主题注册表：`configs/theme_universe.json`（源 ETF/基准篮/关键词组/主题分门槛）。
当前主题：nuclear / quantum / biotech / rare_earth / critical_minerals。
theme_link = 0.40×主题ETF共识 + 0.15×主题基准联动 + 0.10×backlog（披露组件
权重 0——SEC submissions 无业务描述文本，见 §5.3；文本源修复后重验证）。
主题扫描**不归档** watchlist 快照（`archive_watchlist_snapshots=false`），不进入
AI 的 PIT 序列。阶段 3（试点接入）前的校准积压见设计文档。

### 13.19 `scripts/daily_run.py` —— 历史观察与纸面 cohort 入口

```bash
.venv/bin/python scripts/daily_run.py  # 美国市场工作日：三套观察流；周五冻结周度 paper cohort
.venv/bin/python scripts/daily_run.py --generate-trade-plan --capital N  # 需要快速参考时显式生成
.venv/bin/python scripts/daily_run.py --skip-scan --evaluate  # 只跑 cohort 结算
```

按星期自动调度（详见 §15 与 `docs/theme_observation_protocol.md`）：
- 业务日期按 **America/New_York** 计算（可用 `--run-date YYYY-MM-DD` 做确定性覆盖）
- **工作日**：AI 双风格扫描 + 五主题/Venture observation；日度 theme/venture observation 默认不写 cohort
- **周一额外**：数据质量门槛（validate_ttm_population）+ 主题篮子刷新 + Venture 底单重建
- **周五额外**：冻结本周唯一 theme/venture paper cohort（first-freeze-wins）+ 结算已成熟 cohort
- 周末仅 `--evaluate` 可用（按美国市场业务日期）
- 扫描完成后自动跑左侧名单资金流（`flow_tracker.py`，`--skip-flow` 跳过）
- **不会每日自动生成 trade plan**；它只是完整报告的人工快速参考，需要时显式传 `--generate-trade-plan`
- 参考摘要不连接券商、不读取历史/当前持仓、不下单；`--capital` 只用于把模型权重换算成便于阅读的参考名义金额
- 显式生成参考摘要时，本次 AI 双风格扫描失败会 fail-closed；周一若数据质量周检失败也不会生成新的参考摘要

### 13.20 `scripts/flow_tracker.py` —— 左侧名单大单流统计

```bash
.venv/bin/python scripts/flow_tracker.py --auto-left-side --days 8
.venv/bin/python scripts/flow_tracker.py --symbols CRDO,VST --days 8
```

对给定标的回填 SIP 逐笔成交（按日缓存到 `data/flow/`，可续跑），输出
$100K/$1M 大单买方主动性（tick rule 近似）、场外占比与 3 日价格联合判定
（`accumulate_confirm` / `accumulate_unconfirmed` / `distribute` / `mixed`）。
定位是注释层（不进选股闸门）；单日流向是噪声，以多日聚合为准。
- runner 调度/结果摘要日志：`.debug_logs/daily_YYYYMMDD.log`；子进程完整输出仍直接写控制台

### 13.21 `scripts/audit_nonop_gain_screen.py` —— 非经营利得季度审计（只读）

```bash
python scripts/audit_nonop_gain_screen.py --cache-dir cache
```

每个财报季结束后运行：只读扫描本地 SEC 缓存（零网络、零扫描/报告副作用），用
TTM 净利率−经营利润率裂口与最新单季 `NonoperatingIncomeExpense / 营收` 尖峰
（≥25% 且 ≥$200M）两条透镜列出非经营投资利得 / 税务扭曲候选，并标注处置类利得
冲减。新命中进入人工复核队列，永不直接晋升为生产阈值（AGENTS.md §8）。
可选 `--output-json <path>` 输出命中明细；阈值可用 `--min-ttm-gap` /
`--min-quarterly-ratio` / `--min-quarterly-abs` 覆盖。

### 13.22 `scripts/audit_universe_coverage.py` —— 选股底单基准覆盖率审计（默认离线）

```bash
python scripts/audit_universe_coverage.py \
  --watchlist data/ai_watchlist.csv \
  --benchmark data/benchmarks/sp500_202610.csv:SP500 \
  --benchmark data/benchmarks/nasdaq100_202610.csv:NASDAQ100
```

对比本地选股底单 `data/ai_watchlist.csv`（当前 890 行 / 749 只独立股票，含 `SRC:MANUAL` 手工补充）与 `data/benchmarks/` 下的 S&P 500 / Nasdaq-100 成分快照，统计覆盖率并按基准顺序输出缺失标的列表（默认只读离线；显式传入 `--fetch --fetch-ym YYYY-MM` 时才联网刷新基准快照）。

### 13.23 `scripts/intraday_watch.py` —— 盘中监控（只读）

```bash
# 默认：监控最新日报中列出的全部股票（Priority Review + Offense + Secondary Radar）+ 临时 Entry 影子
python scripts/intraday_watch.py

# 更宽范围
python scripts/intraday_watch.py --scope attention   # 所有 watch/priority 状态（约百只）
python scripts/intraday_watch.py --scope all         # 全决策池（较慢，约 1 分钟）
python scripts/intraday_watch.py --symbols ADI,CTAS  # 自定义名单

# 盘中每 5 分钟刷新 + 保存 markdown 快照
python scripts/intraday_watch.py --poll 300 --save
```

只读监控工具：只刷新价格（Alpaca snapshots + 日线），输出 现价 / 涨跌 / vs SMA50·SMA200 / 52 周回撤·位置 / 20d·60d 收益 / 告警标记（`S50↓` 跌破 SMA50、`S50✖` 当日下穿、`EXT` 偏离 SMA200 >60%、`HI` 距 52 周高 ≤3%、`LO` 处于 52 周低位、`MOVE` 单日 |涨跌| ≥3%、`PE` 财报窗口）。**不写入决策快照、不改变 Action List**——官方决策保持日级与不可变；缓存被强制关闭（`cache_enabled=False`）以保证盘中拿到最新价。`--scope report` 默认覆盖日报全部列出标的名（`--include-weekly` 可并入周报）。

**临时 Entry 影子（默认开启，`--no-shadow` 关闭）**：把当前价当作"临时收盘价"，复用生产 Entry v2 构建器与 Action 映射，对名单重算 Entry State/Score，并列出翻转的门（如 `overextension:PASS→BLOCK`）。Quality 沿用最新快照（基本面不随盘中变化）。该影子**明确是临时/未验证结果，不是决策**，也不会写入任何快照；仅用于盘中判断"如果现在收盘，名单会怎么变"。收起该功能用 `--no-shadow`。完整能力说明与安全边界见 `docs/intraday_watch.md`。

盘中表格同时显示 IEX 价格来源、时间、年龄及不可用原因。涨跌和技术指标使用同一拆股口径。默认只对同一常规交易日内、报价年龄不超过 180 秒且个股与 QQQ 时差不超过 120 秒的观测计算影子。盘中预览使用相同规则。 [盘中报价规则](docs/intraday_watch.md#3-数据与计算)

### 13.24 v1.3.0 名单状态与中短线复核

| 工具 | 用途 |
|---|---|
| `scripts/decision_status.py` | 查看正式 SIP 名单的期望交易日、实际交易日、首次可读时间和失败原因。 |
| `scripts/render_intraday_preview.py` | 生成带 IEX 标记的临时日报、周报和详报。 |
| `scripts/swing_review.py` | 复算收盘形态，或用下一交易日的报价观测生成开盘复核卡。 |
| `scripts/review_swing_coverage.py` | 核对归档的财务与三源发现池覆盖，或从冻结输入重放中线视图。 |
| `scripts/forward_observations.py` | 导入正式回执、登记人工选择和纸面路径、汇总到期结果。 |
| `scripts/evaluate_swing_experiment.py` | 事先冻结等待、退出和排序协议，接入独立价格标签结算。 |

运行命令、配置和字段解释见 [中短线选股与复核手册](docs/swing_trading_user_guide.md)。

### 13.25 美股四时段发现与冻结回放（研究）

从 v2.2.0 起，可按手册保存 `outputs/session-settings.json`，用 `.venv/bin/python scripts/run_session_operation.py --enable` 启动一次采集。原报告首页按美东交易日历推荐所选行情源的当前时段报告。没有当前有效报告时显示等待状态、最近有效报告的时段与时间，正式榜仍可直接打开。 [首次配置和定时运行](docs/us_equities_23h_operations.md#保存一次设置平时打开原首页) · [v2.2.0 发布说明](docs/releases/v2.2.0.md)

正式收盘名单仍使用完成交易的 SIP 日线。下面的独立入口读取冻结的行情、财务及证券身份证据，不改变正式名单或调度。模式 `auto` 由证据的时点识别时段，不表示自动在线下载。

```bash
.venv/bin/python run_scan.py --config configs/config.production.json --market-session auto \
  --session-discovery-version v1 \
  --session-market-evidence /path/to/market.json --session-cross-section /path/to/inputs.json \
  --session-output-root outputs/session_decisions
.venv/bin/python scripts/intraday_watch.py --scope discovery --session-root outputs/session_decisions
```

输出含时段 Top-15、相同决策的详报、波段复核和覆盖缺口。也可用 `scripts/export_reading_reports.py --session-root outputs/session_decisions` 一次性导出指定目录的时段报告、榜外发现和个人复核。笔记绑定原快照，时段提醒与正式提醒分开。 [运行与恢复手册](docs/us_equities_23h_operations.md) · [四时段实施检查点](docs/agent_specs/us_equities_23h_progress_20261207.md)

冻结回放也可用 `--session-discovery-version v2` 同时研究开场跳空和时段内走势。独立打开该次生成的 `daily.html`，或用 `decision_status.py --session-root <回放根> --json` 查看 `historical_replays`。 [v2 参数和回放命令](docs/us_equities_23h_operations.md#归档和首次触发复算)

四时段功能是可选研究功能，不要求修改原正式命令或启用定时任务。已有盘前、常规盘和夜盘的同一时段内发布证据。盘后目前只验证了真实行情的事后读取至报告。不要将这些小样解读为全市场实时覆盖或稳定收益增量。[研究版交接](docs/agent_specs/us_equities_23h_handoff_20261207.md) · [v2.1.0 发布说明](docs/releases/v2.1.0.md)

## 14. 说明与限制

- 本轮修改与使用影响：[统一使用说明](docs/changes_and_usage_20261106.md)（正式SIP的时间窗口、IEX监控、缓存/旧快照、研究结果与交付范围）。

- 最新审查收尾：[五项审查问题修复与验收](docs/review_followup_20261106/report.md)（1,363项测试；120日合法样本恢复，缓存/配置复用/外部CLI修复；原策略参数保留）。

- 最新验收：[SIP收盘名单、IEX盘中来源与日期修复重算](docs/sip_eod_migration_20261106/report.md)（全池726份决策、日报/周报各15名；长期及压力期评估和归因已重做，原始冻结证据保持不变）。

- 迁移前补充验收：[逐层归因、行业/证券集中度、成本与QQQ目标澄清](docs/review_20261106/same_day_backtest/completion/report.md)（已补齐实施方案D/E缺项；不穷举参数，保留原候选拒绝结论；受日期修复影响的数值以最新验收为准）。

- 迁移前实施结果：[2016—2026跨周期Top-15回测与最小改进验收](docs/review_20261106/same_day_backtest/report.md)（infi前台、smoke先行；唯一候选未通过，生产排序默认值保留）。

- 已执行的实施方案：[长期选股回测与最小改进](docs/review_20261106/implementation_review_plan.md)（结果见上方验收报告）。

- 历史精简计划：[当日改进与回测验收](docs/review_20261106/same_day_backtest_plan.md)（保留原计划，实验结果以最新验收报告为准）。

- 完整研发计划：[选股能力提升、阈值审查与效果评估总方案](docs/review_20261106/selection_capability_master_plan.md)（研究计划，覆盖财务/量价阈值、回测、Top-15和前瞻人工验证；不代表已完成实验）。

- Top-15 后续研究：[改进顺序与完整使用验证方案](docs/review_20261106/top15_improvement_and_validation_protocol.md)（方案草案，覆盖名单、纸面使用和人工增量三层）。

- 最新专项审查：[2026-11-06 计算、逻辑与优化建议](docs/review_20261106/README.md)；[修复、四项优化与四项专项验收](docs/review_20261106/implementation_and_validation.md)（含离线工具、冻结研究证据和缓存/版本迁移说明）。

- 当前代码审查与修复记录：[问题、修复建议与验收条件](docs/code_review_and_repair_handoff_20261018.md)（交接基线）及 [修复结果与复验记录](docs/code_review_repair_results_20261018.md)（R03–R05 已复验通过；完整测试 1188 项通过）。
- 设计、逻辑与计算审查记录：[2026-10-03 问题清单与优化建议](docs/archive/experiments/design_and_calculation_review_20261003.md)（含复现证据、优先级和修复验收条件；记录不代表问题已修复）。
- 模块重构方案：[2026-10-03 拆分边界与渐进迁移计划](docs/archive/experiments/modular_refactoring_plan_20261003.md)（含公共计算契约、依赖方向、兼容迁移和验收标准；方案尚未实施）。
- 本项目用于研究与筛选，不构成投资建议。
- 历史回测为工程近似，不等价于完整 PIT 学术数据库回测。
- ETF 持仓抓取依赖第三方页面结构，建议定期抽检 watchlist 刷新结果。
- 配置扩展建议遵循：
  1. 在 `ScanConfig` 增加字段
  2. 在 `resolve_channel_profile` 接入通道覆盖
  3. 在过滤步骤或打分逻辑中显式使用
  4. 同步更新本 README

## 15. 历史实盘试点流程（当前非主路线）

> **状态：暂停作为产品主路线。** `docs/live_pilot_protocol.md` 保留为历史研究协议和
> 人工交易参考，但 2026-10-10 起不再驱动研发优先级。当前项目首先建设
> Company Quality / Entry Quality / Action List / Detailed Report。不要据此新增自动下单、
> account-NAV、仓位优化或自动调仓功能。
>
> 下面命令仍可用于兼容的观察 / 人工复核工作流。

日常观察运行：

```bash
.venv/bin/python scripts/daily_run.py
```

按 America/New_York 业务日期自动执行：工作日跑 AI 双风格 + 五主题 + Venture 三套 observation；
周一额外跑数据质量门槛 + 主题篮子刷新 + venture 三层底单重建；周五冻结本周唯一
theme/venture paper cohort，并结算已经成熟的 120d cohort。
**trade plan 是人工快速参考，不是自动交易任务。** 需要把完整扫描压缩成简表时显式生成：

```bash
.venv/bin/python scripts/daily_run.py --generate-trade-plan --capital 100000
```

可选参数：`--evaluate`（非周五强制结算）、`--skip-scan`（跳过扫描只跑维护）、
`--skip-flow`（跳过资金流注释层）。

手动分步命令（与 daily_run.py 等价）：

```bash
# ① 每周：双风格观察扫描（信号源，自动归档 PIT 快照）
.venv/bin/python scripts/observation_scan.py

# ② 每周：数据质量门槛（必须 PASS；连续 FAIL 暂停开仓）
.venv/bin/python scripts/validate_ttm_population.py

# ③ 可选：把完整双风格扫描压缩成便于人工阅读的快速参考
.venv/bin/python scripts/generate_trade_plan.py --capital 100000

# ④ 人工复核并自行决策
#    trade_plan 只是参考摘要：不连接券商、不读取持仓、不生成订单、不自动交易。
#    次日开盘、参考权重、财报窗口、止损和 QQQ<SMA200 等字段仅用于展示预注册研究/
#    人工执行协议的上下文，是否交易及如何执行完全由用户自行决定。

# ⑤ 五主题 + Venture sleeve（P0 纸面观察，互不阻塞）
.venv/bin/python scripts/theme_observation_scan.py                   # 日度 observation，不归档 cohort
.venv/bin/python scripts/theme_observation_scan.py --sleeve venture # Venture observation
.venv/bin/python scripts/theme_observation_scan.py --archive-cohort # 周五冻结本周 theme cohort
.venv/bin/python scripts/theme_observation_scan.py --sleeve venture --archive-cohort
.venv/bin/python scripts/theme_observation_scan.py --evaluate       # 结算成熟 cohort
```

输出示例（`trade_plan_*.md` 核心段）：

```
- 熔断器: QQQ close=744.44 vs SMA200=665.55 → trend_ok=True
- 总资金: $100,000 | 可部署 90%（现金缓冲 10%）| 单仓上限 10%
- 持有期: 120 个交易日（分批滚动，每月一个新 cohort）

## 双风格合并仓（两风格同时选中，置信度最高）（7 个仓位）
| MU | ...momentum(watch_for_pullback)... | 9.0% | 9,000 |
| QCOM | ...momentum(research_now)... | 9.0% | 9,000 |
...
### risk_off 独有（3 个仓位）
| CHKP | low_value | keep | 4.5% | 4,500 |   ← 20-F 年报申报者，数据滞后 ~9 个月（已知）
```

参考协议（用于人工复核和研究记录，不是程序交易指令）：
- drop/left_side_watch、watch/theme_only 的权重规则是参考分层语义；
- 跳空、熔断、止损等规则用于解释研究/人工交易协议，程序不会自动执行；
- theme/venture paper cohort 每周五 first-freeze 一次；成熟后记录 15bps/side 成本后的绝对收益、vs QQQ 超额与 vs 注册主题篮超额；
- 阶段评估由人工根据协议复核。

历史基线（Phase 4R v2，2023-2026，诚实数字）：risk_on low_value 120d 超额
+4.94pp/期（t=1.82 未达显著）、momentum +1.16pp（t=0.53）；risk_off 持仓期
-3.89pp（t=-2.86，职责=熔断保护+绝对收益）。截面排名 IC t=3~7（已验证）。
完整语义见 `outputs/performance_final_verified.md`。
