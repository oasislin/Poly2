#!/usr/bin/env python3
"""EXP1 - Multi-source NWP causal time-slice skill vs Polymarket market (read-only).

Work order: `docs/audit/P8-WO-20261202-EXP1-MULTISOURCE-SKILL.md`.

Design (see WO §3):
- Pull `NOAA NBM (nbm/co)`, `NOAA HRRR (hrrr/sfc)`, `ECMWF IFS (ifs/oper)` historical
  time slices via `Herbie` and compare them (plus an equal-weight ensemble) against the
  current single-source `GEFS` (p1 `selected_bin_p_model`) and the Polymarket best-ask.
- Strict causal filter: an init is usable for a scan at `t_scan` only if
  `init + publish_lag <= t_scan` (HRRR 1.5h, NBM 2.0h, IFS 6.0h).
- Target-day TMax is aggregated over the local main-warming window; a run that does not
  cover the afternoon (`<=12:30` local start and `>=17:00` local end, max gap <=3.5h,
  >=3 steps) is REJECTED as a half-day truncation (never used as a fake full-day TMax).
- Zero training: `p_bin = NormalCDF` over the 2F ladder interval with `sigma` from a
  fixed climate prior in {2.0, 2.5, 3.0}F plus inter-model spread. No parameter is fit
  on the 4 evaluation days.

Read-only guarantees: this script never writes outside `data/eval/exp1_multisource/`
and never mutates `src/`, `configs/`, `evidence/`, `data/audit_logs/` or
`data/market_recordings/`.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import warnings
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

warnings.filterwarnings("ignore")

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.data_processing.constants import STATION_METADATA  # noqa: E402
from src.data_acquisition.settlement_metar_stream import (  # noqa: E402
    compute_local_day_window_utc,
    resolve_station_timezone,
)
from src.prediction.live_p5_producer import parse_polymarket_bin_label  # noqa: E402

# ---------------------------------------------------------------------------
# Constants (pre-registered, not fit on data)
# ---------------------------------------------------------------------------

STATIONS: Tuple[str, ...] = ("KORD", "KMIA", "KLGA", "KATL", "KDAL", "KSEA")
DEFAULT_TARGET_DAYS: Tuple[str, ...] = (
    "2026-11-27",
    "2026-11-28",
    "2026-11-29",
    "2026-11-30",
)
OUT_DIR = REPO_ROOT / "data" / "eval" / "exp1_multisource"
CACHE_DIR = OUT_DIR / "herbie_cache"
AUDIT_LOG_ROOT = REPO_ROOT / "data" / "audit_logs" / "PAPER"

# model -> (herbie model, product, t2m search, publish_lag_h, horizon_h, step_h)
MODEL_SPEC: Dict[str, Dict[str, object]] = {
    "nbm": {
        "model": "nbm",
        "product": "co",
        "search": "TMP:2 m above ground",
        "var": "t2m",
        "publish_lag_h": 2.0,
        "horizon_h": 84,
        "native_step_h": 1,
    },
    "hrrr": {
        "model": "hrrr",
        "product": "sfc",
        "search": "TMP:2 m above ground",
        "var": "t2m",
        "publish_lag_h": 1.5,
        "horizon_h": 18,
        "native_step_h": 1,
    },
    "ifs": {
        "model": "ifs",
        "product": "oper",
        "search": "mx2t3",
        "var": "mx2t3",
        "publish_lag_h": 6.0,
        "horizon_h": 144,
        "native_step_h": 3,
    },
}

# Max-window (local) used to compute TMax from available steps, and completeness rules.
MAX_WINDOW_LOCAL_START_H = 10  # local 10:00
MAX_WINDOW_LOCAL_END_H = 19  # local 19:00 (inclusive)
COMPLETE_START_LOCAL_LATEST_H = 12.5  # first step must be <= 12:30 local
COMPLETE_END_LOCAL_EARLIEST_H = 17.0  # last step must be >= 17:00 local
COMPLETE_MAX_GAP_H = 3.5
COMPLETE_MIN_STEPS = 3

SIGMA_PRIOR_GRID: Tuple[float, ...] = (2.0, 2.5, 3.0)
DEFAULT_SIGMA_PRIOR = 2.5

KELVIN_OFFSET = 273.15
MIN_VALID_KELVIN = 100.0  # reject 0K / obviously missing GRIB fills


# ---------------------------------------------------------------------------
# Small pure helpers (unit-tested)
# ---------------------------------------------------------------------------


def k_to_f(temp_k: float) -> float:
    """Convert Kelvin to Fahrenheit, guarding missing fills."""
    if temp_k is None or not math.isfinite(temp_k) or temp_k < MIN_VALID_KELVIN:
        raise ValueError(f"invalid kelvin value: {temp_k!r}")
    return (float(temp_k) - KELVIN_OFFSET) * 9.0 / 5.0 + 32.0


def bin_id_to_label(bin_id: str) -> str:
    """Reconstruct a Polymarket `°F` label from a p1/p17 `bin_id` (`62-63F`, `le_49F`, ...)."""
    b = bin_id.strip()
    if b.startswith("le_"):
        return f"<={b[3:-1]}°F"
    if b.startswith("ge_"):
        return f">={b[3:-1]}°F"
    if "-" in b and b.endswith("F"):
        return f"{b[:-1]}°F"
    if b.endswith("F"):
        return f"{b[:-1]}°F"
    raise ValueError(f"Unrecognized bin_id: {bin_id!r}")


def bin_interval_f(bin_id: str) -> Tuple[float, float]:
    """Return the continuous `[lo, hi)` °F interval for an integer bin (settlement ladder).

    Ladder convention: integer bin `[a, b]` <=> exact °F in `[a - 0.5, b + 0.5)`.
    Open-ended bins use `-inf` / `+inf`.
    """
    spec = parse_polymarket_bin_label(bin_id_to_label(bin_id))
    lo = -math.inf if spec.lower_int_f is None else spec.lower_int_f - 0.5
    hi = math.inf if spec.upper_int_f is None else spec.upper_int_f + 0.5
    return lo, hi


def normal_cdf(x: float, mu: float, sigma: float) -> float:
    if sigma <= 0:
        return 1.0 if x >= mu else 0.0
    return 0.5 * (1.0 + math.erf((x - mu) / (sigma * math.sqrt(2.0))))


def bin_probability(mu_f: float, sigma_f: float, bin_id: str) -> float:
    """Normal interval probability for a 2F ladder bin (zero-training)."""
    lo, hi = bin_interval_f(bin_id)
    p_hi = 1.0 if math.isinf(hi) else normal_cdf(hi, mu_f, sigma_f)
    p_lo = 0.0 if math.isinf(lo) else normal_cdf(lo, mu_f, sigma_f)
    return max(0.0, min(1.0, p_hi - p_lo))


def select_causal_init(
    scan_ts: datetime,
    cycles_utc_hours: Sequence[int],
    publish_lag_h: float,
    horizon_h: float,
    window_start_utc: datetime,
    window_end_utc: datetime,
    *,
    max_lookback_days: int = 10,
) -> Optional[datetime]:
    """Latest init that is causally available AND can cover the target max-window.

    Conditions (all must hold):
      init + publish_lag <= scan_ts        (no future function)
      init <= window_start_utc             (forecast starts no later than window start)
      init + horizon >= window_end_utc     (run horizon reaches window end)
    """
    best: Optional[datetime] = None
    for dday in range(0, max_lookback_days + 1):
        day = (scan_ts - timedelta(days=dday)).date()
        for cyc in cycles_utc_hours:
            init = datetime(day.year, day.month, day.day, int(cyc), tzinfo=timezone.utc)
            if init > scan_ts:
                continue
            if init + timedelta(hours=publish_lag_h) > scan_ts:
                continue
            if init > window_start_utc:
                continue
            if init + timedelta(hours=horizon_h) < window_end_utc:
                continue
            if best is None or init > best:
                best = init
    return best


def local_hour_decimal(ts_utc: datetime, tz) -> float:
    lt = ts_utc.astimezone(tz)
    return lt.hour + lt.minute / 60.0


def aggregate_tmax(
    steps: Sequence[Tuple[datetime, float]],
    tz,
    window_start_utc: datetime,
    window_end_utc: datetime,
) -> Tuple[Optional[float], bool, str]:
    """Aggregate TMax (°F) over the local main window and run completeness checks.

    `steps` are `(valid_ts_utc, temp_f)` already within `[window_start, window_end]`.
    Returns `(tmax_f or None, complete, reason)`.
    """
    kept = sorted((ts, v) for ts, v in steps if window_start_utc <= ts <= window_end_utc)
    if len(kept) < COMPLETE_MIN_STEPS:
        return None, False, f"INSUFFICIENT_STEPS:{len(kept)}"
    local = [(local_hour_decimal(ts, tz), ts, v) for ts, v in kept]
    first_local = min(x[0] for x in local)
    last_local = max(x[0] for x in local)
    if first_local > COMPLETE_START_LOCAL_LATEST_H:
        return None, False, f"INCOMPLETE_START:{first_local:.2f}h>{COMPLETE_START_LOCAL_LATEST_H}h"
    if last_local < COMPLETE_END_LOCAL_EARLIEST_H:
        return None, False, f"INCOMPLETE_END:{last_local:.2f}h<{COMPLETE_END_LOCAL_EARLIEST_H}h"
    ordered = sorted(x[0] for x in local)
    max_gap = max((ordered[i + 1] - ordered[i]) for i in range(len(ordered) - 1))
    if max_gap > COMPLETE_MAX_GAP_H + 1e-9:
        return None, False, f"INCOMPLETE_GAP:{max_gap:.2f}h>{COMPLETE_MAX_GAP_H}h"
    return float(max(x[2] for x in local)), True, "OK"


def brier(pairs: Sequence[Tuple[float, int]]) -> float:
    if not pairs:
        return float("nan")
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs)


def logloss(pairs: Sequence[Tuple[float, int]], eps: float = 1e-6) -> float:
    if not pairs:
        return float("nan")
    total = 0.0
    for p, y in pairs:
        q = min(1.0 - eps, max(eps, p))
        total += -(y * math.log(q) + (1 - y) * math.log(1.0 - q))
    return total / len(pairs)


def dm_test_cluster(
    loss_market: Sequence[float],
    loss_model: Sequence[float],
    clusters: Sequence[str],
) -> Dict[str, float]:
    """Diebold-Mariano with city-day cluster-robust variance.

    `d_i = loss_market_i - loss_model_i` (>0 means model beats market).
    Returns dbar, dm, p_value, n, n_clusters.
    """
    if not loss_market or len(loss_market) != len(loss_model):
        return {"dbar": float("nan"), "dm": float("nan"), "p_value": float("nan"), "n": 0, "n_clusters": 0}
    d = [float(a) - float(b) for a, b in zip(loss_market, loss_model)]
    n = len(d)
    dbar = sum(d) / n
    groups: Dict[str, List[float]] = {}
    for di, g in zip(d, clusters):
        groups.setdefault(str(g), []).append(di)
    g_count = len(groups)
    if g_count < 2:
        return {"dbar": dbar, "dm": float("nan"), "p_value": float("nan"), "n": n, "n_clusters": g_count}
    cluster_ss = sum((sum(v) - len(v) * dbar) ** 2 for v in groups.values())
    var = cluster_ss / (n ** 2) * (g_count / (g_count - 1))
    if var <= 0:
        return {"dbar": dbar, "dm": float("nan"), "p_value": float("nan"), "n": n, "n_clusters": g_count}
    dm = dbar / math.sqrt(var)
    p = 2.0 * (1.0 - 0.5 * (1.0 + math.erf(abs(dm) / math.sqrt(2.0))))
    return {"dbar": dbar, "dm": dm, "p_value": p, "n": n, "n_clusters": g_count}


# ---------------------------------------------------------------------------
# Data loading (read-only)
# ---------------------------------------------------------------------------


def _iter_jsonl(path: Path):
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except Exception:
                continue


def load_settlements(roots: Sequence[Path]) -> Dict[Tuple[str, str], Dict[str, str]]:
    """Map `(station_id, target_date)` -> settlement truth (synthetic `p9-` excluded)."""
    out: Dict[Tuple[str, str], Dict[str, str]] = {}
    for root in roots:
        for p9 in sorted(root.glob("*/p9_settlement_truths.jsonl")):
            for rec in _iter_jsonl(p9):
                if str(rec.get("market_id", "")).startswith("p9-"):
                    continue
                key = (rec["station_id"], rec["target_date"])
                out[key] = {
                    "winning_bin_id": rec.get("winning_bin_id"),
                    "settled_temp_f_exact": rec.get("settled_temp_f_exact"),
                    "day_start_utc": rec.get("day_start_utc"),
                    "settle_close_utc": rec.get("settle_close_utc"),
                    "station_timezone": rec.get("station_timezone"),
                }
    return out


@dataclass
class QuoteRow:
    station_id: str
    target_date: str
    bin_id: str
    hour_key: str
    scan_ts_utc: datetime
    best_ask: float
    p_gefs: float
    tau_hours: float


def load_quote_universe(
    roots: Sequence[Path],
    settlements: Dict[Tuple[str, str], Dict[str, str]],
    target_days: Sequence[str],
) -> List[QuoteRow]:
    """Unbiased full-quote set: dedup `(station, target, bin, UTC hour)` keeping latest scan."""
    dedup: Dict[Tuple[str, str, str, str], QuoteRow] = {}
    td_set = set(target_days)
    for root in roots:
        for p1 in sorted(root.glob("*/p1_scan_decisions.jsonl")):
            for rec in _iter_jsonl(p1):
                if rec.get("best_ask_price") in (None, "None"):
                    continue
                if rec.get("target_date") not in td_set:
                    continue
                q = rec.get("best_ask_price")
                p = rec.get("selected_bin_p_model")
                tau = rec.get("tau_hours")
                if q in (None, "None") or p in (None, "None") or tau in (None, "None"):
                    continue
                key_cd = (rec["station_id"], rec["target_date"])
                if key_cd not in settlements:
                    continue
                ts = datetime.fromisoformat(str(rec["scan_ts_utc"]).replace("Z", "+00:00"))
                row = QuoteRow(
                    station_id=rec["station_id"],
                    target_date=rec["target_date"],
                    bin_id=rec["bin_id"],
                    hour_key=str(rec["scan_ts_utc"])[:13],
                    scan_ts_utc=ts,
                    best_ask=float(q),
                    p_gefs=float(p),
                    tau_hours=float(tau),
                )
                k = (row.station_id, row.target_date, row.bin_id, row.hour_key)
                prev = dedup.get(k)
                if prev is None or row.scan_ts_utc > prev.scan_ts_utc:
                    dedup[k] = row
    return sorted(dedup.values(), key=lambda r: (r.station_id, r.target_date, r.hour_key, r.bin_id))


def compute_g4_baseline(roots: Sequence[Path], target_days: Sequence[str]) -> Dict[str, float]:
    """Reproduce the review report's all-quote baseline on the SAME target days.

    Must use the same universe as the multi-source table: only ``target_days`` and
    exclude synthetic ``p9-`` settlement rows.  (An earlier version scanned every
    directory on disk, which pulled in 11-26 / 12-01 and inflated n to 6,485.)
    """
    td_set = set(target_days)
    win: Dict[Tuple[str, str], str] = {}
    for root in roots:
        for p9 in sorted(root.glob("*/p9_settlement_truths.jsonl")):
            for rec in _iter_jsonl(p9):
                if str(rec.get("market_id", "")).startswith("p9-"):
                    continue
                win[(rec["station_id"], rec["target_date"])] = rec.get("winning_bin_id")
    dedup: Dict[Tuple[str, str, str, str], Tuple[float, float]] = {}
    for root in roots:
        for p1 in sorted(root.glob("*/p1_scan_decisions.jsonl")):
            for rec in _iter_jsonl(p1):
                if rec.get("target_date") not in td_set:
                    continue
                q = rec.get("best_ask_price")
                p = rec.get("selected_bin_p_model")
                tau = rec.get("tau_hours")
                if q in (None, "None") or p in (None, "None") or tau in (None, "None"):
                    continue
                key_cd = (rec["station_id"], rec["target_date"])
                if key_cd not in win:
                    continue
                dedup[(key_cd[0], key_cd[1], rec["bin_id"], str(rec["scan_ts_utc"])[:13])] = (float(q), float(p))
    pairs = []
    for (st, td, bid, _hr), (q, p) in dedup.items():
        y = 1 if bid == win[(st, td)] else 0
        pairs.append((q, p, y))
    if not pairs:
        return {"n": 0}
    n = len(pairs)
    bm = sum((p - y) ** 2 for _, p, y in pairs) / n
    bq = sum((q - y) ** 2 for q, _, y in pairs) / n
    return {"n": n, "brier_gefs": bm, "brier_ask": bq, "bq_minus_bm": bq - bm}


# ---------------------------------------------------------------------------
# NWP fetch layer (network; cached; isolated from pure logic)
# ---------------------------------------------------------------------------


def _extract_station(ds, var: str, lat: float, lon: float) -> float:
    import numpy as np

    la = ds["latitude"].values if "latitude" in ds.coords else ds["lat"].values
    lo = ds["longitude"].values if "longitude" in ds.coords else ds["lon"].values
    arr = np.asarray(ds[var].values).squeeze()
    if la.ndim == 1:
        iy = int(np.argmin(np.abs(la - lat)))
        wrapped = ((lo - lon + 180.0) % 360.0) - 180.0
        ix = int(np.argmin(np.abs(wrapped)))
    else:
        # Curvilinear (NBM/HRRR Lambert) grids report longitude in 0..360; wrap the
        # target longitude before the nearest-cell search or coastal/southern stations
        # get matched to the wrong side of the grid (e.g. KMIA -> Gulf of Alaska).
        wrapped = ((lo - lon + 180.0) % 360.0) - 180.0
        d2 = (la - lat) ** 2 + wrapped ** 2
        iy, ix = np.unravel_index(int(np.argmin(d2)), d2.shape)
    return float(arr[iy, ix])


def fetch_step(model_key: str, init_utc: datetime, fxx: int, station_id: str) -> Optional[Tuple[datetime, float]]:
    """Fetch one (init, fxx) 2m temperature for one station; return (valid_utc, temp_f) or None."""
    from herbie import Herbie

    spec = MODEL_SPEC[model_key]
    meta = STATION_METADATA[station_id]
    init_str = init_utc.strftime("%Y-%m-%d %H:%M")
    try:
        H = Herbie(
            init_str,
            model=spec["model"],
            product=spec["product"],
            fxx=fxx,
            save_dir=str(CACHE_DIR),
            verbose=False,
        )
        ds = H.xarray(spec["search"])
        if "valid_time" in ds:
            valid_utc = _to_utc(ds["valid_time"].values)
        else:
            valid_utc = init_utc + timedelta(hours=fxx)
        temp_k = _extract_station(ds, spec["var"], meta["latitude"], meta["longitude"])
        return valid_utc, k_to_f(temp_k)
    except Exception:
        return None


def _to_utc(value) -> datetime:
    """Normalize a numpy datetime64 / 0-d array / datetime / str to tz-aware UTC datetime."""
    import numpy as np

    if isinstance(value, np.ndarray):
        value = value.reshape(-1)[0]
    if isinstance(value, np.datetime64):
        # Convert via microsecond precision to avoid ns->int truncation surprises.
        us = value.astype("datetime64[us]").astype(datetime)
        return us.replace(tzinfo=timezone.utc)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value) / 1e9, tz=timezone.utc)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _fxx_in_window(model_key: str, init_utc: datetime, window_start_utc: datetime, window_end_utc: datetime) -> List[int]:
    spec = MODEL_SPEC[model_key]
    step = int(spec["native_step_h"])
    horizon = int(spec["horizon_h"])
    fxxs = []
    for h in range(0, horizon + 1, step):
        valid = init_utc + timedelta(hours=h)
        if window_start_utc <= valid <= window_end_utc:
            fxxs.append(h)
    return fxxs


def compute_forecast_tmax(
    model_key: str,
    station_id: str,
    target_date: str,
    init_utc: datetime,
) -> Dict[str, object]:
    """Fetch a run's steps, aggregate TMax, enforce completeness. Network + pure mix."""
    tz = resolve_station_timezone(station_id)
    td = date.fromisoformat(target_date)
    day_start, day_end = compute_local_day_window_utc(td, tz)
    ws = datetime(td.year, td.month, td.day, MAX_WINDOW_LOCAL_START_H, tzinfo=tz).astimezone(timezone.utc)
    we = datetime(td.year, td.month, td.day, MAX_WINDOW_LOCAL_END_H, tzinfo=tz).astimezone(timezone.utc)
    fxxs = _fxx_in_window(model_key, init_utc, ws, we)
    steps: List[Tuple[datetime, float]] = []
    fetched = 0
    for fxx in fxxs:
        res = fetch_step(model_key, init_utc, fxx, station_id)
        if res is not None:
            steps.append(res)
            fetched += 1
    tmax, complete, reason = aggregate_tmax(steps, tz, ws, we)
    return {
        "model": model_key,
        "station_id": station_id,
        "target_date": target_date,
        "init_utc": init_utc.isoformat(),
        "published_utc": (init_utc + timedelta(hours=MODEL_SPEC[model_key]["publish_lag_h"])).isoformat(),
        "n_fxx_requested": len(fxxs),
        "n_fxx_fetched": fetched,
        "fxx_range": [fxxs[0], fxxs[-1]] if fxxs else [],
        "tmax_f": tmax,
        "complete": complete,
        "reason": reason,
        "steps": [(ts.isoformat(), round(v, 3)) for ts, v in sorted(steps)],
    }


