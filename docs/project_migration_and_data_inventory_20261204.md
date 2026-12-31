# 本地数据盘点与项目迁移指南（2026-12-04）

本文档记录项目迁移前在本地核对的磁盘占用、Git 跟踪边界、缓存/研究/生成物分类，以及新环境重建与校验步骤。

- **盘点日期**：2026-12-04
- **原始盘点时的代码基线**：`main` `6ffceb7`（`v1.5.1`）
- **复核基线**：2026-12-04 本地 `main` 为 `98f4bfb`，程序发布版本为 `v2.0.0`（标签指向 `0c48a89`）。迁移前重新确认目标服务器使用的提交和版本。
- **Python 环境**：Python `3.12.3`（`.venv/`）
- **磁盘占用总计**：实际已分配 **11.26 GiB**（GNU `du -sh .` 向上取整显示 **`12G`**；宿主分区剩余 41G / 123G）

> 说明：下表同时给出精确分配空间（`KiB` / `MiB` / `GiB`，1024 进制）与 `du -sh` 常见显示值，避免换算歧义。

> 本文的容量、文件数量、最新日期和调度状态均是 2026-12-04 盘点或复核时的快照，迁移和清理前应重新核对。**不迁移到新服务器**表示该用途可在新环境暂不需要，不能直接推断旧机上的文件可删除。保留正式快照和研究证据，确需清理重复文件时先核实引用路径及保留副本。

> **2026-12-05 本机清理记录**：清理发布验证副本、报告预览及盘中留痕共 739 个文件，约 89.8 MiB。清理旧 IEX 缓存 591 个文件，约 3.139 GiB，并清理其余可重新下载的 SEC 和 SIP 缓存 3,406 个文件，约 3.363 GiB。以上为文件分配空间。保留正式快照、阅读报告、扫描归档、研究数据、SEC 连续告警状态和研究文档明确引用的缓存文件。清理前对价值与回踩研究的缓存输入核对发现，10 个 SIP 文件哈希匹配，724 个财务缓存文件与记录的哈希不同；保留当前文件不代表能够恢复当时的原始输入。之后运行需要重新下载被清除的缓存，网络异常时也无法使用已清除的旧缓存回退。盘中监控直接获取 IEX 行情。下表保留清理前的盘点数据。`decision_previews/` 中的文件被研究脚本引用，继续保留。

---

## 1. 全局占用总览与迁移策略

| 类别 | 路径 | 精确占用 | `du -sh` | Git 跟踪 | 迁移策略 |
|---|---|---:|---:|---|---|
| 外部数据缓存 | `cache/` | 6.54 GiB | 6.6G | 否（仅 `README.md`） | **可不迁**（SEC 可预热；SIP 行情由扫描阶段获取；也可选择性迁移缓存） |
| 决策快照 | `outputs/decisions/` | 403.6 MiB | 404M | 否（仅 `README.md`） | **必须迁移**（36 个交易日的生产与旧档快照及指针） |
| 冻结研究数据集与评估 | `outputs/` 内研究目录 | 2.10 GiB | ~2.1G | 否 | **建议迁移 / 归档**（被 `docs/` 脚本按路径引用） |
| 历史旧归档 | `outputs/_archive_*` | 1.39 GiB | ~1.4G | 否 | **可跳过**（除非要复现 2026-10 之前旧实验） |
| 阅读报告、扫描和预览 | `outputs/reports/` 等 | 164.7 MiB | ~165M | 部分目录说明受跟踪 | **按用途迁移**（符合条件的生产 SIP 阅读页可重建；扫描原件可能被历史工具读取） |
| Python 虚拟环境 | `.venv/` | 609.5 MiB | 610M | 否 | **不要迁移**（新机器用 `pip install -e .` 重建） |
| Git 元数据 | `.git/` | 47.7 MiB | 48M | 仓库本身 | **通过 `git clone` 获取**（留意 `evidence-observations` 等分支） |
| 文档与仓库内证据 | `docs/`、`evidence/` | 22.1 MiB | ~23M | 是 | **随 Git 自动迁移** |
| 输入数据与观察池 | `data/` | 3.0 MiB | 3.0M | **部分跟踪** | 核心 CSV 随 Git；候选池历史需手动迁移，`flow/` 按需迁移 |
| 源码、测试、脚本、配置 | `src/`、`tests/`、`scripts/`、`configs/`、`research/` | 12.5 MiB | ~12.5M | 是 | **随 Git 自动迁移** |
| 调试日志 | `.debug_logs/` | 6.1 MiB | 6.2M | 否 | **按需归档**（需要保留故障或运行记录时迁移） |
| 密钥与环境变量 | `.env` | 4.0 KiB | 4.0K | 否 | **必须手动迁移或重建**（严禁提交到 Git） |

