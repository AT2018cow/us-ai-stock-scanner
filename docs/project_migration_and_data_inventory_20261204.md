# 本地数据盘点与项目迁移指南（2026-12-04）

本文档记录项目迁移前在本地核对的磁盘占用、Git 跟踪边界、缓存/研究/生成物分类，以及新环境重建与校验步骤。

- **盘点日期**：2026-12-04
- **代码基线**：`main` `6ffceb7`（`v1.5.1`，工作区干净，与 `origin/main` 同步）
- **Python 环境**：Python `3.12.3`（`.venv/`）
- **磁盘占用总计**：实际已分配 **11.26 GiB**（GNU `du -sh .` 向上取整显示 **`12G`**；宿主分区剩余 41G / 123G）

> 说明：下表同时给出精确分配空间（`KiB` / `MiB` / `GiB`，1024 进制）与 `du -sh` 常见显示值，避免换算歧义。

---

## 1. 全局占用总览与迁移策略

| 类别 | 路径 | 精确占用 | `du -sh` | Git 跟踪 | 迁移策略 |
|---|---|---:|---:|---|---|
| 外部数据缓存 | `cache/` | 6.54 GiB | 6.6G | 否（仅 `README.md`） | **可不迁**（新环境预热重建；也可选择性只带 SIP/SEC 缓存） |
| 正式决策快照 | `outputs/decisions/` | 403.6 MiB | 404M | 否 | **必须迁移**（36 个交易日不可变前瞻证据） |
| 冻结研究数据集与评估 | `outputs/` 内研究目录 | 2.10 GiB | ~2.1G | 否 | **建议迁移 / 归档**（被 `docs/` 脚本按路径引用） |
| 历史旧归档 | `outputs/_archive_*` | 1.39 GiB | ~1.4G | 否 | **可跳过**（除非要复现 2026-10 之前旧实验） |
| 可重建报告/扫描/预览 | `outputs/reports/` 等 | 164.7 MiB | ~165M | 否（仅 `README.md`） | **可跳过**（`reports/` 可从 `decisions/` 重建） |
| Python 虚拟环境 | `.venv/` | 609.5 MiB | 610M | 否 | **不要迁移**（新机器用 `pip install -e .` 重建） |
| Git 元数据 | `.git/` | 47.7 MiB | 48M | 仓库本身 | **通过 `git clone` 获取**（留意 `evidence-observations` 等分支） |
| 文档与仓库内证据 | `docs/`、`evidence/` | 22.1 MiB | ~23M | 是 | **随 Git 自动迁移** |
| 输入数据与观察池 | `data/` | 3.0 MiB | 3.0M | **部分跟踪** | 核心 CSV 随 Git；**`watchlist_history/` 与 `flow/` 需手动迁移** |
| 源码、测试、脚本、配置 | `src/`、`tests/`、`scripts/`、`configs/`、`research/` | 12.5 MiB | ~12.5M | 是 | **随 Git 自动迁移** |
| 调试日志 | `.debug_logs/` | 6.1 MiB | 6.2M | 否 | **不要迁移** |
| 密钥与环境变量 | `.env` | 4.0 KiB | 4.0K | 否 | **必须手动迁移或重建**（严禁提交到 Git） |

---

## 2. 必须手动迁移的非 Git 状态（不可丢失）

仅执行 `git clone` 会漏掉以下本地文件，迁移时务必打包或单独处理：

1. **环境变量 `.env`（4.0 KiB）**
   - 包含 `ALPACA_API_ENDPOINT`、`ALPACA_API_KEY`、`ALPACA_API_SECRET`、`SEC_USER_AGENT`。
2. **Git 忽略的输入历史 `data/watchlist_history/` 与 `data/flow/`**
   - `data/watchlist_history/`：**2.6 MiB**，共 **50 个文件**（最新为 `ai_watchlist_20261125T132834Z.csv`），用于保留 PIT 候选池来源。
   - `data/flow/`：**56.0 KiB**，共 **13 个文件**。
   - 其余 `data/` 下 42 个文件（约 183 KiB 表观大小）受 Git 跟踪。
