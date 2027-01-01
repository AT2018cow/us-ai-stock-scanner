# 中短线选股与复核手册

用日报决定先研究谁，用详报核对证据，在「我的研究」记录判断与下次复核条件。需要继续跟踪盘中价格或开展可追溯的纸面比较时，再使用相应工具。

## v2.6.0 阅读速查

| | 每日点报告 Daily Snapshot | 区间线报告 Trend Review |
|---|---|---|
| 文件 | `daily.html` | `weekly.html` |
| 阅读目的 | 查看当期质量、估值、价格结构和风险 | 查看持续强势、进出名单、行业及遗漏情况 |
| 时间范围 | 单个收盘时点，保留 20D 等当期指标 | 截至该日最近 5、20、60 或 120 个交易日 |
| 正式名单 | Action List 展示每日名单 | Official weekly review 展示本期周度名单，变化统计使用每日名单 |
| 更新频率 | 每次正式收盘报告导出时 | 与日报同步，无需单独设置周末任务 |

**升级已有安装**。更新源码后，在项目根目录执行 `.venv/bin/python -m pip install -e .`。继续使用原生产配置和每日调度。**旧 HTML 必须重新导出才能使用统一卡片和跨栏导航。** 已下载或分享的旧文件需用新导出的副本替换。立即刷新最近一期用 `.venv/bin/python scripts/export_reading_reports.py`，要更新所有可用历史页面则追加 `--include-history`。两者都从已有决策归档生成，无需重新扫描或下载行情。

## 每天从同一个首页看报告

在浏览器打开并收藏 `outputs/reports/index.html`。首页显示最近发布的美股交易日、上期以来的进出名单，以及专题筛选和下行研究状态。

- **跟踪与个人复核**使用当期正式日报，可设置每次先读的股票数量。想知道某家公司为何入榜或落榜，可直接搜索代码，查看当期判断和归档证据。
- **发现新机会**在相同阅读名额下，最多用三个稳定留存股的阅读位展示新晋优先复核股。展开**超出本次阅读预算**或**正式跟踪日报全名单**可回看其余股票。选**全部变化**可查两期之间可核验的变化。
- **阅读日报**和**阅读周报**打开正式名单的阅读副本。在股票卡片里展开 **Full Report · 股票代码**，即可在当前页查看详报。首页下方可按日期回看已导出的报告。

报告文件布局见[阅读目录说明](../outputs/reports/README.md)，快照、缓存和研究数据的用途见[输出目录说明](../outputs/README.md)。

### 每日点报告 Daily Snapshot

打开 **阅读日报**。英文日报只展示当期判断。页首为正式 SIP 交易日、决策池规模、市场环境和正式名单数量。页首下方直接显示各栏目标题，默认收起。点击标题展开或收起，可同时打开多个栏目。收起父栏目后再展开，已打开的个股仍保持展开。

- **Momentum Watch** 展示强势股。手机端首行是排名、代码、评级与 20 日涨幅，次行是估值分（Val）、入场分（Entry）和入场状态。形态和交叉标签紧随其后。点行查看收盘价、均线位置、60 日收益、相对 QQQ 强度、正式判断和未通过的检查。仅供研究，不代表就绪。
- **Action List** 沿用正式顺序。展开后各行动分组默认打开，点分组标题可单独收起。点股票行查看判断，再展开 Full Report 查看详报。Entry 数字为入场分，字母为公司质量等级。**Grace retention** 表示稳定规则暂时保留该股票，须核对当前状态。展开可看支持理由、风险、财务质量、价格结构和下次复核条件。分数沿用原量纲，不是上涨概率。N/A 表示缺少相应证据。
- **Off-List Priority** 收录已达到 Priority Review 条件但不在当日日榜的全部股票，包括同时进入 Growth Leaders 的股票。按全池优先级排列，超过 15 只可展开余项。只有确认归档上限和回放结果时才显示容量已满。Selection reason unavailable 表示未能核实原因。
- **Research Watch** 包含归档中的 Growth Leaders、Secondary Watch 和 Topic Screens。Growth 综合质量、营收增长和相对强度，Secondary 保留原 B 级就绪组。各栏可重叠，交集提示只相对点名的栏目，例如 outside Momentum Watch 仍可能属于榜外优先复核。
- **Company Report** 是独立个股页，也是日报中 **Full Report** 的内容。展开 **Scorecard, checks & original evidence** 核对完整评分、门槛表和原始来源。
- **Downside Research** 为独立下行研究。留意无候选与数据不可用的区别。其余专题和 **Coverage & methodology** 可按需展开。

