# `PAPER` 阶段亏损诊断与 `EXP1 / EXP2` 可行性验证收工总结报告

> **坐标声明（三行惯例）**：  
> ① **地图位置**：`S3-11` 连续假盘验证暂停收口节点（位于 [`docs/PROJECT_TASKS.md`](../PROJECT_TASKS.md) `M4/M5/M8` 阶段 3 联调窗口，衔接 [`投注设计可行性判定_F1-F5_20261201.md`](投注设计可行性判定_F1-F5_20261201.md) 路径 0–2 决策点）。  
> ② **本批贡献**：完成 `PAPER` 亏损独立重算复核、`S3-11` 假盘下单停机止损，并先后派发与验收 **实验 1（多源 NWP 因果时间片相对市场技能）** 与 **实验 2（日内 `METAR` 实况脉冲盘口时延套利）**，形成完整、可复现的双轨证伪档案。  
> ③ **离实钱步数**：`4` 步（寻找并通过 `F1 > 0` 或结构性套利可行性检验 $\to$ 概率源/新策略回测过门 $\to$ `S3-11 / S3-15 / GATE-LIVE` $\to$ 实盘）。

---

## 0. 全局核心结论（给决策者与外部顾问的一页摘要）

1. **`F1` 核心策略前提在当前“预测侧”与“脉冲时延侧”均未成立**：
   - **亏损诊断（`11-27 ~ 11-30`）**：现行单源 `GEFS` + 相对 edge `(p - q_eff)/q_eff >= m` 在 `11-28/29`（12cd）毛亏 `-$1,172.58`（`728` 笔 / `71` 市场，仅 `2` 命中市场）、样本外 `11-30` 单日四档全负毛亏 `-$630.60`（`751` 笔 / `47` 市场）。
   - **全市场无偏检验（`n = 5,526` 去重报价，未受选单过滤）**：现行模型 `Brier = 0.09830` 显著劣于 Polymarket 卖一 `0.06756`（`>=40¢` 主力档模型均值仅 `0.2599` vs 实况 `0.5639` vs 卖一 `0.6166`），且在 `is_bridge_active=True/False` 与全部 `tau` 分层上均落后市场。
   - **实验 1（多源 NWP 升级检验）**：修好 2D 网格经度环绕 bug 后，`NBM`（`MAE=1.77°F`）、`IFS`（`2.20°F`）、`HRRR`（`3.21°F`）回归正常气象精度，但**等权多源及三个单源在 `n=5,105` 全报价上依然全面输给 Polymarket 卖一**（`Brier_multi=0.09704` vs `0.07020`，`DM = -3.35, p = 8.08e-4`）。
   - **实验 2（实况脉冲时延套利检验）**：以公网真实入网时刻 `AWC receiptTime` 为 $T_0$（`receiptTime - obsTime` 中位 `209.228s`），`226` 次破档脉冲 / `352` 个死档观测在 `T0+5s / +10s` 的**可执行确定性套利 = `0 / 0`，总净利 = `$0`**；死档在 $T_0$ 时 `93/94` `YES Ask <= 0.01`，逐帧回放实锤市场已在 `AWC` 到网前几秒内清空买盘。
2. **关于“散户占比 60%–70% 破坏盘口”原始商业假设的复盘**：
   - 早期报告所引高比例实为“活跃钱包人头数”（`80%–88%`），而非“成交资金体量”（机器人/做市商占 `55%–85%` 体量，散户体量仅 `15%–25%`）；
   - 实测 `5,526` 条报价显示 Polymarket 盘口在核心价位相当有效（`5–15¢` `ask=0.0893` vs `hit=0.0927`；`>=40¢` `ask=0.6166` vs `hit=0.5639`），且 `<5¢` 尾部反而因投机需求偏贵（`ask=0.0077` vs `hit=0.0018`），并未出现可供弱模型捡漏的系统性错价。
