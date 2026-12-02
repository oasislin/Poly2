# Finding：PAPER 试单早期胜率偏低与价格区间盈亏分化观察（2026-11-27 ~ 2026-11-28）

> **性质声明（非泛化性边界）**：本文档仅记录 `2026-11-29 14:31 BJT` 时点下对有限 `PAPER` 审计日志（**11 个已结算城市日、59 个已结算 `market_id`、464 笔去重已结算成交**）的阶段性探索观察，**不构成可泛化的统计定论，也不直接触发策略参数修改**；留作后续积累更多交易日样本后复盘对照（Review Baseline）。

---

## 1. 观测范围与关键结论摘要

- **样本范围**：`2026-11-27`（6 城，36 个 `market_id`）与 `2026-11-28`（5 个东/中部已结算城市：`KATL / KDAL / KLGA / KMIA / KORD`，23 个 `market_id`），合计 **11 个已结算城市日 / 59 个已结算 `market_id`**（未结算敞口 `$558.41` 分布于 `2026-11-28 KSEA` 及 `11-29 / 11-30`，不计入上述 59 个分母）。
- **核心数值快照（扣费后净额 Net，`attempt_id` 去重口径）**：
  - 真实城市日胜率：**`2 / 11`（18.2%）**（`2026-11-27` 为 `2 / 6`，`2026-11-28` 已结 5 城为 `0 / 5`）
  - 累计已结算投入：**`$1,284.14`**；累计回款：**`$1,055.42`**；**已实现净盈亏：`-$228.72`**