# ---------------------------------------------------------------------------
# Experiment orchestration
# ---------------------------------------------------------------------------


def _cycles_for(model_key: str, args) -> List[int]:
    if model_key == "nbm":
        return args.nbm_cycles
    if model_key == "hrrr":
        return args.hrrr_cycles
    return args.ifs_cycles


def _cache_key(model: str, st: str, td: str, init: datetime) -> str:
    return f"{model}|{st}|{td}|{init.isoformat()}"


def load_cache(path: Path) -> Dict[str, Dict]:
    cache: Dict[str, Dict] = {}
    if path.exists():
        for rec in _iter_jsonl(path):
            k = rec.get("_key")
            if k:
                cache[k] = rec
    return cache


def build_forecast_cache(rows: Sequence[QuoteRow], args, settlements, logger) -> Dict[str, Dict]:
    """Resolve causal init per row, group unique (model, station, target, init), fetch in parallel."""
    tasks: Dict[str, Tuple[str, str, str, datetime]] = {}
    # selection audit samples: one per (station, target_day, model) so that all 6
    # stations and all target days are represented (the old `len<40` cap only kept
    # alphabetically-first station KATL).
    audit_map: Dict[Tuple[str, str, str], Dict] = {}
    for row in rows:
        tz = resolve_station_timezone(row.station_id)
        td = date.fromisoformat(row.target_date)
        ws = datetime(td.year, td.month, td.day, MAX_WINDOW_LOCAL_START_H, tzinfo=tz).astimezone(timezone.utc)
        we = datetime(td.year, td.month, td.day, MAX_WINDOW_LOCAL_END_H, tzinfo=tz).astimezone(timezone.utc)
        for m in args.models:
            spec = MODEL_SPEC[m]
            init = select_causal_init(
                row.scan_ts_utc,
                _cycles_for(m, args),
                spec["publish_lag_h"],
                spec["horizon_h"],
                ws,
                we,
            )
            if init is None:
                continue
            key = _cache_key(m, row.station_id, row.target_date, init)
            tasks[key] = (m, row.station_id, row.target_date, init)
            akey = (row.station_id, row.target_date, m)
            if akey not in audit_map:
                fxxs = _fxx_in_window(m, init, ws, we)
                audit_map[akey] = (
                    {
                        "station": row.station_id,
                        "target_date": row.target_date,
                        "t_scan_utc": row.scan_ts_utc.isoformat(),
                        "model": m,
                        "init_ts_utc": init.isoformat(),
                        "publish_lag_h": spec["publish_lag_h"],
                        "available_ts_utc": (init + timedelta(hours=spec["publish_lag_h"])).isoformat(),
                        "available_le_scan": (init + timedelta(hours=spec["publish_lag_h"])) <= row.scan_ts_utc,
                        "window_start_utc": ws.isoformat(),
                        "window_end_utc": we.isoformat(),
                        "fxx_range": [fxxs[0], fxxs[-1]] if fxxs else [],
                    }
                )
    audit_samples = [audit_map[k] for k in sorted(audit_map)]
    logger(f"[cache] unique (model,station,target,init) tasks = {len(tasks)}")

    cache_path = OUT_DIR / "forecast_cache.jsonl"
    cache = load_cache(cache_path)
    todo = [k for k in tasks if k not in cache]
    logger(f"[cache] loaded {len(cache)} cached; fetching {len(todo)}")

    if todo:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        done = 0
        with open(cache_path, "a", encoding="utf-8") as fh, ThreadPoolExecutor(max_workers=args.workers) as ex:
            futures = {}
            for k in todo:
                m, st, td, init = tasks[k]
                futures[ex.submit(compute_forecast_tmax, m, st, td, init)] = k
            for fut in as_completed(futures):
                k = futures[fut]
                try:
                    rec = fut.result()
                except Exception as exc:  # never crash the whole run on one bad advected task
                    m, st, td, init = tasks[k]
                    rec = {
                        "model": m,
                        "station_id": st,
                        "target_date": td,
                        "init_utc": init.isoformat(),
                        "tmax_f": None,
                        "complete": False,
                        "reason": f"FETCH_EXCEPTION:{type(exc).__name__}:{exc}",
                    }
                rec["_key"] = k
                cache[k] = rec
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                done += 1
                if done % 25 == 0 or done == len(todo):
                    logger(f"[cache] fetched {done}/{len(todo)}")

    # persist selection audit samples
    with open(OUT_DIR / "causal_audit_samples.json", "w", encoding="utf-8") as fh:
        json.dump(audit_samples, fh, ensure_ascii=False, indent=2)
    return cache


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def score_rows(rows: Sequence[QuoteRow], cache: Dict[str, Dict], args, settlements) -> List[Dict]:
    """Attach model probabilities per quote row using the causal init cache."""
    out: List[Dict] = []
    for row in rows:
        truth = settlements[(row.station_id, row.target_date)]
        win_bin = truth.get("winning_bin_id")
        settled = truth.get("settled_temp_f_exact")
        y = 1 if row.bin_id == win_bin else 0
        tz = resolve_station_timezone(row.station_id)
        td = date.fromisoformat(row.target_date)
        ws = datetime(td.year, td.month, td.day, MAX_WINDOW_LOCAL_START_H, tzinfo=tz).astimezone(timezone.utc)
        we = datetime(td.year, td.month, td.day, MAX_WINDOW_LOCAL_END_H, tzinfo=tz).astimezone(timezone.utc)
        model_tmax: Dict[str, Optional[float]] = {}
        for m in args.models:
            spec = MODEL_SPEC[m]
            init = select_causal_init(
                row.scan_ts_utc, _cycles_for(m, args), spec["publish_lag_h"], spec["horizon_h"], ws, we
            )
            if init is None:
                model_tmax[m] = None
                continue
            rec = cache.get(_cache_key(m, row.station_id, row.target_date, init))
            model_tmax[m] = rec.get("tmax_f") if rec and rec.get("complete") else None

        avail = {m: v for m, v in model_tmax.items() if v is not None}
        mu_multi = sum(avail.values()) / len(avail) if avail else None
        if len(avail) >= 2:
            mean = mu_multi
            var_models = sum((v - mean) ** 2 for v in avail.values()) / len(avail)
        else:
            var_models = 0.0

        p_by_sigma: Dict[str, Optional[float]] = {}
        if mu_multi is not None:
            for sp in SIGMA_PRIOR_GRID:
                sigma = math.sqrt(sp * sp + var_models)
                p_by_sigma[str(sp)] = bin_probability(mu_multi, sigma, row.bin_id)

        # single-model probabilities (sigma = prior only, no inter-model spread)
        p_single: Dict[str, Optional[float]] = {}
        for m in args.models:
            v = model_tmax.get(m)
            p_single[m] = (
                bin_probability(v, DEFAULT_SIGMA_PRIOR, row.bin_id) if v is not None else None
            )

        out.append(
            {
                "station_id": row.station_id,
                "target_date": row.target_date,
                "bin_id": row.bin_id,
                "hour_key": row.hour_key,
                "scan_ts_utc": row.scan_ts_utc.isoformat(),
                "tau_hours": row.tau_hours,
                "best_ask": row.best_ask,
                "p_gefs": row.p_gefs,
                "y": y,
                "settled_temp_f": float(settled) if settled not in (None, "None") else None,
                "tmax_nbm": model_tmax.get("nbm"),
                "tmax_hrrr": model_tmax.get("hrrr"),
                "tmax_ifs": model_tmax.get("ifs"),
                "mu_multi": mu_multi,
                "var_models": var_models,
                "p_multi_2.0": p_by_sigma.get("2.0"),
                "p_multi_2.5": p_by_sigma.get("2.5"),
                "p_multi_3.0": p_by_sigma.get("3.0"),
                "p_nbm": p_single.get("nbm"),
                "p_hrrr": p_single.get("hrrr"),
                "p_ifs": p_single.get("ifs"),
            }
        )
    return out