3. **正式不可变决策快照 `outputs/decisions/`（403.6 MiB / `du` `404M`，1,926 个文件）**
   - 覆盖 **36 个交易日**（`2026-10-09` 至 `2026-12-03`）。
   - 含每日 `decisions.jsonl`、`action_list.md`、`weekly_review.md`、`detailed/`、`run_manifest.json`、`short_research.json`、`short_candidates.csv` 等。
   - 含最新指针 `latest_production.json`（指向 `2026-12-03/production`）、`latest_risk_off.json`（指向 `2026-10-16/risk_off`）以及 `publication_attempts/`（68 KiB）。
   - 由于实时 SEC 申报会随时间更新，正式快照无法保证日后完全一致复现，属于核心本地资产。
4. **浏览器中的个人笔记与提醒（`localStorage`）**
   - `outputs/reports/review.html` 中的个人判断笔记与提醒保存在**当前机器浏览器的 `localStorage`** 中，绑定访问路径/来源。
   - 迁移机器或更换 `reports/` 磁盘路径前，务必先在 `review.html` 导出 JSON 备份，迁移后再于新环境导入（见 `outputs/reports/README.md`）。
5. **前向观察台账（若后续启用）**
   - 本机当前未生成 `outputs/forward/ledger.sqlite3`；若迁移前启用了 `--forward-ledger`，需一并迁移该 SQLite 文件。
6. **宿主机外部调度与云凭据**
   - 若本机配置了 cron / systemd 定时运行 `scripts/run_daily_cron.py`，或本机配置了 `MODAL_PROFILE=infi` 等外部凭据，需在新机器重新配置。

---

## 3. 缓存数据明细（`cache/`，6.54 GiB / `du` `6.6G`）

全部受 `.gitignore` 忽略（仅 `cache/README.md` 受 Git 跟踪）。删除或跳过迁移不会破坏 Git 代码，但会触发重新下载，且可能因 SEC 新申报导致历史重跑输入微调：

| 子路径 / 文件模式 | 精确占用 | 文件数 | 最新修改 | 说明 |
|---|---:|---:|---|---|
| `cache/alpaca/` | 3.14 GiB | 591 | 2026-11-06 | 旧行情日线与 `assets_*` 缓存，已停止更新，迁移时**建议不带** |
| `cache/facts_*.json` | 2.52 GiB | 977 | 2026-11-05 等 | SEC EDGAR companyfacts 原始 JSON |
| `cache/alpaca_sip/` | 735.6 MiB | 246 | 2026-12-04 | 正式收盘 SIP 日线行情与 `assets_*` 缓存 |
| `cache/submissions_*.json` | 147.2 MiB | 979 | — | SEC 公司申报与身份信息缓存 |
| `cache/parsed_fund_*.json` | 7.5 MiB | 963 | — | 从 SEC 解析出的基本面缓存 |
| `cache/facts_meta_*.json` | 3.8 MiB | 977 | — | SEC companyfacts 元数据 |
| `cache/sec_*` / 其他小文件 | 12.0 KiB | 2 | — | 辅助索引文件 |

- 若希望新机器**立即可用且少走网络预热**：只需迁移 `cache/` 中**除 `cache/alpaca/` 之外**的部分（约 **3.40 GiB**），或在新机器直接运行 `.venv/bin/python scripts/refresh_sec_cache.py --config configs/config.production.json` 重建 SEC 缓存。

---

## 4. `outputs/` 完整明细（4.04 GiB / `du` `4.1G`）

### 4.1 正式决策与本地研究数据（2.50 GiB）