3. **当前产线处置**：已依用户授权**停止 `S3-11` 假盘下单进程**，**保留 `M3` 盘口被动录盘（`P13`）、`M1/M2 P5` 预报与 `M10` 只读看板持续运行**，在不消耗假盘池且不产生无效日志的前提下继续沉淀高质量市场录盘资产。

---

## 1. 本阶段工程修补、运维动作与 Git / Issue 状态

| 事项 | 状态 | 关键证据与文件锚点 |
|---|---|---|
| 文档与基线协同修复并推送 | **已推送 `origin/main`**（`aeb3287`） | 同步 `STATUS.md`、`configs/default.yaml`、`src/pipeline/config.py`、`src/ui/m10_consistency.py`；修复 `#196`（`m9_settler` ↔ `bankroll.recovery` 循环导入）与 `#197`（`test_m4_decision_engine.py` `P2 v1.2` 基线），全量 `pytest` `1307 passed, 11 skipped, 0 failed` 后闭合 `#196/#197` |
| 解除假盘回撤熔断（`#198`） | **已实现并验证，待提交**（Issue `open`） | [`src/bankroll/models.py`](../../src/bankroll/models.py)、[`src/bankroll/manager.py`](../../src/bankroll/manager.py)、[`scripts/run_s311_offline_scheduler.py`](../../scripts/run_s311_offline_scheduler.py)、[`tests/unit/bankroll/test_m6_bankroll_and_risk.py`](../../tests/unit/bankroll/test_m6_bankroll_and_risk.py)（新增单测红转绿，相关单测 `109 passed`；仅 `PAPER` 允许关闭，对 `LIVE` 强制抛 `ValueError`） |
| 停止 `S3-11` 假盘下单 | **已执行停止** | 原 `run_s311_offline_scheduler.py`（`PID 66587`）已优雅退出并清理 `data/audit_logs/offline_scheduler.pid`（未改 `scripts/paper_start.sh`） |
| 上游采集与只读看板 | **持续运行中** | `M3` 录盘（`PID 1518` / `75729`）、`M1/M2 P5`（`PID 1532`）、`M10` 看板（`PID 1565`，`127.0.0.1:8765`）、`caffeinate -i`（`PID 1573`） |

---

## 2. 双轨可行性验证详细汇总（`EXP1` & `EXP2`）

### 2.1 实验 1：多源 NWP 因果时间片相对市场技能验证（[`P8-WO-20261202-EXP1-MULTISOURCE-SKILL`](P8-WO-20261202-EXP1-MULTISOURCE-SKILL.md)）

- **交付工件**：[`scripts/eval/eval_exp1_multisource_skill.py`](../../scripts/eval/eval_exp1_multisource_skill.py)、[`tests/unit/eval/test_exp1_multisource_skill.py`](../../tests/unit/eval/test_exp1_multisource_skill.py)、[`EXP1_返修与重跑验收报告_20261202.md`](EXP1_返修与重跑验收报告_20261202.md)、[`metrics_summary.json`](../../data/eval/exp1_multisource/metrics_summary.json)。
- **返修与验收核查**：
  - 首轮查出 `_extract_station` 在 2D 曲线网格（NBM/HRRR `lo ∈ [221, 301]`）未做经度 `0–360` 环绕导致 `KMIA` 错抓阿拉斯加湾/温哥华外海格点（`-33°F` 偏差）、`G4` 分母混入跨日与合成 `p9-` 行（`6,485` vs `5,105`）、`G3` 抽样仅含 `KATL`。
  - 返修后三项均彻底修复，我方独立复跑单测 **`34 passed in 2.35s`**、`causal_audit_samples.json` **`68/68`（6 站 × 4 日 × 3 模型）全部 `available_le_scan=true`**、`G4` 统一为 `n = 5,105`、`F-2` 与配置零改动。
- **关键实测结果（`2026-11-27 ~ 2026-11-30`，6 站 × 4 日 = 24 city-day，`n = 5,105`）**：

