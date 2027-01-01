# 统一股票卡片与名单关系 · Goal 实施与验收方案

2027-01-01 · **Goal 已实施，独立审查及两项修复已完成**。基线为 [v2.5.1](../releases/v2.5.1.md)（`d59fec4`）。对应 [v2.6.0 发布说明](../releases/v2.6.0.md)。

读者在任一名单找到股票后，应当能看清它的正式判断、入选这个栏目的原因、还出现在哪些栏目，以及在哪里查看唯一一份完整证据。保留 Momentum Watch 第一位和现有多层折叠体验。

## 一、可直接使用的 Goal

> 按本文件实施一个 Goal，依次完成阶段一 P0-1 至 P0-4、阶段二 P1-1 至 P1-2。仅调整离线 HTML 阅读层，复用同日正式决策和已验证归档。使用历史副本和少量构造样例验收，交付手机与桌面预览、测试结果和手册更新。不得修改生产选股、正式归档、调度或研究统计。完成后停在独立 Code Review 前，不自动提交、推送或发版。

| 阶段 | 交付 | 预计工作时间 |
|---|---|---:|
| 一 | 核对归档名单，提升榜外优先复核，统一卡片、标签、详报入口和跨栏往返，生成第一份可点击日报 | 3–5 小时 |
| 二 | 解释排名、入选和未入选原因，核对日周榜身份，完成手机适配、回归、预览和手册 | 2–3 小时 |

总计约 5–8 小时，按一名执行者、环境和历史样本可用估算，不含人工审查、返工及发布。两阶段连续执行，第一阶段留预览和进度记录，不要求中途审批。审查提出的四项证据与身份要求、三项阅读体验改进均已纳入下列任务和验收，不另设阶段。

## 二、需要解决的真实问题

下表来自本地 2026-12-03 正式 SIP 归档与对应的 v2.5.1 阅读页。它是回归样本，运行时不得按日期、代码或数量写特例。用户反馈的另一份报告有 42 只观察股和 18 只 Radar 成员，未提供该期原始归档，不把两期数字混用。

| 核对项 | 实际证据 | 对设计的影响 |
|---|---|---|
| 重叠 | Watch 52 只、Growth 10 只，交集为 TLN、LSCC、UI、HEI、PWR、MPWR | 保留两个筛选入口，明确交叉标签。该样本 Watch 是简化详情，未复现同股两份 Full Report，另用构造输入验收重复详报 |
| 榜外优先复核 | 全池有 9 只正式 `PRIORITY_REVIEW` 未进日榜，旧 Radar 只列 8 只。APH 在 Growth 第 4 位，已被 Radar 排除 | 直接读取正式状态与日榜差集，不能把旧 Radar 数字当成总数 |
| 评级 | COP、LIN、TRGP、JCI 属于 B 级且已是优先复核 | 移除阅读页中笼统的 “Quality A + READY” 描述 |
| 名次 | LSCC 是 Watch 第 5、Growth 第 2、全池第 41。APH 全池第 5 却不在正式日榜 | 区分栏内名次、全池优先级及经过稳定规则选出的正式名单 |
| 证据范围 | PANW 在 Watch 第 7，当日无对应归档详报 | 有决策就显示可核验摘要。无完整证据时说明缺失，不生成空入口 |

## 三、先确定读者看到什么

### 1. 日报结构

保留英文、默认深色、内部滚动、一级栏目默认收起、多个栏目可同时展开。首页不恢复 Quick Jump，不新增一屏说明。标题下用一句话解释关系，详细规则放在末栏。以下是上述样本的布局示意。

```text
Daily Snapshot
722 stocks · Defensive market · 15 on list
Action List is the official shortlist. Research views can overlap.

+ Momentum Watch              52 stocks
  For research only. Not an entry signal.
+ Action List                 15 stocks
+ Off-List Priority            9 stocks
  Priority Review outside the daily shortlist
+ Research Watch               3 screens
    + Growth Leaders          10 stocks
    + Secondary Watch          5 stocks
    + Topic Screens           Paused
+ Downside Research           No candidates
+ Coverage & Methodology
```

