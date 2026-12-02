# Finding：PAPER 试单胜率与价格区间盈亏分化跟踪核对（2026-11-27 ~ 2026-11-29 全量结算）

> **性质声明与基线衔接**：本文档为 [finding-paper-early-winrate-and-edge-buckets-20261129.md](./finding-paper-early-winrate-and-edge-buckets-20261129.md)（基线时点 `2026-11-29 14:31 BJT`）的**同规则续篇**，记录截至 **`2026-11-30 16:37 BJT`** 时点下，随着 `2026-11-28 KSEA` 与 `2026-11-29` 全部 6 城完成 `P9` 结算后的对照核验结果。仍属阶段性探索观察，**不构成可泛化统计定论，也不直接触发策略参数修改**。

---

## 1. 观测范围与基线对比摘要

- **样本扩展**：在前篇 **`2026-11-27`（6 城）+ `2026-11-28`（东/中部 5 城）** 基础上，新增 **`2026-11-28 KSEA`** 与 **`2026-11-29` 全 6 城（`KATL / KDAL / KLGA / KMIA / KORD / KSEA`）** 结算真值，合计 **`18` 个已结算城市日 / `107` 个有持仓已结 `market_id` / `1,063` 笔去重已结算成交**（另有 `6` 个零持仓归档，未结算净敞口 `$931.94` 分布于 `2026-11-30` 与 `2026-12-01`，不计入已结算分母）。
- **核心数值对照（扣费后净额 `net`）**：
  - **城市日胜出档命中率**：`4 / 18`（**`22.2%`**；基线为 `2 / 11` = `18.2%`），其中城市日净盈利比例为 `3 / 18`（`16.7%`，`11-29 KMIA` 虽命中 `80-81F` 回款 `$128.65`，但净盈亏仍为 `-$114.22`）。
  - **`M10` 看板实测（`Decimal` 口径，`settlement_rows = 113`）**：
    - 累计总成交额：`$3,590.98676`；累计手续费：`$32.14691`；当前可用自由资金：`$3,978.10633`（初始 `$6,000`）；未结算净敞口：`$931.93704`
    - **累计已实现净盈亏**：**`-$1,089.49084`**（基线为 `-$228.72`，单 `11-29` 结算即新增亏损 `-$1,152.43832`，部分被 `11-28 KSEA` 盈利 `+$291.66` 对冲）
  - **`§5.2` 价格分桶复现脚本（`attempt_id` 去重 `1,063` 笔）**：
    - 累计已结算净投入：**`$2,691.20`**；累计回款：**`$1,601.24`**；**已实现净盈亏：`-$1,089.96`**（与 `M10` 差 `$0.47`）
- **对前篇三大 Finding 的核对结论**：
  1. **Finding 1（`<5¢` 失血 vs `15–40¢` 盈利）完全复现且更极端**：`<5¢` 从 `288` 笔增至 **`704` 笔**（占总笔数 `66.2%`），净投入从 `$416.76` 增至 **`$1,000.79`**（占总投入 `37.2%`），回款仍为 **`$0.00`**；`15–40¢`（`92` 笔）投入 `$596.79`、回款 `$887.92`，净赚 **`+$291.13`**，仍是**唯一盈利的价格区间**。
  2. **Finding 2（相对 `edge` 放行尾盘、跳过模型命中的中心胜出档）在 `11-29` 再次重演**：`2026-11-29` 的 `KLGA / KORD / KSEA` 模型均值均直接覆盖或贴近胜出档位（`p_model` 最高分别达 `57.5% / 73.3% / 58.2%`），但在 `P1` 有价扫描中分别被 `SKIP_EDGE_BELOW_M` 拦截 `103 / 66 / 85` 次，`ORDERED` 均为 **`0`**；仅 `KMIA 80-81F` 放行 `7` 笔。
  3. **Finding 3（运行断档假说证伪/降级）**：`2026-11-29` **未再出现白天 14 小时断档**（仅凌晨有一次 `2.2h` 间隔 `07:38Z -> 09:50Z`，全天每站有 `42~70` 次 `P17` 快照），但单日仍净亏 **`-$1,152.44`**，说明连续运行下 Finding 1 + Finding 2 的结构性失血机制依然主导亏损。

---

## 2. 样本明细与多维拆解

### 2.1 站点汇总（`M10` 看板实时口径，含未结算敞口）