| 模型 / 组合 | 样本 `n` | 点报全样本 `MAE` | `Brier_model` | `Brier_ask` | `Brier_ask - model` | 聚类 `DM`（`p`） | 门禁结论 |
|---|---:|---:|---:|---:|---:|---:|---|
| 现行 `GEFS (p17)` 基线 | 5,105 | `RMSE 3.78°F` (`n=30`) | `0.09907` | `0.07020` | `-0.02887` | `< 0` | 不通过 |
| 等权多源（`σ=2.0`） | 5,105 | — | `0.09486` | `0.07020` | `-0.02466` | `-2.87` (`4.13e-3`) | 不通过 |
| **等权多源（`σ=2.5` 默认）** | **5,105** | — | **`0.09704`** | **`0.07020`** | **`-0.02684`** | **`-3.35` (`8.08e-4`)** | **不通过** |
| 等权多源（`σ=3.0`） | 5,105 | — | `0.09935` | `0.07020` | `-0.02915` | `-3.73` (`1.90e-4`) | 不通过 |
| 单源 `NOAA NBM` | 5,105 | **`1.77°F`**（`bias -0.73°F`） | `0.09603` | `0.07020` | `-0.02583` | `-3.44` (`5.91e-4`) | 不通过 |
| 单源 `ECMWF IFS` | 5,105 | `2.20°F`（`bias -1.73°F`） | `0.09951` | `0.07020` | `-0.02931` | `-3.44` (`5.76e-4`) | 不通过 |
| 单源 `NOAA HRRR`（短窗） | 1,979 | `3.21°F`（`bias -2.92°F`） | `0.09967` | `0.03883` | `-0.06084` | `-7.30` (`2.80e-13`) | 不通过 |

- **分层本质**：`tau < 6h` 市场几乎靠实况锁定（`Brier_ask=0.00091` vs `Brier_multi=0.03166`）；`>=40¢` 主力档（`n=819`）多源均值仍低估至 `0.2250` vs 实况 `0.5446` vs 卖一 `0.6013`（`DM=-2.62`）；仅 **`tau >= 24h`**（`n=2,652`）缩小至 `-0.00951`（`0.10244` vs `0.09293`, `DM=-1.06, p=0.289`），但仍未反超市场。

### 2.2 实验 2：日内 `METAR` 实况脉冲盘口时延与确定性套利检验（[`P8-WO-20261202-EXP2-METAR-LATENCY`](P8-WO-20261202-EXP2-METAR-LATENCY.md)）

- **交付工件**：[`scripts/eval/eval_exp2_metar_pulse_latency.py`](../../scripts/eval/eval_exp2_metar_pulse_latency.py)、[`tests/unit/eval/test_exp2_metar_pulse_latency.py`](../../scripts/eval/test_exp2_metar_pulse_latency.py)、[`EXP2_实况脉冲盘口时延与确定性套利检验报告_20261202.md`](EXP2_实况脉冲盘口时延与确定性套利检验报告_20261202.md)、[`summary.json`](../../data/eval/exp2_metar_latency/summary.json)。
- **验收与独立复核**：
  - 我方独立复跑单测 **`11 passed in 2.92s`**；`100%` 严守 `T0 = dispatch_ts_utc`（`AWC receiptTime`），剔除 `SPECI`（`40` 例单列）。
  - 实测 `receiptTime - obsTime`（`n=1,881`）：`p50 = 209.228s`、`p90 = 270.906s`、`min = 127.56s`、`n_missing = 0`。
  - 检出 `79` 组 / `6` 站共 **`226` 次破档脉冲**（43 首报 + 183 严格破档）、**`352` 个死档观测**：在 `T0 + 5s / +10s`（`fee=0.01`, `min_shares>=5`, `notional>=$1`）下，**可执行正利润事件 = `0 / 0`，总净利 = `$0`，merge 套利 = `0`**；$T_0$ 时可观测死档 `YES Ask p50 = 0.001`（`93/94 <= 0.01`）。
  - **独立绕过 `30s` 配对窗口复查补充**：我方直接绕过 `pair_dual_side_books(..., pair_max_skew_sec=30.0)` 重扫原始 `P13` 全量帧确认，虽在 `[-60s, +300s]` 偶见极个别 `NO Ask = 0.998–0.999` 残单（收益 `0.1%–0.2%`，12 天 6 站总量 `< $2–$3`），但对 `KATL 2026-11-24 62-63°F` 逐帧还原实锤：**市场于 `dt = -4.18s ~ -4.05s`（即 `AWC receiptTime` 前 4 秒）已将 `YES Bid = 0.002 / NO Ask = 0.998` 彻底清空**，充分印证市场参与者接入了比 `AWC` 更快的实况源。