只有展开 Research Watch 才显示三个子栏。标题数字注明单位，`screens` 只数实际存在的子栏，`stocks` 只数本栏去重证券。不要把各栏直接相加。没有该栏目历史证据时保留可用的旧摘要或标明 `Unavailable`，不能误报零命中。保留风险、新鲜度、缺失数据提示及下行研究独立性说明。

### 2. 日报的两个维度

- **正式位置**只有三种。进入当天正式名单为 `Action List`，其余正式优先复核为 `Off-List Priority`，其他为 `Outside daily list`。正式位置与原始 Action、Entry 分开显示。宽限留榜股票仍属于 Action List。
- **研究归属**允许多选。Momentum、Growth、Secondary Watch、专题和 Downside 表示不同研究视角。Breakout、Recovery、Leader 表示动量形态。Grace 表示经核验的留榜原因。形态、标签与评级均不能代替正式状态。
- **主要展示位置**决定详报放在哪里，不改变证券属于哪些名单。对同一股票不创建新的综合评级或总排名。

## 四、阶段一 · 四项 P0

### P0-1　按真实名单重组栏目

以同一报告日、同一正式快照为范围。先建立每个栏目的有序证券列表及反向归属，再渲染 HTML。按以下顺序确定来源。

1. **正式名单**以已校验 manifest 的 `daily_symbols`、`weekly_symbols` 为准。评级、分数、Entry、Action、风险和全池名次取同日 `StockDecision`。
2. **历史附加名单**以对应报告中实际发布的成员及出现顺序为准。日报只认 `action_list.md` 对应分组。按归档渲染版本识别标题或折叠分组，用组内证券标识和同日决策核对。旧 Radar 行首的全池名次不能当成组内编号。不得从全部详报链接、周报成员或补齐后的榜外栏反推日报归属。
3. **核对与降级**。可用现有视图模型核对 Growth 和 Secondary 的成员、顺序。结果冲突时保留可核验的归档顺序，显示 `Archived order`，记录差异，不用今天的公式解释当时名次。原分组无法可靠识别时保留清理后的原文并标明 `Membership unverified`，不生成未经证实的交叉标签、计数或排名。经核实的空组才可显示 0。
4. **阅读层派生栏目**按下表生成 Momentum Watch 与 Off-List Priority。不得据此修改历史报告的原始可见集合。

| 新入口 | 数据来源和边界 | 与其他入口的关系 |
|---|---|---|
| Momentum Watch | 复用 [screen()](../../src/ai_value_scanner/decision/momentum_watch.py) 的完整 `watch`，默认前 15，余项可展开 | 现行规则排除正式日榜与榜外优先复核。允许与 Growth、Secondary 等重叠 |
| Action List | 当前正式日榜，原有分组、顺序、Grace 规则不变 | 不能用全池排名前 15 或所有优先复核替代 |
| Off-List Priority | 全部正式决策中 `action_state == PRIORITY_REVIEW` 且代码不在日榜，按 `(priority, symbol)` 升序 | 不再扣除 Growth，也不沿用旧榜外分组的 15 只截断。超过 15 只可折叠余项，标题报全数 |
| Research Watch → Growth Leaders | 保留原 Growth 成员、排序与最多 10 只的限制 | 与 Watch 或 Off-List Priority 重叠也保留原位 |
| Research Watch → Secondary Watch | 保留原 Secondary B + Entry Ready 分组及顺序，最多 5 只 | 不用新榜外全集重新筛选或补位。若有交叉，显示对应标签 |
| Research Watch → Topic Screens | 原样保留已发布专题、暂停状态和来源 | 只对有可靠逐股证据的成员加标签，不把 ETF 来源当作入选依据 |
| Downside Research | 保留原有独立状态、风险字段、候选明细与 CSV | 不参与正向优先级分层，不能因交叉标签推断方向反转 |

合并旧 Additional Research 与 Secondary Radar 的导航层。旧 Cap-Omitted 的有效成员通过新榜外栏访问。旧 Secondary Watch 和专题不得随父栏目移除而丢失。新榜外栏是阅读层对全池的补充展示，不代表原报告当时已经覆盖这些股票。