- **三大可验证 Finding**：
  1. **`<5¢` 尾部档位显著失血，核心盈利仅来自 `15¢ ~ 40¢`**：`<1¢`（136 笔）与 `1–5¢`（152 笔）合计投入 `$416.76`、回款 **`$0.00`**；而 `15–40¢`（51 笔）投入 `$356.06`、回款 `$819.40`，净赚 **`+$463.34`**。
  2. **相对收益率 `edge` 门槛叠加 `sigma` 偏宽，系统性放行低价尾盘、跳过模型命中的中心档位**：[`compute_level_edge`](file:///Users/ericlin/SynologyDrive/Project/Poly%20Way2/src/pricing/edge_math.py#L56-L68) 采用 `(p_model - q_eff) / q_eff`，极低价格分母使远端尾盘极易跨过 `m_threshold ≈ 0.112`；同时 6 个模型均值较准确或接近实况的中心胜出档位，在 `P1` 有价扫描中 **100% 被 `SKIP_EDGE_BELOW_M` 拦截**，`P3` 下单尝试次数均为 `0`。
  3. **`2026-11-28` 美国白天 14 小时断档导致隔夜盲投**：`p17_forecast_snapshots.jsonl` 在 `2026-11-28T12:08Z -> 2026-11-29T02:06Z` 存在 **`14.0 小时`**空白，导致 `11-28` 已结 5 城 **129 笔成交中有 128 笔发生在 `12:08Z` 之前**（提前 10–30 小时盲投，缺乏白天实况/METAR 桥接更新）。

---

## 2. 样本明细与多维拆解

### 2.1 站点汇总（含未结算敞口，与 M10 监控面板对账一致）

| 站点 | 总投入（含未结算） | 未结算敞口（`open_mids`） | 已结算投入 | 已结算回款 | 已结算净盈亏 | 胜/已结 `market_id` |
|---|---:|---:|---:|---:|---:|---:|
| `KATL` | `$292.88323` | `$93.23522` (7) | `$199.64801` | `$0.00000` | `$-199.64801` | `0/14` |
| `KDAL` | `$226.46397` | `$102.80780` (8) | `$123.65617` | `$0.00000` | `$-123.65617` | `0/14` |
| `KLGA` | `$189.74914` | `$65.03527` (7) | `$124.71387` | `$0.00000` | `$-124.71387` | `0/9` |
| `KMIA` | `$500.51051` | `$80.46792` (4) | `$420.04259` | `$624.24000` | `$+204.19741` | `1/8` |
| `KORD` | `$329.38705` | `$74.47777` (8) | `$254.90928` | `$0.00000` | `$-254.90928` | `0/8` |
| `KSEA` | `$303.54886` | `$142.38208` (16) | `$161.16678` | `$431.18000` | `$+270.01322` | `1/6` |
| **合计** | **`$1,842.54276`** | **`$558.40606` (50)** | **`$1,284.13670`** | **`$1,055.42000`** | **`$-228.71670`** | **`2/59`** |

> 注：因为同一城市同一天向 `3~9` 个互斥温度档位分散下注（每城每日仅 `1` 个档位胜出），按 `market_id` 计数会被互斥损失天然稀释，因此评估预测与下注命中应以**城市日（`2/11`）**和**资金/价格段期望**为主。

### 2.2 分城市日详情：`P9` 实况真值 vs `P17` 预报范围 vs 已结算结果

| 日期 | 站点 | `P9` 实况（胜出档） | `P17 prior_mu0` | `P17 sigma` | 胜出档最新模型概率 | 下注档位数 / 成交笔数 | 净投入 | 回款 | 净盈亏 |
|---|---|---|---|---|---|---:|---:|---:|---:|
| `2026-11-27` | `KATL` | `50°F` (`50-51F`) | `50.3..50.4` | `2.5..2.8` | `71.6%` | 8 / 63 | `$135.01` | `$0.00` | `-$135.01` |
| `2026-11-27` | `KDAL` | `69.08°F` (`68-69F`) | `64.2..64.9` | `2.6..2.8` | `56.3%` | 9 / 31 | `$47.58` | `$0.00` | `-$47.58` |
| `2026-11-27` | `KLGA` | `57.02°F` (`56-57F`) | `50.8..53.7` | `2.5..2.7` | `57.6%` | 4 / 20 | `$47.66` | `$0.00` | `-$47.66` |
| `2026-11-27` | `KMIA` | `73.04°F` (`72-73F`) | `75.9..76.3` | `1.5..1.6` | `42.9%` | 5 / 82 | `$370.11` | `$624.24` | `+$254.13` |
| `2026-11-27` | `KORD` | `46.94°F` (`46-47F`) | `45.9..46.9` | `2.9..3.1` | `73.3%` | 4 / 73 | `$195.75` | `$0.00` | `-$195.75` |
| `2026-11-27` | `KSEA` | `48.92°F` (`48-49F`) | `49.7..50.3` | `3.7..5.4` | `54.2%` | 6 / 66 | `$161.17` | `$431.18` | `+$270.01` |
| `2026-11-28` | `KATL` | `62.06°F` (`62-63F`) | `55.1..56.0` | `2.8..3.1` | `1.0%` | 6 / 24 | `$64.64` | `$0.00` | `-$64.64` |
| `2026-11-28` | `KDAL` | `71.06°F` (`70-71F`) | `71.6..72.5` | `2.8..3.1` | `25.5%` | 5 / 26 | `$76.07` | `$0.00` | `-$76.07` |
| `2026-11-28` | `KLGA` | `51.98°F` (`52-53F`) | `50.2..53.6` | `2.6..2.8` | `30.4%` | 5 / 31 | `$77.05` | `$0.00` | `-$77.05` |
| `2026-11-28` | `KMIA` | `73.04°F` (`72-73F`) | `75.1..76.2` | `1.6..2.1` | `12.6%` | 3 / 23 | `$49.93` | `$0.00` | `-$49.93` |
| `2026-11-28` | `KORD` | `53.96°F` (`54-55F`) | `48.9..49.7` | `3.1..3.4` | `7.9%` | 4 / 25 | `$59.16` | `$0.00` | `-$59.16` |

> 说明：需注意 `2026-11-27` 部分盘口包含了 `#189 / #191 / #195` 修复合入前的历史仓位行为（例如 `KMIA 11-27` 站日投入超过 `$250`），`2026-11-28` 单城投入则基本回落至 `$50 ~ $77` 区间。

### 2.3 按入场均价分层统计（464 笔去重已结算成交）

| 入场均价分桶 | 成交笔数 | 胜出成交笔数 | 净投入 | 结算回款 | 净盈亏 |
|---|---:|---:|---:|---:|---:|
| `< 1¢` | 136 | 0 | `$116.40` | `$0.00` | `-$116.40` |
| `1¢ ~ 5¢` | 152 | 0 | `$300.36` | `$0.00` | `-$300.36` |
| `5¢ ~ 15¢` | 114 | 7 | `$438.29` | `$188.73` | `-$249.56` |
| `15¢ ~ 40¢` | 51 | 15 | `$356.06` | `$819.40` | `+$463.34` |
| `>= 40¢` | 11 | 5 | `$73.03` | `$47.29` | `-$25.74` |

观察要点：
- `< 5¢` 合计 **288 笔（占全部成交笔数 62.1%）**，投入 **`$416.76`（占总投入 32.5%）**，回款 **`$0.00`**。
- **`15¢ ~ 40¢`** 是唯一定价显著有效且盈利的区间：51 笔投入 `$356.06`，收回 `$819.40`（净赚 `+$463.34`）。

---

## 3. 机制与链路验证

### 3.1 `edge` 公式与决策门槛

在 [`src/pricing/edge_math.py`](file:///Users/ericlin/SynologyDrive/Project/Poly%20Way2/src/pricing/edge_math.py#L56-L68) 中：

```python
q_eff = price * (1 + fee_rate * (1 - price))
net_ev = p_model - q_eff
edge = (p_model - q_eff) / q_eff
```

并在 [`src/decision/engine.py`](file:///Users/ericlin/SynologyDrive/Project/Poly%20Way2/src/decision/engine.py#L914-L924) 中用 `best_ask_edge < ctx.m_threshold`（当前日志中 `m_threshold ≈ 0.112`）作为 `SKIP_EDGE_BELOW_M` 过滤条件。

由于 `edge` 以有效买价 `q_eff` 为分母（相对收益率口径），在 `sigma` 偏宽时会出现典型不对称：
- 远端/次优低价档位（`0.1¢ ~ 5¢`）分母极小，只要高斯分布尾部略微溢出 `1% ~ 10%` 概率，就能给出数倍乃至数十倍的正 `edge`，持续触发下单；
- 中心档位市场卖价常处于 `29¢ ~ 99¢`，一旦模型因 `sigma` 较宽或预测滞后给出低于 `best_ask_price` 的概率，即全部被 `SKIP_EDGE_BELOW_M` 跳过。

### 3.2 6 个零成交中心胜出档位的 `P1` / `P3` 审计核查

针对均值命中或接近实况却未能买入正主的 6 个城市日胜出档位，全量扫描去重后 `p1_scan_decisions` 与 `p3_execution_attempts` 的真实拦截统计如下：

| 胜出中心档位 (`market_id`) | `P1 SKIP_EDGE_BELOW_M` | `P1` 有价区间 `p_model` | `P1` 有价区间 `best_ask` | `P1` 最优 `best_ask_edge` | `P3` 尝试次数 |
|---|---:|---|---|---|---|
| `2026-11-27 KATL 50-51F` (`7338484`) | `114` | `0.137 .. 0.714` | `0.290 .. 0.999` | `-0.228` (`p=0.287, ask=0.370`) | `0` |
| `2026-11-27 KDAL 68-69F` (`-`) | `135` | `0.005 .. 0.563` | `0.480 .. 0.998` | `-0.414` (`p=0.563, ask=0.960`) | `0` |
| `2026-11-27 KLGA 56-57F` (`-`) | `58` | `0.170 .. 0.575` | `0.250 .. 0.999` | `-0.219` (`p=0.571, ask=0.730`) | `0` |
| `2026-11-27 KORD 46-47F` (`-`) | `111` | `0.215 .. 0.733` | `0.390 .. 0.999` | `-0.260` (`p=0.733, ask=0.990`) | `0` |
| `2026-11-28 KDAL 70-71F` (`-`) | `57` | `0.197 .. 0.255` | `0.290 .. 0.540` | `-0.247` (`p=0.227, ask=0.300`) | `0` |
| `2026-11-28 KLGA 52-53F` (`-`) | `30` | `0.200 .. 0.290` | `0.340 .. 0.700` | `-0.222` (`p=0.290, ask=0.370`) | `0` |

> 补充全局 `P1`（265,897 条去重决策）：`BLOCKED_NO_BOOK_DEPTH=259,078`、`SKIP_EDGE_BELOW_M=4,283`、`ORDERED=1,892`、`BLOCKED_BELOW_MIN_ORDER=644`；全局 `P3`：`FILLED=670`、`PARTIAL=2`、`PAPER_MATCH_ABORTED_GAP:R1_NO_FRAME_AFTER_ARRIVE=219`、`SAFETY_GATE_SINGLE_ORDER_EXCEEDED=88`、`SAFETY_GATE_DAILY_LIMIT_EXCEEDED=13`（其余为少数 `R2/R3` gap 中止）。

### 3.3 `2026-11-28` 预报断流与成交时间分布

- `p17_forecast_snapshots.jsonl` 记录的 >=2h 连续空白：
  - `2026-11-28T05:13:24Z -> 2026-11-28T12:08:10Z`（**`6.9 小时`**）
  - `2026-11-28T12:08:10Z -> 2026-11-29T02:06:04Z`（**`14.0 小时`**，覆盖美国本土 `11-28` 白天主要升温窗口）
- 对应 `2026-11-28` 成交时间戳分布：
  - `KATL`: `24/24` 笔发生于 `12:08Z` 前（`2026-11-27T07:57:13 .. 2026-11-28T02:24:48`）
  - `KDAL`: `26/26` 笔发生于 `12:08Z` 前（`2026-11-27T14:00:42 .. 2026-11-28T00:59:48`）
  - `KLGA`: `30/31` 笔发生于 `12:08Z` 前（最晚 `2026-11-28T12:13:48`）
  - `KMIA`: `23/23` 笔发生于 `12:08Z` 前（`2026-11-27T09:59:21 .. 2026-11-28T02:14:48`）
  - `KORD`: `25/25` 笔发生于 `12:08Z` 前（`2026-11-27T07:14:33 .. 2026-11-28T00:09:48`）

---

## 4. 后续复盘（Review）建议议题

待后续积累更多连续不断流样本后，建议按以下顺序做离线对照与诊断（暂不预设结论）：

1. **连续无断档下的 `15¢ ~ 40¢` vs `<5¢` / `5¢ ~ 15¢` 分层盈利延续性**：验证 `<5¢` 零回款亏损与 `15¢ ~ 40¢` 正收益在 2–4 周样本下是否稳定复现。
2. **分布宽度（`prior_sigma0` / 日内收敛）与盘口对比**：基于录制好的 `P13` 盘口快照，检验在相同时间截面下模型概率与 Polymarket 盘口隐含分布的系统性差异。
3. **相对 `edge` 与价格/概率下限联动对照**：在不改变线上参数的前提下，先基于 `P13` 历史录屏做回放灵敏度测试（如增加 `best_ask_price` / `selected_bin_p_model` 下限或 `net_ev` 双重约束的对照实验）。
4. **运行连续性**：对比无 14 小时休眠断流日与存在长断流日的胜率及预测误差差异。

---

## 5. 可复现工件与数据校验和

### 5.1 关键源码与静态/快照数据 SHA-256（采集时点：`2026-11-29T14:39+08:00`）

| 文件路径 | SHA-256 | 说明 |
|---|---|---|
| `src/pricing/edge_math.py` | `55243ab24f81815ff3c812da189cd1b55c23ab3f3d328d5e5165fae1e5f04e15` | `compute_level_edge` 源码 |
| `src/decision/engine.py` | `478492fddfa4f8d15f87a1488748cbf646420433c560b18db36167d4b74420e1` | `SKIP_EDGE_BELOW_M` 判定源码 |
| `data/audit_logs/PAPER/2026-11-26/p1_scan_decisions.jsonl.gz` | `0fe54b6cd50aeeafad3d89139ea3addb4bd555c82f8ac7fa49ac77f48d34c3f8` | 历史压缩归档 |
| `data/audit_logs/PAPER/2026-11-26/p17_forecast_snapshots.jsonl` | `9c726a34f8e6f51c242240beca9116a6346b15d570ba0c115dd5bd06d3706bcb` | 历史快照 |
| `data/audit_logs/PAPER/2026-11-27/p1_scan_decisions.jsonl` | `d84490db0c3d84007248567ecd3643e6393cc9df90fdfe249d63711b0a2afb17` | 历史扫描决策 |
| `data/audit_logs/PAPER/2026-11-27/p3_execution_attempts.jsonl` | `1292fb675fa03789a9418658e00b724a556a7e13e769320bac25c1bf38334c6d` | 历史成交记录 |
| `data/audit_logs/PAPER/2026-11-27/p9_settlement_truths.jsonl` | `44a291a8ca6db64398aabd1300b6200348c2b99cc172d417593ed5ff0173fc5a` | 11-26 真值 |
| `data/audit_logs/PAPER/2026-11-27/p17_forecast_snapshots.jsonl` | `4f1e90f0213417192f78456b60a4e0b4898fc3e0e6825637057ee4cfd7cd5e78` | 历史预报快照 |
| `data/audit_logs/PAPER/2026-11-28/p1_scan_decisions.jsonl` | `a64d6de94fbe4978ee793c379ec3be9bcb1c90e7fa86ca369a97d4e05bbd6c92` | 历史扫描决策 |
| `data/audit_logs/PAPER/2026-11-28/p3_execution_attempts.jsonl` | `2bbbea0714cda4fd3770772901979358e97796048070cd9634049c9984f28593` | 历史成交记录 |
| `data/audit_logs/PAPER/2026-11-28/p9_settlement_truths.jsonl` | `06a68377123dfc7b7743a1f9d5f67bd6a672baadf5e6778eebcdab904f0ee411` | 11-27 真值 |
| `data/audit_logs/PAPER/2026-11-28/p17_forecast_snapshots.jsonl` | `73ad08b925bed0708788ac133880deb2a65e84c8684f58361acacf5634ed444d` | 历史预报快照 |
| `data/audit_logs/PAPER/2026-11-29/p9_settlement_truths.jsonl` | `e1706e84334219b5bac8ecaf3dfea77b2ce10cf855f8782d88e6de34c3d72141` | 11-28 东/中部 5 城真值 |

> 注：`data/audit_logs/PAPER/2026-11-29/{p1_scan_decisions,p3_execution_attempts,p17_forecast_snapshots}.jsonl` 在本报告生成时仍处于实时追加状态，未结算敞口与最新扫描计数会随时间变化。

### 5.2 复现命令（只读聚合）

```bash
python3 - <<'EOF'
import glob, gzip, json
from collections import defaultdict

def open_any(p):
    return gzip.open(p, "rt", encoding="utf-8") if p.endswith(".gz") else open(p, "rt", encoding="utf-8")

p9 = {}
for p in sorted(glob.glob("data/audit_logs/PAPER/*/p9_settlement_truths.jsonl*")):
    with open_any(p) as fh:
        for line in fh:
            if line.strip():
                r = json.loads(line)
                p9[(r["target_date"], r["station_id"])] = r

mid_meta = {}
for p in sorted(glob.glob("data/audit_logs/PAPER/*/p1_scan_decisions.jsonl*")):
    with open_any(p) as fh:
        for line in fh:
            if line.strip():
                r = json.loads(line)
                mid = str(r.get("market_id") or "")
                if mid and mid not in mid_meta:
                    mid_meta[mid] = (r.get("target_date"), r.get("station_id"), r.get("bin_id"))

seen = set()
buckets = defaultdict(lambda: {"fills": 0, "win_fills": 0, "cost_net": 0.0, "payout": 0.0})
def p_bucket(px):
    if px < 0.01: return "<1c"
    if px < 0.05: return "1-5c"
    if px < 0.15: return "5-15c"
    if px < 0.40: return "15-40c"
    return ">=40c"

for p in sorted(glob.glob("data/audit_logs/PAPER/*/p3_execution_attempts.jsonl*")):
    with open_any(p) as fh:
        for line in fh:
            if line.strip():
                r = json.loads(line)
                aid = r.get("attempt_id")
                if aid in seen or r.get("terminal_status") not in ("FILLED", "PARTIAL"):
                    continue
                seen.add(aid)
                td, st, bid = mid_meta.get(str(r["market_id"]), (None, r.get("station_id"), None))
                truth = p9.get((td, st))
                if truth is None:
                    continue
                gross = float(r.get("filled_usd") or 0.0)
                fee = float(r.get("fee_paid_usd") or 0.0)
                shares = float(r.get("filled_shares") or 0.0)
                px = float(r.get("actual_avg_fill_price") or (gross / shares if shares > 0 else 0.0))
                won = (bid == truth["winning_bin_id"])
                b = buckets[p_bucket(px)]
                b["fills"] += 1
                b["win_fills"] += int(won)
                b["cost_net"] += gross + fee
                b["payout"] += (shares if won else 0.0)

for k in ["<1c", "1-5c", "5-15c", "15-40c", ">=40c"]:
    b = buckets[k]
    print(f"{k:6s}: fills={b['fills']:3d} win_fills={b['win_fills']:2d} cost=${b['cost_net']:7.2f} pay=${b['payout']:7.2f} pnl=${b['payout']-b['cost_net']:+7.2f}")
EOF
```