---

## 2. 需要检查的非 Git 状态

仅执行 `git clone` 会漏掉以下本地状态，按说明迁移、备份或重建：

1. **环境变量 `.env`（4.0 KiB）**
   - 包含 `ALPACA_API_ENDPOINT`、`ALPACA_API_KEY`、`ALPACA_API_SECRET`、`SEC_USER_AGENT`。
2. **Git 忽略的输入历史 `data/watchlist_history/` 与 `data/flow/`**
   - `data/watchlist_history/`：**2.6 MiB**，共 **50 个文件**（最新为 `ai_watchlist_20261125T132834Z.csv`），用于保留 PIT 候选池来源。
   - `data/flow/`：**56.0 KiB**，共 **13 个文件**，是可选逐笔成交工具的历史数据；若需继续该研究或保留其历史，手动迁移或另行归档。
   - 其余 `data/` 下 42 个文件（约 183 KiB 表观大小）受 Git 跟踪。
3. **正式不可变决策快照 `outputs/decisions/`（403.6 MiB / `du` `404M`，1,926 个文件）**
   - 有 **36 个交易日目录**（`2026-10-09` 至 `2026-12-03`），其中 19 期是 2026-11-06 以后的生产 SIP 归档，另有 17 期旧生产或 `risk_off` 历史归档；均有保留价值。
   - 含每日 `decisions.jsonl`、`action_list.md`、`weekly_review.md`、`detailed/`、`run_manifest.json`、`short_research.json`、`short_candidates.csv` 等。
   - 含最新指针 `latest_production.json`（指向 `2026-12-03/production`）、`latest_risk_off.json`（指向 `2026-10-16/risk_off`）以及 `publication_attempts/`（68 KiB）。
   - 由于实时 SEC 申报会随时间更新，正式快照无法保证日后完全一致复现，属于核心本地资产。
4. **浏览器中的个人笔记与提醒（`localStorage`）**
   - `outputs/reports/review.html` 中的个人判断笔记与提醒保存在**当前机器浏览器的 `localStorage`** 中，绑定访问路径/来源。
   - 迁移机器或更换 `reports/` 磁盘路径前，务必先在 `review.html` 导出 JSON 备份，迁移后再于新环境导入（见 `outputs/reports/README.md`）。
5. **前向观察台账（若后续启用）**
   - 本机当前未生成 `outputs/forward/ledger.sqlite3`；若迁移前启用了 `--forward-ledger`，需一并迁移该 SQLite 文件。
6. **宿主机外部调度与云凭据**
   - 2026-12-04 核对时，本机每日 11:00（Asia/Singapore）扫描 cron 已注释暂停。迁移时重新核对实际任务和时间；在新机验收后按目标时区配置并启用。
   - 如使用其他 cron / systemd 服务、任意路径的 `--forward-ledger` 或 `MODAL_PROFILE=infi` 等外部配置，也需核对并按需迁移或重建。SQLite 台账使用期间应通过一致性备份处理 WAL/SHM。

### 四时段研究模式的额外迁移项（2026-12-07）

只使用正式 SIP 收盘扫描或原 IEX 监控的用户不需要迁移这部分。已运行四时段试点的用户，请在没有时段写入任务时复制各自的运行根。保留 `capture/` 的索引及原始分片、`inputs/` 的补评截面、`reports/` 的全部快照、指针及 `publication_history/`，以及 `operations/`、冻结的证券底单、同源量能档案、原配置和纸面回测输入／输出。它们是研究证据，不是重新下载就能恢复的缓存。仅 `enrichment_cache/` 可在新机重新建立。不要把时段指针混入 `outputs/decisions/`。

采用自动选报告和采集设置时，也复制 `outputs/session-settings.json`。核对其中的底单、运行目录和量能索引路径。相对路径按该设置文件所在目录解析。在新机用已迁移的归档重新导出首页，定时任务按运行手册独立配置。