**验收**　12 月 3 日显示 15 只正式日榜、9 只榜外优先复核、10 只 Growth 和 5 只 Secondary Watch。APH 保留原 Growth 名次，同时出现在新榜外栏。12 月 1 日核对榜外 18 只及最后一只均可读。另模拟现行计算与归档顺序不同，确认保留原成员和顺序且不误用新公式。

### P0-2　统一股票卡片

正向名单共用同一个摘要组件，固定字段位置。桌面一行显示栏内名次、代码、Quality 等级、Val、Entry 分、20D、Entry 状态。手机分两行，标签紧随其后，首屏无需横滑。只有标题和说明随栏目改变。缺值统一显示 `N/A`，分数两位小数，涨幅一位百分数，排序不使用显示值。

```text
05   LSCC     A                    +34.2%
Val 0.63      Entry 0.78    Watch Pullback
Momentum · Breakout     Growth #2

  Why here              20D +34.2% · RS60 vs QQQ +30.9 pp
  Also in Growth #2     Revenue growth +63.4% · Quality 0.74
  Formal action         Watch Pullback
  Overall rank          #41
  Why not Priority Review
  Risks & next review
  + Full Report · LSCC
```

示意值按样本四舍五入，实际以当日归档为准。Entry 状态与形态分列，尤其要让 `Trend damaged`、风险、Grace 和证据不足保持可见。统一行动分组内的编号为整张正式日榜的位置，不能每组从 1 开始。Downside 保留专用风险内容，不强套多头就绪文案。

**验收**　同一证券在不同栏的代码、评级、估值、入场分、20 日涨幅及正式状态一致。不同的只有栏内排名、归属提示和该栏的入选解释。验证缺值、较长代码和手机窄屏。

### P0-3　交叉标签和计数

每个证券从实际成员表生成标签。主行只显示最有用的形态、交叉归属和必要风险，其余在展开后按固定顺序展示。例：LSCC 在 Momentum 显示 `Growth #2`，在 Growth 显示 `Momentum #5`。APH 在 Growth 显示 `Off-List Priority`，不可误标为正式日榜。

有可核实交集时，在相关研究栏目展开后的首行给出简短的重叠摘要。12 月 3 日 Growth 显示 `6 also in Momentum Watch · 4 outside Momentum Watch`。两数仅相对点名的参照栏计算，合计为本栏去重证券数。余下 4 只中还有 APH 与榜外栏重叠，不能称作全报告新增 4 只。多栏交集按优先展示的参照栏给一条摘要，其余保留逐股标签。统计按完整名单计算，不随默认前 15 或用户筛选改变。筛选命中数另报，不隐藏成员、不补位、不增加开关。

**验收**　真实样本中 Growth 与 Watch 的交集恰为上述 6 只。日榜、榜外优先复核、完整 Watch、Growth、Secondary Watch 五个入口合计 91 个展示位置，按证券代码去重为 84 只。这个对照只用于该样本，不含专题和下行。不同股类代码不按 CIK 合并。

### P0-4　一股一份可用档案

**同一正式快照共享已授权的详报来源，每个独立 HTML 文件各自去重。** 使用快照身份与规范代码定位，CIK 有记录时核对。不得跨期、跨快照或跨股类复用。日报和周报分别自包含。

