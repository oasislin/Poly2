#!/usr/bin/env python3
"""EXP2 - Intraday METAR pulse vs Polymarket book latency / deterministic arbitrage (read-only).

Work order: ``docs/audit/P8-WO-20261202-EXP2-METAR-LATENCY.md``.

Anti-cheat contract (WO §3.2):
- The master time anchor ``T0`` is ALWAYS ``dispatch_ts_utc`` (= AWC ``receiptTime``);
  ``obsTime`` is NEVER used as the public-availability instant.
- Any report whose ``receiptTime`` is missing is EXCLUDED from the second-level latency
  denominator (only counted / disclosed).
- ``T0`` is the earliest instant a legitimate public participant could see the bulletin.

Method (WO §3.3):
- Routine ``METAR`` only (``SPECI`` strictly separated; ADR-0009 §4 / ADR-0012 §5).
- ``floor(x + 0.5)`` settlement rounding via ``settle_round_pos_inf``.
- A boundary-crossing pulse occurs when the running intraday max integer deg F strictly
  rises and kills previously-live 2 deg F bins (``upper_int_f < M_now_int`` -> ``p_true == 0``).
- Deterministic arbitrage at ``T0 + {5s, 10s}`` on the dead bins' ``NO`` ask, charging the
  frame ``fee_rate`` and enforcing ``min_order_size_shares`` + ``min_notional_usd``.

Read-only guarantees: never writes outside ``data/eval/exp2_metar_latency/`` and never
mutates ``src/``, ``configs/``, ``evidence/``, ``data/audit_logs/`` or
``data/market_recordings/``.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import warnings
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

warnings.filterwarnings("ignore")

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.audit.p13_reader import load_p13_session_readonly  # noqa: E402
from src.data_acquisition.passive_book_recorder import MarketBookRecordEnvelope  # noqa: E402
from src.data_acquisition.settlement_metar_stream import (  # noqa: E402
    LiveAwcMetarAdapter,
    RawMetarReport,
    SettlementIsomorphicParser,
    compute_local_day_window_utc,
    resolve_station_timezone,
    settle_round_pos_inf,
)
from src.execution.orderbook_views import (  # noqa: E402
    DualSideBookPair,
    pair_dual_side_books,
    parse_p4_snapshot_from_p13_dict,
)
from src.prediction.live_p5_producer import IntegerBinSpec, parse_polymarket_bin_label  # noqa: E402
from src.utils.causal_utils import parse_utc_timestamp  # noqa: E402

# ---------------------------------------------------------------------------
# Pre-registered constants (not fit on data)
# ---------------------------------------------------------------------------

DEFAULT_STATIONS: Tuple[str, ...] = ("KORD", "KMIA", "KLGA", "KATL", "KDAL", "KSEA")
DELTAS_SEC: Tuple[int, ...] = (-30, 0, 5, 10, 15, 30, 60, 120, 180, 300)
EXEC_DELTAS_SEC: Tuple[int, ...] = (5, 10)
# A frame whose recv_ts is older than this relative to the eval instant is flagged STALE
# (P13 cannot guarantee a fresh sample at 5s/10s; this is disclosed, never hidden).
DEFAULT_SAMPLE_TOLERANCE_SEC = 60.0
# Latest causal frame is accepted if within this staleness window of the query instant.
DEFAULT_MAX_STALENESS_SEC = 300.0
DEFAULT_PAIR_MAX_SKEW_SEC = 30.0
OUT_DIR = REPO_ROOT / "data" / "eval" / "exp2_metar_latency"
RECORDINGS_ROOT = REPO_ROOT / "data" / "market_recordings"

PASS = "PASS"
FAIL = "FAIL"


# ---------------------------------------------------------------------------
# Pure data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RoutineObs:
    """One parsed METAR/SPECI observation with exact rounded integer deg F."""

    obs_ts: datetime
    dispatch_ts: Optional[datetime]
    temp_f: Optional[float]
    temp_f_int: Optional[int]
    report_type: str
    raw_text: str
    is_cor: bool
    source_channel: str = "AWC_LIVE"
    sequence_hint: int = 0


@dataclass(frozen=True)
class Ladder:
    """Parsed Polymarket integer ladder for one ``(station, target_date)``."""

    station_id: str
    target_date: str
    labels: Tuple[str, ...]
    specs: Tuple[IntegerBinSpec, ...]

    def label_of(self, bin_id: str) -> Optional[str]:
        for label in self.labels:
            if parse_polymarket_bin_label(label).bin_id == bin_id:
                return label
        return None


@dataclass(frozen=True)
class PulseEvent:
    """One boundary-crossing intraday max pulse (or the day's initial reading)."""

    station_id: str
    target_date: str
    t0_utc: datetime
    obs_ts_utc: datetime
    raw_text: str
    prev_max_int: Optional[int]
    new_max_int: int
    new_temp_f: Optional[float]
    newly_dead_bin_ids: Tuple[str, ...]
    reached_bin_id: Optional[str]
    is_initial: bool
    report_type: str

    @property
    def receipt_minus_obs_sec(self) -> float:
        return (self.t0_utc - self.obs_ts_utc).total_seconds()


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested)
# ---------------------------------------------------------------------------


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """Nearest-rank percentile on a pre-sorted list (``q`` in [0,1])."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return float(ordered[idx])


def build_observations(reports: Sequence[RawMetarReport]) -> List[RoutineObs]:
    """Parse raw reports into ``RoutineObs`` using the settlement-isomorphic parser."""
    out: List[RoutineObs] = []
    for rep in reports:
        parsed = SettlementIsomorphicParser.parse_report(rep)
        out.append(
            RoutineObs(
                obs_ts=rep.obs_ts_utc,
                dispatch_ts=rep.dispatch_ts_utc,
                temp_f=float(parsed.temp_f_dec) if parsed.temp_f_dec is not None else None,
                temp_f_int=parsed.temp_f_int,
                report_type=rep.report_type,
                raw_text=rep.raw_text,
                is_cor=rep.is_cor,
                source_channel=rep.source_channel,
                sequence_hint=rep.sequence_hint,
            )
        )
    return out


def dedup_routine(observations: Sequence[RoutineObs]) -> List[RoutineObs]:
    """Keep one routine METAR per ``obs_ts`` (COR later wins), sorted by receipt then obs.

    Strictly excludes ``SPECI`` and any report missing ``dispatch_ts`` (receiptTime) or a
    parseable temperature, so no 0s-lag record can leak into the pulse denominator.
    """
    by_obs: Dict[datetime, RoutineObs] = {}
    for o in observations:
        if o.report_type != "METAR" or o.dispatch_ts is None or o.temp_f_int is None:
            continue
        prev = by_obs.get(o.obs_ts)
        if prev is None:
            by_obs[o.obs_ts] = o
            continue
        cur_key = (1 if o.is_cor else 0, o.dispatch_ts, o.sequence_hint)
        prev_key = (1 if prev.is_cor else 0, prev.dispatch_ts or prev.obs_ts, prev.sequence_hint)
        if cur_key > prev_key:
            by_obs[o.obs_ts] = o
    return sorted(by_obs.values(), key=lambda o: (o.dispatch_ts or o.obs_ts, o.obs_ts))


def _bin_bounds(spec: IntegerBinSpec) -> Tuple[float, float]:
    lo = -math.inf if spec.lower_int_f is None else float(spec.lower_int_f)
    hi = math.inf if spec.upper_int_f is None else float(spec.upper_int_f)
    return lo, hi


def find_bin_for_value(specs: Sequence[IntegerBinSpec], value: int) -> Optional[IntegerBinSpec]:
    """Return the integer bin whose ``[lower_int_f, upper_int_f]`` contains ``value``."""
    for spec in specs:
        lo, hi = _bin_bounds(spec)
        if lo <= value <= hi:
            return spec
    return None


def dead_bins_at(specs: Sequence[IntegerBinSpec], m_now_int: int) -> List[IntegerBinSpec]:
    """Bins whose physical win probability is exactly 0 once max int reaches ``m_now_int``.

    A 2 deg F bin ``[L, U]`` is dead iff ``U < m_now_int`` (the running max already exceeds
    the bin's upper integer, so the bin cannot contain the settled max).
    """
    out: List[IntegerBinSpec] = []
    for spec in specs:
        if spec.upper_int_f is not None and spec.upper_int_f < m_now_int:
            out.append(spec)
    return out


def detect_boundary_pulses(
    routine_sorted: Sequence[RoutineObs],
    specs: Sequence[IntegerBinSpec],
) -> List[PulseEvent]:
    """Detect boundary-crossing pulses from a receipt-time-ordered routine stream.

    ``routine_sorted`` must be the output of :func:`dedup_routine` (METAR-only, dispatch
    present, temperature parseable, sorted by receiptTime).  The running max only moves on
    strict integer rises; a pulse is emitted only when at least one previously-live bin dies.
    """
    events: List[PulseEvent] = []
    prev_max: Optional[int] = None
    for o in routine_sorted:
        assert o.temp_f_int is not None and o.dispatch_ts is not None
        ni = o.temp_f_int
        if prev_max is None:
            newly = dead_bins_at(specs, ni)
            if newly:
                reached = find_bin_for_value(specs, ni)
                events.append(
                    PulseEvent(
                        station_id="",
                        target_date="",
                        t0_utc=o.dispatch_ts,
                        obs_ts_utc=o.obs_ts,
                        raw_text=o.raw_text,
                        prev_max_int=None,
                        new_max_int=ni,
                        new_temp_f=o.temp_f,
                        newly_dead_bin_ids=tuple(b.bin_id for b in newly),
                        reached_bin_id=reached.bin_id if reached is not None else None,
                        is_initial=True,
                        report_type="METAR",
                    )
                )
            prev_max = ni
            continue
        if ni > prev_max:
            newly = [
                b
                for b in specs
                if b.upper_int_f is not None and prev_max <= b.upper_int_f < ni
            ]
            if newly:
                reached = find_bin_for_value(specs, ni)
                events.append(
                    PulseEvent(
                        station_id="",
                        target_date="",
                        t0_utc=o.dispatch_ts,
                        obs_ts_utc=o.obs_ts,
                        raw_text=o.raw_text,
                        prev_max_int=prev_max,
                        new_max_int=ni,
                        new_temp_f=o.temp_f,
                        newly_dead_bin_ids=tuple(b.bin_id for b in newly),
                        reached_bin_id=reached.bin_id if reached is not None else None,
                        is_initial=False,
                        report_type="METAR",
                    )
                )
            prev_max = ni
    return events


def detect_speci_new_highs(
    observations: Sequence[RoutineObs],
    specs: Sequence[IntegerBinSpec],
) -> List[Dict[str, object]]:
    """Separate table: SPECI bulletins that set a physical high above the prior routine max.

    SPECI never enters settlement (ADR-0009 §4) but may move sentiment; ``T0 = receiptTime``.
    """
    routine = [o for o in observations if o.report_type == "METAR" and o.temp_f_int is not None]
    speci = [o for o in observations if o.report_type == "SPECI" and o.dispatch_ts is not None]
    if not speci:
        return []
    out: List[Dict[str, object]] = []
    for s in sorted(speci, key=lambda o: o.dispatch_ts or o.obs_ts):
        if s.temp_f_int is None:
            continue
        prior_routine = [
            r.temp_f_int
            for r in routine
            if (r.dispatch_ts or r.obs_ts) <= (s.dispatch_ts or s.obs_ts) and r.temp_f_int is not None
        ]
        prior_max = max(prior_routine) if prior_routine else None
        is_new_high = prior_max is None or s.temp_f_int > prior_max
        if not is_new_high:
            continue
        killed = [b.bin_id for b in dead_bins_at(specs, s.temp_f_int)]
        out.append(
            {
                "station_id": "",
                "t0_utc": (s.dispatch_ts or s.obs_ts).isoformat(),
                "obs_ts_utc": s.obs_ts.isoformat(),
                "receipt_minus_obs_sec": ((s.dispatch_ts or s.obs_ts) - s.obs_ts).total_seconds(),
                "temp_f_int": s.temp_f_int,
                "prior_routine_max_int": prior_max,
                "would_kill_bin_ids": killed,
                "raw_text": s.raw_text,
            }
        )
    return out


def summarize_receipt_obs_latency(observations: Sequence[RoutineObs]) -> Dict[str, object]:
    """Distribution of ``dispatch_ts_utc - obs_ts_utc`` plus the missing-receiptTime count."""
    with_receipt = [o for o in observations if o.dispatch_ts is not None]
    without_receipt = [o for o in observations if o.dispatch_ts is None]
    deltas = [(o.dispatch_ts - o.obs_ts).total_seconds() for o in with_receipt]  # type: ignore[operator]
    ordered = sorted(deltas)
    return {
        "n_total": len(observations),
        "n_with_receipt": len(with_receipt),
        "n_missing_receipt_excluded": len(without_receipt),
        "min_sec": percentile(ordered, 0.0) if ordered else None,
        "p25_sec": percentile(ordered, 0.25) if ordered else None,
        "p50_sec": percentile(ordered, 0.50) if ordered else None,
        "p90_sec": percentile(ordered, 0.90) if ordered else None,
        "max_sec": percentile(ordered, 1.0) if ordered else None,
        "mean_sec": (sum(deltas) / len(deltas)) if deltas else None,
        "n_negative_lag": sum(1 for d in deltas if d < 0),
    }


def no_side_arbitrage(
    ask_levels: Sequence[Tuple[float, float]],
    *,
    fee_rate: float,
    min_shares: float,
    min_notional_usd: float,
) -> Dict[str, object]:
    """Deterministic ``buy NO`` economics on a dead bin.

    ``q_eff = p * (1 + fee * (1 - p))`` (WO §3.3); payout is 1.0 per share because the bin
    is physically dead.  Enforces ``shares >= min_shares`` and ``notional >= min_notional``;
    the best-level result is the conservative primary, full-depth is secondary.
    """
    out: Dict[str, object] = {
        "has_no_ask": False,
        "best_ask": None,
        "q_eff": None,
        "shares_req": None,
        "best_level_size": None,
        "notional": None,
        "depth_ok": False,
        "min_ok": False,
        "executable": False,
        "profit_best": 0.0,
        "cost_eff": 0.0,
        "full_depth_shares": 0.0,
        "full_depth_profit": 0.0,
        "full_depth_cost_eff": 0.0,
        "full_depth_executable": False,
    }
    if not ask_levels:
        return out
    try:
        p, size = float(ask_levels[0][0]), float(ask_levels[0][1])
    except (TypeError, ValueError, IndexError):
        return out
    if not (0.0 < p < 1.0) or size <= 0.0:
        return out
    q = p * (1.0 + fee_rate * (1.0 - p))
    n_req = max(float(min_shares), float(math.ceil((min_notional_usd / p) - 1e-9)))
    notional = p * n_req
    depth_ok = size + 1e-9 >= n_req
    min_ok = (n_req + 1e-9 >= min_shares) and (notional + 1e-9 >= min_notional_usd)
    profit_best = n_req * (1.0 - q)
    executable = bool(depth_ok and min_ok and q < 1.0 and profit_best > 0.0)

    fd_shares = 0.0
    fd_profit = 0.0
    fd_cost = 0.0
    fd_notional = 0.0
    for lp, ls in ask_levels:
        lp, ls = float(lp), float(ls)
        if not (0.0 < lp < 1.0) or ls <= 0.0:
            continue
        lq = lp * (1.0 + fee_rate * (1.0 - lp))
        if lq >= 1.0:
            break
        fd_shares += ls
        fd_profit += ls * (1.0 - lq)
        fd_cost += lq * ls
        fd_notional += lp * ls
    fd_exec = (
        fd_shares + 1e-9 >= min_shares
        and fd_notional + 1e-9 >= min_notional_usd
        and fd_profit > 0.0
    )

    out.update(
        has_no_ask=True,
        best_ask=p,
        q_eff=q,
        shares_req=n_req,
        best_level_size=size,
        notional=notional,
        depth_ok=depth_ok,
        min_ok=min_ok,
        executable=executable,
        profit_best=profit_best,
        cost_eff=q * n_req,
        full_depth_shares=fd_shares,
        full_depth_profit=fd_profit,
        full_depth_cost_eff=fd_cost,
        full_depth_executable=fd_exec,
    )
    return out


# ---------------------------------------------------------------------------
# P13 IO (read-only) - inventory + event-window frame loading
# ---------------------------------------------------------------------------


def iter_session_dirs(recordings_root: Path) -> List[Path]:
    base = Path(recordings_root) / "PASSIVE_RECORD"
    if not base.exists():
        return []
    out: List[Path] = []
    for day in sorted(base.glob("*")):
        if not day.is_dir():
            continue
        for sess in sorted(day.glob("*")):
            if sess.is_dir() and list(sess.glob("p13_book_stream_*.jsonl")):
                out.append(sess)
    return out


def scan_p13_inventory(recordings_root: Path) -> Dict[Tuple[str, str], Dict[str, object]]:
    """First pass: per ``(station, target_date)`` collect bins, files, recv range, frame count."""
    inventory: Dict[Tuple[str, str], Dict[str, object]] = {}
    for sess in iter_session_dirs(recordings_root):
        for fp in sorted(sess.glob("p13_book_stream_*.jsonl")):
            station_from_file = fp.name.replace("p13_book_stream_", "").replace(".jsonl", "")
            with fp.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    st = rec.get("station_id")
                    td = rec.get("target_date")
                    if not st or not td:
                        continue
                    key = (st, td)
                    entry = inventory.get(key)
                    if entry is None:
                        entry = {
                            "station_id": st,
                            "target_date": td,
                            "bins": set(),
                            "files": set(),
                            "min_recv": None,
                            "max_recv": None,
                            "n_frames": 0,
                        }
                        inventory[key] = entry
                    lbl = rec.get("bin_label")
                    if lbl:
                        entry["bins"].add(lbl)  # type: ignore[union-attr]
                    entry["files"].add(str(fp))  # type: ignore[union-attr]
                    entry["n_frames"] = int(entry["n_frames"]) + 1  # type: ignore[call-overload]
                    try:
                        rts = parse_utc_timestamp(rec["recorded_ts_utc"], field_name="recorded_ts_utc")
                    except Exception:
                        continue
                    if entry["min_recv"] is None or rts < entry["min_recv"]:  # type: ignore[operator]
                        entry["min_recv"] = rts
                    if entry["max_recv"] is None or rts > entry["max_recv"]:  # type: ignore[operator]
                        entry["max_recv"] = rts
    return inventory


def build_ladder(station_id: str, target_date: str, labels: Sequence[str]) -> Optional[Ladder]:
    specs: List[IntegerBinSpec] = []
    clean_labels: List[str] = []
    for lbl in sorted(set(labels)):
        try:
            spec = parse_polymarket_bin_label(lbl)
        except ValueError:
            continue
        specs.append(spec)
        clean_labels.append(lbl)
    if not specs:
        return None
    specs_sorted = tuple(
        sorted(
            specs,
            key=lambda b: (
                (0, b.upper_int_f or 0)
                if b.lower_int_f is None
                else ((2, b.lower_int_f) if b.upper_int_f is None else (1, b.lower_int_f))
            ),
        )
    )
    return Ladder(station_id=station_id, target_date=target_date, labels=tuple(clean_labels), specs=specs_sorted)


def load_event_window_frames(
    recordings_root: Path,
    keep_windows: Dict[Tuple[str, str], List[Tuple[datetime, datetime]]],
) -> Dict[Tuple[str, str], List[MarketBookRecordEnvelope]]:
    """Second pass: keep only envelopes inside event windows for groups we care about."""
    needed_stations = {k[0] for k in keep_windows}
    grouped: Dict[Tuple[str, str], List[MarketBookRecordEnvelope]] = defaultdict(list)
    for sess in iter_session_dirs(recordings_root):
        for fp in sorted(sess.glob("p13_book_stream_*.jsonl")):
            station_from_file = fp.name.replace("p13_book_stream_", "").replace(".jsonl", "")
            if station_from_file not in needed_stations:
                continue
            with fp.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    st = rec.get("station_id")
                    td = rec.get("target_date")
                    key = (st, td)
                    windows = keep_windows.get(key)
                    if not windows:
                        continue
                    try:
                        rts = parse_utc_timestamp(rec["recorded_ts_utc"], field_name="recorded_ts_utc")
                    except Exception:
                        continue
                    if not any(start <= rts <= end for start, end in windows):
                        continue
                    try:
                        grouped[key].append(parse_p4_snapshot_from_p13_dict(rec))
                    except Exception:
                        continue
    for key in grouped:
        grouped[key].sort(key=lambda e: (e.payload.recv_ts_utc, e.seq_id))
    return grouped


# ---------------------------------------------------------------------------
# Book-state queries (reuse pair_dual_side_books)
# ---------------------------------------------------------------------------


def book_pairs_at(
    envelopes: Sequence[MarketBookRecordEnvelope],
    *,
    as_of: datetime,
    max_staleness_sec: float,
    pair_max_skew_sec: float,
    allow_gap_frames: bool = True,
) -> Dict[Tuple[str, str, str, str], DualSideBookPair]:
    """Causal dual-side pairs at ``as_of`` using only frames within the staleness window.

    ``allow_gap_frames=True`` keeps snapshots flagged ``gap_detected`` (a gap flag marks a
    transport interruption *before* the frame; the snapshot itself is still the latest known
    full book).  Gap prevalence is separately quantified and disclosed per event, so results
    are never silently contaminated.
    """
    lo = as_of - timedelta(seconds=max_staleness_sec)
    window = [e for e in envelopes if lo <= e.payload.recv_ts_utc <= as_of]
    if not window:
        return {}
    return pair_dual_side_books(
        window,
        as_of_ts_utc=as_of,
        max_book_staleness_sec=max_staleness_sec,
        pair_max_skew_sec=pair_max_skew_sec,
        allow_gap_frames=allow_gap_frames,
    )


def _pair_for_bin(
    pairs: Dict[Tuple[str, str, str, str], DualSideBookPair],
    station_id: str,
    target_date: str,
    bin_label: str,
) -> Optional[DualSideBookPair]:
    best: Optional[DualSideBookPair] = None
    for (st, td, lbl, _mid), pair in pairs.items():
        if st == station_id and td == target_date and lbl == bin_label:
            # A market id should be unique per bin; pick the one with a live frame.
            if pair.yes_frame is not None or pair.no_frame is not None:
                if best is None:
                    best = pair
    return best


def _frame_age_sec(pair: Optional[DualSideBookPair], outcome: str, as_of: datetime) -> Optional[float]:
    if pair is None:
        return None
    frame = pair.no_frame if outcome == "NO" else pair.yes_frame
    if frame is None:
        return None
    return (as_of - frame.recv_ts_utc).total_seconds()


def _no_ask_levels(pair: Optional[DualSideBookPair]) -> Tuple[Tuple[float, float], ...]:
    if pair is None or pair.no_frame is None or pair.no_frame.ask_book is None:
        return ()
    return tuple((float(p), float(s)) for p, s in pair.no_frame.ask_book.levels)


def _yes_best(pair: Optional[DualSideBookPair]) -> Tuple[Optional[float], Optional[float]]:
    if pair is None or pair.yes_frame is None:
        return None, None
    f = pair.yes_frame
    ask = float(f.ask_book.levels[0][0]) if (f.ask_book is not None and f.ask_book.levels) else None
    bid = float(f.best_bid) if f.best_bid is not None else None
    return bid, ask


def _yes_bid_size(pair: Optional[DualSideBookPair]) -> Optional[float]:
    """Depth (shares) available at the best YES bid, if a bid book is present."""
    if pair is None or pair.yes_frame is None or pair.yes_frame.bid_book is None:
        return None
    levels = pair.yes_frame.bid_book.levels
    return float(levels[0][1]) if levels else None


def _mid(bid: Optional[float], ask: Optional[float]) -> Optional[float]:
    if bid is not None and ask is not None:
        return (bid + ask) / 2.0
    return None


def _first_repaired_after(
    envelopes: Sequence[MarketBookRecordEnvelope],
    *,
    station_id: str,
    target_date: str,
    bin_label: str,
    t0: datetime,
    cap_ts: datetime,
) -> Optional[datetime]:
    """Earliest recorded NO-frame after ``t0`` whose best NO ask is >= 1.0 (or no ask book).

    Returns the repair instant (lower bound of mispricing disappearance), or ``None`` if no
    repair frame was observed within ``cap_ts`` (censored).
    """
    candidates = [
        e
        for e in envelopes
        if e.station_id == station_id
        and e.target_date == target_date
        and e.bin_label == bin_label
        and e.payload.outcome == "NO"
        and t0 < e.payload.recv_ts_utc <= cap_ts
    ]
    candidates.sort(key=lambda e: (e.payload.recv_ts_utc, e.seq_id))
    for e in candidates:
        ab = e.payload.ask_book
        if ab is None or not ab.levels:
            return e.payload.recv_ts_utc
        if float(ab.levels[0][0]) >= 1.0 - 1e-12:
            return e.payload.recv_ts_utc
    return None


# ---------------------------------------------------------------------------
# METAR fetch (network) with JSONL cache
# ---------------------------------------------------------------------------


def _load_metar_cache(path: Path) -> Dict[str, Dict[str, object]]:
    cache: Dict[str, Dict[str, object]] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                key = rec.get("_key")
                if key:
                    cache[key] = rec
    return cache


def _report_to_dict(rep: RawMetarReport) -> Dict[str, object]:
    return {
        "station_id": rep.station_id,
        "obs_ts_utc": rep.obs_ts_utc.isoformat(),
        "dispatch_ts_utc": rep.dispatch_ts_utc.isoformat() if rep.dispatch_ts_utc is not None else None,
        "report_type": rep.report_type,
        "is_cor": rep.is_cor,
        "raw_text": rep.raw_text,
        "source_channel": rep.source_channel,
        "sequence_hint": rep.sequence_hint,
    }


def _dict_to_report(d: Dict[str, object]) -> RawMetarReport:
    dispatch = d.get("dispatch_ts_utc")
    return RawMetarReport(
        station_id=str(d["station_id"]),
        obs_ts_utc=parse_utc_timestamp(d["obs_ts_utc"], field_name="obs_ts_utc"),
        dispatch_ts_utc=(
            parse_utc_timestamp(dispatch, field_name="dispatch_ts_utc") if dispatch else None
        ),
        report_type=str(d.get("report_type", "METAR")),  # type: ignore[arg-type]
        is_cor=bool(d.get("is_cor", False)),
        raw_text=str(d["raw_text"]),
        source_channel=str(d.get("source_channel", "AWC_LIVE")),
        sequence_hint=int(d.get("sequence_hint", 0)),
    )


def fetch_group_reports(
    adapter: LiveAwcMetarAdapter,
    *,
    station_id: str,
    target_date: str,
    start_utc: datetime,
    end_utc: datetime,
    cache: Dict[str, Dict[str, object]],
    cache_fh,
    allow_network: bool,
    logger,
) -> Tuple[RawMetarReport, ...]:
    key = f"{station_id}|{target_date}|{start_utc.isoformat()}|{end_utc.isoformat()}"
    if key in cache:
        return tuple(_dict_to_report(d) for d in cache[key]["reports"])  # type: ignore[index]
    if not allow_network:
        return ()
    try:
        reports = adapter.fetch_window(station_id, start_utc, end_utc)
    except Exception as exc:
        logger(f"[metar] fetch failed {station_id} {target_date}: {type(exc).__name__}: {exc}")
        reports = ()
    rec = {"_key": key, "reports": [_report_to_dict(r) for r in reports]}
    cache[key] = rec
    if cache_fh is not None:
        cache_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        cache_fh.flush()
    return tuple(reports)


# ---------------------------------------------------------------------------
# Experiment orchestration
# ---------------------------------------------------------------------------


def _dedup_events_key(ev: PulseEvent) -> Tuple[str, str, datetime]:
    return (ev.station_id, ev.target_date, ev.t0_utc)


def analyze_event_books(
    event: PulseEvent,
    ladder: Ladder,
    envelopes: Sequence[MarketBookRecordEnvelope],
    *,
    max_staleness_sec: float,
    pair_max_skew_sec: float,
    sample_tolerance_sec: float,
) -> Dict[str, object]:
    """Compute the two mandated book-reaction dimensions for one pulse event."""
    t0 = event.t0_utc
    pair_cache: Dict[int, Dict[Tuple[str, str, str, str], DualSideBookPair]] = {}

    # Disclose P13 transport-gap prevalence inside the event window [T0-60s, T0+360s].
    win_lo = t0 - timedelta(seconds=60)
    win_hi = t0 + timedelta(seconds=360)
    win_frames = [e for e in envelopes if win_lo <= e.payload.recv_ts_utc <= win_hi]
    gap_prevalence = (
        sum(1 for e in win_frames if e.gap_detected) / len(win_frames) if win_frames else None
    )

    def pairs_at(delta: int):
        nonlocal pair_cache
        if delta not in pair_cache:
            pair_cache[delta] = book_pairs_at(
                envelopes,
                as_of=t0 + timedelta(seconds=delta),
                max_staleness_sec=max_staleness_sec,
                pair_max_skew_sec=pair_max_skew_sec,
            )
        return pair_cache[delta]

    # --- Dimension 1: deterministic arbitrage on newly-dead bins ---
    dead_bins_report: List[Dict[str, object]] = []
    for bin_id in event.newly_dead_bin_ids:
        label = ladder.label_of(bin_id)
        if label is None:
            continue
        pre_pair = _pair_for_bin(pairs_at(0), event.station_id, event.target_date, label)
        pre_bid, pre_ask = _yes_best(pre_pair)
        pre_age = _frame_age_sec(pre_pair, "NO", t0)
        per_delta: Dict[str, Dict[str, object]] = {}
        for delta in DELTAS_SEC:
            pair = _pair_for_bin(pairs_at(delta), event.station_id, event.target_date, label)
            no_levels = _no_ask_levels(pair)
            fee_rate = float(pair.no_frame.fee_rate) if (pair and pair.no_frame) else 0.01
            min_shares = float(pair.no_frame.min_order_size_shares) if (pair and pair.no_frame) else 5.0
            min_notional = (
                float(pair.no_frame.min_notional_usd)
                if (pair and pair.no_frame and pair.no_frame.min_notional_usd is not None)
                else 1.0
            )
            arb = no_side_arbitrage(
                no_levels,
                fee_rate=fee_rate,
                min_shares=min_shares,
                min_notional_usd=min_notional,
            )
            age = _frame_age_sec(pair, "NO", t0 + timedelta(seconds=delta))
            yes_bid, yes_ask = _yes_best(pair)
            yes_bid_size = _yes_bid_size(pair)
            per_delta[str(delta)] = {
                "no_best_ask": arb["best_ask"],
                "no_q_eff": arb["q_eff"],
                "no_ask_available": bool(arb["has_no_ask"]),
                "frame_age_sec": age,
                "sampled": (age is not None and age <= sample_tolerance_sec),
                "no_arb_executable": arb["executable"],
                "no_arb_profit_best": arb["profit_best"],
                "no_arb_cost_eff": arb["cost_eff"],
                "no_arb_shares_req": arb["shares_req"],
                "no_arb_depth_ok": arb["depth_ok"],
                "no_arb_full_depth_shares": arb["full_depth_shares"],
                "no_arb_full_depth_profit": arb["full_depth_profit"],
                "yes_best_bid": yes_bid,
                "yes_best_ask": yes_ask,
                "yes_bid_size": yes_bid_size,
                # Merge/split path (WO §3.3 1-②): mint YES+NO for $1, sell YES at bid -> cash b.
                # GROSS residual only, reported separately and NEVER mixed into the NO total.
                "merge_arb_gross_per_share": yes_bid,
            }
        repair_ts = _first_repaired_after(
            envelopes,
            station_id=event.station_id,
            target_date=event.target_date,
            bin_label=label,
            t0=t0,
            cap_ts=t0 + timedelta(seconds=max(300, max_staleness_sec)),
        )
        dead_bins_report.append(
            {
                "bin_id": bin_id,
                "bin_label": label,
                "pre_event_yes_bid": pre_bid,
                "pre_event_yes_ask": pre_ask,
                "pre_event_no_frame_age_sec": pre_age,
                "deltas": per_delta,
                "first_repaired_after_t0_sec": (
                    (repair_ts - t0).total_seconds() if repair_ts is not None else None
                ),
                "repair_censored": repair_ts is None,
            }
        )

    # --- Dimension 2: price discovery on the reached bin ---
    discovery_series: List[Dict[str, object]] = []
    if event.reached_bin_id is not None:
        label = ladder.label_of(event.reached_bin_id)
        if label is not None:
            for delta in DELTAS_SEC:
                pair = _pair_for_bin(pairs_at(delta), event.station_id, event.target_date, label)
                bid, ask = _yes_best(pair)
                age_b = _frame_age_sec(pair, "YES", t0 + timedelta(seconds=delta))
                discovery_series.append(
                    {
                        "delta_sec": delta,
                        "yes_best_bid": bid,
                        "yes_best_ask": ask,
                        "yes_mid": _mid(bid, ask),
                        "frame_age_sec": age_b,
                        "sampled": (age_b is not None and age_b <= sample_tolerance_sec),
                    }
                )

    return {
        "event": {
            "station_id": event.station_id,
            "target_date": event.target_date,
            "t0_utc": t0.isoformat(),
            "obs_ts_utc": event.obs_ts_utc.isoformat(),
            "receipt_minus_obs_sec": event.receipt_minus_obs_sec,
            "prev_max_int": event.prev_max_int,
            "new_max_int": event.new_max_int,
            "new_temp_f": event.new_temp_f,
            "is_initial": event.is_initial,
            "raw_text": event.raw_text,
            "newly_dead_bin_ids": list(event.newly_dead_bin_ids),
            "reached_bin_id": event.reached_bin_id,
            "gap_prevalence_in_window": gap_prevalence,
            "n_frames_in_window": len(win_frames),
        },
        "dead_bins": dead_bins_report,
        "discovery_series": discovery_series,
    }


def _classify_discovery(series: Sequence[Dict[str, object]]) -> Dict[str, object]:
    """Classify when the reached bin's 50% `YES` move happened relative to ``T0``.

    Prefers the two-sided ``mid`` when available; otherwise falls back to the (usually
    present) ``yes_best_ask`` so one-sided books do not all collapse to INSUFFICIENT_DATA.
    """
    basis = None
    pts: List[Tuple[int, float]] = []
    for key in ("yes_mid", "yes_best_ask"):
        cand = [(int(p["delta_sec"]), p[key]) for p in series if p.get(key) is not None]
        if len(cand) >= 2:
            basis = key
            pts = cand
            break
    if basis is None or len(pts) < 2:
        return {"class": "INSUFFICIENT_DATA", "n_points": len(pts), "price_basis": basis}
    base = next((m for d, m in pts if d <= -30), pts[0][1])
    end = next((m for d, m in reversed(pts) if d >= 300), pts[-1][1])
    total = float(end) - float(base)
    if abs(total) < 1e-9:
        return {"class": "NO_MOVE", "n_points": len(pts), "price_basis": basis, "base_mid": base, "end_mid": end}
    target_level = float(base) + 0.5 * total
    sign = 1.0 if total > 0 else -1.0
    cross_delta: Optional[int] = None
    for d, m in pts:
        if sign * (float(m) - target_level) >= 0:
            cross_delta = d
            break
    if cross_delta is None:
        cls = "NO_50PCT_CROSS"
    elif cross_delta <= 0:
        cls = "BEFORE_T0"
    elif cross_delta <= 10:
        cls = "AFTER_T0_0_10S"
    elif cross_delta <= 30:
        cls = "AFTER_T0_10_30S"
    else:
        cls = "AFTER_T0_30_300S"
    return {
        "class": cls,
        "n_points": len(pts),
        "price_basis": basis,
        "base_mid": base,
        "end_mid": end,
        "total_move": total,
        "cross_delta_sec": cross_delta,
    }


def run(args) -> Dict[str, object]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_dir = Path(args.out_dir) if args.out_dir else OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    def logger(msg: str) -> None:
        print(msg, flush=True)

    recordings_root = Path(args.recordings_root)
    logger(f"[phase0] inventory scanning {recordings_root} ...")
    inventory = scan_p13_inventory(recordings_root)
    logger(f"[phase0] groups found = {len(inventory)}")

    # --- select groups ---
    stations = set(args.stations) if args.stations else None
    target_dates = set(args.target_dates) if args.target_dates else None
    selected: List[Tuple[str, str]] = []
    for (st, td) in sorted(inventory.keys()):
        if stations is not None and st not in stations:
            continue
        if target_dates is not None and td not in target_dates:
            continue
        selected.append((st, td))
    if args.max_groups and len(selected) > args.max_groups:
        selected = selected[: args.max_groups]
    logger(f"[phase0] selected groups = {len(selected)}")

    adapter = LiveAwcMetarAdapter()
    metar_cache_path = out_dir / "metar_cache.jsonl"
    metar_cache = _load_metar_cache(metar_cache_path)
    logger(f"[metar] cache loaded = {len(metar_cache)} keys")

    all_events: List[PulseEvent] = []
    speci_rows: List[Dict[str, object]] = []
    all_observations: List[RoutineObs] = []
    group_meta: Dict[Tuple[str, str], Dict[str, object]] = {}

    cache_fh = None if args.no_network else metar_cache_path.open("a", encoding="utf-8")
    try:
        for (st, td) in selected:
            try:
                tz = resolve_station_timezone(st)
            except Exception as exc:
                logger(f"[skip] {st}: timezone unresolved ({exc})")
                continue
            td_date = date.fromisoformat(td)
            day_start, settle_close = compute_local_day_window_utc(td_date, tz)
            fetch_end = settle_close + timedelta(days=1)
            reports = fetch_group_reports(
                adapter,
                station_id=st,
                target_date=td,
                start_utc=day_start,
                end_utc=fetch_end,
                cache=metar_cache,
                cache_fh=cache_fh,
                allow_network=not args.no_network,
                logger=logger,
            )
            observations = build_observations(reports)
            # Keep only observations physically inside the local target day for pulse math.
            day_obs = [o for o in observations if day_start <= o.obs_ts < settle_close]
            all_observations.extend(day_obs)
            ladder = build_ladder(st, td, inventory[(st, td)]["bins"])  # type: ignore[arg-type]
            if ladder is None:
                group_meta[(st, td)] = {"reports": len(reports), "ladder_bins": 0, "events": 0}
                continue
            routine_sorted = dedup_routine(day_obs)
            events = detect_boundary_pulses(routine_sorted, ladder.specs)
            # stamp identity
            events = [
                PulseEvent(
                    station_id=st,
                    target_date=td,
                    t0_utc=e.t0_utc,
                    obs_ts_utc=e.obs_ts_utc,
                    raw_text=e.raw_text,
                    prev_max_int=e.prev_max_int,
                    new_max_int=e.new_max_int,
                    new_temp_f=e.new_temp_f,
                    newly_dead_bin_ids=e.newly_dead_bin_ids,
                    reached_bin_id=e.reached_bin_id,
                    is_initial=e.is_initial,
                    report_type=e.report_type,
                )
                for e in events
            ]
            all_events.extend(events)
            for row in detect_speci_new_highs(day_obs, ladder.specs):
                row["station_id"] = st
                row["target_date"] = td
                speci_rows.append(row)
            group_meta[(st, td)] = {
                "reports": len(reports),
                "routine_day": len(routine_sorted),
                "ladder_bins": len(ladder.specs),
                "events": len(events),
                "min_recv": inventory[(st, td)]["min_recv"].isoformat() if inventory[(st, td)]["min_recv"] else None,  # type: ignore[union-attr]
                "max_recv": inventory[(st, td)]["max_recv"].isoformat() if inventory[(st, td)]["max_recv"] else None,  # type: ignore[union-attr]
                "n_frames": inventory[(st, td)]["n_frames"],
            }
    finally:
        if cache_fh is not None:
            cache_fh.close()

    logger(f"[phase1] pulse events = {len(all_events)} across {len(selected)} groups")
    latency = summarize_receipt_obs_latency(all_observations)

    # --- Phase 2: load event-window frames ---
    keep_windows: Dict[Tuple[str, str], List[Tuple[datetime, datetime]]] = defaultdict(list)
    for ev in all_events:
        key = (ev.station_id, ev.target_date)
        keep_windows[key].append(
            (ev.t0_utc - timedelta(seconds=60), ev.t0_utc + timedelta(seconds=360))
        )
    # merge overlapping windows per group
    merged_windows: Dict[Tuple[str, str], List[Tuple[datetime, datetime]]] = {}
    for key, wins in keep_windows.items():
        wins = sorted(wins)
        merged: List[Tuple[datetime, datetime]] = []
        for start, end in wins:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        merged_windows[key] = merged
    logger(f"[phase2] loading event-window frames for {len(merged_windows)} groups ...")
    group_frames = load_event_window_frames(recordings_root, merged_windows)
    logger(f"[phase2] groups with frames = {len(group_frames)}")

    ladders: Dict[Tuple[str, str], Ladder] = {}
    for (st, td) in selected:
        ladder = build_ladder(st, td, inventory[(st, td)]["bins"])  # type: ignore[arg-type]
        if ladder is not None:
            ladders[(st, td)] = ladder

    # --- Phase 3: per-event book analysis ---
    event_records: List[Dict[str, object]] = []
    discovery_records: List[Dict[str, object]] = []
    for ev in all_events:
        key = (ev.station_id, ev.target_date)
        ladder = ladders.get(key)
        if ladder is None:
            continue
        envs = group_frames.get(key, [])
        rec = analyze_event_books(
            ev,
            ladder,
            envs,
            max_staleness_sec=args.max_staleness_sec,
            pair_max_skew_sec=args.pair_max_skew_sec,
            sample_tolerance_sec=args.sample_tolerance_sec,
        )
        event_records.append(rec)
        disc = _classify_discovery(rec["discovery_series"])  # type: ignore[arg-type]
        discovery_records.append(
            {
                "station_id": ev.station_id,
                "target_date": ev.target_date,
                "t0_utc": ev.t0_utc.isoformat(),
                "reached_bin_id": ev.reached_bin_id,
                **disc,
            }
        )

    summary = _build_summary(
        args,
        latency,
        event_records,
        discovery_records,
        speci_rows,
        group_meta,
        inventory,
        selected,
    )

    # --- write outputs ---
    _write_outputs(out_dir, event_records, discovery_records, speci_rows, latency, summary, all_events)
    logger("[write] outputs under " + str(out_dir.relative_to(REPO_ROOT) if out_dir.is_relative_to(REPO_ROOT) else out_dir))
    print(json.dumps(summary.get("headline", {}), ensure_ascii=False, indent=2), flush=True)
    return summary


def _iter_valid_arb(event_records, delta_key: str):
    """Yield (event_rec, dead_rec, delta_dict) for executable positive-profit cells."""
    for rec in event_records:
        for db in rec["dead_bins"]:  # type: ignore[union-attr]
            dd = db["deltas"][delta_key]  # type: ignore[index]
            if dd.get("no_arb_executable") and (dd.get("no_arb_profit_best") or 0) > 0:
                yield rec, db, dd


def _build_summary(
    args,
    latency: Dict[str, object],
    event_records: List[Dict[str, object]],
    discovery_records: List[Dict[str, object]],
    speci_rows: List[Dict[str, object]],
    group_meta: Dict[Tuple[str, str], Dict[str, object]],
    inventory: Dict[Tuple[str, str], Dict[str, object]],
    selected: List[Tuple[str, str]],
) -> Dict[str, object]:
    n_events = len(event_records)
    total_dead_bins = sum(len(r["dead_bins"]) for r in event_records)  # type: ignore[arg-type]

    def _delta_block(delta: int) -> Dict[str, object]:
        key = str(delta)
        cells = [
            (rec, db, dd)
            for rec in event_records
            for db in rec["dead_bins"]  # type: ignore[union-attr]
            for dd in [db["deltas"][key]]  # type: ignore[index]
            if dd is not None
        ]
        sampled = [c for c in cells if c[2].get("sampled")]
        sampled_nongap = sampled  # per-frame gap flag lives on the envelope; event-level gap is disclosed
        no_ask_avail = [c for c in cells if c[2].get("no_ask_available")]
        exec_cells = [
            c for c in cells if c[2].get("no_arb_executable") and (c[2].get("no_arb_profit_best") or 0) > 0
        ]
        profit = [float(c[2]["no_arb_profit_best"]) for c in exec_cells]
        cost = [float(c[2]["no_arb_cost_eff"]) for c in exec_cells]
        events_with_opp = len(
            {(c[0]["event"]["station_id"], c[0]["event"]["target_date"], c[0]["event"]["t0_utc"]) for c in exec_cells}  # type: ignore[index]
        )
        # Merge/split path (YES bid residual) - GROSS, separate from the NO total.
        merge_cells = [
            c for c in cells if (c[2].get("merge_arb_gross_per_share") or 0) > 0
        ]
        merge_gross = [float(c[2]["merge_arb_gross_per_share"]) for c in merge_cells]
        return {
            "delta_sec": delta,
            "n_cells": len(cells),
            "n_sampled": len(sampled),
            "n_sampled_nongap": len(sampled_nongap),
            "n_no_ask_available": len(no_ask_avail),
            "n_executable_positive": len(exec_cells),
            "events_with_opportunity": events_with_opp,
            "event_share_with_opportunity": (events_with_opp / n_events) if n_events else None,
            "total_profit_usd": sum(profit),
            "total_cost_eff_usd": sum(cost),
            "profit_p50": percentile(profit, 0.50),
            "profit_p90": percentile(profit, 0.90),
            "profit_max": percentile(profit, 1.0),
            "merge_arb_gross_cells": len(merge_cells),
            "merge_arb_gross_sum_per_share": sum(merge_gross),
            "merge_arb_gross_p50": percentile(merge_gross, 0.50),
            "merge_arb_gross_max": percentile(merge_gross, 1.0),
        }

    delta_blocks = {str(d): _delta_block(d) for d in EXEC_DELTAS_SEC}

    # survival stats (over dead-bin observations that were exploitable at 5s or 10s)
    survival_secs: List[float] = []
    for delta in EXEC_DELTAS_SEC:
        for rec in event_records:
            for db in rec["dead_bins"]:  # type: ignore[union-attr]
                dd = db["deltas"][str(delta)]  # type: ignore[index]
                if dd.get("no_arb_executable") and (dd.get("no_arb_profit_best") or 0) > 0:
                    s = db.get("first_repaired_after_t0_sec")
                    if s is not None:
                        survival_secs.append(float(s))

    disc_classes: Dict[str, int] = defaultdict(int)
    for d in discovery_records:
        disc_classes[str(d.get("class"))] += 1

    n_groups = len(selected)
    # daily profit ceiling: spread total profit across observed station-days
    profit_5 = float(delta_blocks["5"]["total_profit_usd"]) if "5" in delta_blocks else 0.0
    profit_10 = float(delta_blocks["10"]["total_profit_usd"]) if "10" in delta_blocks else 0.0

    gap_vals = [
        float(rec["event"]["gap_prevalence_in_window"])  # type: ignore[index]
        for rec in event_records
        if rec["event"].get("gap_prevalence_in_window") is not None  # type: ignore[index]
    ]
    gap_stats = {
        "n_events_with_window_frames": len(gap_vals),
        "gap_prevalence_p50": percentile(gap_vals, 0.50),
        "gap_prevalence_p90": percentile(gap_vals, 0.90),
        "n_events_ge_50pct_gap": sum(1 for g in gap_vals if g >= 0.5),
        "n_events_full_gap_100pct": sum(1 for g in gap_vals if g >= 0.999),
    }

    headline = {
        "n_groups": n_groups,
        "n_pulse_events": n_events,
        "n_dead_bin_observations": total_dead_bins,
        "receipt_obs_latency": latency,
        "gap_prevalence": gap_stats,
        "arb_at_5s": delta_blocks.get("5"),
        "arb_at_10s": delta_blocks.get("10"),
        "survival_sec_p50": percentile(survival_secs, 0.50),
        "survival_sec_p90": percentile(survival_secs, 0.90),
        "survival_sec_max": percentile(survival_secs, 1.0),
        "survival_n": len(survival_secs),
        "discovery_classes": dict(disc_classes),
        "total_profit_5s_usd": profit_5,
        "total_profit_10s_usd": profit_10,
        "daily_profit_ceiling_5s_usd": (profit_5 / n_groups) if n_groups else None,
        "daily_profit_ceiling_10s_usd": (profit_10 / n_groups) if n_groups else None,
        "n_speci_new_highs": len(speci_rows),
        "config": {
            "stations": list(args.stations) if args.stations else None,
            "target_dates": list(args.target_dates) if args.target_dates else None,
            "deltas_sec": list(DELTAS_SEC),
            "exec_deltas_sec": list(EXEC_DELTAS_SEC),
            "sample_tolerance_sec": args.sample_tolerance_sec,
            "max_staleness_sec": args.max_staleness_sec,
            "pair_max_skew_sec": args.pair_max_skew_sec,
            "fee_rate_source": "P4 frame fee_rate (0.01 era)",
            "min_order_size_shares": 5.0,
            "min_notional_usd": 1.0,
            "settlement_rounding": "floor(x+0.5)",
            "speci_in_settlement": False,
        },
        "groups": {f"{k[0]}|{k[1]}": v for k, v in sorted(group_meta.items())},
    }
    return {"headline": headline}


def _write_outputs(
    out_dir: Path,
    event_records: List[Dict[str, object]],
    discovery_records: List[Dict[str, object]],
    speci_rows: List[Dict[str, object]],
    latency: Dict[str, object],
    summary: Dict[str, object],
    all_events: List[PulseEvent],
) -> None:
    with (out_dir / "pulse_events.jsonl").open("w", encoding="utf-8") as fh:
        for rec in event_records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    with (out_dir / "price_discovery.json").open("w", encoding="utf-8") as fh:
        json.dump(discovery_records, fh, ensure_ascii=False, indent=2)

    with (out_dir / "speci_events.jsonl").open("w", encoding="utf-8") as fh:
        for row in speci_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    with (out_dir / "receipt_obs_latency.json").open("w", encoding="utf-8") as fh:
        json.dump(latency, fh, ensure_ascii=False, indent=2)

    with (out_dir / "summary.json").open("w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)

    # CSV: one row per (event, dead bin, exec delta)
    import csv

    with (out_dir / "arb_opportunities.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "station_id",
                "target_date",
                "t0_utc",
                "obs_ts_utc",
                "new_max_int",
                "dead_bin_id",
                "dead_bin_label",
                "delta_sec",
                "no_best_ask",
                "q_eff",
                "shares_req",
                "profit_best_usd",
                "cost_eff_usd",
                "frame_age_sec",
                "sampled",
                "executable",
                "first_repaired_after_t0_sec",
            ]
        )
        for rec in event_records:
            ev = rec["event"]  # type: ignore[index]
            for db in rec["dead_bins"]:  # type: ignore[union-attr]
                for delta in EXEC_DELTAS_SEC:
                    dd = db["deltas"][str(delta)]  # type: ignore[index]
                    writer.writerow(
                        [
                            ev["station_id"],
                            ev["target_date"],
                            ev["t0_utc"],
                            ev["obs_ts_utc"],
                            ev["new_max_int"],
                            db["bin_id"],
                            db["bin_label"],
                            delta,
                            dd.get("no_best_ask"),
                            dd.get("no_q_eff"),
                            dd.get("no_arb_shares_req"),
                            dd.get("no_arb_profit_best"),
                            dd.get("no_arb_cost_eff"),
                            dd.get("frame_age_sec"),
                            dd.get("sampled"),
                            dd.get("no_arb_executable"),
                            db.get("first_repaired_after_t0_sec"),
                        ]
                    )

    # Audit samples: real pulses with raw_text + obs/receipt + nearest book change instant.
    samples: List[Dict[str, object]] = []
    for rec in event_records:
        ev = rec["event"]  # type: ignore[index]
        nearest_change = None
        for db in rec["dead_bins"]:  # type: ignore[union-attr]
            rr = db.get("first_repaired_after_t0_sec")
            if rr is not None and (nearest_change is None or rr < nearest_change):
                nearest_change = rr
        samples.append(
            {
                "station_id": ev["station_id"],
                "target_date": ev["target_date"],
                "obs_ts_utc": ev["obs_ts_utc"],
                "receipt_ts_utc": ev["t0_utc"],
                "receipt_minus_obs_sec": ev["receipt_minus_obs_sec"],
                "prev_max_int": ev["prev_max_int"],
                "new_max_int": ev["new_max_int"],
                "newly_dead_bin_ids": ev["newly_dead_bin_ids"],
                "reached_bin_id": ev["reached_bin_id"],
                "raw_text": ev["raw_text"],
                "nearest_book_change_after_t0_sec": nearest_change,
            }
        )
    with (out_dir / "audit_samples.json").open("w", encoding="utf-8") as fh:
        json.dump(samples, fh, ensure_ascii=False, indent=2)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="EXP2 METAR pulse latency vs Polymarket (read-only)")
    p.add_argument("--recordings-root", default=str(RECORDINGS_ROOT))
    p.add_argument("--out-dir", default=None)
    p.add_argument("--stations", nargs="+", default=None)
    p.add_argument("--target-dates", nargs="+", default=None)
    p.add_argument("--max-groups", type=int, default=0)
    p.add_argument("--no-network", action="store_true", help="use METAR cache only")
    p.add_argument("--sample-tolerance-sec", type=float, default=DEFAULT_SAMPLE_TOLERANCE_SEC)
    p.add_argument("--max-staleness-sec", type=float, default=DEFAULT_MAX_STALENESS_SEC)
    p.add_argument("--pair-max-skew-sec", type=float, default=DEFAULT_PAIR_MAX_SKEW_SEC)
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
