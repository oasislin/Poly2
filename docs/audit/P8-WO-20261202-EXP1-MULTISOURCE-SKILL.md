# 工单 `P8-WO-20261202-EXP1-MULTISOURCE-SKILL`：多源 NWP 因果时间片相对市场技能验证（实验 1）

> **坐标声明（三行惯例）**：  
> ① **地图位置**：`F1–F5` 路径 1 首期摸底验证（位于 [`投注设计可行性判定_F1-F5_20261201.md`](投注设计可行性判定_F1-F5_20261201.md) `§4 路径 1` 与 [`诊断与预注册回放规格_PAPER亏损_20261130.md`](诊断与预注册回放规格_PAPER亏损_20261130.md) `§7.6` 前置核查）。  
> ② **本批贡献**：在不改动任何生产代码、不开展历史重训的前提下，利用 `Herbie` 拉取 `NOAA NBM` / `NOAA HRRR` / `ECMWF IFS` 的**严格因果发布时间片**，在全市场无偏 `P13` 报价上对比其与 Polymarket 盘口及现行单源 `GEFS`（`P17`）的 `Brier / Log-Loss / DM` 技能差，判定“升级预报源能否跑赢市场”。  
> ③ **离实钱步数**：`4` 步（实验 1/2 探明方向 $\to$ 若 `F1` 路径 1 成立则重建概率源过 `DM` 门 $\to$ 过 `S3-11 / S3-15 / GATE-LIVE` $\to$ 实盘）。

---

## 1. 法定依据与问题背景