| 站点 | 累计净投入（USD） | 未结算净敞口（USD） | 已结算市场数 / 胜场 | 已实现净盈亏（USD） | 较基线净盈亏变化 |
|---|---:|---:|---:|---:|---:|
| `KATL` | `$632.90500` | `$190.81334` | `20` / `0` | `-$442.09166` | `-$242.44365` |
| `KDAL` | `$508.72119` | `$172.24190` | `23` / `0` | `-$336.47929` | `-$212.82312` |
| `KLGA` | `$572.79118` | `$198.39579` | `14` / `0` | `-$374.39539` | `-$249.68152` |
| `KMIA` | `$772.13547` | `$109.22274` | `13` / `2` | **`+$89.97727`** | `-$114.22014` |
| `KORD` | `$596.77212` | `$144.67670` | `14` / `0` | `-$452.09542` | `-$197.18614` |
| `KSEA` | `$539.34292` | `$116.58657` | `23` / `2` | **`+$425.59365`** | `+$155.58043` |
| **合计** | **`$3,622.66788`** | **`$931.93704`** | **`107` / `4`** | **`-$1,089.49084`** | **`-$860.77414`** |

> 分结算日汇总（`M10` 口径）：`2026-11-27`（36 市场 / 2 胜）投入 `$957.27967`、回款 `$1,055.42`、净盈亏 **`+$98.14033`**；`2026-11-28`（32 市场 / 1 胜）投入 `$452.36285`、回款 `$417.17`、净盈亏 **`-$35.19285`**；`2026-11-29`（39 市场 / 1 胜）投入 `$1,281.08832`、回款 `$128.65`、净盈亏 **`-$1,152.43832`**。
> 未结算在途敞口（共 `63` 个市场）：`2026-11-30`（36 市场）`$555.13644`（持仓 `$550.01304` + 费 `$5.12340`）；`2026-12-01`（27 市场）`$376.80060`（持仓 `$373.34522` + 费 `$3.45538`）。

### 2.2 新增已结算城市日详情（`2026-11-28 KSEA` 与 `2026-11-29` 6 城）

| 日期 | 站点 | `P9` 实况（胜出档） | `P17 prior_mu0` | `P17 prior_sigma0` | 胜出档最新模型概率 | 下注档位 / 成交笔（胜出笔） | 净投入 | 回款 | 净盈亏 |
|---|---|---|---|---|---:|---:|---:|---:|---:|
| `2026-11-28` | `KSEA` | `46.94°F` (`46-47F`) | `47.2..50.0` | `3.7..5.4` | `55.9%` | `9` / `61` (`6`) | `$125.51` | `$417.17` | **`+$291.66`** |
| `2026-11-29` | `KATL` | `60.08°F` (`60-61F`) | `63.9..65.7` | `2.5..3.4` | `28.9%` | `6` / `86` (`0`) | `$242.44` | `$0.00` | `-$242.44` |
| `2026-11-29` | `KDAL` | `64.94°F` (`64-65F`) | `60.0..61.5` | `2.7..4.4` | `57.5%` | `9` / `84` (`0`) | `$212.82` | `$0.00` | `-$212.82` |
| `2026-11-29` | `KLGA` | `57.02°F` (`56-57F`) | `57.1..58.6` | `2.5..3.0` | `57.5%` | `5` / `73` (`0`) | `$249.68` | `$0.00` | `-$249.68` |
| `2026-11-29` | `KMIA` | `80.06°F` (`80-81F`) | `80.6..81.1` | `1.5..1.6` | `93.5%` | `5` / `50` (`7`) | `$242.87` | `$128.65` | `-$114.22` |
| `2026-11-29` | `KORD` | `46.94°F` (`46-47F`) | `43.4..46.6` | `2.8..3.7` | `73.3%` | `6` / `70` (`0`) | `$197.19` | `$0.00` | `-$197.19` |
| `2026-11-29` | `KSEA` | `48.92°F` (`48-49F`) | `48.6..50.2` | `3.7..5.4` | `56.1%` | `8` / `175` (`0`) | `$136.55` | `$0.00` | `-$136.55` |

> 说明：`2026-11-29` 单城投入均已贴近或达到 `$250` 单城单日上限的 `55% ~ 100%`（`$136.55 ~ $249.68`），因此即使只沿用前两日相同的尾盘失血结构，单日亏损绝对额也直接放大到 `-$1,152.44`。

### 2.3 按入场均价分层对照（基线 `464` 笔 vs 最新 `1,063` 笔）