1. 在 [reader.py](../../src/ai_value_scanner/reporting/reader.py) 写出任一页面前，收集经校验的 `action_list.md` 与 `weekly_review.md` 实际引用的合法详报，取并集。沿用路径白名单、代码核对与 HTML 清理。仅为本页已有的证券挂载正文，引用关系不能改变名单归属。保留独立个股页和 `review-data.js` 的 `detailSymbols` 集合，不扫描目录、不引入未引用附件。
2. 日报完整档案落点按 `Action List → Off-List Priority → Momentum Watch → Growth Leaders → Secondary Watch` 选择。该顺序仅用于确定档案位置，日报栏目展示仍以 Momentum 开始。周报优先放在 `Official weekly review`。其他入口保留紧凑摘要、本栏入选理由和主位置提示，不复制详情正文。专题或下行若是本页唯一引用，保留其详报；若与其他入口重叠，保留专有解释。
3. 有 JavaScript 时，次入口提供 `View in Momentum Watch · #5` 一类页内按钮。展开所有父层、余项和目标股票，定位并聚焦，不打开相邻股票或新窗口。若目标被过滤，提供明确的 `Clear filters & view` 操作，不静默改筛选。
4. 主位置提供 `← Back to Growth Leaders` 一类返回按钮，名称随来源变化。只在当前页面记住最近一次跨栏跳转的来源、滚动位置、折叠状态和筛选条件。返回时恢复跳转前的视图和来源按钮焦点，包括为查看目标临时清除的筛选。无需浏览器历史栈或持久存储。无 JavaScript 时隐藏往返按钮，保留主栏目名、代码、原始位次和原生展开路径。
5. 两份原文都没有授权详报时，展示实际可用的同日证据及 `Full report unavailable`，不要伪造完整档案。已声明为必需的归档文件损坏时继续执行原校验规则，不放宽发布校验。

**验收**　构造两个栏目都引用同一份详报的输入，核对该股只有一个实际的内联详报节点，两个入口均可定位。用 LSCC 从 Growth 跳到被筛选隐藏的 Momentum 卡片再返回，另测目标在折叠余项内的情况。BILL 的详报只由周报授权，日报 Watch 第 20 仍能展开一次，不能因此获得日报 Growth 标签。PANW 保留缺失提示。所有内部 ID 唯一，按钮均有目标，无空按钮、失效相对链接或 `href="#..."`。

## 五、阶段二 · 两项 P1

### P1-1　说明为什么排在这里

每栏展开后只用一行英文说明排序。摘要编号统一为 `List rank`，展开后展示 `Overall rank`（归档正式全池优先级）。互不比较不同栏的第 1 名。沿用现有排序，不生成混合评分。

| 栏目 | 英文短说明 | 需要保留的细节 |
|---|---|---|
| Momentum Watch | 20D return, then strength vs QQQ and quality | 60 日相对强度、质量分均降序，最终按代码升序 |
| Action List | Official shortlist order with retention rules | 稳定和宽限规则影响入选，实际顺序取归档 |
| Off-List Priority | Overall priority outside the daily list | 正式全池优先级升序，同名次按代码 |
| Growth Leaders | Quality, revenue growth and strength vs QQQ | 复用 [attention.py](../../src/ai_value_scanner/decision/attention.py) 的既有排序。公式及财报窗口扣分放到方法说明 |
| Secondary Watch | Overall priority within the archived B-ready group | 保留归档组内顺序和上限 |

Growth 方法说明应准确写出 `Quality + 0.5 × clip(Revenue YoY, 0, 1) + 0.5 × clip(RS60 vs QQQ, 0, 1) − earnings penalty`。财报窗口风险扣 0.06，得分按现有六位精度比较，再按质量分、Entry 分降序及代码升序。历史版本来源不明时用 `Archived order`，不把现行公式套到旧数据上。

卡片展开后用一行 `Why here` 展示最能解释本栏排序的同日数值。跨栏时用一行 `Also in …` 给出另一栏的关键依据，参见 P0-2 的 LSCC 示例。Momentum 优先显示 20D 与 RS60，Growth 优先显示营收增速与质量分。相对 QQQ 的差值用百分点（pp），增长率用百分数。缺项省略，依据不足时只报已核实的位次。避免声称单个指标决定精确排名，不新增分数。

**验收**　LSCC 同时显示 Momentum #5、Growth #2、Overall #41，能读到各栏对应的不同依据。切换筛选后原名次不重排。正式日榜仍与 `daily_symbols` 逐项一致。

### P1-2　说明为什么出现、为什么没入榜

展开卡片先解释该入口，再展示正式状态和证据。每种说明优先使用一到三条当天已有事实，完整门槛按需展开，不重复堆叠长段文字。

