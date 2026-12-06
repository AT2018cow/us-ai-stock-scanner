# 价值与回踩研究输入身份审查

审查日期为 2026-12-06。研究运行身份是 `value_pullback_20261106_v2`。本审查只读取本地证据，在临时目录进行复算，没有下载数据、启动 Modal、覆盖原始证据或写入生产状态。历史研究是回溯比较，保留原报告中的候选池近似、重叠持有期和成本等限制。

## 结论与证据范围

| 工作 | 当前证据 | 可执行范围 |
| --- | --- | --- |
| 长期月度、2020 压力期、2022 熊市的 D0/A/B/C | 三个 prepared manifest 中的 21 项冻结数据、元数据和旧基线输入均匹配。原始代码及配置 72 项与本地 Git 提交 `74d5e8346c965dc0042804bda00283f0b81dc634` 一致。 | 原始输入和历史代码具备重新执行条件。只对月度五个日期进行了隔离 smoke，完整三组新一轮重跑尚未执行。不能用当前生产源码代替历史源码。 |
| 已归档的长期与压力期结果 | 三组评估各 8 项原始 CSV/JSON、对应 manifest、run_spec 均匹配；紧凑证据包 36 项 `SHA256SUMS` 与其 manifest 中 35 项均匹配。 | 可核验已有存档，且已使用冻结标签和归档成员独立复算 3,248 个 fixed_usage 组，最大误差 `1.1102230246251565e-16`。该复算验证收益和选中数量，不独立证明选股成员或所有汇总指标。 |
| 2026-11-05 正式快照 D0/A/B/C 影子对照 | `snapshot_validation.json` 的 2 份快照文件和 10 份 SIP 缓存匹配，724 份财务解析缓存全部哈希不匹配。 | 可以检查原始 Top-15、汇总和校验记录的完整性。按原始输入精确复现影子对照，需恢复对应原始财务缓存并通过完整身份校验。 |
| 原始 prepared checkpoint | 三组本地 manifest、coverage 与 parity 保留，但各缺 `cache.pkl`。 | 不能从这些本地 checkpoint 直接续跑。可在独立目录使用已核对的冻结输入与原始代码重新 prepare；无证据表明重新生成的 pickle 会逐字节相同。 |
| P2 组合及 P3 深度稳健性 | 原始记录为初筛未触发，robustness manifest 给出跳过原因。 | 可核验跳过记录；没有实际完成的结果可复现，也不能把跳过视为通过。 |

本机当前 72 个已记录源码/配置中 12 个哈希不同。`base_git_sha=99b9d90810bfaff3f4d38082ba9a9cbf62054225` 只覆盖其中 67 个，另外五个研究源码/协议文件在当时未提交。提交 `74d5e8346c965dc0042804bda00283f0b81dc634` 的 72 个文件和两个后处理文件均与记录哈希一致。离线校验还以该提交为基准核对 `scripts/validate_mvp_snapshot.py` 的 SHA256。影子对照直接调用这个校验器，研究运行的两份源码哈希清单原先未收录它。

2026-12-05 清理前已记录 724 个哈希差异，本次独立核对结果相同。按 726 条决策逐条比较当前缓存与快照的三项财务来源哈希及日期，37 条相符、688 条不符、1 条缺失；其中 436 条不符决策的质量等级为 A 或 B。该统计按决策计数，不等于不同 CIK 或缓存文件数。缓存哈希不匹配与决策语义身份不匹配属于不同检查，不能据此推断原实验结果偏差大小。直接在临时输出目录调用原快照对照函数，实际在 ECL 抛出 `snapshot fundamental identity mismatch`，没有产生影子结果。

## 本次验证

- 校验紧凑证据包、原始评估文件、冻结输入以及当前和历史代码哈希，使用下方只读脚本。结论基于本机当前文件，远端备份和 Modal Volume 未查询。
- 在临时目录从 `74d5e83` 导出历史代码，对月度五个预设 smoke 日期重新 prepare。2,976 行、388 个基线名额检查通过，最大误差 `9.020562075079397e-17`。该检查没有重跑完整研究。
- 用本地冻结 CSV 和归档成员/组别文件执行 `independent_check`，月度、COVID、熊市分别核验 2,080、336、832 组，输出写入临时目录。历史归档记录的同一项检查也为 3,248 组。
- 在 `cache/`、`outputs/`、`data/` 和 `evidence/` 查找同名 `parsed_fund_*.json`，仅发现当前 `cache/` 中的 724 份，未发现其他本地同名副本。此搜索不涵盖其他服务器、备份或云卷。
- 用 `74d5e83` 的校验器离线验收 11 月 5 日完整快照。补齐 11 月 4 日的 `run_manifest.json` 后，日报和周报的连续入榜标记能按原样生成，快照校验通过。将本次验收读取的 59 份辅助文件登记到[补充校验清单](value_pullback_snapshot_support_20261206.sha256)。这些文件的哈希来自本次验收的本地归档，原研究记录继续使用自己的哈希清单。

