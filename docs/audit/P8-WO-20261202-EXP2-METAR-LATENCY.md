# 工单 `P8-WO-20261202-EXP2-METAR-LATENCY`：日内 `METAR` 实况脉冲盘口时延与确定性套利检验（实验 2）

> **坐标声明（三行惯例）**：  
> ① **地图位置**：`F1–F5` 路径 2 与早期 [`polymarket-weather-market-microstructure-analysis.md §4.1`](../reports/polymarket-weather-market-microstructure-analysis.md#41-核心-alpha-来源分钟级降维打击) 原始假设检验（位于 [`投注设计可行性判定_F1-F5_20261201.md`](投注设计可行性判定_F1-F5_20261201.md) `§4 路径 2` 与 [`PAPER亏损诊断独立复核与全市场检验报告_20261201.md`](PAPER亏损诊断独立复核与全市场检验报告_20261201.md) `§3.1` 后续探明）。  
> ② **本批贡献**：直接利用本地 `P13` 高频逐帧盘口录制语料与官方 `AWC METAR`（含真实入网回执时刻 `receiptTime`），定量检验“日内实况高温突破 2°F 档位边界后，Polymarket 盘口在 `[0s, 300s]` 内是否存在未撤单的滞后错价与可吃确定性套利利润”，回答“不拼长期天气预测、改抓实况脉冲时延是否可行”。  
> ③ **离实钱步数**：`4` 步（实验 1/2 探明方向 $\to$ 若存在真实时延窗口则立项秒级事件流架构 $\to$ 过 `S3-15 / GATE-LIVE` $\to$ 实盘）。

---

## 1. 法定依据与问题背景

1. [`polymarket-weather-market-microstructure-analysis.md §4.1 & §6`](../reports/polymarket-weather-market-microstructure-analysis.md)：系统最初的核心 Alpha 设想是“官方 ASOS `0.1°C` `T`-group 实况发布（$T_0$）后，做市商机器人滞后 `1–3 min`、散户滞后 `45–90 min`，从而形成分钟级先发优势窗口”。
2. [`PAPER亏损诊断独立复核与全市场检验报告_20261201.md`](PAPER亏损诊断独立复核与全市场检验报告_20261201.md)：现行产线将 `live_p5_producer` 设为 `1800s`（30 分钟）拉取一次、将调度器设为 `60s` 轮询，结构上完全无法捕捉秒~分钟级实况脉冲；在重构产线前，必须先用真实 `P13` 订单簿数据核查该时延窗口在 2026 年底的 Polymarket 天气盘是否**真实存在**、**滞后几秒**、**深度有多少**。
3. [`ADR-0009 §4`](../adr/ADR-0009：芝加哥%2008-31%20特报（SPECI）结算语义裁决与截断层规则.md#4-2026-11-19-s1-06--g-15-修订节--世界事实变更跟随当前决策) 与 [`ADR-0012 §5`](../adr/ADR-0012：法定结算真值源（NWS%20WRH）、僵尸仓位双轨估值与舍入闭环裁决.md#5-2026-11-19-s1-06--g-15-修订节--世界事实变更跟随当前决策)：法定结算仅采纳例行 `METAR`（剔除 `SPECI`），`T`-group `0.1°C` 转华氏度并按 `floor(x + 0.5)` 舍入为结算整数温，日界为站当地 `ZoneInfo` `[00:00, 24:00)`。

---

## 2. 执行边界与红线（Hard Constraints）

- **纯只读回测，零生产改动**：
  - 严禁修改 `src/`、`configs/`、`scripts/paper_*.sh`、`evidence/` 及既有 `docs/audit/` 文档；
  - 严禁修改或写入 `data/audit_logs/`、`data/market_recordings/`、`data/live_p5/`；
  - 严禁启动或重启 `S3-11` 下单调度器，严禁调用任何交易下单接口。
- **代码复用要求**：
  - `P13` 读取与双侧拼簿必须复用 [`load_p13_session_readonly`](../../src/audit/p13_reader.py#L48) 与 [`pair_dual_side_books`](../../src/execution/orderbook_views.py)；
  - `AWC METAR` 拉取与解析必须复用 [`LiveAwcMetarAdapter`](../../src/data_acquisition/settlement_metar_stream.py#L455)、[`SettlementIsomorphicParser`](../../src/data_acquisition/settlement_metar_stream.py)、[`compute_local_day_window_utc`](../../src/data_acquisition/settlement_metar_stream.py#L107) 与 [`settle_round_pos_inf`](../../src/data_acquisition/settlement_metar_stream.py)；
  - bin 境界解析复用 [`parse_polymarket_bin_label`](../../src/prediction/live_p5_producer.py)。

---

## 3. 实验规格与“反时间基准作弊”设计

### 3.1 数据范围
- **盘口输入**：`data/market_recordings/PASSIVE_RECORD/` 下全部可用日期目录（当前已有 `2026-11-21 ~ 2026-12-01` 及运行中当日会话；以 `EXEC13` 后全量 `0.01` 费率时代 `Yes+No` 双侧连续录盘 `2026-11-22 ~ 2026-12-01` 为主样本，覆盖 `KORD, KMIA, KLGA, KATL, KDAL, KSEA` 6 站）。
- **实况 `METAR` 输入**：通过 `LiveAwcMetarAdapter.fetch_window(...)` 拉取覆盖上述 `P13` 会话对应本地日历窗的官方 `AWC` 报文（保留完整 `obs_ts_utc` 与 `dispatch_ts_utc`；若 `AWC` 保留窗口对最早一两天已过期，须如实报告可拉取到的日期范围并仅对拥有 `dispatch_ts_utc` 的区间做主统计——**严禁把缺少 `receiptTime` 的 IEM 归档报文混入秒级延迟分母！**）。

### 3.2 关键反作弊条款：$T_0$ 必须采用 `receiptTime`（`dispatch_ts_utc`），禁止用 `obsTime`
> **核心陷阱警示**：机场例行 `METAR` 的观测标称时刻 `obsTime`（如每小时 `:53`）通常早于 NWS/FAA 将报文实际分发到公网 `AWC` 接口的时刻 `receiptTime`（`dispatch_ts_utc`）数分钟（常见 `2–7 分钟`）。  
> **如果错误地以 `obsTime` 作为 $T_0$，会把机场传感器到公网发布的正常传输耗时当成“Polymarket 盘口慢了 4 分钟”！**
- **硬性规定**：
  1. 主时间基准 **$T_0 \equiv \text{dispatch\_ts\_utc}$**（即 `AWC receiptTime`，全市场任何合法公网参与者最早可见该报文的时间点）；
  2. 报告必须单独统计并披露所有有效脉冲事件上 `dispatch_ts_utc - obs_ts_utc` 的分布（`min / p25 / p50 / p90 / max`）；
  3. 仅在 `receiptTime` 为非空有效 UTC 时间戳时计入秒级延迟统计；`receiptTime is None` 的记录直接剔除并披露剔除数。

### 3.3 脉冲事件定义与错价检验维度

#### A. 主事件集合：例行 `METAR` 日内最高温跨档突破（Boundary-Crossing Pulse）
在每个 `(station_id, target_date)` 当地日历窗 `[day_start_utc, settle_close_utc)` 内，按 `dispatch_ts_utc` 递增维护截至目前的合法例行 `METAR`（严格排除 `SPECI`）累计最高温 `M_now_f` 及法定舍入整数 `M_now_int = settle_round_pos_inf(M_now_f)`：
- 当某条报文到达时刻 $T_0 = \text{dispatch\_ts\_utc}$ 使 `M_now_int` 严格上升，并首次达到或超过某个 2°F 档位 $B_k = [L_k, U_k]$ 的下界（即 $M_{\text{now,int}}^{\text{new}} > M_{\text{now,int}}^{\text{prev}}$ 且使得此前所有上界 $< M_{\text{now,int}}^{\text{new}}$ 的低档位在物理上**胜率严格归零 `p_true ≡ 0`**），记为一次 **物理破档脉冲事件（Cross-Bin Pulse）**。
- *对照补充（独立单列，不混入主表）*：另单独统计 `SPECI` 特报出现创新高时（虽依 `ADR-0009` 不进入法定结算，但可能触发市场情绪/交易反应），$T_0 = \text{SPECI.receiptTime}$ 前后盘口是否提前异动。

#### B. 必检两类盘口反应（窗口 $\Delta t \in \{-30\text{s}, 0\text{s}, +5\text{s}, +10\text{s}, +15\text{s}, +30\text{s}, +60\text{s}, +120\text{s}, +180\text{s}, +300\text{s}\}$）
注意核对 `P13` 帧覆盖度（若某事件前后 60s 内 `P13` 因断网或休眠存在 gap，须标注并剔除或单列说明 `P13` 帧采样间隔）：
1. **第一类：确定性必死低档（`upper_int_f < M_now_int`，`p_true ≡ 0`）的“无风险/确定性套利机会”**
   - 检查在 $T_0 + \delta_{\text{exec}}$（其中公网反应+下单延迟做两档敏感性：**$\delta_{\text{exec}} = 5\text{s}$** 与 **$\delta_{\text{exec}} = 10\text{s}$**）：
     - ① **直接买 `NO`（`NO` 侧 Ask 折价）**：是否有 `best_ask_NO < 1.0` 且满足购买 `NO` 成本 $q_{\text{eff,NO}} = p_{\text{NO}} \cdot (1 + \text{fee} \cdot (1 - p_{\text{NO}})) < 1.0$（考虑最小下单股数 `min_order_size_shares = 5` 与最小名义额 `$1.0`）；
     - ② **卖 `YES` / 对应合并套利（`YES` 侧 Bid 残余）**：是否仍有 `best_bid_YES > 0`（统计净残值与可吃深度；注意若无预先持仓则需关注直接买 `NO` 与持仓止损卖出两类口径，分别列清不得混算！）；
   - 统计满足上述条件且扣费后净利润 $> 0$ 的**事件占比、总可吃美元成本、扣费后确定性总利润（USD）、单次利润分布（`p50 / p90 / max`）**，以及**错价挂单存活时间（从 $T_0$ 到该错价盘口消失经过了多少秒）**。
2. **第二类：新晋档位 / 上方邻档的价格反应曲线（Price Discovery Lag）**
   - 跟踪当前刚达到或上方的热门档位在 $T_0 - 30\text{s}$ 到 $T_0 + 300\text{s}$ 之间的 `mid / best_ask / best_bid` 变化：
     - 盘口价格调整的 **50% 幅度** 是在 $T_0$ **之前**就已经发生（说明盘口靠其它快源如 5-min ASOS/Synoptic/传感器已先于 `AWC receiptTime` 定价），还是在 $T_0$ **之后**（`0–10s`、`10–30s`、`30–180s`）才开始调价？

---

## 4. 交付物清单

1. 只读验证脚本：[`scripts/eval/eval_exp2_metar_pulse_latency.py`](../../scripts/eval/eval_exp2_metar_pulse_latency.py)
2. 单元测试：[`tests/unit/eval/test_exp2_metar_pulse_latency.py`](../../tests/unit/eval/test_exp2_metar_pulse_latency.py)（使用合成 `RawMetarReport` 与合成 `P13` 帧验证：① `SPECI` 严格隔离；② `receiptTime=None` 不得进入秒级延迟分母；③ `floor(x + 0.5)` 破档判断与 `5s / 10s` 延迟及手续费扣除后的 `NO` 侧套利净利精确计算）
3. 结构化中间结果（JSON/CSV）：`data/eval/exp2_metar_latency/`（事件明细表，含每个脉冲事件 `obsTime`、`receiptTime`、前后温度与档位、各 $\Delta t$ 盘口价差与可吃利润）
4. 完整验证报告：`docs/audit/EXP2_实况脉冲盘口时延与确定性套利检验报告_20261202.md`

---

## 5. 验收门禁（交回后由审查方逐条核验）

| 门禁 | 验收内容 | 判定标准 |
|---|---|---|
| **G1 边界红线** | `git status` 与 `git diff -- src/ configs/ evidence/ scripts/paper_*.sh` | 零非授权改动；运行中 `M3 / P5 / M10` 守护零中断 |
| **G2 单测通过** | 运行 `python3 -m pytest tests/unit/eval/test_exp2_metar_pulse_latency.py -q` | 全部 passed，0 failed，0 skipped |
| **G3 时间基准合规** | 检查报告 `receiptTime - obsTime` 分布与 $T_0$ 定义 | 100% 以 `receiptTime`（`dispatch_ts_utc`）为 $T_0$；`receiptTime is None` 严格剔除并明示数量；附不少于 10 条真实脉冲事件对账样例（含原始 `raw_text`、`obsTime`、`receiptTime`、最近盘口变化时间戳） |
| **G4 交易约束写实** | 检查费率、最小下单量与公网反应延迟 | 强制包含 `5s / 10s` 两档反应延迟、扣除 `fee_rate`（依 `P4` 帧或 `0.01`）、满足 `min_shares >= 5` & `notional >= $1`；不得按 `0s` 或 `0` 费率虚增利润 |
| **G5 客观可行性结论** | 两步分离给出结论（`原始观测值 / 判定阈值 / 结论`） | 明确答出：① `AWC` 可回溯有效破档事件总数 `N`；② 在 `5s / 10s` 延迟后仍存可吃正利润的事件数、存活中位秒数、总净利润与日均利润天花板；③ 盘口是否存在“先于 `AWC receiptTime` 调价”现象，客观判定该路线是否值得立项 |