新机先用 `.venv/bin/python scripts/decision_status.py --session-root /path/to/moved-session --json` 只读核对，随后打开归档 HTML。需要离线复核时，再按运行手册把新路径提供给 `export_reading_reports.py --session-root`。已在不同绝对路径、不复制补评缓存的隔离副本中核对盘前及常规盘的分片、快照与真实发布回执。历史回执可能保留采集时的绝对路径，不要为迁移修改历史文件。离线读取成功不代表已验证新机联网续跑；如正式归档根的绝对路径变更，新的操作配置身份也会变，不把它当作旧检查点的同身份续跑。[四时段运行与回滚](us_equities_23h_operations.md) · [实测记录](agent_specs/us_equities_23h_progress_20261207.md#四时段证据异地读取验收)

---

## 3. 缓存数据明细（`cache/`，6.54 GiB / `du` `6.6G`）

全部受 `.gitignore` 忽略（仅 `cache/README.md` 受 Git 跟踪）。删除或跳过迁移不会破坏 Git 代码，但会触发重新下载，且可能因 SEC 新申报导致历史重跑输入微调：

| 子路径 / 文件模式 | 精确占用 | 文件数 | 最新修改 | 说明 |
|---|---:|---:|---|---|
| `cache/alpaca/` | 3.14 GiB | 591 | 2026-11-06 | IEX 等旧行情日线与 `assets_*` 缓存；该时间点未见近期更新，正式 SIP 扫描可不迁，其他 IEX 使用场景按需保留 |
| `cache/facts_*.json` | 2.52 GiB | 977 | 最新 2026-12-04 | SEC EDGAR companyfacts 原始 JSON，计数不含 `facts_meta_*` |
| `cache/alpaca_sip/` | 735.6 MiB | 246 | 2026-12-04 | 正式收盘 SIP 日线行情与 `assets_*` 缓存 |
| `cache/submissions_*.json` | 147.2 MiB | 979 | — | SEC 公司申报与身份信息缓存 |
| `cache/parsed_fund_*.json` | 7.5 MiB | 963 | — | 从 SEC 解析出的基本面缓存 |
| `cache/facts_meta_*.json` | 3.8 MiB | 977 | — | SEC companyfacts 元数据 |
| `cache/sec_pending_streaks.json` | 约 12 KiB | 1 | 2026-12-04 | 最新财报未覆盖的连续天数诊断；要延续告警历史时迁移 |

- 若希望减少新机联网和预热，可按需迁移 `cache/` 中除 `cache/alpaca/` 外的部分（约 **3.40 GiB**）。单独运行 `scripts/refresh_sec_cache.py` 只预热 SEC，SIP 行情仍需扫描阶段获取；SEC 与行情接口权限、数据可用性及缺口会影响实际重建结果。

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
| `outputs/decisions_v1_1_0/` | 21.7 MiB | 113 | — | **按需迁或归档**：`v1.1.0` 快照；`scripts/finalize_value_pullback_review.py` 和价值/回踩研究引用其中路径 |
| `outputs/short_research_20261122/` | 11.8 MiB | 60 | 2026-11-22 | **可跳过**：做空研究单次扫描运行输出 |
| `outputs/short_research_v1/` | 8.0 MiB | 134 | 2026-11-22 | **保留或归档**：仅 54 个文件在 Git 证据目录找到相同字节内容，另 80 个文件约 6.9 MiB 为独有记录 |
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

### 4.3 阅读报告、扫描与临时预览（164.7 MiB）

| 路径 | 精确占用 | 文件数 | 说明与迁移建议 |
|---|---:|---:|---|
| `outputs/reports/` | 51.7 MiB | 951 | **符合条件的阅读页可重建**：干净目录实测从 `decisions/` 生成 19 期生产 SIP 阅读页；先导出浏览器中的笔记。目录里的 README 受 Git 跟踪 |
| `outputs/scans/` | 13.8 MiB | 625 | **按需迁或归档**：原始扫描 CSV/MD 被观察工具及历史回测使用；目录 README 受 Git 跟踪 |
| `outputs/latest_v1_4_0_20261124_seeded/` | 28.7 MiB | 170 | **可跳过**：`v1.4.0` 发布验证副本 |
| `outputs/latest_v1_4_0_20261124/` | 28.1 MiB | 134 | **可跳过**：`v1.4.0` 发布验证副本 |
| `outputs/latest_code_20261124/` | 11.8 MiB | 63 | **可跳过**：发布前代码验证快照 |
| `outputs/report_layout_preview_20261124/` | 9.6 MiB | 59 | **可跳过**：报告布局预览 |
| `outputs/preview_stability_1104/` | 8.8 MiB | 38 | **可跳过**：Top-15 稳定性预览 |
| `outputs/` 根目录 `ai_value_scan_*` 等 | 9.0 MiB | 914 | **按需迁或归档**：部分脚本读取根目录最近扫描；移动或清理前核对消费者和具体日期 |
| `outputs/intraday/`、`preview_intraday_*`、`report_v2_preview_*` | 3.2 MiB | 275 | **可跳过**：盘中监控留痕与临时预览 |

---

## 5. 已知重复副本（理论冗余约 386.7 MiB）

基于 >= 10 MiB 文件的 SHA256 校验，已确认的重复组（共 11 组）。该数字是每组保留一份后的理论冗余，不是已批准的删除清单；同字节文件可能分别被脚本、清单或冻结研究引用，必须先确认保留路径及用途。

- `outputs/_archive_pre_mvp_202610/post_pr23_baseline_202610/` 下两份 `weight_dataset_risk_*` 与其 `modal_download/datasets/` 内文件重复（62.5 MiB + 55.0 MiB）；该目录 `alpha_attribution/corrected_risk_on_dataset/weight_dataset_risk_on.csv` 与 `post_pr26_alpha_202610/modal_download/datasets/weight_dataset_risk_on.csv` 重复（42.4 MiB），合计约 **160 MiB**；
- `outputs/review_followup_20261106/attribution/` 与 `outputs/sip_eod_migration/attribution/` 下的 `stage_members.csv` 完全重复（59.9 MiB + 28.4 MiB），以及 `sip_covid_weekly_v1/dataset.csv` 重复（22.6 MiB），合计 **110.9 MiB**；
- `outputs/historical_selection_v1_20261011_03/` 中 `company_quality_dataset_risk_off` 与 `entry_quality_dataset_risk_off` 重复两套（36.1 MiB + 35.4 MiB），合计 **71.5 MiB**；
- `outputs/swing_historical_bounded_20261125/` 内部 `pullback_reclaim_v1_archive_outcome.json` 与 `reconstructed_outcome.json` 重复两份（11.6 MiB x 2），合计 **23.2 MiB**；
- `outputs/decisions/2026-11-23/production/decisions.jsonl` 与 `latest_v1_4_0_20261124/`、`latest_v1_4_0_20261124_seeded/` 重复两份（10.5 MiB x 2），合计 **21.0 MiB**；
- 小于 10 MiB 的做空研究产物逐文件核对后，有 54 个文件与 Git 证据目录内某文件的 SHA256 相同，另有 80 个文件未匹配，分布于 `repair_20261122_smoke`、`repair_full`、`repair_smoke`、`review2_full`、`review2_smoke`，包含检查点和复现命令。完整保留或归档这些独有证据。

---

## 6. 迁移操作清单

### 方案 A：日常生产与正式快照（约 407 MiB 非 Git 数据 + Git、环境和个人备份）

适合只想在新机器继续跑每日扫描、看离线报告、保留历史正式决策记录：

1. **迁移前在旧机器浏览器导出笔记**：打开 `outputs/reports/review.html` 导出个人笔记与提醒 JSON。
2. **新机器拉取代码并建环境**。以下命令固定到包含本指南及正式发布校验修复的 `v2.0.2` 标签。
   ```bash
   git clone --branch v2.0.2 https://github.com/AT2018cow/us-ai-stock-scanner.git us-ai-stock-scanner
   cd us-ai-stock-scanner
   python3.12 -m venv .venv
   .venv/bin/pip install -e .
   ```
3. **拷贝非 Git 必须文件**（从旧机器同步到新机器同名路径）：
   - `.env`
   - `data/watchlist_history/`
   - `outputs/decisions/`
   - （按需）`data/flow/`、实际使用的前向台账及其他未跟踪输入
   - （可选，减少联网和预热）`cache/alpaca_sip/`、`cache/facts_*.json`、`cache/facts_meta_*.json`、`cache/submissions_*.json`、`cache/parsed_fund_*.json` 与 `cache/sec_pending_streaks.json`（跳过 `cache/alpaca/`，约 3.40 GiB）

   **v2.4.0 补充**。迁移时保留 `outputs/decisions/latest_production.json` 及对应日期的完整 `production/` 目录，并一并保留历史决策目录。Daily Snapshot 的宽限留榜标记需要可比的上期证据。Trend Review 的完整 20 日窗口需要含报告日在内连续 20 个交易日的有效正式 SIP 归档。若要回看更早日期的完整区间，还需保留该日期之前的归档。建议尽量长期保留，空间有限时可将最近 60 个交易日作为本机留存参考，更早归档另行备份。60 日是维护建议，不是运行门槛。

4. **重建离线阅读报告**（无需迁移 `outputs/reports/`）：
   ```bash
   .venv/bin/python scripts/export_reading_reports.py --include-history
   ```
   导出器只重建通过校验的生产 SIP 归档。2026-12-04 使用隔离副本实测重建 19 期（2026-11-06 至 2026-12-03）；36 期决策目录中的其他 17 期仍应作为历史快照保留。损坏或不符合要求的历史归档会被跳过并记录警告，应检查导出日志。

   在新机器打开 `weekly.html`，分别检查 **5 sessions** 和 **20 sessions** 的日期、覆盖数及缺档提示。与迁移前同一报告日比较。缺档时先检查原始决策目录，重新导出无法补造缺失的快照。只更新最近一期也会读取窗口内的历史数据。

5. **在新机器浏览器导入个人笔记**：打开新的 `outputs/reports/review.html` 导入第 1 步导出的 JSON。
6. **若未拷贝 `cache/`，执行一次 SEC 预热**：
   ```bash
   .venv/bin/python scripts/refresh_sec_cache.py --config configs/config.production.json
   ```
   此命令只准备 SEC 缓存。正式扫描会获取 SIP 行情，应另行确认 Alpaca 权限、SEC 标识及预热回执。不要仅凭预热成功认定报告已发布。
7. **验收后切换调度**：确认新机时区和交易日收盘后的 SIP 等待时间，配置现有生产命令并核查首次自然运行的回执及 `decision_status.py`。旧机扫描 cron 在 2026-12-04 已暂停，切换时重新核对两台服务器的实际调度状态。

### 方案 B：含活跃冻结研究数据的迁移

在方案 A 基础上，额外同步以下目录以支持离线复算和研究脚本：

- `outputs/review_followup_20261106/`（含四套冻结 SIP 数据集 `datasets/`）
- `outputs/swing_historical_bounded_20261125/`
- `outputs/short_research_v1/`（含本地独有的修复与复验证据，或迁入可核验的独立归档）
- `outputs/decisions_v1_1_0/`（需要重跑价值/回踩研究时）
- （如仍需回溯 10 月/11 月初审计）`outputs/review_20261106/`、`outputs/sip_eod_migration/`、`outputs/historical_selection_v1_20261011_03/`、`outputs/historical_selection_bear2022_20261017_01/`、`outputs/decision_experiments/`、`outputs/value_pullback_20261106/`

2026-12-04 盘点中，方案 A 的决策快照与候选池历史约 407 MiB，另加上述前三项约 544 MiB；其余可选目录、Git、Python 环境和个人备份另计。迁移当天重新测量。方案 B 按研究用途选择路径，保留产物不等于已在新机重跑研究。

### 新机器验收检查

```bash
# 1. 全量单元测试，记录通过数、跳过数和退出码
.venv/bin/python -m unittest discover -s tests

# 2. 校验最新正式决策快照
.venv/bin/python scripts/validate_mvp_snapshot.py outputs/decisions/2026-12-03/production

# 3. 校验报告首页是否已重建
test -f outputs/reports/index.html && test -f outputs/reports/review.html

# 4. 检查当期正式名单状态（按执行时间判断 current / awaiting_sip）
.venv/bin/python scripts/decision_status.py --style production
```

方案 A 未迁移 `outputs/review_followup_20261106/datasets/` 时，做空研究冻结数据集成测试类可能跳过；2026-12-04 在无该数据的临时目录中实测为 `skipped=1`。如需与旧机完整回归覆盖对齐，先迁移相应冻结数据并核对测试通过数和跳过数。快照命令中的日期是本次盘点样例，切换时以实际最新正式快照为准。

## 7. 清理前的用途核对

- 先确认个人笔记已导出、正式快照及需保留的研究证据已有可验证备份。检查将要移动或清理的具体文件是否被现有脚本、归档 manifest、哈希清单或复现命令引用。
- `outputs/decisions/`、`data/watchlist_history/` 与做空研究独有证据应保留。`outputs/decisions_v1_1_0/`、历史数据集、回测输出和原始扫描依据研究需求保留或归档。
- `outputs/reports/` 的符合条件的 SIP 阅读页可以重建；清理前保留 Git 跟踪的 README，并确认个人浏览器笔记已备份。扫描结果不是通用可重建副本，须按具体用途核查。
- 重复文件按完整路径和 SHA256 逐项核实，确认保留副本及其调用方后再处理。本文数字仅是盘点结果，不是删除命令。
- 旧 `.venv/` 和日志可在新环境验证、日志用途确认后按需处理；迁移前旧机若仍需运行则保留其解释器。