| 入场均价分桶 | 成交笔数（旧 → 新） | 胜出笔数（旧 → 新） | 净投入（新） | 结算回款（新） | 净盈亏（旧 → 新） |
|---|---:|---:|---:|---:|---:|
| `< 1¢` | `136 → 338` | `0 → 0` | `$238.50` | `$0.00` | `-$116.40 → -$238.50` |
| `1¢ ~ 5¢` | `152 → 366` | `0 → 0` | `$762.29` | `$0.00` | `-$300.36 → -$762.29` |
| `5¢ ~ 15¢` | `114 → 248` | `7 → 13` | `$970.95` | `$605.90` | `-$249.56 → -$365.05` |
| **`15¢ ~ 40¢`** | `51 → 92` | `15 → 17` | `$596.79` | `$887.92` | **`+$463.34 → +$291.13`** |
| `>= 40¢` | `11 → 19` | `5 → 10` | `$122.67` | `$107.42` | `-$25.74 → -$15.25` |
| **合计** | **`464 → 1,063`** | **`27 → 40`** | **`$2,691.20`** | **`$1,601.24`** | **`-$228.72 → -$1,089.96`** |

---

## 3. 机制核对细节（`2026-11-29` 新增证据）

### 3.1 中心胜出档位的 `P1` / `P3` 拦截复查