---

## 3. 战略判断与后续可选路线

1. **当前明确结论**：
   - 停止 `PAPER` 假盘盲目下单是完全正确的决定；
   - **当前已有策略（单源 GEFS、未矫正等权多源 `NBM/HRRR/IFS`、以及基于 `AWC receiptTime` 的脉冲套利）均不具备可持续的正期望收益，禁止投入真实资金或继续堆砌上层交易工程复杂度。**
2. **若未来重开研究，仅建议在离线环境考察以下 3 个备选方向（不立项先做小样本证伪）**：
   - **方向 A（长时效 + 偏差矫正与原生概率分布）**：仅聚焦 `tau >= 24h`（实验 1 唯一接近打平市场 `−0.0095` 的窗口），测试对 `NBM / IFS` 做冷偏置修正（消除 `-0.7°F ~ -1.7°F` 系统偏冷）并直接消费 `nbmqmd` 原生概率分位数而非等方差正态近似，看 `DM` 能否稳定转正；
   - **方向 B（结构性套利 `neg-risk` Dutch book）**：脱离“比市场更会预测天气”，改在本地 `P13` 全套档位语料中离线检索是否出现过 `Σ best_ask_YES < 1 - fees` 或跨侧合成套利窗口及其真实可吃深度；
   - **方向 C（更低时延实时观测源调研）**：评估比 `AWC receiptTime`（中位滞后 ~209s）显著更快的合法实况通道（如 FAA ASOS 直推 / NWS/Synoptic 实时流），若无法比市场快出至少 10–30 秒则彻底放弃日内手速赛道。

---

## 4. 收工现场与工件索引（SHA-256）

- **当前后台守护**：`M3` 录盘（`PID 1518` + `75729`）、`M1/M2 P5`（`PID 1532`）、`M10` 看板（`PID 1565`）、`caffeinate -i`（`PID 1573`）运行中；`S3-11` 已停机。
- **未提交本地改动提示**：工作区当前包含 `#198`（4 个修改文件：`src/bankroll/models.py`、`src/bankroll/manager.py`、`scripts/run_s311_offline_scheduler.py`、`tests/unit/bankroll/test_m6_bankroll_and_risk.py`）以及 `EXP1`、`EXP2`、本总结报告的新增文件，均保留在本地未作 `commit / push`。
- **关键文档与汇总工件 SHA-256**：
  - `docs/audit/PAPER亏损诊断独立复核与全市场检验报告_20261201.md`：`5543673dfd8a09c5876989b42d8c577a1138ee26862455e3d2fc5388ac6`
  - `docs/audit/投注设计可行性判定_F1-F5_20261201.md`：`7cedd320df45a465d6aa95fdc22c2fdbd315f8f5e05443430ae8eae454e295ea`
  - `docs/audit/EXP1_返修与重跑验收报告_20261202.md`：`84dad53b65f2e4e3b1e573e2cdc846e3eb4e22bee43e89b79b9ec92ba23a5fc7`
  - `data/eval/exp1_multisource/metrics_summary.json`：`de18edee3fd482d210ea4465476fa2a094ae3be8f910fe9158878dcc6e898890`
  - `docs/audit/EXP2_实况脉冲盘口时延与确定性套利检验报告_20261202.md`：`5b9166f874f0f59845be4a81aa2052781bdeff4beda5e366f832767e134e5744`
  - `data/eval/exp2_metar_latency/summary.json`：`9434369ff1b5d7196a46d4b7fa5f76c538436fad8bace5ddfdec8d29a6327253`
