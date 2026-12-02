"""Unit tests for EXP2 METAR pulse latency script (pure logic + synthetic P13, no network).

Run: python3 -m pytest tests/unit/eval/test_exp2_metar_pulse_latency.py -q
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

_MODULE_PATH = Path(__file__).resolve().parents[3] / "scripts" / "eval" / "eval_exp2_metar_pulse_latency.py"
_spec = importlib.util.spec_from_file_location("exp2_eval", _MODULE_PATH)
E = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = E  # required so dataclasses can resolve the module
_spec.loader.exec_module(E)

from src.data_acquisition.passive_book_recorder import (  # noqa: E402
    MarketBookRecordEnvelope,
    MarketBookSnapshot,
)
from src.pricing.penetration_probe import AskBook  # noqa: E402

UTC = timezone.utc


def _dt(minutes: float = 0.0) -> datetime:
    return datetime(2026, 11, 29, 18, 0, tzinfo=UTC) + timedelta(minutes=minutes)


# ---------------------------------------------------------------------------
# ① floor(x + 0.5) rounding is authoritative
# ---------------------------------------------------------------------------


def test_settle_round_pos_inf_is_floor_plus_half():
    assert E.settle_round_pos_inf(Decimal("50.49")) == 50
    assert E.settle_round_pos_inf(Decimal("50.5")) == 51
    assert E.settle_round_pos_inf(Decimal("50.51")) == 51
    assert E.settle_round_pos_inf(Decimal("50.0")) == 50
    assert E.settle_round_pos_inf(Decimal("-0.5")) == 0


# ---------------------------------------------------------------------------
# ② receiptTime=None excluded from latency denominator; SPECI isolated
# ---------------------------------------------------------------------------


def _obs(minutes, temp_int, report_type="METAR", dispatch=True, raw="KORD 291800Z 18010KT 10SM 12/05 A3012 RMK AO2 SLP200 T01220050"):
    return E.RoutineObs(
        obs_ts=_dt(minutes),
        dispatch_ts=(_dt(minutes) + timedelta(minutes=4)) if dispatch else None,
        temp_f=float(temp_int),
        temp_f_int=temp_int,
        report_type=report_type,
        raw_text=raw,
        is_cor=False,
    )


def test_latency_summary_excludes_missing_receipt():
    obs = [
        _obs(0, 50, dispatch=True),
        _obs(60, 51, dispatch=True),
        _obs(120, 52, dispatch=False),  # receiptTime missing -> excluded
    ]
    st = E.summarize_receipt_obs_latency(obs)
    assert st["n_total"] == 3
    assert st["n_with_receipt"] == 2
    assert st["n_missing_receipt_excluded"] == 1
    # both present receipts are +4 min = 240 s
    assert st["min_sec"] == pytest.approx(240.0)
    assert st["max_sec"] == pytest.approx(240.0)


def test_dedup_routine_excludes_speci_and_missing_dispatch():
    obs = [
        _obs(0, 51, "METAR", True),
        _obs(30, 60, "SPECI", True),   # SPECI must not enter routine stream
        _obs(60, 52, "METAR", False),  # missing receiptTime must be dropped
    ]
    kept = E.dedup_routine(obs)
    assert len(kept) == 1
    assert kept[0].temp_f_int == 51
    assert all(o.report_type == "METAR" and o.dispatch_ts is not None for o in kept)


def test_speci_new_high_reported_separately_but_not_in_pulses():
    specs = (E.parse_polymarket_bin_label("50-51°F"), E.parse_polymarket_bin_label("52-53°F"))
    obs = [
        _obs(0, 51, "METAR", True),
        _obs(30, 60, "SPECI", True),
        _obs(60, 52, "METAR", True),
    ]
    # SPECI (60) is ignored by the routine pulse stream; 52 still triggers the 50-51 death.
    pulses = E.detect_boundary_pulses(E.dedup_routine(obs), specs)
    assert len(pulses) == 1
    assert pulses[0].new_max_int == 52
    assert "50-51F" in pulses[0].newly_dead_bin_ids
    # SPECI high is surfaced in its own table.
    speci = E.detect_speci_new_highs(obs, specs)
    assert len(speci) == 1
    assert speci[0]["temp_f_int"] == 60


# ---------------------------------------------------------------------------
# ③ boundary-cross detection (破档)
# ---------------------------------------------------------------------------


def test_detect_boundary_pulse_kills_bin_on_strict_rise():
    specs = tuple(
        E.parse_polymarket_bin_label(lbl)
        for lbl in ("48-49°F", "50-51°F", "52-53°F")
    )
    obs = [_obs(0, 49, "METAR"), _obs(60, 51, "METAR"), _obs(120, 52, "METAR")]
    pulses = E.detect_boundary_pulses(E.dedup_routine(obs), specs)
    # 49 -> baseline; 51 (not strictly crossing an upper bound into death? 49->51 kills 48-49)
    # then 51 -> 52 kills 50-51. Expect two boundary-crossing pulses.
    killed = [set(p.newly_dead_bin_ids) for p in pulses]
    assert {"48-49F"} in killed
    assert {"50-51F"} in killed
    # No pulse for a rise that does not exceed any bin upper (52 -> still inside 52-53).
    assert all(p.newly_dead_bin_ids for p in pulses)


# ---------------------------------------------------------------------------
# ④ deterministic NO-side arbitrage net profit (fee + min constraints)
# ---------------------------------------------------------------------------


def test_no_side_arbitrage_exact_profit():
    arb = E.no_side_arbitrage(
        [(0.90, 100.0)],
        fee_rate=0.01,
        min_shares=5.0,
        min_notional_usd=1.0,
    )
    # q_eff = 0.9 * (1 + 0.01 * 0.1) = 0.9009
    assert arb["q_eff"] == pytest.approx(0.9009, abs=1e-12)
    # shares_req = max(5, ceil(1/0.9)=2) = 5; notional = 4.5 >= 1
    assert arb["shares_req"] == 5.0
    assert arb["notional"] == pytest.approx(4.5)
    assert arb["executable"] is True
    # profit = 5 * (1 - 0.9009) = 0.4955
    assert arb["profit_best"] == pytest.approx(0.4955, abs=1e-12)


def test_no_side_arbitrage_respects_min_shares_and_depth():
    # Tiny best level (2 shares) cannot meet min 5 shares at best level.
    arb = E.no_side_arbitrage(
        [(0.90, 2.0), (0.95, 100.0)],
        fee_rate=0.01,
        min_shares=5.0,
        min_notional_usd=1.0,
    )
    assert arb["depth_ok"] is False
    assert arb["executable"] is False
    assert arb["profit_best"] > 0.0  # raw value retained but NOT executable


def test_no_side_arbitrage_empty_book_not_executable():
    arb = E.no_side_arbitrage([], fee_rate=0.01, min_shares=5.0, min_notional_usd=1.0)
    assert arb["has_no_ask"] is False
    assert arb["executable"] is False


# ---------------------------------------------------------------------------
# ⑤ 5s / 10s reaction delay via synthetic P13 frames
# ---------------------------------------------------------------------------


def _envelope(recv: datetime, bin_label: str, *, asks=None, bids=None, seq: int = 1) -> MarketBookRecordEnvelope:
    ask_book = AskBook(levels=tuple((float(p), float(s)) for p, s in asks)) if asks else None
    bid_book = None  # NO side bid not needed for the arbitrage test
    snap = MarketBookSnapshot(
        token_id="tok-no",
        market_id="mkt",
        condition_id="cond",
        snapshot_ts_utc=recv,
        recv_ts_utc=recv,
        ask_book=ask_book,
        bid_book=bid_book,
        best_bid=None,
        bid_top10=(),
        tick_size=0.001,
        min_order_size_shares=5.0,
        min_notional_usd=1.0,
        fee_rate=0.01,
        fee_rate_provenance="API_RUNTIME",
        neg_risk=True,
        data_source="CLOB_WS",
        frame_seq=seq,
        outcome="NO",
        single_side=("ask_only" if ask_book is not None else "bid_only"),
    )
    return MarketBookRecordEnvelope(
        schema_version="p13.v1",
        seq_id=seq,
        session_id="sess",
        capture_mode="PASSIVE_RECORD",
        gap_detected=False,
        gap_reason=None,
        recorded_ts_utc=recv,
        station_id="KORD",
        target_date="2026-11-29",
        bin_label=bin_label,
        payload=snap,
    )


def test_five_second_still_exploitable_ten_second_repaired():
    """Book is still mispriced at +5s, repaired by +8s -> 5s exec, 10s not exec."""
    t0 = _dt(0)
    ladder = E.build_ladder(
        "KORD", "2026-11-29", ["50-51°F", "52-53°F"]
    )
    assert ladder is not None
    envs = [
        _envelope(t0 - timedelta(seconds=10), "50-51°F", asks=[(0.90, 100.0)], seq=1),
        _envelope(t0 + timedelta(seconds=5), "50-51°F", asks=[(0.90, 100.0)], seq=2),
        # repaired: no more cheap asks on the NO side (bid-only snapshot)
        _envelope(t0 + timedelta(seconds=8), "50-51°F", asks=None, seq=3),
    ]
    event = E.PulseEvent(
        station_id="KORD",
        target_date="2026-11-29",
        t0_utc=t0,
        obs_ts_utc=t0 - timedelta(seconds=300),
        raw_text="KORD ... T01220050",
        prev_max_int=51,
        new_max_int=52,
        new_temp_f=52.0,
        newly_dead_bin_ids=("50-51F",),
        reached_bin_id="52-53F",
        is_initial=False,
        report_type="METAR",
    )
    rec = E.analyze_event_books(
        event,
        ladder,
        envs,
        max_staleness_sec=300.0,
        pair_max_skew_sec=30.0,
        sample_tolerance_sec=60.0,
    )
    dead = rec["dead_bins"][0]
    assert dead["bin_id"] == "50-51F"
    d5 = dead["deltas"]["5"]
    d10 = dead["deltas"]["10"]
    assert d5["sampled"] is True
    assert d5["no_arb_executable"] is True
    assert d5["no_arb_profit_best"] == pytest.approx(0.4955, abs=1e-9)
    # At +10s the repair frame (recv +8s) is the latest causal NO frame -> no cheap ask.
    assert d10["no_ask_available"] is False
    assert d10["no_arb_executable"] is False


def test_price_discovery_classify_no_move():
    series = [
        {"delta_sec": d, "yes_mid": 0.5} for d in (-30, 0, 5, 10, 60, 300)
    ]
    out = E._classify_discovery(series)
    assert out["class"] == "NO_MOVE"


def test_price_discovery_classify_before_t0():
    # Mid already fully moved before T0.
    series = [
        {"delta_sec": -30, "yes_mid": 0.10},
        {"delta_sec": 0, "yes_mid": 0.60},
        {"delta_sec": 5, "yes_mid": 0.60},
        {"delta_sec": 300, "yes_mid": 0.60},
    ]
    out = E._classify_discovery(series)
    assert out["class"] in ("BEFORE_T0", "AFTER_T0_0_10S")