| 路径 | 精确占用 | 文件数 | 最新修改 | 说明与迁移建议 |
|---|---:|---:|---|---|
| `outputs/decisions/` | 403.6 MiB | 1,926 | 2026-12-04 | **必迁**：36 个交易日正式快照与指针 |
| `outputs/review_20261106/` | 614.5 MiB | 223 | 2026-11-06 | **按需迁**：11-06 审查 `infi_results`（含 IEX/SIP 原始结果 401M）、`completion_download`（124M）、评估（67M）、Top-15 冻结样本（21M） |
| `outputs/historical_selection_v1_20261011_03/` | 437.3 MiB | 169 | 2026-10-12 | **按需迁**：历史选股 v1 修复队列（`analysis` 147M、`analysis_v2` 139M、`modal_download` 73M、`repaired` 71M） |
| `outputs/sip_eod_migration/` | 417.0 MiB | 269 | 2026-11-06 | **按需迁**：SIP 迁移重标定数据集（243M）、归因（99M）、评估（53M）、正式决策（22M） |
| `outputs/review_followup_20261106/` | 394.3 MiB | 90 | 2026-11-06 | **建议迁**：四套冻结 SIP 数据集（`datasets/` 243M）及归因/评估；多项新研究（如做空 v1、regime、a_ready）直接读取其 `datasets/` |
| `outputs/swing_historical_bounded_20261125/` | 141.9 MiB | 34 | 2026-11-25 | **建议迁**：中短线有界历史比较输入、路径结果与 `study.sqlite3`（37M） |
| `outputs/historical_selection_bear2022_20261017_01/` | 30.4 MiB | 51 | — | **按需迁**：2022 熊市回放数据 |
| `outputs/decision_experiments/` | 30.0 MiB | 184 | 2026-10-13 | **按需迁**：历史实验快照（部分被研究脚本引用） |
| `outputs/decision_previews/` | 23.1 MiB | 100 | 2026-11-24 | **可跳过**：历史预览快照 |
| `outputs/decisions_v1_1_0/` | 21.7 MiB | 113 | — | **可跳过**：`v1.1.0` 发布期（11-04/11-05）快照备份 |
| `outputs/short_research_20261122/` | 11.8 MiB | 60 | 2026-11-22 | **可跳过**：做空研究单次扫描运行输出 |
| `outputs/short_research_v1/` | 8.0 MiB | 134 | 2026-11-22 | **可删除/跳过**：与 Git 内的 `docs/short_research_v1/evidence/` 完全重复 |
| `outputs/decision_samples/` | 6.5 MiB | 59 | — | **可跳过**：限制扫描数量的样本快照 |
| `outputs/value_pullback_20261106/` | 5.5 MiB | 61 | — | **按需迁**：价值与回踩有界实验运行记录 |
| `outputs/posthoc_62*`（4 个目录） | 10.6 MiB | 788 | — | **可跳过**：62 样本事后验证历史产物 |
| `outputs/m4_revalidation_*`（2 个目录） | 1.6 MiB | 29 | — | **可跳过**：M4 阶段重验小产物 |
| `outputs/mvp_v11_*`、`p0_identity_evidence/`（7 个目录） | 2.1 MiB | 37 | — | **可跳过**：v1.1 / P0 历史小产物 |

### 4.2 历史归档（1.39 GiB）

| 路径 | 精确占用 | 文件数 | 最新修改 | 说明与迁移建议 |
|---|---:|---:|---|---|
| `outputs/_archive_pre_mvp_202610/` | 1.38 GiB | 4,533 | 2026-10-13 | **可跳过**：MVP 之前旧运行与旧权重数据集（含 `post_pr23_baseline_202610` 324M、`historical_selection_v1_20261011_02` 228M、4 个 `weight_dataset_risk_*.csv` 约 240M） |
| `outputs/_archive_superseded_20261019/` | 12.9 MiB | 91 | — | **可跳过**：被替代的旧结果 |

### 4.3 可重建报告、扫描与临时预览（164.7 MiB）

| 路径 | 精确占用 | 文件数 | 说明与迁移建议 |
|---|---:|---:|---|
| `outputs/reports/` | 51.7 MiB | 951 | **可跳过（可重建）**：离线阅读 HTML/JS 副本；迁移 `outputs/decisions/` 后执行 `export_reading_reports.py --include-history` 即可完整生成 |
| `outputs/scans/` | 13.8 MiB | 625 | **可跳过**：按月份归档的原始扫描 CSV/MD |
| `outputs/latest_v1_4_0_20261124_seeded/` | 28.7 MiB | 170 | **可跳过**：`v1.4.0` 发布验证副本 |
| `outputs/latest_v1_4_0_20261124/` | 28.1 MiB | 134 | **可跳过**：`v1.4.0` 发布验证副本 |
| `outputs/latest_code_20261124/` | 11.8 MiB | 63 | **可跳过**：发布前代码验证快照 |
| `outputs/report_layout_preview_20261124/` | 9.6 MiB | 59 | **可跳过**：报告布局预览 |
| `outputs/preview_stability_1104/` | 8.8 MiB | 38 | **可跳过**：Top-15 稳定性预览 |
| `outputs/` 根目录 `ai_value_scan_*` 等 | 9.0 MiB | 914 | **可跳过**：根目录旧扫描散落文件 |
| `outputs/intraday/`、`preview_intraday_*`、`report_v2_preview_*` | 3.2 MiB | 275 | **可跳过**：盘中监控留痕与临时预览 |

---