**读懂同一只股票的不同位次。** 栏内编号（List rank）按各自名单排列，筛选不重排。Overall rank 是全池优先级。比如 LSCC 可以同时排在 Momentum 第 5、Growth 第 2、全池第 41。Why here 给出该栏依据，Formal action 才是正式判断。Entry ready 仍可能因质量条件未满足而停留在 Hold / Monitor。正式周榜有独立的名次，不沿用日榜的榜外原因。

**查清未获优先复核的原因。** 展开股票卡片，查看 **Why not Priority Review**。摘要最多显示三项，点 **Additional checks (N)** 查看其余 N 项。每项列出观测值和 required 门槛。例如防守市场下，RS60 vs QQQ 为 3.02%，低于要求的 5%。Unknown 表示证据不足，无法确认是否达标，N/A 表示相应数值不可用。已经获得优先复核但未进日榜的股票，请看 **Why outside Action List**。

**读旧报告时辨认未核实的分组。** 看到 **Membership unverified** 时，可展开保留的原文和可用详报，但无法确认该组的完整成员。不能把它当成零命中。**Archived order** 则表示成员及顺序可以核对，但当前排序公式未获确认。

**跨栏看证据。** 同一份 HTML 内每只股票最多挂载一份完整详报，可复用同一正式快照内日报或周报已引用的证据。点 View in 跳到主位置。目标被筛选隐藏时可选 Clear filters & view，再用 Back to 返回原处并恢复筛选。禁用脚本时依照 Evidence 给出的栏目、代码和位次展开，超过 15 位先点 Show remaining。Full report unavailable 表示只有当期摘要可供核对。旧 HTML 不会自行改变，运行 `.venv/bin/python scripts/export_reading_reports.py --include-history` 可更新可用的历史页面。

日报与独立详报不再展示前次状态、排名变化、在榜或 Ready 天数。20 日涨幅、财务同比等仍是当前判断依据。原 Markdown 和个人复核页保留各自历史信息，周报集中呈现跨日变化。升级后可直接运行 `.venv/bin/python scripts/export_reading_reports.py` 更新最近一期，无需重新扫描。

### 查找涨得快、尚未进入主榜的公司

**从 v2.3.0 起默认显示**。每日任务继续使用 `.venv/bin/python scripts/run_daily_cron.py --config configs/config.production.json`，安排在实际常规收盘至少 20 分钟后。无需为观察栏增加任务或开启四时段采集。

正式 SIP 日报先展示 **Momentum Watch（强势股观察）**，下方是正式名单。点栏目标题后默认列前 15 只，按 20 日涨幅、60 日相对 QQQ 强度、质量分依次降序，同分按代码排序。勾选 **A only**或筛选形态可以查看其余匹配项。单文件离线打开时可直接展开其余股票，禁用脚本时可直接滚动阅读。

观察栏使用同日决策池，覆盖行情有效、质量 A/B、未进当日 Top-15 且未获优先复核的公司。按下表从上往下归类，每只只算一次。

| 形态 | 同时满足的条件 |
|---|---|
| 强势修复 | 20 日涨幅至少 15%，高于 50 日均线，60 日收益仍为负 |
| 强势突破 | 20 日涨幅至少 15%，高于 50 日均线，60 日强于 QQQ |
| 持续领涨 | 20 日涨幅至少 8%，价格至少为 50 日均线的 1.10 倍，60 日领先 QQQ 至少 10 个百分点 |

“突破”是走势标签，未必创出新高。展开卡片看估值分、正式状态和阻断项。即使走势强劲，公司也可能估值过高或长期趋势受损。该栏仅供人工研究，保留原 Entry、Action 和正式排名，独立于旧动量专题、个人发现视图和四时段研究。

新快照保留四项动量指标的原始精度，用于判断形态及排序。旧快照若只有六位小数的门槛记录，就按原记录回看。临界点可能与原始精度计算有差异，不回填历史值。

**观察栏里涨幅很大，为什么仍未就绪？** 例如股价在 50 日均线上方、20 日涨幅达 16%，但 60 日仍为负，可标为强势修复。正式判断仍保留 60 日趋势阻断，20 日涨幅也超过原上限。趋势豁免、快速重新入榜及放宽带宽仅做了[历史对照](momentum_watch_20261229/goal2/report.md)，日常使用无需运行研究脚本。