def _price_band(q: float) -> str:
    if q < 0.05:
        return "<5c"
    if q < 0.15:
        return "5-15c"
    if q < 0.40:
        return "15-40c"
    return ">=40c"


def _tau_band(tau: float) -> str:
    if tau < 6:
        return "tau<6h"
    if tau < 24:
        return "6-24h"
    return "tau>=24h"


def _metrics_block(rows: Sequence[Dict], sigma_key: str, model_key: str) -> Dict:
    """Compute Brier/LogLoss/DM on rows where the model prob is present."""
    sub = [r for r in rows if r.get(model_key) is not None]
    if not sub:
        return {"n": 0}
    pairs_multi = [(r[model_key], r["y"]) for r in sub]
    pairs_ask = [(r["best_ask"], r["y"]) for r in sub]
    pairs_gefs = [(r["p_gefs"], r["y"]) for r in sub]
    clusters = [f"{r['station_id']}|{r['target_date']}" for r in sub]
    loss_ask = [(r["best_ask"] - r["y"]) ** 2 for r in sub]
    loss_multi = [(r[model_key] - r["y"]) ** 2 for r in sub]
    dm = dm_test_cluster(loss_ask, loss_multi, clusters)
    return {
        "n": len(sub),
        "coverage": len(sub) / len(rows) if rows else float("nan"),
        "brier_multi": brier(pairs_multi),
        "brier_gefs": brier(pairs_gefs),
        "brier_ask": brier(pairs_ask),
        "logloss_multi": logloss(pairs_multi),
        "logloss_gefs": logloss(pairs_gefs),
        "logloss_ask": logloss(pairs_ask),
        "brier_ask_minus_multi": brier(pairs_ask) - brier(pairs_multi),
        "logloss_ask_minus_multi": logloss(pairs_ask) - logloss(pairs_multi),
        "dm_dbar": dm["dbar"],
        "dm_stat": dm["dm"],
        "dm_p_value": dm["p_value"],
        "n_clusters": dm["n_clusters"],
        "p_avg_multi": sum(r[model_key] for r in sub) / len(sub),
        "hit_rate": sum(r["y"] for r in sub) / len(sub),
        "ask_avg": sum(r["best_ask"] for r in sub) / len(sub),
    }


