# 美股四时段研究版交接

**2026-12-08 研究版验收通过，生产推广 NO-GO。** 按已批准的研究版口径交付，可在独立目录手动运行。正式 SIP 收盘、现有 IEX 盘中入口、选股参数和调度不变。盘后时段内实际发布和正式日线三点对账转为未来默认启用前的门槛，本次不宣称通过。这不是正式发版。[原验收方案](us_equities_23h_implementation_and_validation_20261207.md) · [本次交付证据](us_equities_23h_progress_20261207.md#12-月-8-日研究版收口验收)

## 现在可以怎样用

1. 要看现在最值得复核的股票，打开对应时段的 `daily.html`，先核对最上方的行情源、截止时间、可读时刻和有效覆盖。单文件可直接发到聊天框，个股详情能在页内展开。
2. 想找新股票，先看榜外异动。**研究线索不等于确认入榜。** 通过其他异动门槛、但缺同源量能历史的原池外股票只保留线索，不凭这条线索进入 Top-15。要按票搜索和记笔记，可从完整离线站点打开「时段发现」或「时段复核」。
3. 想核对扫描状态，用 `.venv/bin/python scripts/decision_status.py --session-root outputs/session_23h_research/live_pre_20261207 --json` 查阅实际试点。正式读者继续使用原日榜和原状态入口。 [运行与回滚手册](../us_equities_23h_operations.md)

### 用真实冻结盘前输入离线试跑

以下命令不取新数据，生成到新的隔离目录。原盘前发布回执保持不变，重放产物不能用于冒充第一次实际发布。

```bash
root=outputs/session_23h_research/live_pre_20261207
.venv/bin/python run_scan.py --config configs/config.production.json --market-session auto \
  --session-market-evidence "$root/capture/sip/2026-12-07/pre_market/archive_20261207T091000Z.json" \
  --session-cross-section "$root/inputs/9935f2c923a8da064b90c4e966bbbc90e87984a0802af3650c6c9591cf3c310e/cross-section.json" \
  --session-output-root outputs/session_23h_research/pilot_handoff_20261207 --session-capture-clock
```

命令最后输出快照路径，打开其中的 `daily.html`。已用当前代码实跑，原榜顺序 PLTR、MSFT、NVDA 不变，全部五只已评分股票的 Quality、Entry、Action 与优先级保持一致。日报和周报均有深色、可滚动、内联详报。验收文件 `pilot_handoff_20261207/verified-handoff.json` 的 SHA256 为 `5059a0becb2e669abb4cbc204b436d2a1543fa40cf14beeecb35ddb2e8f9efee`。全量回归 1,698 项通过，最后补入的归因边界专项 4 项单独通过。

迁移时分开保留运行根的 `capture/`、`inputs/`、`reports/`、`operations/` 和冻结底单，不把证据依赖当成可删除缓存。封存索引引用同目录原分片，不能仅复制一个索引 JSON。券商凭据仍按既有迁移说明处理，不放进研究归档或 Git。

## 四时段交付状态

| 时段 | 工程与报告 | 历史行情覆盖 | 目标账户实际发布 | 经济证据与默认 |
| --- | --- | --- | --- | --- |
| 夜盘 | 已走通真实行情回放、补评与独立 HTML | 新制 SIP 自 12 月 6 日美东晚间开始，旧 BOATS 试跑独立保留 | 12 月 8 日六票加 QQQ 补采开场八个连续窗，按实际时钟发布，并非开场准时逐窗轮询 | 新制 SIP 首夜一份固定时点已结算，12 月 8 日实际发布未结算。BOATS 两个配对日期不代替 SIP。不默认开启 |
| 盘前 | 两窗、补评、HTML、实际回执与离线重试通过 | 有真实 SIP 固定时点样本，日级冻结研究另按原池 A/B 报告 | 12 月 7 日六票加 QQQ 试点实际发布 | 固定时点两个主比较配对日期，实际发布一份底单已结算。不默认开启 |
| 常规 | 两窗、原分片中断恢复、实际开盘成交与报告逐字节复现通过 | 有真实 SIP 固定时点样本 | 12 月 7 日六票加 QQQ 试点实际发布 | 固定时点一个主比较配对日期，实际发布一份底单已结算。不默认开启，原 IEX 监控保留 |
| 盘后 | 真实历史截面回放至独立 HTML 通过，迟到读取核实五只股票的收盘竞价 | 有真实 SIP 固定时点样本和连续开场两窗 | 迟到读取不算时段内发布，仍需到点验收 | 固定时点一个主比较配对日期。迟到读取因超过原入场时段未获纸面资格。不默认开启，正式 SIP 收盘入口保留 |

四个固定时点小样只说明相应输入可结算，不支持稳定收益增量。不同场所、模拟与实际回读的结果均不合并。[冻结配对和单股贡献](us_equities_23h_progress_20261207.md#固定时点小样的单股贡献复核) · [目标账户的权限小样](us_equities_23h_progress_20261207.md#阶段-1-的行情小样)

## 未通过、不得据此推广的项目

| 范围 | 目前已证实 | 仍缺的证据 |
| --- | --- | --- |
| 工程与生产隔离 | 独立时段报告、归档回放、个人复核、纸面冻结／结算可运行；盘前和常规盘发布可回读；常规盘从原分片恢复过一次进程中断；原正式归档和指针未被替换 | 实际六票加 QQQ 试点不足以证明全天全市场吞吐、连续断流后的恢复或完整真实专题／下行横截面 |
| 行情与发布 | 四时段均有真实 SIP 行情样本；盘前和常规盘已有自然延迟发布，12 月 8 日夜盘已真实补采并回读；历史回放、延迟回执和 BOATS 分开 | 盘后开场连续采集与实际发布；夜盘开场逐窗准时刷新；同交易日正式 SIP 日线三点对账 |
| 收益与放量 | 固定时点 A/B/C 和开盘替代退出可复算。首夜 SIP 固定时点、实际盘前及常规盘已完成同一交易日首个收盘结算 | 12 月 8 日实际夜盘退出尚未到期。新制量能要求至少十个先前的同源可比交易日。缺跨日期、含实际池外换入的证据，不能推广收益或默认启用 |

首夜固定时点窄样本中，WMT 和 JPM 的财务均可评分，但异动首先未通过流动性门槛；JPM 的统一资格也未通过。已出现的 AAPL、PLTR 线索都来自正式榜内，缺足量同源历史，不能当成确认的新股发现。这只解释该窄样本为何没有池外换入，并不代表全市场无机会。

## 未来生产推广的到点取证

以下安排留作证据记录和后续启用手册，不是本次研究版交付的等待项，也未设置自动执行。

以下时间均为**新加坡时间**，只是按当前模式最早可验证的时间。发生请求失败、缺失或身份不符时按原样记录，不用模拟时钟补成成功。

| 事项 | 最早可用时间 |
| --- | --- |
| 12 月 7 日常规盘开场两窗 | 已完成，12 月 7 日 23:05:42 回读；[恢复与回读证据](us_equities_23h_progress_20261207.md#12-月-7-日常规盘隔离发布与中断恢复) |
| 12 月 8 日交易日夜盘开场 | 已补采连续八窗，12 月 8 日 11:02:08 回读；[实际补采与发布证据](us_equities_23h_progress_20261207.md#12-月-8-日夜盘实际补采与隔离发布) |
| 12 月 7 日正式 SIP 日线三点对账 | 前两点（12 月 8 日 05:20 和 09:20）错过。17:00 后仍可留次晨单点，但不能补为完整三点 |
| 下一组完整日线对账和实际盘后开场 | 按 12 月 8 日交易日重新起一组。12 月 9 日 05:20–05:25 取常规收盘后的日线；05:25／05:30 验收盘后两窗；09:20–09:25 取盘后后日线；17:00 后取同一日期的次晨日线 |

继续操作应复用现有隔离运行根和开场前冻结的底单。两窗用相同配置和符号范围，取得可核验的回读时间后才算发布成功。[实际采集命令及交接配置](us_equities_23h_progress_20261207.md#12-月-7-日自然盘前的隔离发布) · [三点对账命令](../us_equities_23h_operations.md#复核开盘和收盘竞价)

到点前已用程序日历核对上述三组采集时钟。六票范围在开场前的冻结底单中均标为夜盘可交易且未停牌，隔离试点配置和日线对账范围的原哈希均匹配。这仅是启动前核对，实际观察以各时段的回执为准。

### 12 月 9 日到点取证

这组三点指向同一个美东交易日 `2026-12-08`。证券范围沿用上轮预先登记的 11 个代码，其中四只来自 12 月 4 日原近门槛小样，未根据 12 月 7 日结果重新选。冻结文件为 `outputs/session_23h_research/sip_daily_input_audit_20261208/scope.json`，SHA256 为 `e9914ecff311ac9a695c7cd6919f763ce4315aaaada3a64695840e584891b8db`。在仓库根定义以下命令，再按时执行对应一行。日线捕获需在窗口结束前取得响应，程序检查真实请求和接收时钟，不支持指定历史时间。不要因错过窗口修改已有文件或拼入另一交易日观测。

```bash
study=outputs/session_23h_research
audit_root="$study/sip_daily_input_audit_20261208"
symbols=F,FOFO,GCTS,JPM,MSFT,NTH,NVDA,PLTR,QQQ,QUCY,WMT
audit_close() {
  .venv/bin/python scripts/audit_session_sip_bars.py capture \
    --session 2026-12-08 --symbols "$symbols" --config configs/config.production.json \
    --output "$audit_root/$1.json"
}
post_market_cycle() (
  set -o noclobber
  .venv/bin/python scripts/run_session_operation.py --enable \
    --root "$study/live_pre_20261207" \
    --universe "$study/universe/current-20261207-asset-flags/universe.json" \
    --config "$study/fixed_clock_pilot/review-config.json" --symbols MSFT,NVDA,PLTR,WMT,JPM,F \
    --delay-minutes 20 --max-windows 1 \
    > "$study/live_pre_20261207/postmarket-20261208-$1-operation.json"
)
compare_sip() {
  .venv/bin/python scripts/audit_session_sip_bars.py compare \
    "$audit_root/close.json" "$audit_root/late.json" "$audit_root/next.json" \
    --output "$audit_root/daily-input-diff.json"
}
```

| 新加坡时间，12 月 9 日 | 命令 |
| --- | --- |
| 05:20–05:25 | `audit_close close` |
| 05:25 | `post_market_cycle first` |
| 05:30 | `post_market_cycle second` |
| 09:20–09:25 | `audit_close late` |
| 17:00–22:30 | `audit_close next`，收齐三点后运行 `compare_sip` |

上述盘后命令写入原隔离研究根，不运行正式扫描。各次运行保留独立 stdout 回执，与报告内可读回执一起核验。三点日线对账只看 11 个代码的原始 SIP 日线与价格／流动性预筛，不能当作对整张正式名单的同一性验证。

回滚只需停止手动研究任务，或在离线站点省去 `--session-root` 重新导出。保留研究报表、冻结资料和旧笔记。无需覆盖正式指针，也没有自动安装调度。