### 区间线报告 Trend Review

打开「阅读周报」或独立的 `weekly.html`。默认 **5 sessions**，可切换 **20 / 60 / 120 sessions**。四个区间都以报告日为末日，按交易日历回溯。切换无需联网或 JavaScript。日报、周报仍由同一条每日任务生成，不需要额外安排周末任务。

**手机阅读**。在周报顶部点 **5D、20D、60D 或 120D** 切换交易日窗口。先看日期和覆盖数，再向下滚动。点折叠栏标题展开或收起。在区间内容下方展开 Official weekly review 查看独立的正式周度名单，切换区间不改变其成员。若仍看到旧版顶部跳转按钮，请确认已升级到 v2.6.0 并重新导出这期 HTML。

#### 60 / 120 日 · 哪些股票反复走强

- **Persistent Leaders** 按完整 Watch 在栏天数降序、每日正式入榜天数升序排列，包含已退出的股票。每只证券只展示最近一次含观察命中的连续可核验段。例：Watch 12/19、Daily 0/19、Observed 19/60 表示仅能确认这 19 天中观察命中 12 天、正式入榜 0 天。查看 Segment 和 CIK 核对日期及发行人。
- **Industry Rotation** 以两端同一 SIC 大类的 A/B 公司为分母，每组至少五家，同一 CIK 多股类合计一次。2/20 到 5/20 为增加 15 个百分点。扩大和收缩各列最多五组。窗口中断时仅列当前行业覆盖。该指标无法直接衡量资金流。
- **Coverage Audit** 每行是一段连续记录。Ref 统计全池有效 20 日涨幅前一成中的 A/B 入围天数。Off Daily 为其中未进正式每日名单的天数。Missed 进一步排除原日报补充栏目或完整 Watch 覆盖的日期。Priority 为入围且榜外优先复核的天数。Top blocker 给出未入榜日最常见的阻断项及出现天数。展开 Reference dates 核对日期。遗漏次数不代表损失的收益。
- 前两张个股排名表默认各显示十行，展开 More results 查看其余记录。底部可查相邻可比日的正式名单、观察与下行事件，以及未能确认的变化。

#### Company Timeline · 查看一家公司的变化

在 60 或 120 日窗口展开 **Company Timeline**（副标题 Fundamental Evolution），再按代码查找股票。区间内出现过的强势观察、正式每日名单和下行研究成员都可查看，包括已退出的股票。

1. **先看日期与 CIK**。每段从最早可核验日读到最后可核验日。Evidence break 表示归档、决策或发行人身份出现断点。分段前后不计算升降，只有一天的段只显示当日值。
2. **比较分数**。Quality、Valuation 和 Profitability & cash 的 Change 是归档评分之差。N/A 代表当日缺值。只有两端经营现金流同比都有记录且计算口径一致时，才显示 OCF YoY 及百分点变化。估值分变化可能来自价格波动。
3. **展开后看 Key events**。起始行记录当时所在的名单，此后仅显示关键变化。同一交易日的名单进出、跨栏、评级、Entry、Action 和财报更新合并为一行。New filing observed 所在行显示系统观察到变化的日期，filed 后为实际披露日期。相同申报编号下的修订不会记成另一份财报。
   下行筛选缺失或发行人身份不符时，Downside N/A 标出证据中断。Downside restored 显示恢复核验当天的状态（Selected 或 Not selected），不推断缺档期间的入榜或退榜。
4. **区分涨幅口径**。Trailing 20D 和 Trailing 60D 是各端点往前看的滚动涨幅。当前快照缺少可核验的跨期拆股记录，所以显示 Period return unavailable，不用原始收盘价估算区间收益。

#### 阅读示例 · 从观察名单查到个股事件

以 2026-12-03 为末日的[历史验收样本](agent_specs/trend_review_long_windows_20261231.md)为例，切到 **60D** 后只有 19 个交易日可核验。

- **查持续强势**。APP 显示 Watch 19/19、Daily 0/19。只能确认在这 19 天内每天都符合观察条件且未入正式日榜，另外 41 天未知。
- **查行业变化**。该样本缺少期初归档，Industry Rotation 显示 Unknown。此时可以查看当期行业覆盖，无法判断行业在 60 日内是否走强。
- **查退榜时的变化**。展开 Company Timeline → ARRY。11 月 9 日同一行记录了新财报、评级从 B 降到 C 和退出 Watch。12 月 3 日仍能看到估值分 1.00 和滚动 20 日涨幅 −18.9%。同日发生的事件不一定存在因果关系。

