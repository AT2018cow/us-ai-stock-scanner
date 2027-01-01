# 报告阅读目录

在浏览器打开 `index.html`，从最近一期的日报或周报进入个股详报，也可以选择首页上的历史交易日。首页显示最近成功导出的交易日。

```text
reports/
  index.html
  review.html                    # 所有日期共享的个人复核入口
  review-workflow.js
  history/
    YYYY-MM-DD/
      daily.html
      weekly.html
      review-data.js             # 由正式快照导出的当期公开研究数据
      detailed/<股票代码>.html
      short_candidates.csv       # 当期下行研究有归档 CSV 时
```

## v2.5.1 阅读路径

- **阅读日报 → Daily Snapshot**。查看强势股、正式每日名单和下行研究。按栏目、行动分组、个股及详报逐层展开，可同时保留多个展开项。
- **阅读周报 → Trend Review**。默认最近 5 个交易日，可切换至 20、60 或 120 个交易日查看趋势，关闭 JavaScript 仍可切换。变化统计来自每日名单。60/120 日窗口展开 Company Timeline，再选股票代码查看关键事件和评分变化。展开 Official weekly review 查看独立的正式周度名单。
- **Full Report → Company Report**。点击正式名单内的股票查看支持理由和风险，展开 Scorecard, checks & original evidence 核对原始数据。

页面是经校验的正式生产 SIP 快照的离线阅读副本。日报、周报和个股详报可单文件分享，日报和周报内嵌可展开的详报。若要使用历史首页和个人复核，请复制整个 `reports/` 目录。正式快照和来源信息在 [decisions/](../decisions/README.md)。

选择“跟踪与个人复核”可看当期正式名单。“发现新机会”最多用三个稳定留存股的阅读位展示刚升级的股票，展开“正式跟踪日报全名单”可回看原名单。“全部变化”汇集两期之间可核验的变化。搜索能查询当期榜外公司。

“我的研究”按交易日、证券 CIK 和已读快照摘要核对自选股提醒。股票消失或同一代码换了发行人时，从原 CIK 的条目选“停止跟踪，保留记录”。笔记存于当前浏览器，移动目录或更换设备前可单独导出 JSON。浏览器限制保存时，页面会提示在关闭前备份。[个人复核操作](../../docs/swing_trading_user_guide.md#保存个人判断与复核提醒)

正式生产批处理成功时自动更新最新一期。旧 HTML 需要重新导出才能使用 v2.5.1 多层折叠布局。要更新已有历史阅读页时，在项目根目录运行 `.venv/bin/python scripts/export_reading_reports.py --include-history`。省略 `--include-history` 仅重新导出最新一期，仍会读取最多 20 个交易日的决策归档。报告缺少历史时显示实际覆盖，无法确认的连续性标为 Unknown。有损坏的历史归档时，导出会记录警告并继续处理有效的当期报告。缺少可比上期时，首页会显示变化待核验。[发布排查与安装](../../docs/swing_trading_user_guide.md)