| 场景 | 展示 | 证据条件 |
|---|---|---|
| Momentum / Growth | `Why here` | 形态、20D、均线、相对强度或营收增长、现金转化等本栏依据。缺项不推断 |
| Secondary Watch | `Why here` | 说明已核实的 B 级、Entry Ready 和归档组内位次。是否获得优先复核单独看正式 Action |
| 正式名单 | `Why on list` | 优先复核、宽限留榜或已核验的其他入选原因。缺少原因时保留已入榜事实 |
| 正式优先复核但不在日榜 | `Why outside Action List` | 容量原因经核实才显示 `Shortlist capacity reached`，否则显示 `Qualified for Priority Review · Selection reason unavailable` |
| 其他榜外公司 | `Why not Priority Review` | 使用已有质量路径、Entry 阻断项和市场确认依据。警告与硬阻断分开，缺证据显示未知 |

复用 [build_research_day() 与 entry_explanation()](../../src/ai_value_scanner/decision/research_workflow.py)。解释未获优先复核时同时读取 `actionBlockers`、Entry 阻断项和市场确认依据，按实际失败的路径展示观测值和门槛。Entry Ready 只表示入场条件就绪。不能因没有 Entry 阻断项就推断为容量不足，也不能把风险提示升级为硬阻断。

容量解释须同时满足以下条件，任一缺失都只保留已获资格的事实。

- 当期 manifest 的 `input_provenance.decision_attention_cap` 是正整数（排除布尔值），且不小于当期日榜和周榜各自的实际长度。不得用推算值、满 15 只、全池名次或旧 Cap-Omitted 标题代替。
- 既有工作流确认相邻交易日、策略版本、正式 SIP 来源、时钟及所需的发行人身份可比。按归档上限回放的正式日榜与 `daily_symbols` 逐项一致。
- 该股经核验的 `reason` 为 `outside_capacity`。不要修改原始记录或研究工作流来满足展示要求。Grace 仍沿用既有核验结果，不因旧档缺少容量字段而抹去。

**验收**　12 月 3 日 ABNB 为 `ENTRY_READY`、`HOLD_MONITOR`，显示 B 级质量置信度 0.767 低于 0.80。COP 等已获优先复核的 B 级股票不显示“为何未获优先复核”。覆盖 Grace、普通榜外阻断、容量已证实、上限缺失或无效、无可比上期、留榜同代码换 CIK 和回放不一致。日报只讲当期结论，不恢复历史对比。

## 六、实现范围与兼容边界

- 优先修改 [daily_snapshot.py](../../src/ai_value_scanner/reporting/daily_snapshot.py) 和 [reader.py](../../src/ai_value_scanner/reporting/reader.py)。复用 [view_model.py](../../src/ai_value_scanner/decision/view_model.py) 的归档版本口径和 [integrated.py](../../src/ai_value_scanner/decision/integrated.py) 已计算的选股依据。新增代码限于小型阅读投影和共享卡片。优先从既有结构化输入取数，再与归档成员核对，不按显示文本重建决策。
- 按归档渲染版本同时验证标题式旧文档与分组折叠式文档。保持路径白名单、转义和 HTML 清理。复用已授权详报时核对同一代码，避免重复 ID 或错挂其他证券。
- 在 [trend_review.py](../../src/ai_value_scanner/reporting/trend_review.py) 中只将 `Official weekly review` 个股摘要对齐统一布局。共享卡片必须明确当前名单上下文。正式周榜的位置和编号只取 `weekly_symbols`，保留同日正式 Action、Entry 和 Overall rank，不能注入日报的榜外身份、Grace、日榜排除原因或日报交叉标签。其余 5/20/60/120 日变化、遗漏审计、时间线和历史可见集合保持原义。不要把新展示位置回填进历史覆盖。
- 原始 Markdown、决策快照、manifest、归档校验、历史选股与研究代码、`review-data.js` 数据契约、盘中和四时段报告均不改。正式 SIP 导出仍按既有流程运行。不新增 CLI、用户配置、数据库、在线服务或外部资源。

## 七、验收、预览与交接

### 历史样本与预期结果

下表来自对本地 2026-11-06 至 2026-12-03 共 19 期归档的只读核查，列出四个重点验收日。以下是新页面的验收目标，尚未执行。真实归档仅用于本地隔离核对，单元测试用小样例，不依赖 Git 忽略的生产数据。