#### 5 / 20 日 · 逐日查看变化

- **Watch now** 是当前完整观察池数量。**Watch entries** 是相邻可比日的入栏次数，**Daily changes** 是每日正式名单的进出次数之和。反复进出会多次计数。展开 **Session breakdown** 查看每日规模、市场环境和下行研究覆盖。
- **Momentum Watch** 区分全程在栏、期初不在而期末在栏的股票。后者可能是重新入栏。**Joined watch** 和 **Left watch** 列出具体日期。退出可能因为进入正式名单、成为榜外优先复核股、或不再符合形态与质量条件。统计使用完整观察池，跌出前 15 不等于退出。
- **Daily Action List** 对比每日正式名单成员及关注股票的行动状态。**Cross-list activity** 覆盖强势观察、每日正式名单与下行研究之间的六个方向。当某股票前一日位于来源栏、当日新进入目标栏时计一次，不要求同时退出来源栏。持续重叠不重复计数。涉及下行研究时，两日筛选均须完成且入选记录的 CIK 必须匹配。展开 **Stock histories** 可查看按日期和 CIK 标识的个股记录，降至 C 级后仍显示可核验的评级、估值分与 20 日涨幅。20D 是每个时点的过去 20 日涨幅。报告不按未复权价格估算区间收益。
- **Industry breadth** 按 SIC 前两位合并发行人，展示当日强势占比最高的五组，每组至少五家。Net 只比较区间内持续可观察且行业一致的发行人。**Downside Research** 的 0 表示完成筛选但无候选，N/A 表示没有可用的已完成筛选。
- **Coverage audit** 先取全池有效 20 日涨幅前一成中的 A/B 股票。Top 10 是历史基准，Top 15 是当前默认展示，All watch 是完整观察池。Extra 为原归档日报补充栏目，Added 为完整观察池相对原日报的新增覆盖。各列存在重叠。最近五个可比交易日中至少三天进入参照集，入围时均未被原日报或完整观察池覆盖，记为持续遗漏。评级变化本身不等于缺档。
- **Official weekly review** 位于区间内容下方。该折叠栏沿用归档的正式周度名单及顺序，四个时间窗口共用，不能用它替代每日名单计算变化。

例如 19/20 表示 20 个计划交易日有 19 份可用归档。缺档、策略不一致或时钟异常的相邻日不计算迁移，无法核验发行人或数据时不推断退榜。即使日期齐全，个股身份仍可能无法核验。**Continuity · Unknown** 单列这些股票，避免把无法判断的持续性显示为无人持续入栏。

只导出最新一期也会读取窗口内的历史决策。保留旧 HTML 无法代替保留快照。换机前请查看[迁移指南](project_migration_and_data_inventory_20261204.md)。

### 正式榜、时段发现和历史回放怎么选