## 5. 已知重复副本（约 386.7 MiB 可回收）

基于 >= 10 MiB 文件的 SHA256 校验，已确认的重复组（共 11 组）：

- `outputs/_archive_pre_mvp_202610/post_pr23_baseline_202610/` 与其 `modal_download/datasets/` 重复（`weight_dataset_risk_on.csv` 62.5 MiB、`weight_dataset_risk_off.csv` 55.0 MiB，另含 `corrected_risk_on_dataset` 42.4 MiB），合计约 **160 MiB**；
- `outputs/review_followup_20261106/attribution/` 与 `outputs/sip_eod_migration/attribution/` 下的 `stage_members.csv` 完全重复（59.9 MiB + 28.4 MiB），以及 `sip_covid_weekly_v1/dataset.csv` 重复（22.6 MiB），合计 **110.9 MiB**；
- `outputs/historical_selection_v1_20261011_03/` 中 `company_quality_dataset_risk_off` 与 `entry_quality_dataset_risk_off` 重复两套（36.1 MiB + 35.4 MiB），合计 **71.5 MiB**；
- `outputs/swing_historical_bounded_20261125/` 内部 `pullback_reclaim_v1_archive_outcome.json` 与 `reconstructed_outcome.json` 重复两份（11.6 MiB x 2），合计 **23.2 MiB**；
- `outputs/decisions/2026-11-23/production/decisions.jsonl` 与 `latest_v1_4_0_20261124/`、`latest_v1_4_0_20261124_seeded/` 重复两份（10.5 MiB x 2），合计 **21.0 MiB**；
- 此外小于 10 MiB 的目录中，`outputs/short_research_v1/`（8.0 MiB）与 Git 跟踪的 `docs/short_research_v1/evidence/` 完全相同。

---

## 6. 迁移操作清单

### 方案 A：最小线上迁移（只保日常生产与前瞻快照，约 410 MiB + Git）

适合只想在新机器继续跑每日扫描、看离线报告、保留历史正式决策记录：

1. **迁移前在旧机器浏览器导出笔记**：打开 `outputs/reports/review.html` 导出个人笔记与提醒 JSON。
2. **新机器拉取代码并建环境**：
   ```bash
   git clone <repo_url> us-ai-stock-scanner
   cd us-ai-stock-scanner
   python3.12 -m venv .venv
   .venv/bin/pip install -e .
   ```
3. **拷贝非 Git 必须文件**（从旧机器同步到新机器同名路径）：
   - `.env`
   - `data/watchlist_history/`
   - `data/flow/`
   - `outputs/decisions/`
   - （可选，省去重新预热）`cache/alpaca_sip/`、`cache/facts_*.json`、`cache/facts_meta_*.json`、`cache/submissions_*.json`、`cache/parsed_fund_*.json`（跳过 `cache/alpaca/`，约 3.40 GiB）
4. **重建离线阅读报告**（无需迁移 `outputs/reports/`）：
   ```bash
   .venv/bin/python scripts/export_reading_reports.py --include-history
   ```
5. **在新机器浏览器导入个人笔记**：打开新的 `outputs/reports/review.html` 导入第 1 步导出的 JSON。
6. **若未拷贝 `cache/`，执行一次 SEC 预热**：
   ```bash
   .venv/bin/python scripts/refresh_sec_cache.py --config configs/config.production.json
   ```

### 方案 B：含活跃冻结研究数据的迁移（约 2.5 GiB + Git）

在方案 A 基础上，额外同步以下目录以支持离线复算和研究脚本：

- `outputs/review_followup_20261106/`（含四套冻结 SIP 数据集 `datasets/`）
- `outputs/swing_historical_bounded_20261125/`
- （如仍需回溯 10 月/11 月初审计）`outputs/review_20261106/`、`outputs/sip_eod_migration/`、`outputs/historical_selection_v1_20261011_03/`、`outputs/historical_selection_bear2022_20261017_01/`、`outputs/decision_experiments/`、`outputs/value_pullback_20261106/`

### 新机器验收检查

```bash
# 1. 全量单元测试（应全部通过并退出 0）
.venv/bin/python -m unittest discover -s tests

# 2. 校验最新正式决策快照
.venv/bin/python scripts/validate_mvp_snapshot.py --snapshot-dir outputs/decisions/2026-12-03/production

# 3. 校验报告首页是否已重建
test -f outputs/reports/index.html && test -f outputs/reports/review.html
```