| 报告日 | 核对重点 | 预期结果 |
|---|---|---|
| 2026-11-20 | 空栏、Grace、跨报告详报 | 榜外优先复核为 0。CCC、TXN、BRKR、AAPL 保留已核实的 Grace。核对 CVCO、MAS、VLTO 在日报 Watch 可读同日周报引用的详报 |
| 2026-12-01 | 超过 15 只、交叉归属、无归档容量 | 榜外 18 只由旧 Cap-Omitted 15 只、Growth 的 APH 与 PLTR、Secondary 的 EMR 组成。保留原分组位次。即使研究记录返回 `outside_capacity`，也不写成容量已满 |
| 2026-12-02 | 明确记录容量的正例 | 归档上限 15，榜外 12 只。带上前一交易日核验回放，满足 P1-2 全部条件的股票可显示容量原因 |
| 2026-12-03 | 统一卡片、交集、角色与详报 | 核对 91 个位置、84 只证券和 6 只 Watch/Growth 交集。APH 在日报为榜外优先复核、Growth #4，在正式周榜为 #5，周榜卡片不显示日榜排除文案。另核对 LSCC 排名与往返、BILL 详报、PANW 缺失和 ABNB 质量路径 |

### 执行与交接

1. **先存基线**。记录 Git 提交、输入日期和归档摘要，使用正式发布指针及完整 `production/` 的临时副本。四个验收日连同 11 月 19 日和 11 月 30 日的前日上下文一起复制，保留指针实际指向的完整快照。基线与新版使用相同的隔离输入，分别保存导出结果。只对重复引用、身份冲突、旧格式无法识别等样本缺口补构造测试。不等待新交易日，不下载数据，不启动大规模回测。
2. **验证数据和导航**。按 P0/P1 样例核对名单顺序、跨栏标签、唯一档案、空栏、缺证据、筛选和排序。核对原始归档未变，正式日榜、周榜、完整 Watch、Growth 和旧 Secondary Watch 未因展示调整而增删重排。历史统计、独立个股页代码集合与 `detailSymbols` 仍与基线一致。
3. **离线阅读**。选 12 月 3 日的日报和周报分别复制到没有其他文件的目录。在 390 × 500 手机窗口和普通桌面窗口检查深色、内部滚动、多个栏目同时展开、最长卡片及返回顶部。启用 JS 核对跨栏往返、焦点和筛选恢复。禁用 JS 核对能从次入口按提示找到主档案。对照导出大小和耗时，有明显重复渲染再优化，不设武断的字节或秒数门槛。
4. **测试与文档**。在 [发布测试](../../tests/test_decision_publication.py)、[观察栏测试](../../tests/test_momentum_watch.py) 和 [趋势测试](../../tests/test_trend_review.py) 附近补最少必要的回归用例。更新 README、[使用手册](../swing_trading_user_guide.md) 和 [阅读目录说明](../../outputs/reports/README.md)，明确旧 HTML 需重新导出、名单关系与无脚本阅读方式。

以下命令在实施阶段运行，`CASE` 指向已准备好的隔离副本，不能指向生产目录。第一条检查最新一期导出，第二条覆盖上述历史样本。

```bash
.venv/bin/python scripts/export_reading_reports.py --snapshot-root "${CASE:?}/decisions"
.venv/bin/python scripts/export_reading_reports.py --snapshot-root "${CASE:?}/decisions" --include-history
PYTHONPATH=tests .venv/bin/python -m unittest test_decision_publication test_momentum_watch test_trend_review
.venv/bin/python -m unittest discover -s tests
```

将两阶段进度、预览路径、测试结果、真实数据和构造样例的区别、未能验证的限制记在本文件末尾。预览与明细放在 Git 忽略的 `outputs/unified_stock_cards_preview/<date>/` 下。中断后先检查工作区和证据再续跑。交付后进行独立审查，发布由用户另行决定。

## 八、实施记录 · 2027-01-02

基线 `d59fec4`。离线副本和预览根目录为 `outputs/unified_stock_cards_preview/`，未纳入版本控制。使用同一份正式指针和六期 production 副本。输入清单见根目录的 `baseline.sha`。11 月 19 日、11 月 30 日只作为相邻交易日上下文。没有重跑扫描、下载行情或改动策略。

