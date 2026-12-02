#!/usr/bin/env python3
"""只读探针：统计“模型 edge 绝对值 > 5%”的报价子集的胜率。

数据源（只读，不修改任何现有文件）：
  data/audit_logs/PAPER/*/p1_scan_decisions.jsonl
  data/audit_logs/PAPER/*/p9_settlement_truths.jsonl

口径：
  - 去重：按 (station_id, target_date, bin_id, hour) 保留该小时最后一个 scan 帧，
    即“每小时末帧”，不依赖是否下单（unbiased）。
  - 模型概率 p = selected_bin_p_model；市场价 q = best_ask_price。
  - edge 两种口径都输出：
        absolute = p - q
        relative = (p - q) / q        （与 src/pricing/edge_math.edge 同构）
  - 胜率 hit = 1 当且仅当该 bin == 当日 turn 获胜 bin。

运行：python3 scripts/probe_edge_winrate.py
"""
import glob
import json
import os
from collections import defaultdict

ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "audit_logs", "PAPER",
)


def load_truth():
    win = {}
    for f in sorted(glob.glob(os.path.join(ROOT, "*", "p9_settlement_truths.jsonl"))):
        for line in open(f, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("winning_bin_id"):
                win[(r["station_id"], r["target_date"])] = r["winning_bin_id"]
    return win


def load_quotes(win):
    best = {}
    for f in sorted(glob.glob(os.path.join(ROOT, "*", "p1_scan_decisions.jsonl"))):
        for line in open(f, encoding="utf-8"):
            if '"best_ask_price": null' in line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            st, td, b = r.get("station_id"), r.get("target_date"), r.get("bin_id")
            if (st, td) not in win:
                continue
            try:
                p = float(r.get("selected_bin_p_model"))
                q = float(r.get("best_ask_price"))
            except (TypeError, ValueError):
                continue
            if not (0.0 <= q <= 1.0 and 0.0 <= p <= 1.0):
                continue
            ts = str(r.get("scan_ts_utc") or "")
            key = (st, td, b, ts[:13])
            if key not in best or ts > best[key][0]:
                best[key] = (ts, p, q)
    rows = []
    for (st, td, b, _h), (_ts, p, q) in best.items():
        rows.append(dict(st=st, td=td, b=b, p=p, q=q,
                         hit=1 if b == win[(st, td)] else 0))
    return rows


def abs_bucket(e):
    a = abs(e)
    if a < 0.05:
        return "<5%"
    if a < 0.10:
        return "5-10%"
    if a < 0.20:
        return "10-20%"
    return ">=20%"


def px_bucket(q):
    if q < 0.05:
        return "<5c"
    if q < 0.15:
        return "5-15c"
    if q < 0.40:
        return "15-40c"
    return ">=40c"


def summarize(name, sub):
    n = len(sub)
    if not n:
        print(f"\n== {name} == n=0")
        return
    w = sum(r["hit"] for r in sub)
    mp = sum(r["p"] for r in sub) / n
    mq = sum(r["q"] for r in sub) / n
    print(f"\n== {name} ==")
    print(f"  n={n}  wins={w}  win_rate={w / n:.4f}  "
          f"mean_p={mp:.4f}  mean_q={mq:.4f}  mean_p-mean_q={mp - mq:+.4f}")


def load_fills(win):
    """实际成交口径：p3(去重, 排除 gateway, filled_shares>0) -> p1 -> p9。"""
    p3 = {}
    for f in sorted(glob.glob(os.path.join(ROOT, "*", "p3_execution_attempts.jsonl"))):
        for line in open(f, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("schema_version") == "p3.gateway.v1":
                continue
            aid = r.get("attempt_id")
            if aid:
                p3[aid] = r
    p1 = {}
    for f in sorted(glob.glob(os.path.join(ROOT, "*", "p1_scan_decisions.jsonl"))):
        for line in open(f, encoding="utf-8"):
            line = line.strip()
            if not line or '"best_ask_price": null' in line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            p1[r.get("decision_id")] = r
    out = []
    for r in p3.values():
        try:
            sh = float(r.get("filled_shares") or 0)
            usd = float(r.get("filled_usd") or 0)
        except (TypeError, ValueError):
            continue
        if sh <= 0:
            continue
        d = p1.get(r.get("decision_id"))
        if not d:
            continue
        st, td, b = d.get("station_id"), d.get("target_date"), d.get("bin_id")
        if (st, td) not in win:
            continue
        try:
            q = float(d.get("best_ask_price"))
            p = float(d.get("selected_bin_p_model"))
        except (TypeError, ValueError):
            continue
        hit = 1 if b == win[(st, td)] else 0
        out.append(dict(st=st, td=td, b=b, p=p, q=q, usd=usd, sh=sh,
                        pay=(sh if hit else 0.0), hit=hit))
    return out


def summarize_fills(name, sub):
    n = len(sub)
    if not n:
        print(f"\n== [成交] {name} == n=0")
        return
    w = sum(r["hit"] for r in sub)
    usd = sum(r["usd"] for r in sub)
    pay = sum(r["pay"] for r in sub)
    mp = sum(r["p"] for r in sub) / n
    mq = sum(r["q"] for r in sub) / n
    print(f"\n== [成交] {name} ==")
    print(f"  n={n}  wins={w}  win_rate={w / n:.4f}  "
          f"mean_p={mp:.4f}  mean_q={mq:.4f}  usd={usd:.2f}  pay={pay:.2f}  pnl={pay - usd:+.2f}")


def main():
    win = load_truth()
    rows = load_quotes(win)
    print(f"结算 city-day 数: {len(win)}")
    print(f"去重后报价(每小时末帧)数: {len(rows)}")

    # 主口径：模型 edge 绝对差 > 5%
    summarize("|p - q| > 5%（绝对差）", [r for r in rows if abs(r["p"] - r["q"]) > 0.05])
    summarize("p - q > +5%（模型认为被低估，买YES信号）",
              [r for r in rows if r["p"] - r["q"] > 0.05])
    summarize("p - q < -5%（模型认为被高估）",
              [r for r in rows if r["p"] - r["q"] < -0.05])
    # 参考口径：相对 edge（与线上 edge_math.edge 同构）
    summarize("|(p - q)/q| > 5%（相对 edge，参考）",
              [r for r in rows if r["q"] > 0 and abs((r["p"] - r["q"]) / r["q"]) > 0.05])

    # 主口径按 edge 强度分桶
    print("\n-- |p - q| > 5% 子集：按 edge 强度 --")
    primary = [r for r in rows if abs(r["p"] - r["q"]) > 0.05]
    for bname in ["5-10%", "10-20%", ">=20%"]:
        sub = [r for r in primary if abs_bucket(r["p"] - r["q"]) == bname]
        summarize(f"abs edge {bname}", sub)

    # 买YES信号子集按价格带分桶
    print("\n-- p - q > +5% 子集：按市场价 q 分桶 --")
    buys = [r for r in rows if r["p"] - r["q"] > 0.05]
    for bname in ["<5c", "5-15c", "15-40c", ">=40c"]:
        sub = [r for r in buys if px_bucket(r["q"]) == bname]
        summarize(f"price {bname}", sub)

    # ---- 按目标日拆分（买YES信号 p-q>+5%） ----
    print("\n-- p - q > +5% 子集：按 target_date --")
    for td in sorted({r["td"] for r in buys}):
        summarize(f"target {td}", [r for r in buys if r["td"] == td])

    # ---- 按站点拆分（买YES信号 p-q>+5%） ----
    print("\n-- p - q > +5% 子集：按 station --")
    for st in sorted({r["st"] for r in buys}):
        summarize(f"station {st}", [r for r in buys if r["st"] == st])

    # ---- 实际成交口径 ----
    fills = load_fills(win)
    print(f"\n实际成交(去重, filled_shares>0)笔数: {len(fills)}")
    summarize_fills("全部成交", fills)
    summarize_fills("|p - q| > 5%", [r for r in fills if abs(r["p"] - r["q"]) > 0.05])
    summarize_fills("p - q > +5%（买YES信号）", [r for r in fills if r["p"] - r["q"] > 0.05])
    summarize_fills("p - q < -5%", [r for r in fills if r["p"] - r["q"] < -0.05])

    print("\n-- [成交] p - q > +5%：按 target_date --")
    buy_fills = [r for r in fills if r["p"] - r["q"] > 0.05]
    for td in sorted({r["td"] for r in buy_fills}):
        summarize_fills(f"target {td}", [r for r in buy_fills if r["td"] == td])


if __name__ == "__main__":
    main()