| 你要做什么 | 从哪里开始 | 用哪套规则 |
| --- | --- | --- |
| 看每天的正式 Top-15 | 打开原首页的「阅读日报」。也可在「发现新机会」看正式榜上新晋优先复核股。 | 正式收盘选股默认是 MVP v2。 |
| 找夜盘、盘前等时段的新异动 | [保存一次采集设置](us_equities_23h_operations.md#保存一次设置平时打开原首页)，用 `.venv/bin/python scripts/run_session_operation.py --enable` 运行一次采集，再从原首页看「时段发现」。需要连续更新时，[单独设置时段定时任务](us_equities_23h_operations.md#可选的窄范围定时示例)。 | 四时段采集使用发现规则 v1。 |
| 用历史数据研究开场跳空 | [显式启用 v2 回放](us_equities_23h_operations.md#归档和首次触发复算)，直接打开本次回放生成的 `daily.html`。要查回放状态，用 `decision_status.py --session-root <本次回放根> --json` 查看 `historical_replays`。 | 四时段发现规则 v2，专用于离线回放。 |

采用自动选报告功能的版本会读取 `outputs/session-settings.json`。首页按美东交易日历切换时段状态，时段报告在采集、生成并核验可读后更新。正式日榜、周榜仍通过原首页阅读。v2 回放的结果保存在它自己的输出目录。

### 每日正式扫描怎么定时

已经定时生成收盘报告的用户，升级后可继续使用下方命令和原调度时间，只需满足收盘后的等待要求。首次安装或升级时，在仓库根目录执行 `.venv/bin/python -m pip install -e .`。定时任务从仓库根目录运行，使用该仓库的 `.venv/bin/python`。每日任务先做 SEC 财报预热，再用完整的收盘 SIP 日线做全量选股，最后更新正式快照和阅读首页。

```bash
.venv/bin/python scripts/run_daily_cron.py --config configs/config.production.json
```

将任务安排在当日美股常规盘实际收盘至少 20 分钟后，并给生成报告留出时间。例如，cron 按 `Asia/Singapore` 解释时间时，可设为星期二至星期六上午 11 点，覆盖美东星期一至星期五的收盘。使用以下示例时，把路径换成实际安装目录。

```cron
0 11 * * 2-6 cd /srv/us-ai-stock-scanner && .venv/bin/python scripts/run_daily_cron.py --config configs/config.production.json
```

跑完后打开 `outputs/reports/index.html`。维护者可用 `.venv/bin/python scripts/decision_status.py --style production` 确认交易日和发布状态。`--limit` 和 `--skip-scan` 留给试跑和单独预热，正式任务使用上面的标准命令。

时段研究使用独立的采集任务和设置。只看收盘后的正式报告时，定时器只需要调用 `run_daily_cron.py`。如果另行配置了 `outputs/session-settings.json`，正式扫描更新首页时也会展示时段研究区，时段报告的更新由独立的采集任务负责。 [四时段采集配置](us_equities_23h_operations.md#保存一次设置平时打开原首页)

首次升级若希望把已有生产 SIP 归档也放上首页，可一次执行 `.venv/bin/python scripts/export_reading_reports.py --include-history`。使用独立 `--decision-output-root` 时，对导出命令传入相同路径的 `--snapshot-root`。根目录名为 `decisions` 时，阅读目录位于同级的 `reports/`，其他名称则位于该根目录内的 `reports/`。

### 在聊天窗口里阅读单个 HTML 文件

可单独发送 `history/<交易日>/daily.html`、`weekly.html` 或 `detailed/<股票代码>.html`。报告和复核页默认使用深色，即使查看器报告浅色系统偏好。展开股票卡片或详报后，在报告内部向下滚动即可。支持 JavaScript 的查看器可用 **Back to top** 返回顶部。关闭 JavaScript 时仍可滚动和展开。下行研究附带 CSV 时，可在页面里展开查看。

要使用**跟踪与个人复核**或**发现新机会**，请在浏览器打开完整 `reports/` 目录的 `index.html`。该流程使用同目录的脚本与各期研究数据。

## 保存个人判断与复核提醒

1. 从首页打开**跟踪与个人复核**，选择股票或按代码搜索。在公司判断下方选择深入研究、等待条件或放弃本次判断，填写结论、支持证据、证据来源及失效条件。只想留在自选时，选择**加入自选**。
2. 在**下次再看**选择提醒条件并点**保存本期记录**。例如，选择**经营现金流同比增速提高**后，只要可比归档里的同比增速提高，就会提示复核，包括申报编号未变、上年同期现金流更正的情况。证据缺失或两期同比口径不一致时会提示待核验。
3. 次日打开**我的研究**查看提醒。复核后可记录新判断或保存为**本期已复核**。如果公司已不在当前报告中，或同一代码已换成另一发行人，仍可找到原代码与 CIK 的条目，点**停止跟踪，保留记录**。原笔记继续出现在记录历史中。

笔记与阅读预算存于当前浏览器的本地报告路径。其他标签页保存笔记或调整预算时，当前页的提醒和列表可更新，正在编辑的笔记草稿会保留。复制整个 `reports/` 可带走阅读页，移动目录、更换浏览器或设备前，请在**我的研究**另行导出 JSON 备份。复制后的页面可用**导入 JSON**恢复。浏览器限制本地保存时，在关闭当前页前导出备份。

## 首页日期落后时排查发布状态

首页显示最近成功导出的日期。若应有的新一期尚未出现，可查看正式名单状态和运行回执。若回执为 `reading_report_export_failed`，修复输出目录或归档中报错的原因后，单独执行 `.venv/bin/python scripts/export_reading_reports.py` 即可重建最新一期，无需重新扫描。

阅读副本会先完成整批渲染，再更新已导出的文件。安装阶段遇到文件替换异常时，导出会尝试恢复已替换的文件。如恢复也遇到存储异常，报错会给出剩余备份目录。

上一个交易日的归档缺失、损坏或不可比时，有效的当期报告仍可导出。首页会说明上期变化待核验，损坏归档所在日期见导出警告。缺少候选池覆盖记录、或该字段为 `null` 的合法归档仍可导出，覆盖情况显示为未知。若当期归档本身校验失败，按回执排查。

```bash
.venv/bin/python scripts/decision_status.py --style production
.venv/bin/python scripts/decision_status.py --style production --json
```

| 状态 | 如何阅读 |
| --- | --- |
| `current` | 已找到与期望交易日一致、来源和报告完整性均通过校验的正式 SIP 快照。开盘前和盘中，通常以最近已完成的交易日为准。 |
| `awaiting_sip` | 当前交易日已收盘，新名单仍在收盘后的 20 分钟等待窗口。此时可能仍显示上一期文件。 |
| `overdue` / `failed` | 到可发布时间仍缺少当期有效名单，或该期有失败回执。查看 `reason_code` 和相应正式尝试记录。 |
| `invalid` | 最新指针、时间、SIP 来源或归档内容未通过检查。先定位报告的校验错误。 |

输出包含期望日、已发布日、首次可读时间和可用报告路径。正式名单写入和读回都按交易所实际收盘时间执行 20 分钟门禁，包括提前收盘。合法旧快照没有首次可读时间时，该值保持未知。后面三种告警状态 `overdue`、`failed`、`invalid` 的退出码为 1。对于损坏的快照，可用 `--json` 查看结构化 `invalid` 和校验错误。正式回执位于 `outputs/decisions/publication_attempts/production/formal/`。当 cron 扫描或复用后未能通过指针读回校验，会写入 `latest_pointer_verification_failed` 和完成时间。调整开关、修改自选文件或比较报告时，用独立的 `--decision-output-root`，因为正式归档按交易日和档案身份保留。带 `--limit`、`--skip-scan` 或有扫描上限的运行属于非正式流程，正式发布以回执为准。

排查 SEC 预热时，一起看回执的 `status`、`prewarm_status` 和 `prewarm_issues`。`published` 与 `incomplete` 同时出现，表示报告已发布，部分证券的最新财务证据尚未通过校验。若当期正式 SIP 报告已验证且预热仅有个股 XBRL 回退异常，回执显示 `prewarm_status=degraded`，任务退出 `0`，受影响的证券仍计入 `failed` 并可按代码和 CIK 查看。`prewarm_status=failed` 时检查实际抓取、写入、校验或映射故障，正式名单是否已更新仍看发布状态。缺少 `prewarm_issues` 的旧回执可能把证据不足也计入 `failed`，研判历史运行时应同时看 `incomplete` 和发布状态。

## 查阅原始 Markdown 和决策证据

| 产物 | 内容及读法 |
| --- | --- |
| `action_list.md` / `weekly_review.md` | 先看行动判断和触发条件，再看清单位置、全池名次、**Ready age** 和复核门检。 `[NEW]`、`[LIST Nd]` 和 `GRACE 1/2` 描述日报榜龄和宽限。启用形态时显示突破、回踩和已知事件摘要，启用中线时增加 **20–60 session context**。提供自选 CSV 时，两份报告都可增加 **Followed Stocks**，包括榜外仍可匹配的股票。 |
| `detailed/<SYMBOL>.md` | 复核条件表（部分版本标题为 **Next Review Conditions**）列出条件、方向、观察值、阈值、余量、状态、时点和理由。余量使用原指标单位，百分比指标的余量以小数记录。按配置增加 **SIP Close Swing Review**、中线同行明细及 **Exact Filing Research**。 |
| `decisions.jsonl` / `run_manifest.json` | 结构化决策保存 `review_conditions`、`ready_age` 和启用时的 `swing_review`、`medium_review`、`financial_review`。manifest 记录决策文件摘要、报告渲染修订和输入证据。自选跟踪可同时保存结果与前日依据。 |

**Ready age** 从收盘确认日计第 1 个交易日。只有前一交易日能核验同一证券的非 Ready 状态时，才可追溯本轮首次 Ready 日。 `at least N trading session(s)` 是已观测天数的下界。 `unavailable for this session` 表示当日证据不足。经同日行情确认退出 Ready 时，才显示当日重置。

例如 v2 的 B 级股票需要 Quality 至少 0.68、Quality 置信度至少 0.80，并已达到 `ENTRY_READY` 且 Entry 分数至少 0.80，才符合优先复核条件。要判断还差哪一步，在正式名单展开该股的 **Full Report**，先读 **Price & entry** 和 **Next review**，再展开 **Scorecard, checks & original evidence**，在复核条件表的 **Result** 列找 `BLOCK (blocking)`。旧快照可能没有完整条件表。完整决策规则见 [README 的策略与报告说明](../README.md)。

行动变化只在能核验同一发行人时显示。CIK 缺失、代码换发行人或离线阅读页缺少可比上期时，先读当期行动和证据。报告版式以各期 `run_manifest.json` 的 `report_renderer_revision` 为准。重新导出阅读页会保留旧快照及其原始报告。

## 启用自选、形态、中线或财务证据

先复制生产配置，按需设置下表字段。形态与中线使用 `official_market_mode=sip_eod`，生产配置已满足。路径按仓库根目录解析。

浏览器里的「我的研究」适合个人笔记与提醒。`review_watchlist_csv` 用于随正式快照归档的 **Followed Stocks**，由运行扫描的人维护。

| 配置 | 默认值 | 启用方式 |
| --- | --- | --- |
| `review_watchlist_csv` | 空 | 提供 UTF-8 CSV，列为 `symbol,cik,added_at_utc,reason`。时间需要时区。按代码与 CIK 匹配，退榜和被排除时也可显示原因。加入自选仅增加跟踪记录。 |
| `enable_swing_review` | `false` | 设为 `true`，保存收盘平台突破、回踩收复、确认日、失效位和阻力位。 |
| `swing_event_calendar_csv` | 空 | 可为形态报告提供带来源和首次可知时间的事件修订。缺来源、存在冲突或时间未确定时，查看报告的相应状态。 |
| `enable_medium_review` | `false` | 设为 `true`，增加已完成周的收盘与十周均线、60 日相对 QQQ 强弱，以及基于 SIC 的 5/20 日同行比较和覆盖率。 |
| `financial_coverage_json` | 空 | 提供财务证据数组，与归档最新定期申报的 CIK、accession、日期、表单和已知币种及期末匹配后显示。列作恢复候选或待审，原 Quality 继续用生产口径。 |

例如将配置副本保存为 `/tmp/scanner-swing.json`，在 SIP 可发布窗口运行：

```bash
.venv/bin/python run_scan.py --config /tmp/scanner-swing.json \
  --decision-output-root outputs/swing_review_trial
.venv/bin/python scripts/decision_status.py \
  --snapshot-root outputs/swing_review_trial --style production
```

新报告开关和自选内容随归档冻结。自选 CSV 缺失或有坏行时，`Followed Stocks` 标为不可用，正式名单可以照常发布。财务审计及三源发现池可先用冻结快照离线检查。输入和具体命令见 [收盘形态与开盘复核](swing_setup_opening_review.md) · [财务覆盖、发现池与中线视图](medium_term_coverage_review.md)。

研究排序假设时，可在离线页打开**比较高级设置**。基线可重现时，页面会显示不同财报窗口风险扣分对应的名次、名单成员及现金空位。使用 `--decision-policy-version v1 --enable-v2-shadow` 时，请在 v2 影子目录查看其日报与周报。正式离线复核页对应正式 v1 快照。[比较口径与复现](review_workflow_acceptance_20261202.md#高级策略比较如何解读)

## 次日看开盘卡和盘中预览

收盘快照已启用形态时，可用下一交易日的观测文件生成开盘卡。观测文件由使用端提供，按股票代码记录报价来源、时间、接收时间和核验后的拆股清单；无拆股也要显式提供空清单。把命令中的 `YYYY-MM-DD` 换为**收盘快照**的交易日。

```bash
.venv/bin/python scripts/swing_review.py opening \
  --snapshot outputs/swing_review_trial/YYYY-MM-DD/production \
  --observations /tmp/swing-opening.json --format markdown
```

卡片用当下可观察价格 `P` 重算跳空、距结构失效位 `S` 的距离 `P−S`、到阻力 `R` 的距离 `R−P` 和两者之比。 `P≤S` 时标记失效，`P≥R` 时标记已越过目标。实际 SIP 开盘成交、日线开盘字段和盘前指示价各有来源标签。缺少阻力或有效拆股证据时，相应项显示缺失。可加 `--format json` 供后续程序读取。[开盘观测字段及示例](swing_setup_opening_review.md#开盘卡)

盘中监控和预览读取 IEX。两者共用行情时间及拆股检查，默认报价年龄上限 180 秒，个股与 QQQ 时差上限 120 秒。检查未通过时，查看显示的降级原因。预览目录有临时日报、周报、详报与 `preview_manifest.json`，临时复核条件带 IEX 标记。

```bash
.venv/bin/python scripts/intraday_watch.py --scope report
.venv/bin/python scripts/render_intraday_preview.py \
  --config configs/config.production.json --output-dir outputs/intraday_review_trial
```

[盘中输出与告警](intraday_watch.md)

### 如何阅读夜盘与其他时段的研究名单

时段报告把已取得可靠时点行情的股票重新评估，也单列池外异动线索。先看表首的行情源、截止、已评分数和正式榜覆盖，再看动作与详报。BOATS 是单一 ATS，不能用来代替交易所夜盘的 SIP 结果。固定时点历史样本与实际延迟采集会分别标注。报价或量能历史不足时，报告可能留下研究线索或空名单，不代表全市场没有异动。

首次把研究设置保存到 `outputs/session-settings.json` 后，仍从 `outputs/reports/index.html` 打开报告。首页会按美东交易日历选择当前时段；等待首窗、第二窗或报告核验时会显示状态，同时标明最近一份有效时段报告的截止和可读时间。正式日榜、周榜仍有独立入口。采集用 `scripts/run_session_operation.py --enable` 启动。深色 `daily.html` 仍可单文件分享。 [首次配置和运行](us_equities_23h_operations.md#保存一次设置平时打开原首页)

历史 v2 回放打开该次生成的 `daily.html`，或通过 `decision_status.py --json` 查看 `historical_replays`。其中「首窗待确认」只是当时的观察状态，等到第二窗核对后才评估准入。常规首页推荐使用实际发布回执；v2 回放可在它自己的目录中复核。 [回放命令](us_equities_23h_operations.md#归档和首次触发复算)

从首页打开「时段复核」或「时段发现」，输入代码能查本次为何入榜或未评分。「比较高级设置」看最近正式榜、原池时段重排、加入新发现后的冻结名单。可以照常保存判断、自选和备份；回看打开的是笔记所引用的时段快照。时段提醒和正式提醒分开，只在两次快照的行情源、时段、配置及证券身份可比时提示已观察到的变化。

比较页会标明 A 是实际已发布的名单，还是从 SIP 归档或冻结日级数据重建的参考榜。仅支持原池 A/B 对照的历史范围不显示 C 或换入换出，不能据此评价池外发现。

查看盘后报告时，留意「行情截止」和「首次可读」是否都在同一时段。已验证的盘后样本是事后读取，不能当作当时可行动的榜单。夜盘量能历史不足时，榜外异动先列研究线索，不能凭涨幅或单笔成交直接进入时段名单。[适用范围与验收](agent_specs/us_equities_23h_handoff_20261207.md#四时段交付状态)

## 记录人工决定并复盘

可在日常正式 cron 命令上追加 `--forward-ledger outputs/forward/ledger.sqlite3` 自动导入回执。也可用下面的命令补导入已经落盘的回执、查看本次针对哪些快照和个股开展观察：

```bash
.venv/bin/python scripts/forward_observations.py import-receipts --style production
.venv/bin/python scripts/forward_observations.py list --kind snapshot
.venv/bin/python scripts/forward_observations.py list --kind observation --parent SNAPSHOT_ID
.venv/bin/python scripts/forward_observations.py summary PROTOCOL_ID
```

先登记协议，再同期记录人工选择（`deep_dive`、`wait`、`reject`）及理由、用时和纸面计划。证据到期后再录入结算，提前退出需先按合同登记退出决定。摘要按观察协议、期限、成熟状态和 Ready 年龄展示覆盖及收益。登记、JSON 输入和结算例子见 [前向观察与纸面记录](forward_observation_ledger.md)。

要比较立即入场、等待确认、结构退出或候选排序，使用 `scripts/evaluate_swing_experiment.py` 先登记协议和冻结样本，再提供独立价格输入结算。这轮历史比较用了 11 个同版本正式 SIP 日档，成熟的等待结果来自 2 个日期、32 个持现金的机会。没有发生 FCF 候选排序换人。现有结果支持复查计算与纸面路径，改动正式交易优先级仍需要成熟的前向配对样本。[实验命令与门槛](swing_experiment.md) · [有界历史比较](swing_historical_bounded_20261125/README.md)