机制仍源于 [`compute_level_edge`](../../src/pricing/edge_math.py#L56-L68) 的相对收益率公式 `edge = (p_model - q_eff) / q_eff` 与 [`DeterministicDecider`](../../src/decision/engine.py#L914-L924) 的 `best_ask_edge < ctx.m_threshold`（`≈ 0.112`）。对 `2026-11-29` 全部 6 个胜出档位全量扫描去重后 `p1_scan_decisions` 结果如下：

| `2026-11-29` 胜出档位 | `P1 BLOCKED_NO_BOOK_DEPTH` | `P1 SKIP_EDGE_BELOW_M` | `P1` 有价区间 `p_model` | `P1` 有价区间 `best_ask` | `P1` 最优 `best_ask_edge` | `ORDERED` |
|---|---:|---:|---|---|---:|---:|
| `2026-11-29 KATL 60-61F` | `242` | `92` | `0.070 .. 0.307` | `0.250 .. 0.999` | `0.046` | **`0`** |
| `2026-11-29 KDAL 64-65F` | `250` | `108` | `0.124 .. 0.581` | `0.250 .. 0.999` | `-0.373` | **`0`** |
| `2026-11-29 KLGA 56-57F` | `235` | `103` | `0.215 .. 0.575` | `0.320 .. 0.999` | `-0.252` | **`0`** |
| `2026-11-29 KMIA 80-81F` | `235` | `105` | `0.233 .. 0.935` | `0.350 .. 0.999` | `0.669` | **`7`**（`BELOW_MIN_ORDER=2`） |
| `2026-11-29 KORD 46-47F` | `215` | `66` | `0.149 .. 0.733` | `0.340 .. 0.999` | `-0.220` | **`0`** |
| `2026-11-29 KSEA 48-49F` | `250` | `85` | `0.139 .. 0.582` | `0.490 .. 0.999` | `-0.219` | **`0`** |

> 补充当前全局去重统计：
> - 全局 `P1`（`294,459` 条）：`BLOCKED_NO_BOOK_DEPTH=278,794`、`SKIP_EDGE_BELOW_M=9,199`、`ORDERED=3,532`、`BLOCKED_BELOW_MIN_ORDER=2,934`；
> - 全局 `P3`（`2,682` 条）：`FILLED=1,728`、`PARTIAL=2`、`PAPER_MATCH_ABORTED_GAP=594`、`REJECTED:SAFETY_GATE_SINGLE_ORDER_EXCEEDED=267`、`REJECTED:SAFETY_GATE_DAILY_LIMIT_EXCEEDED=90`、`CANCELLED_UNFILLED=1`。

### 3.2 `P17` 预报连续性对照（`2026-11-28` vs `2026-11-29`）

全量扫描 `p17_forecast_snapshots.jsonl*` 中 `>= 2h` 的连续空白窗口（自 `2026-11-28` 起）：
- `2026-11-28T05:13:24.804485+00:00 -> 2026-11-28T12:08:10.648083+00:00`（`6.9h`）
- `2026-11-28T12:08:10.648083+00:00 -> 2026-11-29T02:06:04.031292+00:00`（`14.0h`，对应 `11-28` 白天断档）
- `2026-11-29T07:38:39.826978+00:00 -> 2026-11-29T09:50:01.615416+00:00`（仅 **`2.2h`** 凌晨间隙，此后至 `11-30` 均连续无长断档）

结论：**在无白天 14 小时断档的 `2026-11-29` 上，`<5¢` 全军覆没与中心正主档被 `SKIP_EDGE_BELOW_M` 拦截的现象依然完整复现**。

---

## 4. 后续复盘与实验承接

沿用 [finding-paper-early-winrate-and-edge-buckets-20261129.md §4](./finding-paper-early-winrate-and-edge-buckets-20261129.md#4-后续复盘review建议议题) 的 4 项议题，优先级可明确收敛为优先开展基于已录制 `P13` 盘口快照的离线回放灵敏度对照：
1. **价格下限与净期望（`net_ev`）联合门控对照**：核验过滤 `<5¢` / `<15¢` 尾部档位或要求最低 `selected_bin_p_model` 对回撤与收益的影响；
2. **`prior_sigma0` 与日内收敛校准诊断**：在连续无断档样本下，对照中心正主档模型概率普遍低于市场卖价的原因（`sigma` 偏宽 vs 实盘定价效率）。

---

## 5. 可复现工件与数据校验和

### 5.1 关键源码与快照文件 SHA-256（采集时点：`2026-11-30T16:43+08:00`）

| 文件路径 | SHA-256 | 说明 |
|---|---|---|
| `src/pricing/edge_math.py` | `55243ab24f81815ff3c812da189cd1b55c23ab3f3d328d5e5165fae1e5f04e15` | `compute_level_edge` 源码（未变） |
| `src/decision/engine.py` | `478492fddfa4f8d15f87a1488748cbf646420433c560b18db36167d4b74420e1` | `SKIP_EDGE_BELOW_M` 判定源码（未变） |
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
| `data/audit_logs/PAPER/2026-11-29/p1_scan_decisions.jsonl` | `e05f64541ece0c16c81e9952bbe28428aae763a05c885bceb6087d0dc5265c66` | 11-29 扫描决策快照 |
| `data/audit_logs/PAPER/2026-11-29/p3_execution_attempts.jsonl` | `981b49bd8e7a33f707ffb54025d8385445d0ddbf91e6d59a5abe695cb83c4657` | 11-29 成交记录快照 |
| `data/audit_logs/PAPER/2026-11-29/p9_settlement_truths.jsonl` | `448e49826ce99a8cdf2a02e9a153d5c2025345b6e7fe0b39e04289c05b798038` | 11-28 全 6 城真值（含 KSEA） |
| `data/audit_logs/PAPER/2026-11-29/p17_forecast_snapshots.jsonl` | `69108e4d2cff4d8f66a6d162823d6c8030396a5edf50ddee47fbecc7755e1056` | 11-29 预报快照 |
| `data/audit_logs/PAPER/2026-11-30/p9_settlement_truths.jsonl` | `0a35716b4385fc863fcdabf667030501dcf6553a86b517091e5e94835be7ddd7` | 11-29 全 6 城真值（追加状态） |

> 注：`data/audit_logs/PAPER/2026-11-30/{p1_scan_decisions,p3_execution_attempts,p17_forecast_snapshots,p19_capital_events,p9_settlement_truths}.jsonl` 仍处于实时追加状态，后续新交易日结算落地后数值会继续演进。

### 5.2 复现命令（只读聚合：价格分桶 + `M10` 对账）

```bash
python3 - <<'EOF'
import glob, gzip, json
from collections import defaultdict
from pathlib import Path
from src.execution.clob_gateway import DEFAULT_GATEWAY_CONFIG_PATH
from src.ui.m10_view import build_m10_dashboard_model

def open_any(p):
    return gzip.open(p, "rt", encoding="utf-8") if p.endswith(".gz") else open(p, "rt", encoding="utf-8")

model = build_m10_dashboard_model(
    audit_root=Path("data/audit_logs"),
    execution_mode="PAPER",
    safety_config_path=DEFAULT_GATEWAY_CONFIG_PATH,
    fee_mode="net",
)
print("M10 net_realized_pnl_usd:", model.net_realized_pnl_usd, "unsettled:", model.net_unsettled_exposure_usd)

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
    print(f"{k:6s}: fills={b['fills']:4d} win_fills={b['win_fills']:2d} cost=${b['cost_net']:8.2f} pay=${b['payout']:8.2f} pnl=${b['payout']-b['cost_net']:+8.2f}")
EOF
```