def _point_accuracy(rows: Sequence[Dict], model_col: str) -> Dict:
    sub = [r for r in rows if r.get(model_col) is not None and r.get("settled_temp_f") is not None]
    by_band: Dict[str, Dict] = {}
    for band in ("tau<6h", "6-24h", "tau>=24h"):
        vals = [r for r in sub if _tau_band(r["tau_hours"]) == band]
        if not vals:
            by_band[band] = {"n": 0}
            continue
        errs = [r[model_col] - r["settled_temp_f"] for r in vals]
        by_band[band] = {
            "n": len(vals),
            "mae": sum(abs(e) for e in errs) / len(errs),
            "rmse": math.sqrt(sum(e * e for e in errs) / len(errs)),
            "bias": sum(errs) / len(errs),
        }
    return by_band


def build_strata_tables(scored: Sequence[Dict], sigma_key: str, model_key: str) -> List[Dict]:
    rows: List[Dict] = []

    def add(dim: str, level: str, subset: Sequence[Dict]):
        m = _metrics_block(subset, sigma_key, model_key)
        if m.get("n"):
            rows.append({"dimension": dim, "level": level, **m})

    add("ALL", "ALL", scored)
    for band in ("<5c", "5-15c", "15-40c", ">=40c"):
        add("price_band", band, [r for r in scored if _price_band(r["best_ask"]) == band])
    for band in ("tau<6h", "6-24h", "tau>=24h"):
        add("tau_band", band, [r for r in scored if _tau_band(r["tau_hours"]) == band])
    for td in sorted({r["target_date"] for r in scored}):
        add("target_day", td, [r for r in scored if r["target_date"] == td])
    for st in sorted({r["station_id"] for r in scored}):
        add("station", st, [r for r in scored if r["station_id"] == st])
    return rows


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def run(args) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def logger(msg: str) -> None:
        print(msg, flush=True)

    roots = [AUDIT_LOG_ROOT]
    settlements = load_settlements(roots)
    target_days = tuple(args.target_days)
    settlements = {k: v for k, v in settlements.items() if k[1] in set(target_days) and k[0] in set(args.stations)}

    rows = load_quote_universe(roots, settlements, target_days)
    if args.limit_citydays:
        keep = set()
        for cd in sorted({(r.station_id, r.target_date) for r in rows})[: args.limit_citydays]:
            keep.add(cd)
        rows = [r for r in rows if (r.station_id, r.target_date) in keep]
    logger(f"[data] quote rows = {len(rows)} over {len({(r.station_id, r.target_date) for r in rows})} city-days")

    cache = build_forecast_cache(rows, args, settlements, logger)
    scored = score_rows(rows, cache, args, settlements)

    # structured outputs
    with open(OUT_DIR / "quotes_scored.jsonl", "w", encoding="utf-8") as fh:
        for r in scored:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    summary: Dict[str, object] = {
        "config": {
            "target_days": list(target_days),
            "stations": list(args.stations),
            "models": list(args.models),
            "nbm_cycles_utc": args.nbm_cycles,
            "hrrr_cycles_utc": args.hrrr_cycles,
            "ifs_cycles_utc": args.ifs_cycles,
            "publish_lag_h": {m: MODEL_SPEC[m]["publish_lag_h"] for m in args.models},
            "max_window_local": [MAX_WINDOW_LOCAL_START_H, MAX_WINDOW_LOCAL_END_H],
            "completeness": {
                "start_local_latest_h": COMPLETE_START_LOCAL_LATEST_H,
                "end_local_earliest_h": COMPLETE_END_LOCAL_EARLIEST_H,
                "max_gap_h": COMPLETE_MAX_GAP_H,
                "min_steps": COMPLETE_MIN_STEPS,
            },
            "sigma_prior_grid": list(SIGMA_PRIOR_GRID),
            "default_sigma_prior": DEFAULT_SIGMA_PRIOR,
        },
        "n_quotes": len(scored),
        "n_city_days": len({(r["station_id"], r["target_date"]) for r in scored}),
        "multi_coverage": sum(1 for r in scored if r["mu_multi"] is not None) / len(scored) if scored else float("nan"),
        "by_sigma": {},
        "per_model_single": {},
        "point_accuracy": {},
        "g4_baseline": compute_g4_baseline(roots, target_days),
    }

    for sp in SIGMA_PRIOR_GRID:
        key = f"p_multi_{sp}"
        summary["by_sigma"][str(sp)] = _metrics_block(scored, key, key)
    for m in args.models:
        summary["per_model_single"][m] = _metrics_block(scored, m, f"p_{m}")
        summary["point_accuracy"][m] = _point_accuracy(scored, f"tmax_{m}")

    with open(OUT_DIR / "metrics_summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)

    # strata tables for the default sigma
    main_key = f"p_multi_{DEFAULT_SIGMA_PRIOR}"
    strata = build_strata_tables(scored, "p_multi", main_key)
    with open(OUT_DIR / "metrics_by_strata.json", "w", encoding="utf-8") as fh:
        json.dump(strata, fh, ensure_ascii=False, indent=2)

    # forecast records (flatten cache) for audit
    with open(OUT_DIR / "model_forecasts.json", "w", encoding="utf-8") as fh:
        json.dump(list(cache.values()), fh, ensure_ascii=False, indent=2)

    logger("[write] outputs under data/eval/exp1_multisource/")
    logger(json.dumps({k: summary[k] for k in ("n_quotes", "n_city_days", "multi_coverage")}, ensure_ascii=False))
    logger(json.dumps(summary["by_sigma"][str(DEFAULT_SIGMA_PRIOR)], ensure_ascii=False))


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="EXP1 multi-source NWP skill vs Polymarket (read-only)")
    p.add_argument("--target-days", nargs="+", default=list(DEFAULT_TARGET_DAYS))
    p.add_argument("--stations", nargs="+", default=list(STATIONS))
    p.add_argument("--models", nargs="+", default=["nbm", "hrrr", "ifs"])
    p.add_argument("--nbm-cycles", nargs="+", type=int, default=[12])
    p.add_argument("--hrrr-cycles", nargs="+", type=int, default=[0, 6, 12, 18])
    p.add_argument("--ifs-cycles", nargs="+", type=int, default=[0, 12])
    p.add_argument("--workers", type=int, default=12)
    p.add_argument("--limit-citydays", type=int, default=0)
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