### 阶段一

- 新增阅读层名单投影，按归档分组取得 Growth 和 Secondary 的实际成员与顺序。日报增加完整榜外栏，研究栏保留交叉标签和独立入口。同日经验证的两份报告共用已授权的详报，各页独立去重。第一份预览通过最新一期导出生成。
- 12 月 3 日核对 91 个展示位置、84 只证券。Growth 的 10 只中，6 只也在 Watch，另 4 只不在 Watch，其中 APH 仍在榜外优先复核。BILL 可以从日报 Watch 展开周报原文引用的详报，PANW 保留缺失提示。
- 新旧六期对照目录为 `base/reports/history/` 和 `new/reports/history/`。正式日周榜、完整 Watch 和归档附加组顺序一致，个股页代码集合和每期 `review-data.js` 一致。周报四个区间的正文对照一致。未将额外的展示位置计入历史覆盖。

### 阶段二

- 统一正向名单和正式周榜摘要，分开说明栏内顺序、全池优先级、当前 Action 和各入口依据。11 月 20 日没有榜外优先复核，四只 Grace 标签保留。12 月 1 日列出完整 18 只，均未断言容量已满。12 月 2 日及 3 日分别核实 12 只和 9 只容量原因。APH 的周榜第 5 位未带入日报排除文案。ABNB 明示 B 级置信度 0.767 低于 0.80。
- 构造用例覆盖归档名单和当前计算不一致、无法核实的分组、重复引用、专题独有详报、缺失和无效上限、跨栏归属与发行人核验。手册、README 和离线阅读目录说明已同步。
- 预览在 `2026-12-03/` 下，包含 `daily.html`、`weekly.html` 及对应的 `*.html-390.png`、`*.html-1280.png`。浏览器使用本地 Chromium 模拟手机与桌面窗口，未在真实 iOS 客户端中测试。隔离副本有意只包含六期，长窗口的历史数据缺口按原规则呈现。

### 验收记录

- 最终版本隔离批量导出成功，覆盖六期。复核 346 项输入文件（包括正式指针）的 SHA-256 与基线一致。六期日报和周报无重复 ID、无悬空按钮、无失效相对链接，同页详报按证券唯一。
- 12 月 3 日日报由 726,365 增至 880,964 字节，周报由 1,183,318 增至 1,189,897 字节。日报提供更多卡片证据并复用周报授权详报。六期导出基线约 72 秒，最终约 119 秒，后者同时运行全量测试，不能直接视为同等负载下的性能差异。
- 单文件隔离检查通过 8 组，覆盖日报和周报、390 × 500 与 1280 × 870、脚本开关。浅色系统下保持深色，内部可滚动至最长详报底部。验证 LSCC 从 Growth 前往被筛选隐藏的 Watch 后返回，筛选、焦点和滚动位置恢复；禁用脚本时按文字位置找到同股详报。另用 BILL 检查余项内的详报。
- 发布、强势观察和趋势三组定向测试共 61 项通过。首次全量命令在产生汇总前退出（143），随后以详细日志重新执行。
- 重跑 `OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 .venv/bin/python -m unittest discover -s tests -v`，1,769 项全部通过，336.785 秒。补充检查六期日报的全部 37 个跨栏入口，均定位到同代码股票并可返回原处，包括 Watch 第 50 位与榜外第 18 位。
- 初次交接时待独立 Code Review。未更新生产阅读目录中的 HTML，未提交、推送或发布。

### 独立审查与修复 · 2027-01-02

- P1-2 补全入场和防守确认的观测值、门槛及未知状态。摘要最多三项，其余放入原生折叠栏 Additional checks。重新导出 12 月 3 日隔离样本，FFIV 的 RS60 为 3.02%，要求至少 5%，另有四项可展开。
- P0-1 收紧 Secondary 空组判定。仅有 Cap-Omitted 标题不足以确认空组。无法核实的分组保留原文和独有详报，标记 Membership unverified。构造样例覆盖未知标题、总数冲突及已证实的空组。
- 修复后发布、强势观察和趋势三组定向测试共 63 项通过。上文 1,769 项为审查前的全量记录。