## 离线身份校验

在仓库根目录运行：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/audit_value_pullback_inputs.py
PYTHONDONTWRITEBYTECODE=1 python3 scripts/audit_value_pullback_inputs.py --details
```

脚本只输出 JSON，默认每组最多显示 5 个异常，`--details` 显示全部异常和可用的期望/实际哈希。`readiness` 分别报告历史代码、三组冻结输入、归档评估和快照输入。`snapshot_recorded_inputs_match` 要求原研究记录的输入与 `snapshot_validator_inputs` 中的辅助文件均匹配，且 `cache/alpaca_sip/` 没有清单外的 `bars_*.json`。多余文件在 `snapshot_sip_cache` 中标为 `extra`。即使额外文件价格相同，校验也会拒绝该输入集合，因为历史脚本会打开所有匹配的文件。退出码 `0` 表示所需校验全部通过。`1` 表示存在不匹配、缺失或额外输入。`2` 表示校验清单、输入格式或代码引用无法读取或验证。审查时本机快照财务缓存显示 724 个 mismatch。三组 checkpoint 缺 pickle 会单独报告，可以从冻结输入重新 prepare。`--code-ref` 指向的本地提交须通过源码、后处理脚本、快照校验器和 Python 源文件集合检查。

在独立暂存目录中按原相对路径放入以下文件，再运行校验脚本。

- `snapshot_validation.json` 列出的 724 个财务解析缓存和 10 个 SIP 行情缓存。为复现准备数据时，使用清单中的缓存集合。
- `outputs/decisions_v1_1_0/2026-11-05/production/` 完整快照，包括 `decisions.jsonl`、`run_manifest.json`、`action_list.md`、`weekly_review.md`、`detailed/` 下的 53 份详报、`universe_exclusions.jsonl`、`state_change_alerts.jsonl` 及 `ticker_map_rows.json`。
- `outputs/decisions_v1_1_0/2026-11-04/production/run_manifest.json`，用于校验 11 月 5 日报告的连续入榜标记。

```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/audit_value_pullback_inputs.py \
  --snapshot-input-root /path/to/staged-recovery --details
```

该目录只供校验，脚本不修复或覆盖它。`--source-root` 可指向含 `datasets/` 与 `evaluations/` 的冻结数据根目录，`--raw-root` 可指向原始运行结果根目录。脚本校验哈希与运行身份，不能单独证明候选文件来源可信、环境依赖一致或重算数值相等。

## 证据恢复方案

1. 查找 2026-11-06 前后的旧服务器备份、磁盘快照、已有研究备份或研究时保留的原始缓存。已知原始证据列在 `snapshot_validation.json` 的 `inputs`；具体相对路径和 SHA256 是恢复清单。Modal Volume 的内容尚未核验，不假定其中存在快照缓存。
2. 将候选文件复制到独立暂存目录，保留相对路径。记录文件来源，用上述脚本核对原研究输入和 59 份快照辅助文件的 SHA256，并确认 SIP 目录没有额外的行情文件。有缺失、不符或额外输入时，不启动历史快照对照。发现额外路径时，重新准备只包含清单文件的暂存目录，不改原缓存。
3. 从本地 Git 对象导出 `74d5e83` 到独立代码目录，校验 72 个源码/配置、两个后处理文件和历史快照校验器。独立环境应使用研究记录的 Python 3.12、pandas 2.3.0、numpy 2.0.2、scipy 1.15.3，并记录实际依赖版本。
4. 在隔离目录接入已核对的快照和缓存。先用历史脚本 `scripts/validate_mvp_snapshot.py` 校验 11 月 5 日快照，再执行原快照影子对照，将结果写入新目录。核对原始 `snapshot_validation.json` 所列完整输入、财务来源身份、SIP 收盘价、市值校验与阈值边界，再比较 `snapshot_20261105_top15.csv` 和 `snapshot_summary.csv`。
5. 如无法找到全部原始文件，保存缺失清单并维持“只能核验存档”的状态。新的下载或更新缓存可用于另立身份的新研究，无法证明等同于原快照输入，也不能使用旧 run-id 强行续跑。
