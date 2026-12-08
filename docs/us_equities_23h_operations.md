# 四时段研究运行与恢复

每日正式 SIP 收盘名单由 [`run_daily_cron.py`](swing_trading_user_guide.md#每日正式扫描怎么定时) 按日生成。需要夜盘、盘前等时段的新报告时，单独用 `run_session_operation.py --enable` 采集，规则默认是 v1。连续采集和全市场范围均可按需启用。v2 开场跳空用于离线回放，结果从本次回放目录查看。各份报告会标明行情源、时点和覆盖范围。

## 看哪一份名单

| 需要 | 打开 |
| --- | --- |
| 正式日榜、周榜和历史复核 | 现有正式首页和 `scripts/decision_status.py` |
| 让首页自动推荐当前时段的报告 | 配置下文的 `outputs/session-settings.json` 后，打开原来的 `outputs/reports/index.html` |
| 查看四时段的最近发现 | `scripts/intraday_watch.py --scope discovery --session-root outputs/session_operations/reports` |
| 检查任务及上次成功 | `scripts/decision_status.py --session-root outputs/session_operations --json` |
| 查看 v2 离线回放 | 打开回放自己的 `daily.html`，或用 `decision_status.py --session-root <本次回放根> --json` 查看 `historical_replays` |
| 发到聊天组件 | 对应时段快照的 `daily.html` 或 `weekly.html` |
| 核对单票为什么没出现 | 同一快照的 `coverage.json`、`market.json` 和该票已生成的 `detailed/` |

时段报告同时写行情截止和可见时钟。历史模式显示模拟延迟，延迟采集显示实际行情收齐时间。两者均不是实时交易指令。榜外异动证据与下行选股相互独立。无同行、无借券或无最新财务时，报告不补成合格。

## 保存一次设置，平时打开原首页

在项目根目录下创建 `outputs/session-settings.json`。`universe` 指向你已冻结的证券底单 JSON，路径相对于设置文件。初次准备底单可在目标时段开场前运行 `.venv/bin/python scripts/freeze_session_universe.py --output-dir outputs/session-universes/pilot-001`，输入该目录下的 `universe.json`。这个例子采集两只股票和 QQQ，按 15 分钟更新时段报告。

```json
{
  "universe": "session-universes/pilot-001/universe.json",
  "symbols": ["MSFT", "WMT"],
  "feed": "sip",
  "delay_minutes": 20,
  "refresh_minutes": 15
}
```

```bash
.venv/bin/python scripts/export_reading_reports.py
.venv/bin/python scripts/run_session_operation.py --enable
```

第一条可先生成带时段状态的首页，已有正式 SIP 归档即可。第二条执行一次有界采集。首次运行如果只采到首窗或还在补齐前面的窗口，首页会继续等候下一次采集。新时段报告通过发布回读后会一并刷新首页。正式扫描生成的首页也会读取同一份设置。需要连续更新时，可采用本页下方的五分钟轮询示例，由程序处理美东交易日历、行情延迟和刷新频率。`refresh_minutes` 默认为 5，须为五分钟的整数倍。15 分钟刷新仍封存每个五分钟分片，并保留首窗、第二窗和最后一个截点。任务因中断落后可临时加 `--max-windows`，继续补齐旧截面。

首页先显示所配置行情源的当前时段。等首窗、第二窗或发布核验时，仍可打开最近一份带真实可读回执的报告，它的时段和时间会明确标出。正式日报、周报和个人复核在同一首页。通过浏览器时钟切换时段状态，报告内容更新至最近一次导出。JavaScript 关闭时显示导出时的状态。保存的副本超过七天会提示时段日历待更新。

`root` 可指定独立运行目录，默认同级 `session_operations/`。如需复用冻结的量能目录索引，用 `volume_history` 指定。要采集全底单，显式以 `"all_symbols": true` 替换 `symbols`。BOATS 以 `"feed": "boats"` 独立配置。原有显式参数命令继续可用，也可用 `--settings /path/to/session-settings.json` 运行一份临时配置。首页跟随固定位置的正式设置文件。行情源、底单、范围和延迟影响采集身份，在运行中的时段更换这些设置应使用独立根。

## 从已冻结输入生成 v1 报告

```bash
.venv/bin/python run_scan.py --config configs/config.production.json --market-session auto \
  --session-discovery-version v1 \
  --session-market-evidence /path/to/market.json \
  --session-cross-section /path/to/cross-section.json \
  --session-output-root outputs/session_decisions
```

标准历史回放默认模拟 15 分钟延迟。采集证据有完整开场、连续窗和逐证券收齐时间时，使用 `--session-capture-clock`，并用同一时钟生成截面。不要对稀疏固定时点文件使用该选项。读取历史报告不会联网，也不依赖最新正式指针。

把时段研究接入现有离线首页是可选步骤。

```bash
.venv/bin/python scripts/export_reading_reports.py --session-root outputs/session_decisions
```

### 在浏览器复核一份时段快照

打开完整的离线 `reports/`，从首页对应时段选「时段复核」或「时段发现」。同一页的快照下拉框也可切回正式收盘。阅读预算只控制先看几只；可搜任意代码查看本截面为何入榜、未采集、没有同步报价或待补财务。「发现新机会」在时段模式显示当时归档的榜外异动线索，包括未完成评分的线索。正式模式仍使用原来的等名额阅读视图。

时段复核的 URL 绑定完整 manifest 的 SHA-256；打开更晚的报告不会把旧笔记的证据链接改指最新截面。每次导出读的是指定研究根的各时段指针，已导出的旧时段保留。较早的归档未保存首见时点或 A/B 对照时，页面显示待核验或未记录。「比较高级设置」在时段模式展示归档 A/B/C 名单及 B/C 换入换出，只是同一时点的名单比较。收益需走下面的纸面结算。

时段笔记与正式笔记使用同一浏览器存储和同一份备份。正式提醒走原来的正式链路；时段提醒只比较同一时段、来源、时钟模式、配置、发行人与股份身份的两份证据。不从两个端点猜测中间何时触发。缺可比快照或实际可读回执时明确显示待核验。跟踪、停止跟踪、历史记录和备份都只影响本机，不改变扫描或正式榜龄。要恢复只显示正式报告的首页，将 `outputs/session-settings.json` 移到其他位置，并省略 `--session-root` 重新导出。旧时段快照和本机笔记仍可保留。单独发送的深色日报仍无需脚本或其他文件，复核工作台则需要完整目录和 JavaScript。

## 先在窄范围采集

准备经过核验、在所采时段开场前已经冻结的证券底单。该底单在首次实际轮询后不要替换。按需运行一个有界周期，用同一套规则完成增量采集、财务补评和独立快照发布。没有 `--enable` 不会启动。

```bash
.venv/bin/python scripts/run_session_operation.py --enable \
  --root outputs/session_operations --universe /path/to/frozen/universe.json \
  --symbols MSFT,WMT --delay-minutes 20 --max-windows 1
.venv/bin/python scripts/decision_status.py --session-root outputs/session_operations --json
```

完整链路分别保存在该根的 `capture/`、`inputs/`、`reports/` 和 `operations/`。运行回执记录执行到哪个阶段。行情收齐、准备切换指针、切换后首次核验可读是三个不同的时刻。经济验证只采用最后一个时刻，即状态里的 `verified_readable_at_utc`，不用旧字段 `first_readable_at_utc` 来推定已读。如果补评或渲染失败，状态命令同时报告未更新的阶段与上次成功。相同的市场归档与配置重试时复用已冻结的补评，不重复发布。启用全市场需显式使用 `--all-symbols`。一次夜盘全底单窗口按新的并行设置实测只取数约 61 秒。它不包含 SEC 补评、名单生成和发布，也不是其他交易时段的吞吐承诺。

状态的 `last_attempt.capture_network` 记录采集阶段的请求、回包、限流和异常数，连采集失败也会保留已有计数。`last_attempt.capture_wall_seconds` 是该阶段的墙钟耗时。`last_attempt.capture.coverage` 是最新已采齐窗口的范围，不必等于本次目标截止。分别读覆盖槽、含事件的报价与成交证券数、事件条数和实际收齐时延。已覆盖但未收到报价与缺采不能混为一谈。已有报价不代表具有可成交深度、达到入榜门槛或拿到了 SEC 财务。重试利用原分片时 `new_shard_bytes` 可以为零，原窗口的覆盖和其接收时间仍保留。

SIP 报价和成交查询默认每批最多 100 个代码、4 个并行工作线程，BOATS 保留每批 25 个、1 个线程。每个任务内所有线程共享每秒 3 次的请求上限，同批分页不会拆到不同线程。某个批次取数不完整时不封存该分片，不把失败当成零行情。`--capture-workers 1` 可改回串行，`--market-batch-size 25` 可恢复原 SIP 请求批次。两项只改变传输，不改变窗口、选股、行情源或已封存分片，可在原目录重试。新分片与任务回执保留所用批次上限和线程数。改变 `--shards` 是改变归档分片布局，仍需用独立目录。

### 同一时段怎样复用补评资料

任务默认将日线、拆股、SEC 申报记录与事实暂存在 `<运行根>/enrichment_cache/<行情源>/`。它是可删除的加速层，与 `inputs/` 中已封存、可用于复算的截面不同。缓存按来源和证券或发行人身份核对哈希，停用缓存不会放宽拆股响应校验。只有在本轮行情收齐前实际观测到、且重读时仍未过期的记录才可复用。首次入库和缓存重用保留各自的来源观察时间，不能据此倒推历史 SEC 原始资料当时的字节内容。

常规盘已收、但对应盘后尚未结束满 20 分钟时，日线最多复用 3 分钟。此后切换到独立的较稳定日线键，最多复用 12 小时。拆股最多复用 12 分钟。SEC 申报记录最多复用 4 分钟，超过即重新查询。出现新的截止时点可见 accession 时立即重新取 `companyfacts`，不受它的 45 分钟有效期限制。最新定期财报尚未被事实覆盖时，不把不完整事实存成可命中的版本。缓存过期或身份不符时不自动拿旧记录冒充新证据。

实际接收时钟的 SIP 补评默认用四个 SEC 工作线程，BOATS 和普通历史复算仍用一个。同一发行人的不同股份类别共用一套原始 SEC 资料，各自保留股票决策。所有 SEC 线程共用每秒 3 次的启动限速。单只证券缺事实继续记录为缺证据。遇到 SEC 拒绝或限流时，该轮停止发起新的 SEC 请求，已经可用的证据仍保留。`--sec-workers 1` 可回到串行。

在上述 SIP 实际接收模式中，日线和拆股读取可以与 SEC 补评同时运行，两个来源仍各用原来的限速及隔离缓存。同一轮报告仍等必需证据回来才继续。`--sec-workers 1` 也会将两个来源改回顺序执行，不改已封存输入。

启用 `enable_medium_review` 后，中线参考池取本截面当时可使用的最近一份已核验正式决策归档。不会以本轮有时段报价、入榜或完成多头评分的股票作为同行分母。同行按已知的 SEC SIC 前两位并按发行人去重。需要时只对相关组补取完成的 SIP 日线及拆股，不请求它们的新财务。缺价或身份不再一致的旧成员仍在分母，但不能提供收益。满五家有效同行才展示均值，不影响目标股自己的周线或 QQQ 对照。该可选补评使用隔离的 `medium` 价格缓存和约 45 天的查询范围，不改变生产策略或主名单。

补评成功后，`decision_status.py` 的 `last_attempt.enrichment` 与对应 `run_manifest.json` 的 `enrichment_receipt` 记录命中、未命中、HTTP 回包数、两个来源各自的耗时及是否重叠。回包数不含无回包的网络故障，也不是整个周期的请求总数。加 `--no-enrichment-cache` 可停止跨截点复用；同一截点已经封存的补评仍按原哈希恢复，不重写历史。独立的 `prepare_session_research.py` 仍默认不复用，如确需启用，须同时给出 `--capture-clock`、`--universe` 和 `--enrichment-cache-root`。

运行回执也单列 `enrichment_wall_seconds`、`publication_wall_seconds` 和 `operation_wall_seconds`。实际重建报告时，`publication_timing` 将选股和写报告分开计时。已发布快照另记 `cutoff_to_verified_seconds`，表示从行情截止到报告被核验可读的实际延迟，包含行情商的延迟等待。它与从任务开始计量的处理时间不是同一指标，复用旧报告也不会改写它。

### 手工采行情

日常无需手动拆开上述步骤。排查时可单独运行只采行情的入口。

```bash
.venv/bin/python scripts/capture_session_market.py cycle \
  --root outputs/session_market \
  --universe /path/to/frozen/universe.json \
  --symbols QQQ,MSFT,WMT --delay-minutes 20 --max-windows 1
```

默认 `--feed sip`。BOATS 必须用独立的 `--feed boats`，不做 SIP 缺口回填。只有在同一阶段、同一身份下至少连续两窗且有开场证据时，`latest_capture.json` 才返回 `ready` 和封存归档。准备截面时用同一证券底单。

```bash
.venv/bin/python scripts/prepare_session_research.py \
  --capture-clock --universe /path/to/frozen/universe.json \
  --market-evidence /path/to/sealed/archive.json \
  --output /path/to/new/cross-section.json
```

手工链路的 `ready` 表示行情已封存，不代表报告已经发布。以上命令的 `--root` 选用不同目录时不会复用彼此的材料。

### 归档和首次触发复算

冻结报告可用 `--session-discovery-version v2` 同时检查开场跳空和本时段内的走势。经常做这类回放，可在 `outputs/session-settings.json` 保存 `"replay_discovery_version": "v2"`。线上采集仍使用 v1。v2 自动在同一采集树的 `行情源/交易日/时段/` 目录下查找相邻时段准确边界的封存归档并核对哈希。非标准目录可用 `--session-prior-market` 显式指定同源尾窗或完整归档，此时以指定文件为准。复现仅指定的一组输入时可加 `--session-no-auto-prior`。盘后也可使用经核验的挂牌收盘竞价。缺可靠前锚时，报告仍分析段内异动，卡片中的相对常规收盘累计变动保持时段归属未知。

```bash
.venv/bin/python run_scan.py --config configs/config.production.json --market-session auto \
  --session-market-evidence /path/to/frozen-market.json \
  --session-cross-section /path/to/frozen-cross-section.json \
  --session-discovery-version v2 --session-delay-seconds 1200 \
  --session-output-root outputs/session_gap_review/reports
.venv/bin/python scripts/decision_status.py --session-root outputs/session_gap_review --json
```

报告生成在 `outputs/session_gap_review/reports/`，状态命令接收它的上一级 `outputs/session_gap_review`。状态里 `historical_replays` 的首窗提示取自当时该窗的已知数据。两窗确认后才会评估池外股的准入。新规则的离线报告不生成实际发布回执。重放真实封存的逐窗接收时钟时，加 `--session-capture-clock`。事后取回的历史窗口使用模拟时钟。用 `--session-discovery-version v1` 可以覆盖已保存的 v2 回放偏好。[历史验收方案](agent_specs/us_equities_23h_historical_gap_closure_20261208.md)

离线快照可直接打开，也可从 `decision_status.py` 查询。盘中发现列表和报告首页的时段发布入口只读取常规发布指针。同一输入可分别生成普通报告和附完整观测轨迹的研究快照。

单独复算 v2 触发轨迹时，复用报告的市场归档、截面、前段证据和时钟。截面同时提供股份、拆股、挂牌竞价身份和量能。只传 `--price-basis` 的旧调用仍可用于基本触发回放。

```bash
.venv/bin/python scripts/replay_session_triggers.py --archive /path/to/frozen-market.json \
  --session-cross-section /path/to/frozen-cross-section.json \
  --session-prior-market /path/to/prior-phase-tail.json --session-discovery-version v2 \
  --delay-seconds 1200 --include-lifecycle --output /path/to/new-trigger-history.json
```

只有开场第一窗时，可给状态入口传 `--opening-window FIRST_SHARD --opening-cross-section SECTION --opening-prior-market PRIOR_TAIL`。同一窗的多个分片可以重复传 `--opening-window`。这项检查不读第二窗，输出只表示“待第二窗确认”。默认用 20 分钟的历史模型。若分片当时已真实封存并且希望复现其接收钟点，可加 `--opening-recorded-clock`。

连续采集每个原始分片只存一份。后续截点归档用索引引用同目录的分片和 SHA256。必须一起保留索引、分片和校验文件。移动整个时段目录不会改变索引，单独复制索引不够。旧的单文件行情仍可读。若确需展开成独立行情文件，使用 `scripts/capture_session_market.py materialize --archive … --output …`。展开后事件相同，但文件本身有新哈希，不要用来冒充原研究输入。日报和周报的单文件阅读不受这个约定影响。

采集封存不会为同一批分片重复解析 JSON。生成名单时，当前异动与首个触发回放共用已核验的行情读取和标准化记录。扩展到新截点时仍检查上一份已封存索引所绑定的原分片。如果旧分片不匹配，任务停止，不会给改过的旧内容另签一份新索引。恢复时用有原始哈希且匹配的文件，或在独立目录建立带新身份的研究。不要改旧校验来通过重试。

从完整覆盖的一段阶段前缀复算首个研究线索和首个确认信号，可使用下列入口。输入若只是开场和固定时点尾窗抽样，命令会拒绝。缺少同源、同时段、同钟点的量能历史不会变成确认信号。

```bash
.venv/bin/python scripts/replay_session_triggers.py \
  --archive /path/to/market.json --price-basis /path/to/price-basis.json \
  --output /path/to/new/first-triggers.json
```

要复算实际行情收齐时钟，增加 `--capture-clock`，并保留所有分片的收齐记录。历史默认时钟是模拟延迟，标签不是报告真正首次发布的时间。若报告只覆盖开场若干分钟，不外推成整夜或整日无信号。

时段日报已把连续证据用于异动区。同一股票合并为一行，标记首次出现、持续有效、转为确认、重新满足和方向反转。已经失效与证据不足分开。完整转变序列位于同一快照的 `trigger_history.json`。用原始行情单独回放时，可加 `--include-lifecycle` 输出同类状态。固定时点抽样报告只显示当前线索，不声称知道何时首次出现。

盘前、常规和盘后日报另列「本交易日上时段异动记录」。同一操作目录下，仅承接本轮行情收齐前已完成可读回执的同交易日、同源报告，并检查股票仍在本轮采集范围、证券身份相同。换代码主体、晚到报告、模拟时钟或校验失败的归档不会补入旧截面。没有可核验的历史不代表上时段没有异动。这部分只是供人工复核，不进入本时段新信号、排序或量能确认。纳入的历史另存 `phase_handoff.json`，快照 manifest 绑定其哈希，续跑和离线复核不需要再读取旧指针。

### 复核开盘和收盘竞价

启用波段复核时，时段详报可从连续、同源 SIP 逐笔档案展示挂牌交易所真实开盘成交（`O`）。盘后首窗也检查挂牌交易所收盘竞价成交（`6`），其价格不会替代正式日线收盘价。只有身份、挂牌场所、tape、正成交量和当时可用的时间都能核验时才显示。交易中心的官方数值消息（`Q`、`M`）不能当成交。不用第一笔普通成交、其他交易所的成交或盘前报价作替代。历史模拟仍标明可用时钟是模型。缺所属场所证据、相互冲突的成交或没采到竞价的报告不填值。[Alpaca 成交条件](https://docs.alpaca.markets/us/docs/market-data-faq) · [NYSE TAQ 场所与 tape 编码](https://beta.nyse.com/publicdocs/nyse/data/Daily_TAQ_Client_Spec_v4.0.pdf#page=64)

另可对正式 SIP 日线做只读对账。在同一常规交易日分别于常规收盘后 20–25 分钟、盘后结束后 20–25 分钟、以及下一个交易日的盘前运行 `capture`。早收跟随时段日历。每次使用相同代码、配置和新文件名。工具直接读取正式筛选使用的七个日历日原始 SIP 日线，无生产缓存和指针写入，也不允许用历史时钟补造当时快照。

```bash
.venv/bin/python scripts/audit_session_sip_bars.py capture \
  --session YYYY-MM-DD --symbols QQQ,MSFT,WMT --output /path/to/new/close.json
# 到后两个窗口重复 capture，把输出改为 late.json 和 next.json
.venv/bin/python scripts/audit_session_sip_bars.py compare \
  /path/to/new/close.json /path/to/new/late.json /path/to/new/next.json \
  --output /path/to/new/daily-input-diff.json
```

对账逐股报告缺失、原始日线字段变化、收盘价乘成交量和正式价格／流动性预筛是否翻转。缺少其中一次可先做两点对比，不能标为完整对账。通过该小样不代表完整正式名单、同行横截面及全部指标不变。若看到变化，再用保存的版本独立核对受影响的正式结果，默认不改门槛。

### 为连续刷新提供同时钟量能档案

先用 `scripts/capture_session_market.py volume-history` 从此前同一行情源、同一时段、同一美东截止时钟的已封存窗口生成一份历史。不同钟点分别生成，放在同一个目录。连续运行时把它们冻结成一个目录索引，单个任务不需要每五分钟更换参数。

```bash
.venv/bin/python scripts/capture_session_market.py volume-catalog \
  --output /path/to/volumes/catalog.json /path/to/volumes/sip-overnight-2110.json \
  /path/to/volumes/sip-overnight-2115.json
.venv/bin/python scripts/run_session_operation.py --enable \
  --root outputs/session_operations --universe /path/to/frozen/universe.json \
  --symbols MSFT,WMT --volume-history /path/to/volumes/catalog.json
```

索引仅允许同目录内的历史文件，同源、同时段、同钟点只能登记一个版本。不要覆盖已经参与报告的索引或源文件；刷新历史时用新文件名。操作选择当时已经可用的当前及较早钟点。当前钟点缺历史时保留异动线索，不按其他时段、其他钟点或其他行情源替代，也不把后来才可用的数据倒灌旧信号。模拟延迟的量能样本不进入实际采集模式。确需使用单份历史时，仍可直接传给 `--volume-history`。实际采集走到别的钟点时它不会充作当前历史。

封存的截面保留用过的历史内容，`run_manifest.json` 的 `volume_input` 列出输入索引和使用文件的哈希。离线复核不依赖原目录仍在线。当前钟点有历史文件，也不表示已经达到可用历史天数或量能确认门槛。

### 在时段报告中检查下行研究

下行用独立的 SIP 研究截面，不继承多头的 Top-15、入榜方向或需要 QQQ 日线评分的条件。采集须覆盖该时段冻结底单的全部合格证券，逐窗核对范围及股份身份。有完整查询但未返回可用报价或财报的证券仍计入漏斗，不要求它们都能完成多头评分。`--symbols` 窄样本及固定尾窗的历史抽样不能当完整同行截面。报告分别列底单、实际采集、身份匹配及可用报价数。若已查但没有可核的同行比较，显示资料不足，不误写为「筛选完成但无候选」。原有 S0/S1/S2 条件和同业最小数不变，借券状态未知时不作补全。该功能不改正式收盘的下行研究。

有完整时段截面时，报告 `session_downside_cohort.json` 保留 S0、S1、S2 的原排名，以及同名额、固定五席和 S0/S1 财务对照。可以在取未来标签前冻结这三组，也保留未通过数据验收的日期以便对账。

```bash
.venv/bin/python scripts/evaluate_session_research.py freeze-downside \
  --snapshot /path/to/session/snapshot --output /path/to/new/short-cohort.json
.venv/bin/python scripts/evaluate_session_research.py capture \
  --cohort /path/to/new/short-cohort.json --output /path/to/new/short-execution.json.gz
.venv/bin/python scripts/evaluate_session_research.py evaluate \
  --cohort /path/to/new/short-cohort.json --execution /path/to/new/short-execution.json.gz \
  --output /path/to/new/short-result.json
```

工程小样用 `--smoke`。实际采集报告另传 `--recorded-report-root`，冻结后以核验可读时间起算，不能用行情截止时间代替。模拟以买一卖空、卖一回补，计入价差、报价深度与主／压力两套反应时间和滑点，持有到第一个仍可进入退出窗的常规收盘。同一组另报不含借券费、假设 5% 借券费加 2% 年化股息补偿、假设 15% 借券费加 4% 年化股息补偿。没有实际借券证据时这些只是成本场景。无信号的完整日期固定五席为现金，没到期或缺退出时不填零。

### 区分旧专题和本时段专题

日报和周报先列当时可用的上次正式专题归档，再显示独立的本时段专题及 Research Pool。低估、行业趋势和动量沿用正式归档中的日级防守开关，不能用暂时报价解除暂停。Research Pool 独立于该开关。两个区块都不进入多头 Top-15。Growth Compounder 和 Secondary Radar 仍由同一批时段决策呈现。

新专题榜要求 SIP 连续采集覆盖该时段冻结底单中的全部合格主题成员。已查询但没有同步报价的股票按覆盖缺口单列，不参与排名。有同步报价且通过旧价格／流动性门槛，但缺必须财务或日线的股票会使截面显示「输入不足」。计算同业分位与原专题排序时使用该合格主题截面，并继续使用原同行最少五家的规则。AI 价格联动分使用截至相同常规收盘的股票与配置基准 ETF 回报。有完整可比证据且条件无人满足，才显示「已评估，无入选」。只有确需这一步且主题行情范围完整时才另外补取基准 ETF。封存目录中的 `session_topics.json` 提供各组状态、计数和前次正式 manifest 的身份。

### 研究发现策略时用哪三组对照

固定五席对照使用同一批旧榜外、具备可核时段涨幅的股票。D 仅以时段涨幅排序。E 只用此前已发布的 Quality 评分排序，最近 20 根可核的完整 SIP 常规日线平均成交额作为同分时的次序。F 用确认上行、且符合当前统一质量与入场规则的股票排序。每个席位占五分之一预算，空席是现金。没有先前评分的池外股仍可出现在 D 或 F，但不被补成 E 的低分或高分。没有可用旧评分时不报告带 E 的有效收益差。

给 `scripts/evaluate_session_research.py freeze` 追加 `--discovery-five all`，可同时冻结旧榜外合计、原池榜外、原池外三组范围。然后用现有 `capture` 和 `evaluate`。同一成交窗会在各组之间复用。控制名额、成交时钟和成本，但仍需看实际投入和覆盖；零成交或全现金不能被解释为选股优于另一组。

### 用旧 SIP 归档做单列历史对照

只有明确知道使用哪一份归档时，才给 `scripts/freeze_session_comparison_scope.py` 指定 `--reconstructed-sip-session YYYY-MM-DD --baseline-root /path/to/archives`。它要求全套生产 SIP 归档通过校验，且生成时间不晚于对应的模拟时钟。它不会把生成时间改写成正式发布时刻，也不接受旧 IEX 快照。后续补评仍用原 `--scope-plan` 和同一个 `--baseline-root`，每次都核对名单、决策文件和 SEC 映射哈希。若此前的 SEC 发行人映射存放在另一套归档，可在采集量能时加 `--identity-history-root`。该选项只用于校验历史代码身份，不更换参考名单或行情源。

这类日报标注「SIP 归档重建」。冻结回测在 `universe_mode` 中保留该状态，按它单列收益与样本，即使和真实已发布的对照同处一个批次也不合并。不应把这批结果用作正式策略推广的独立验证。

更早没有 SIP 日报时，可用 `--frozen-sip-dataset /path/to/dataset.csv --frozen-sip-session YYYY-MM-DD` 从已封存的 SIP 日级特征重建参考榜。原 CSV、同名 `*.meta.json` 和同目录 `success.json` 的校验值必须匹配。选择时不读取未来标签，不使用只有日期、无法证明在参考收盘前可见的同日财报。按旧档案说明区分真实历史 watchlist 与近似池，并按基准当时的趋势状态分开统计。给 `prepare_session_research.py` 传入同一个数据集与同一份配置。此入口只比较原池 A 与 B，不支持用今天的映射去假定历史池外身份，所以没有 C−B 或固定五席发现归因。

### 用实际发布回执做纸面回测

默认 `freeze` 仍用历史模拟时钟。要验证实际采集的名单何时可以用于研究，在隔离运行成功后显式提供报告根和快照目录。

```bash
.venv/bin/python scripts/evaluate_session_research.py freeze \
  --recorded-report-root outputs/session_operations/reports \
  --snapshot /path/to/published/session/snapshot --smoke \
  --output /path/to/new/observed-cohort.json
```

`--smoke` 用于不在固定评估时刻的窄范围试跑。结算计时从回读成功起算，不从行情截止或模型延迟起算。主模型和压力模型的入场窗必须都能放在原时段内。如果报告太晚、没有可核回执，或只用历史行情回放生成，不能进入这类验证。回执证明本地报告可读，不证明用户已在聊天组件收到，也不证明已真实成交。

入场和退出窗可分两次保存。第一次 `capture` 只取已经可用的窗口。退出到期后对同一冻结名单加 `--reuse-entry /path/to/first-execution.json.gz`，新文件继续使用原入场报价，只补未取到的窗口及本轮可核的公司行动。已完整查询而报价为空的窗口也要原样保留，不刷新成后来才出现的证据。新执行文件记录所用原文件解压后 SHA256。名单、报价窗口或证券范围不一致会停止。第一次结算文件、原名单和报价不要覆盖。

备份时保留相同目录布局下的快照和 `reports/publication_history/<manifest-sha256>.json`。较新名单覆盖最新指针或同截点发布修订后，仍可用原回执核验旧版本。若写入回执前中断，仍指向同一份快照时可以正常重试补写，但会以实际重试核验的时间为准。若旧版本已经不在指针上又没有归档回执，不倒填假定时钟。

### 在同一名单上研究不同持有期

用已有的冻结 A/B/C 或 D/E/F 名单即可，无需重新跑选股。多持有期的输出独立于原研究，不改原始名单、成交证据或结果。

```bash
.venv/bin/python scripts/evaluate_session_horizons.py capture \
  --cohort /path/to/cohorts.json --asof 2026-12-07T05:38:00Z \
  --output /path/to/new/execution.json.gz
.venv/bin/python scripts/evaluate_session_horizons.py evaluate \
  --cohort /path/to/cohorts.json --execution /path/to/new/execution.json.gz \
  --output /path/to/new/result.json
```

默认比较信号可见后入场和等下一次常规开盘入场。退出标签包括第一常规收盘、入场窗后第一常规开盘及 5、20、60、120 个常规交易日后的收盘。日数以主模型第一收盘为第零日。可用重复的 `--horizon` 或 `--entry-mode` 自选标签。每个报价窗只查询一次，并绑定场所、开始及结束。早收与假日跟随常规日历。开盘标签以开盘起五分钟内的第一个可用双边报价取价，不假设一定参加开盘竞价。

要检验首个常规收盘后是否回吐，可显式选 `--horizon first_close --horizon after_first_close_open`。后者是首个常规收盘之后的下一常规开盘，与「入场窗后第一开盘」不同，夜盘和盘前尤为如此。它不是默认标签。可用 `--reuse-execution` 扩展同一名单、同一标签成熟时刻的旧证据，自动保留已经完整的报价窗。加 `--offline` 时，缺任一所需报价窗或公司行动覆盖会停止，不接触行情或账户配置。

尚未到期时不请求未来行情，回报保留为空。到期但缺行情、缺深度或缺可核公司行动时也保留为空，并另记原因。生效日期清楚、没有零股的拆股可调整实际持股数；明确的美元普通现金股息按除息归属计应收。无法核实的合并、除权、零股和特殊分红不猜测。行情与公司行动有不同的入库时钟，结果记录所见公司的处理日期搜索范围，不把供应商的返回当作完整性保证。[Alpaca 公司行动接口](https://docs.alpaca.markets/us/reference/corporateactions-1)

如果已有档案的行情到期，但公司行动查询只涵盖退出交易日之前的处理日，持有仓位仍不可结算。已明确没买入的席位保持现金。要补同日退出的完整日级处理范围，至少等该纽约日期结束后另存结算证据。供应商日后补录仍可能需要复核。

有明确一级证据时，可给 `evaluate_session_horizons.py evaluate` 增加 `--action-review /path/to/action-review.json`，另存一次重算。不用再请求行情或重排名单。复核文件绑定名单、解压后的原始结算文件及逐事件哈希。支持有日期和来源、能核对股份身份的同代码一比一换股、收购方原普通股不变、普通美元毛股息，以及已交割、按固定美元金额全现金收购的被收购方普通股。不从供应商的处理日推断生效，也不从未知税率推导股息。输出为税前口径，不代表账户实际到账。无法核验的事件仍不结算。

现金并购用 `cash_termination` 记录应收及终止依据。没有卖出成交、卖出报价或场所，不扣交易所卖出成本，不把现金提前再投。比较仍等预设持有期到期。如果现金收购与计划买入或退出同日，只有可核的实际生效时间足以排定先后时才结算。换股、混合对价、有选择权的并购仍需另行核验后支持。

### 解释两组回测差异

已有普通 A/B/C、D/E/F 或多持有期结算时，可在独立目录做离线核对。不会重新取数或重新排名。

```bash
.venv/bin/python scripts/evaluate_session_research.py audit \
  --cohort /path/to/study.json --execution /path/to/execution.json.gz \
  --result /path/to/result.json --output /path/to/new/attribution.json
```

核对名单、报价证据哈希、席位、逐笔金额和每日收益。配对差异拆为换入股贡献、换出股原贡献，以及同股共同部分。同股、同名额却出现不同入出场时点或成本时拒绝归因。空席仍占固定预算，缺报价或未到期不填零。跨日周转按两份已冻结名单的计划等权和现金差额计算，不当作真实成交额。复核同时给出双方实际投入、有无名单变化、去掉最大正贡献股或日期的敏感性。开盘对照只有两边同一入场、且实际退出窗在第一收盘之后才成立。只有入场和退出报价的研究不能据此估计最大持仓内逆向波动。

## 可选的窄范围定时示例

先用手工命令验收同一台机器的 Python、数据权限、冻结底单和两个连续窗口，再考虑定时。下面是 Linux 用户级 systemd 示例，无需替换正式收盘任务。示例路径须换成部署机的绝对路径。运行用户需能读取工作区现有的行情配置和写入独立输出根。

`scanner-session-pilot.service`

```ini
[Unit]
Description=US equity session research pilot

[Service]
Type=oneshot
WorkingDirectory=/srv/scanner
ExecStart=/srv/scanner/.venv/bin/python scripts/run_session_operation.py --enable
```

`scanner-session-pilot.timer`

```ini
[Unit]
Description=Run the isolated session research pilot every five minutes

[Timer]
OnCalendar=*-*-* *:0/5:15 UTC
AccuracySec=1s
Unit=scanner-session-pilot.service

[Install]
WantedBy=timers.target
```

仅在部署者自行启用时才会运行。美东假日、正常休市和早收间隔由程序日历判定，无须在 UTC 定时器里硬编码。执行超出五分钟时不要开并发副本，可在恢复命令中临时调高 `--max-windows` 补齐同身份的遗漏窗口。不要在一个时段未完成时换底单或增减代码。要在跨时段试点中保留交接，可使用同一个报告根以及开场前已经冻结、身份不变的底单。更长的运行应在对应新交易日前主动准备及切换新的底单，并确认不会影响前一时段的延迟尾窗。时段范围、入榜质量和耗时未通过验收前不把该示例改成全市场。

## 故障、重试与回滚

- 遇到中断时使用原参数和原根目录重试。已完成的分片会被核对后复用。若延迟、底单 SHA 或分片规则发生变化，用新根保存研究，不覆盖原始证据。
- `phase_anchor_missing` 表示底单在开场后才冻结。保留真实已采窗口。用一个独立的小样研究可以回放采到的时段，不应把它作为完整的实际采集快照。
- `closed`、`collecting` 或 `catching_up` 不发布报告。缺失或损坏的归档不能作为新输入。上次报告可读，使用者应看它的截止时间。没生成新归档时不会更新报告指针。
- 任务执行时逐阶段记录 `running`。若进程退出且没写出终态，状态命令显示 `interrupted` 和最后记录的阶段。用原命令重试可继续利用已封存文件。
- 同一时点的新版本默认只归档，不覆盖当前指针。确认需要以新版本替换时，在任务上填写 `--revision-reason "实际变更说明"`。旧快照保留，重试已替换的旧版本不能回退指针。
- 要回滚，停止显式启动的时段任务。如果采用上面的示例，停止并禁用 `scanner-session-pilot.timer`，等正在运行的单次任务退出。另存 `outputs/session-settings.json` 后，从其原路径移出，并在不传 `--session-root` 的情况下重导首页。旧归档、正式决策和个人笔记仍可保留。

历史研究的名单范围、部署权限验证、数据哈希和未完成验收见 [四时段实施检查点](agent_specs/us_equities_23h_progress_20261207.md)。[完整方案](agent_specs/us_equities_23h_implementation_and_validation_20261207.md)