1. [`投注设计可行性判定_F1-F5_20261201.md §2 & §4`](投注设计可行性判定_F1-F5_20261201.md)：全市场未选单报价（`n=5,526`）下，现行单源 `GEFS` 模型 `Brier = 0.09830` 显著劣于市场卖一 `0.06756`（`>=40¢` 主力档模型均值仅 `0.2599` vs 实况 `0.5639`），`F1` 当前被证伪。
2. [`PAPER亏损诊断独立复核与全市场检验报告_20261201.md §3.1 & §4`](PAPER亏损诊断独立复核与全市场检验报告_20261201.md)：在 `tau < 6h`、`6–24h`、`>=24h` 三个分层上现行模型均落后市场；待判的核心问题是：**该落后是否源于“单一 GEFS 源信息滞后 + 过窄离散度”，还是连多源 NWP（NBM/HRRR/IFS）都无法跑赢 Polymarket 盘口？**
3. [`P8-KERNEL-CONSENSUS v1.1 §二 D-1`](P8-KERNEL-CONSENSUS_内核讨论定稿_v1.0_20261116.md#d-1-赚钱逻辑--已定稿)：参照系为市场价格，前提为“相对市场有校准优势”，一切实证以样本外统计检验为准。
4. [`AGENTS.md`](../../AGENTS.md)：严禁篡改原始观测值、严禁无工件实证声明、`F-2`（`src/pricing/`）与 `evidence/` 严格零修改。

---

## 2. 执行边界与红线（Hard Constraints）

- **纯只读验证，零生产改动**：
  - 严禁修改 `src/`、`configs/`、`scripts/paper_*.sh`、`evidence/` 及既有 `docs/audit/` 文档；
  - 严禁修改、清理或写入 `data/audit_logs/`、`data/market_recordings/`、`data/live_p5/`；
  - 严禁启动或重启 `S3-11` 下单调度器，严禁触碰任何 CLOB 下单接口；
  - 禁止在本工单内做 20 年历史回填或 960 模型矩阵重训（先低成本摸底，未过本检验绝不开工重训）。
- **代码复用要求**：
  - `P13` 读取必须复用 [`load_p13_session_readonly`](../../src/audit/p13_reader.py#L48) 与 [`pair_dual_side_books`](../../src/execution/orderbook_views.py)（或以只读方式解析 `p1_scan_decisions.jsonl` 并补齐 `P13` `best_bid` / `mid`）；
  - 站点经纬度与 IANA 时区必须读取 [`STATION_METADATA`](../../src/data_processing/constants.py#L9) 与 [`resolve_station_timezone`](../../src/data_acquisition/settlement_metar_stream.py#L94)；
  - 2°F 阶梯离散积分与 bin 解析必须复用 [`parse_polymarket_bin_label`](../../src/prediction/live_p5_producer.py) 与标准 `TMAX` 阶梯定义（`[lo - 0.5, hi + 0.5)` 或与 `p17` `bin_probs` 同刻度对比，须在报告写明 exact 定义）。

---

## 3. 实验规格与严格防未来函数设计

### 3.1 数据范围与主力站点
- **站点（6 个主力站）**：`KORD, KMIA, KLGA, KATL, KDAL, KSEA`（对应经纬度见 `src/data_processing/constants.py`）。
- **目标日（`target_date`）**：覆盖 `2026-11-27`、`2026-11-28`、`2026-11-29`、`2026-11-30`（共 24 个 city-day；若执行时 `2026-12-01` 已在 `data/audit_logs/PAPER/2026-12-02/p9_settlement_truths.jsonl` 完整结算，可追加为第 5 天样本外扩展组并**单独分列汇报**，不得混改前 4 日基线）。
- **真值源**：`data/audit_logs/PAPER/*/p9_settlement_truths.jsonl`（排除 `market_id` 以 `p9-` 开头的零仓合成归档，按 `(station_id, target_date)` 唯一匹配 `winning_bin_id` 与 `settled_temp_f_exact`）。
- **盘口基准时间点（`t_scan`）**：对每个 `(station_id, target_date)`，从 `P13`（及 `p1_scan_decisions.jsonl`）按每小时抽样（与复核报告对齐的 `(st, td, bin_id, hour)` 报价集合），同时记录 **`best_ask`**、**`best_bid`**（若有）与 **`mid`**（双侧存在时）。

### 3.2 多源 NWP 时间片拉取（`Herbie 2026.3.0`）
已实测本机 `/opt/miniconda3/bin/python3` 中 `Herbie 2026.3.0` 可直连以下源的历史起报与逐小时/分段 `fxx`（仅按 `.idx` 拉取近地面 `2m` 温度要素子集，勿整包下载全部气象层）：
1. **`NOAA NBM`**：`model="nbm", product="co"`（AWS S3，每小时起报，官方多模式融合）；若同时可用 `nbmqmd` 概率/标准差产品，优先核查并标注；
2. **`NOAA HRRR`**：`model="hrrr", product="sfc"`（AWS S3，每小时起报，3km 高分辩率短临）；
3. **`ECMWF IFS`**：`model="ifs", product="oper"`（Google Cloud，每 6h/12h 起报）；
4. **现行基线对照**：同站点同时刻 `p17_forecast_snapshots.jsonl`（单源 `GEFS` + 2018 EMOS）。

> **强制时间对齐与防未来函数规则（违反即判定无效）**：
> - 对任意盘口报价时刻 `t_scan`，某次模式起报 `init_ts_utc` 仅当满足：
>   `available_ts_utc = init_ts_utc + publish_lag <= t_scan`
>   才允许被使用！
> - 默认保守发布延迟（若能从公开索引/头部时间戳实测更优则附实证，否则必须使用不小于下述保守延迟）：
>   - `HRRR`：`publish_lag >= 1.5 hours`
>   - `NBM`：`publish_lag >= 2.0 hours`
>   - `IFS`：`publish_lag >= 6.0 hours`
> - **目标日 `TMax` 聚合完整性约束**：
>   - 目标日当地日历窗 `[day_start_utc, settle_close_utc)`（使用 `compute_local_day_window_utc` 处理美东/美中/美西时区）内的**有效预报时刻 `valid_ts_utc = init_ts_utc + fxx`**，必须覆盖该站当地白天升温主力窗口（如当地 `10:00 ~ 18:00`；对于仅覆 `18h` 的 `HRRR` Run，在 `tau > 18h` 缺测时**不得用残缺半天时间片取 max 充当全天 TMax**，必须明确标为该 `tau` 下 `HRRR` 不可用并回退至覆盖全日的 `NBM/IFS`！）。
> - **单位与空间插值**：准确核对 GRIB 变量单位（`K` 转 `°C` 再转 `°F`，注意 `xarray`/`cfgrib` 是否已自动减 `273.15`，严禁双重减 `273.15`），明确说明最近格点（nearest grid）或双线性插值方法；并在报告中打印抽样站点的 `TMax_raw` 物理合理性范围校验。

### 3.3 零训练概率构造与对比指标
为避免过拟合，禁止用这 4 天数据去训练回归系数，只做**预设无参数/少参数基准构造**：
1. **原始温度误差对照（先比点报精度，排在概率转换之前）**：
   - 各单一模式（`NBM` / `HRRR` / `IFS`）及等权多源均值 `mu_ens` 对 `settled_temp_f_exact` 的 `MAE / RMSE / Bias`（分 `tau < 6h / 6–24h / >=24h`，并与 `p17.prior_mu0` 同台对比）。
2. **零训练概率分布构建（对照组）**：
   - **构造 M1（基准直算）**：均值取 `mu_multi`（可用的 `NBM / IFS / HRRR` 等权均值），标准差按 `tau` 分段取跨模式离散度与经验地板合成（如 $\sigma(\tau) = \sqrt{\sigma_{\text{floor}}(\tau)^2 + \text{Var}_{\text{models}}}$，其中 $\sigma_{\text{floor}}$ 只允许使用来自 `configs/climate_floor_v2.json` 或 2019 先验尺度，**严禁用本 4 天事后最优搜索 `σ`**！若做敏感性对照，必须固定先验档位如 `σ_prior ∈ {2.0°F, 2.5°F, 3.0°F}` 全部列明）；
   - **构造 M2（NBM 原生参考，若 `nbmqmd` 含分布/百分位或 `nbm` 含 `TMAX` 字段）**：如实记录并检验。
3. **核心对比指标（全部与 `PAPER亏损诊断独立复核与全市场检验报告_20261201.md` 同口径）**：
   - 全报价无偏集合（`ALL_QUOTES`）下：`Brier_model`、`Brier_ask`、`Brier_mid`（如有双侧）、`LogLoss_model` vs `LogLoss_ask`、`DM` 统计量（按 `city-day` 聚类或 HAC 稳健标准误，不得假定同日逐小时报价相互独立！）；
   - 分层维度：① 价格带（`<5¢ / 5–15¢ / 15–40¢ / >=40¢`）；② 剩余时间（`tau < 6h / 6–24h / >=24h`）；③ 分目标日（单列 `2026-11-28` vs 其余日）；④ 分站点（6 站逐一列明）。

---

## 4. 交付物清单

1. 只读验证脚本：[`scripts/eval/eval_exp1_multisource_skill.py`](../../scripts/eval/eval_exp1_multisource_skill.py)
2. 单元测试：[`tests/unit/eval/test_exp1_multisource_skill.py`](../../tests/unit/eval/test_exp1_multisource_skill.py)（使用本地 mock/合成数据验证：因果时间片过滤 `available_ts_utc <= t_scan`、半日残缺 `fxx` 拒收、温度单位转换、2°F 离散分箱概率归一与 `Brier/DM` 计算）
3. 结构化中间结果（JSON/CSV）：`data/eval/exp1_multisource/`（不得污染 `evidence/` 与 `data/audit_logs/`）
4. 完整验证报告：`docs/audit/EXP1_多源NWP时间片相对市场技能验证报告_20261202.md`（必须包含可执行复现命令、数据校验和、抽检时间片合规日志、完整表格与明确可证伪判定）。

---

## 5. 验收门禁（交回后由审查方逐条核验）

| 门禁 | 验收内容 | 判定标准 |
|---|---|---|
| **G1 边界红线** | `git status` 与 `git diff -- src/ configs/ evidence/ scripts/paper_*.sh` | 零非授权改动；运行中 `M3 / P5 / M10` 守护进程零中断 |
| **G2 单测通过** | 运行 `python3 -m pytest tests/unit/eval/test_exp1_multisource_skill.py -q` | 全部 passed，0 failed，0 skipped |
| **G3 因果时间片审计** | 报告附上不少于 10 条抽样记录 `(station, target_date, t_scan, model, init_ts_utc, publish_lag, available_ts_utc, fxx_range)` | 100% 满足 `available_ts_utc <= t_scan` 且目标日升温主窗完整，无半日截断假 `TMax` |
| **G4 基线复现对齐** | 脚本同口径重算的现行 `GEFS (p17)` 全报价 Brier | 与复核报告同数据切片对得上（不许换分母粉饰），差异需给出确切行数解释 |
| **G5 经济技能客观判定** | 多源相对市场 `Brier_ask - Brier_multi`、`LogLoss_ask - LogLoss_multi` 与聚类 `DM` | **原始观测值 / 判定阈值 / 结论**两步分离报告：重点给出 `>=40¢` 档低估是否缓解、`6–24h` 与全市场是否显著跑赢 `Brier_ask`；不管结果正负如实落盘 |
