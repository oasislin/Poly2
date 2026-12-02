"""Unit tests for EXP1 multi-source NWP skill script (pure logic, no network).

Run: python3 -m pytest tests/unit/eval/test_exp1_multisource_skill.py -q
"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import numpy as np

_MODULE_PATH = Path(__file__).resolve().parents[3] / "scripts" / "eval" / "eval_exp1_multisource_skill.py"
_spec = importlib.util.spec_from_file_location("exp1_eval", _MODULE_PATH)
E = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = E  # required so dataclasses can resolve the module
_spec.loader.exec_module(E)


# ---------------------------------------------------------------------------
# Temperature conversion
# ---------------------------------------------------------------------------


def test_k_to_f():
    assert E.k_to_f(273.15) == pytest.approx(32.0, abs=1e-9)
    assert E.k_to_f(283.15) == pytest.approx(50.0, abs=1e-9)
    assert E.k_to_f(300.0) == pytest.approx(80.33, abs=1e-2)


def test_k_to_f_rejects_missing_fill():
    with pytest.raises(ValueError):
        E.k_to_f(0.0)
    with pytest.raises(ValueError):
        E.k_to_f(float("nan"))


def test_extract_station_wraps_longitude_on_2d_curvilinear_grid():
    """NBM/HRRR 2D grids report lon in 0..360; KMIA (-80.29) must map to 279.71E."""

    class _Arr:
        def __init__(self, v):
            self.values = np.asarray(v)

    class _DS:
        def __init__(self, lat, lon, temp):
            self._lat = _Arr(lat)
            self._lon = _Arr(lon)
            self._temp = _Arr(temp)
            self.coords = {"latitude": self._lat, "longitude": self._lon}

        def __getitem__(self, k):
            if k == "latitude":
                return self._lat
            if k == "longitude":
                return self._lon
            return self._temp

    lat = [[25.79, 25.79], [53.05, 53.05]]
    lon = [[279.71, 221.63], [279.71, 221.63]]  # 0..360 curvilinear grid
    temp = [[42.0, 999.0], [999.0, 999.0]]  # wrong 221.63E cell is a sentinel
    ds = _DS(lat, lon, temp)
    # Without longitude wrapping the 2D branch picks 221.63E (999.0); with it, 279.71E (42.0).
    assert E._extract_station(ds, "t2m", 25.79, -80.29) == pytest.approx(42.0)


# ---------------------------------------------------------------------------
# 2F ladder binning + normalisation
# ---------------------------------------------------------------------------


def test_bin_interval_f():
    assert E.bin_interval_f("62-63F") == (61.5, 63.5)
    lo, hi = E.bin_interval_f("le_49F")
    assert lo == -math.inf and hi == 49.5
    lo, hi = E.bin_interval_f("ge_74F")
    assert lo == 73.5 and hi == math.inf
    assert E.bin_interval_f("50F") == (49.5, 50.5)


def test_bin_probability_normalizes_to_one():
    ladder = ["le_46F", "47-48F", "49-50F", "51-52F", "ge_53F"]
    total = sum(E.bin_probability(50.0, 2.5, b) for b in ladder)
    assert total == pytest.approx(1.0, abs=1e-9)


def test_bin_probability_monotonic_matches_point():
    # The bin centred on the forecast mean should dominate far bins.
    p_center = E.bin_probability(50.0, 2.0, "49-50F")
    p_far = E.bin_probability(50.0, 2.0, "59-60F")
    assert p_center > p_far
    lo, hi = E.bin_interval_f("49-50F")
    assert p_center == pytest.approx(
        E.normal_cdf(hi, 50.0, 2.0) - E.normal_cdf(lo, 50.0, 2.0)
    )


# ---------------------------------------------------------------------------
# Causal init selection (no future function)
# ---------------------------------------------------------------------------


def test_select_causal_init_respects_publish_lag():
    scan = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)
    ws = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)
    we = datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc)
    init = E.select_causal_init(scan, [0, 12], publish_lag_h=6.0, horizon_h=144, window_start_utc=ws, window_end_utc=we)
    assert init == datetime(2026, 11, 27, 0, 0, tzinfo=timezone.utc)
    # 12Z run publishes at 18Z > 13Z scan, must NOT be selected.
    assert init + E.timedelta(hours=6.0) <= scan


def test_select_causal_init_nbm_single_cycle_lags():
    scan = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)
    ws = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)
    we = datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc)
    init = E.select_causal_init(scan, [12], publish_lag_h=2.0, horizon_h=84, window_start_utc=ws, window_end_utc=we)
    # 11-27 12Z + 2h = 14Z > 13Z, so falls back to previous day's 12Z.
    assert init == datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)


def test_select_causal_init_returns_none_when_horizon_too_short():
    scan = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)
    ws = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)
    we = datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc)
    # HRRR-like 18h horizon but init forced far in the past cannot reach window end.
    init = E.select_causal_init(scan, [12], publish_lag_h=1.5, horizon_h=2, window_start_utc=ws, window_end_utc=we)
    assert init is None


# ---------------------------------------------------------------------------
# TMax aggregation: completeness / half-day rejection
# ---------------------------------------------------------------------------


def _hourly_steps(hours, base_day=27, value_fn=None):
    out = []
    for h in hours:
        ts = datetime(2026, 11, base_day, int(h), tzinfo=timezone.utc)
        val = value_fn(h) if value_fn else float(h)
        out.append((ts, val))
    return out


def test_aggregate_tmax_complete_full_window():
    steps = _hourly_steps(range(10, 20))
    ws = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
    we = datetime(2026, 11, 27, 19, tzinfo=timezone.utc)
    tmax, ok, reason = E.aggregate_tmax(steps, timezone.utc, ws, we)
    assert ok and reason == "OK"
    assert tmax == pytest.approx(19.0)


def test_aggregate_tmax_rejects_half_day_truncation():
    # Only morning (10..14 local): afternoon missing -> must reject (no fake full-day TMax).
    steps = _hourly_steps(range(10, 15))
    ws = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
    we = datetime(2026, 11, 27, 19, tzinfo=timezone.utc)
    tmax, ok, reason = E.aggregate_tmax(steps, timezone.utc, ws, we)
    assert tmax is None and not ok
    assert reason.startswith("INCOMPLETE_END")


def test_aggregate_tmax_rejects_gap():
    steps = _hourly_steps([10, 11, 12, 17, 18])
    ws = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
    we = datetime(2026, 11, 27, 19, tzinfo=timezone.utc)
    tmax, ok, reason = E.aggregate_tmax(steps, timezone.utc, ws, we)
    assert tmax is None and not ok
    assert reason.startswith("INCOMPLETE_GAP")


def test_aggregate_tmax_rejects_insufficient_steps():
    steps = _hourly_steps([10, 18])
    ws = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
    we = datetime(2026, 11, 27, 19, tzinfo=timezone.utc)
    tmax, ok, reason = E.aggregate_tmax(steps, timezone.utc, ws, we)
    assert tmax is None and not ok
    assert reason.startswith("INSUFFICIENT_STEPS")


# ---------------------------------------------------------------------------
# Brier / LogLoss / DM
# ---------------------------------------------------------------------------


def test_brier():
    pairs = [(0.9, 1), (0.1, 0), (0.5, 1)]
    expected = ((0.1) ** 2 + (0.1) ** 2 + (0.5) ** 2) / 3
    assert E.brier(pairs) == pytest.approx(expected)


def test_logloss_finite_and_positive():
    pairs = [(0.9, 1), (0.1, 0)]
    val = E.logloss(pairs)
    assert val > 0 and math.isfinite(val)


def test_dm_cluster_model_better():
    # d_i = loss_market - loss_model > 0 on average, with within-cluster variation.
    loss_market = [0.25, 0.30, 0.20, 0.25, 0.30, 0.20]
    loss_model = [0.10, 0.14, 0.08, 0.11, 0.15, 0.07]
    clusters = ["a", "a", "a", "b", "b", "b"]
    dm = E.dm_test_cluster(loss_market, loss_model, clusters)
    assert dm["dbar"] > 0
    assert dm["n"] == 6 and dm["n_clusters"] == 2
    assert dm["dm"] > 0  # model better


def test_dm_cluster_identical_losses_is_not_significant():
    losses = [0.2, 0.1, 0.3, 0.2, 0.1, 0.3]
    clusters = ["a", "a", "a", "b", "b", "b"]
    dm = E.dm_test_cluster(losses, losses, clusters)
    assert dm["dbar"] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# G4: compute_g4_baseline filtering (target_days + p9- synthetic exclusion)
# ---------------------------------------------------------------------------


def _write_jsonl(path: Path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")


def test_compute_g4_filters_to_target_days(tmp_path):
    """p1 rows outside target_days must be skipped even if settlements exist."""

    root = tmp_path / "PAPER" / "run_a"
    # Two settlement rows: one on 11-26 (out of target), one on 11-27 (in)
    settlements = [
        {"station_id": "KORD", "target_date": "2026-11-26", "market_id": "mkt_real_1", "winning_bin_id": "50-51F"},
        {"station_id": "KORD", "target_date": "2026-11-27", "market_id": "mkt_real_2", "winning_bin_id": "52-53F"},
    ]
    _write_jsonl(root / "p9_settlement_truths.jsonl", settlements)

    p1_rows = [
        # 11-26 row: target_date NOT in target_days -> must be skipped
        {"station_id": "KORD", "target_date": "2026-11-26", "bin_id": "50-51F",
         "scan_ts_utc": "2026-11-27T00:00:00Z", "best_ask_price": 0.45,
         "selected_bin_p_model": 0.40, "tau_hours": 12.0},
        # 11-27 row: target_date IN target_days -> counted
        {"station_id": "KORD", "target_date": "2026-11-27", "bin_id": "52-53F",
         "scan_ts_utc": "2026-11-28T00:00:00Z", "best_ask_price": 0.55,
         "selected_bin_p_model": 0.60, "tau_hours": 12.0},
    ]
    _write_jsonl(root / "p1_scan_decisions.jsonl", p1_rows)

    result = E.compute_g4_baseline([tmp_path / "PAPER"], target_days=["2026-11-27"])
    # Original bug: computed n=2 (both rows counted because target_days was ignored).
    assert result["n"] == 1
    assert result["brier_ask"] == pytest.approx((0.55 - 1.0) ** 2)  # ask 0.55 on winning bin


def test_compute_g4_excludes_p9_synthetic_rows(tmp_path):
    """Settlement rows whose market_id starts with 'p9-' must NOT enter the win map."""

    root = tmp_path / "PAPER" / "run_a"
    settlements = [
        # Synthetic row: market_id prefixed "p9-" -> must be excluded from win map
        {"station_id": "KORD", "target_date": "2026-11-27", "market_id": "p9-synth_01", "winning_bin_id": "50-51F"},
        # Real row on a DIFFERENT station+date so p1 row below has no matching win
        {"station_id": "KMIA", "target_date": "2026-11-27", "market_id": "mkt_real_2", "winning_bin_id": "75-76F"},
    ]
    _write_jsonl(root / "p9_settlement_truths.jsonl", settlements)

    # p1 row for KORD 11-27: its matching settlement is the p9- synthetic one (excluded)
    # so this row must be SKIPPED because win map lacks (KORD, 2026-11-27)
    p1_rows = [
        {"station_id": "KORD", "target_date": "2026-11-27", "bin_id": "50-51F",
         "scan_ts_utc": "2026-11-28T00:00:00Z", "best_ask_price": 0.45,
         "selected_bin_p_model": 0.40, "tau_hours": 12.0},
        {"station_id": "KMIA", "target_date": "2026-11-27", "bin_id": "75-76F",
         "scan_ts_utc": "2026-11-28T00:00:00Z", "best_ask_price": 0.55,
         "selected_bin_p_model": 0.60, "tau_hours": 12.0},
    ]
    _write_jsonl(root / "p1_scan_decisions.jsonl", p1_rows)

    result = E.compute_g4_baseline([tmp_path / "PAPER"], target_days=["2026-11-27"])
    # Original bug: p9- rows entered the win map -> n=2. Now n=1 (only KMIA).
    assert result["n"] == 1


def test_compute_g4_empty_when_no_match(tmp_path):
    """When p1 rows exist but no settlements match, result must return n=0 gracefully."""

    root = tmp_path / "PAPER" / "run_a"
    settlements = [
        {"station_id": "KMIA", "target_date": "2026-11-27", "market_id": "mkt_real", "winning_bin_id": "75-76F"},
    ]
    _write_jsonl(root / "p9_settlement_truths.jsonl", settlements)

    # p1 row is for a target_date NOT in target_days AND station not in settlements
    p1_rows = [
        {"station_id": "KORD", "target_date": "2026-11-26", "bin_id": "50-51F",
         "scan_ts_utc": "2026-11-27T00:00:00Z", "best_ask_price": 0.45,
         "selected_bin_p_model": 0.40, "tau_hours": 12.0},
    ]
    _write_jsonl(root / "p1_scan_decisions.jsonl", p1_rows)

    result = E.compute_g4_baseline([tmp_path / "PAPER"], target_days=["2026-11-27"])
    assert result == {"n": 0}


# ---------------------------------------------------------------------------
# G3: build_forecast_cache audit_map coverage (6 stations x 4 days x 3 models)
# ---------------------------------------------------------------------------


def test_build_forecast_cache_audit_covers_all_stations_days_models(tmp_path, monkeypatch):
    """Audit map must dedup by (station, target_date, model) and cover all 6 stations.

    The OLD code capped at len(audit_samples) < 40 and alphabetically took KATL first,
    so only KATL appeared. The NEW code uses audit_map[(st, td, model)] so every
    combination that passes causal_init gets one entry.
    """
    # Point OUT_DIR at tmp so the audit_samples.json file lands in sandbox
    monkeypatch.setattr(E, "OUT_DIR", tmp_path)

    # Fake args — we only need .models, .workers
    args = MagicMock()
    args.models = ["nbm", "hrrr", "ifs"]
    args.workers = 1

    # 6 stations
    stations = ["KORD", "KMIA", "KLGA", "KATL", "KDAL", "KSEA"]
    target_dates = ["2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30"]

    # Build QuoteRow for every (station, target_date) combos
    rows = []
    scan_base = datetime(2026, 11, 28, 13, 0, tzinfo=timezone.utc)
    for st in stations:
        for td in target_dates:
            rows.append(E.QuoteRow(
                station_id=st, target_date=td, bin_id="50-51F",
                hour_key=f"{td}T13", scan_ts_utc=scan_base,
                best_ask=0.50, p_gefs=0.45, tau_hours=12.0,
            ))

    # Fake settlements (just needed for signature, not used in audit_map build)
    settlements = {}

    # Force select_causal_init to ALWAYS return the same init, so every combo passes
    fake_init = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(E, "select_causal_init", lambda *_a, **_kw: fake_init)
    monkeypatch.setattr(E, "_fxx_in_window", lambda *_a, **_kw: list(range(3, 12)))

    # Fake compute_forecast_tmax to return a complete forecast (no network)
    def _fake_tmax(model, st, td, init):
        return {"model": model, "station_id": st, "target_date": td,
                "init_utc": init.isoformat(), "tmax_f": 70.0,
                "complete": True, "reason": "OK"}

    # We need compute_forecast_tmax in the module namespace (not just E.fetch_step)
    # Actually build_forecast_cache calls compute_forecast_tmax directly in the threadpool.
    monkeypatch.setattr(E, "compute_forecast_tmax", _fake_tmax)

    # load_cache on fresh tmp_path returns {} — good
    monkeypatch.setattr(E, "load_cache", lambda _p: {})

    # Now run — this will create forecast_cache.jsonl AND causal_audit_samples.json
    logger = lambda _m: None
    E.build_forecast_cache(rows, args, settlements, logger)

    audit_path = tmp_path / "causal_audit_samples.json"
    assert audit_path.exists(), "causal_audit_samples.json was not written"
    audit_samples = json.loads(audit_path.read_text())

    # Build set of (station, target_date, model) from audit samples
    seen = {(s["station"], s["target_date"], s["model"]) for s in audit_samples}

    # Every (station, target_date, model) must be present — 6 x 4 x 3 = 72
    assert len(seen) == 6 * 4 * 3, f"expected 72 audit entries, got {len(seen)}"

    expected_stations = set(stations)
    expected_models = {"nbm", "hrrr", "ifs"}
    for st in expected_stations:
        for td in target_dates:
            for m in expected_models:
                assert (st, td, m) in seen, f"audit missing ({st}, {td}, {m})"


def test_build_forecast_cache_audit_respects_causal_init_none(tmp_path, monkeypatch):
    """Combos where select_causal_init returns None must NOT appear in audit_map."""
    monkeypatch.setattr(E, "OUT_DIR", tmp_path)

    args = MagicMock()
    args.models = ["nbm", "hrrr", "ifs"]
    args.workers = 1

    rows = [
        E.QuoteRow(
            station_id="KORD", target_date="2026-11-27", bin_id="50-51F",
            hour_key="2026-11-27T13", scan_ts_utc=datetime(2026, 11, 28, 13, 0, tzinfo=timezone.utc),
            best_ask=0.50, p_gefs=0.45, tau_hours=12.0,
        ),
    ]

    # Let nbm/ifs pass but hrrr fail (horizon too short)
    fake_init = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

    def _fake_init(scan, cycles, publish_lag_h, horizon_h, ws, we):
        # With horizon_h=2 and window 15..24 next day, no init from yesterday 12Z can reach
        if horizon_h < 24:
            return None
        return fake_init

    monkeypatch.setattr(E, "select_causal_init", _fake_init)
    monkeypatch.setattr(E, "_fxx_in_window", lambda *_a, **_kw: list(range(3, 12)))
    monkeypatch.setattr(E, "compute_forecast_tmax", lambda *_a, **_kw: {
        "model": "x", "station_id": "y", "target_date": "z",
        "init_utc": "t", "tmax_f": 70.0, "complete": True, "reason": "OK"
    })
    monkeypatch.setattr(E, "load_cache", lambda _p: {})

    logger = lambda _m: None
    E.build_forecast_cache(rows, args, {}, logger)

    audit_samples = json.loads((tmp_path / "causal_audit_samples.json").read_text())
    seen = {s["model"] for s in audit_samples}
    # hrrr must be absent because its horizon is too short for this single-day combos
    assert "hrrr" not in seen, "hrrr should be absent when causal_init returns None"
    # nbm and ifs must be present
    assert seen == {"nbm", "ifs"}


# ---------------------------------------------------------------------------
# _extract_station 1D branch longitude wrapping
# ---------------------------------------------------------------------------


def test_extract_station_wraps_longitude_on_1d_grid():
    """1D grids (IFS regular lon) also need wrapping when target is -180..180 but grid is 0..360."""

    class _Arr:
        def __init__(self, v):
            self.values = np.asarray(v)

    class _DS:
        def __init__(self, lat, lon, temp):
            self._lat = _Arr(lat)
            self._lon = _Arr(lon)
            self._temp = _Arr(temp)
            self.coords = {"latitude": self._lat, "longitude": self._lon}

        def __getitem__(self, k):
            if k == "latitude":
                return self._lat
            if k == "longitude":
                return self._lon
            return self._temp

    # 1D regular grid with lon 0..360. KMIA (-80.29) must map to 279.71E cell, NOT 80.29E.
    lat = [25.79, 30.0, 40.0]  # 1D
    lon = [0.0, 279.71, 80.29, 180.0]  # 1D, 0..360
    # Cell (lat_idx=0, lon_idx=1) = KMIA correct match = 42.0
    # Cell (lat_idx=0, lon_idx=2) = wrong 80.29E side = 999.0 sentinel
    temp = [[999.0, 42.0, 999.0, 999.0],
            [999.0, 999.0, 999.0, 999.0],
            [999.0, 999.0, 999.0, 999.0]]
    ds = _DS(lat, lon, temp)
    # Without wrapping the 1D branch picks lon=80.29 (min |80.29 - (-80.29)|=160.58
    # but wrapping makes it |279.71 - (-80.29)|=0).
    assert E._extract_station(ds, "t2m", 25.79, -80.29) == pytest.approx(42.0)


# ---------------------------------------------------------------------------
# _tau_band / _price_band boundary
# ---------------------------------------------------------------------------


def test_tau_band_boundaries():
    assert E._tau_band(0.0) == "tau<6h"
    assert E._tau_band(5.9) == "tau<6h"
    assert E._tau_band(6.0) == "6-24h"
    assert E._tau_band(23.9) == "6-24h"
    assert E._tau_band(24.0) == "tau>=24h"


def test_price_band_boundaries():
    assert E._price_band(0.0) == "<5c"
    assert E._price_band(0.0499) == "<5c"
    assert E._price_band(0.05) == "5-15c"
    assert E._price_band(0.1499) == "5-15c"
    assert E._price_band(0.15) == "15-40c"
    assert E._price_band(0.3999) == "15-40c"
    assert E._price_band(0.40) == ">=40c"
    assert E._price_band(0.99) == ">=40c"


# ---------------------------------------------------------------------------
# _point_accuracy horizon-stratified MAE/bias computation
# ---------------------------------------------------------------------------


def test_point_accuracy_stratifies_by_tau():
    rows = [
        {"nbm_temp_f": 50.0, "settled_temp_f": 48.0, "tau_hours": 3.0, "station_id": "KORD", "target_date": "2026-11-27"},
        {"nbm_temp_f": 52.0, "settled_temp_f": 51.0, "tau_hours": 4.0, "station_id": "KORD", "target_date": "2026-11-27"},
        {"nbm_temp_f": 55.0, "settled_temp_f": 50.0, "tau_hours": 12.0, "station_id": "KORD", "target_date": "2026-11-27"},
        {"nbm_temp_f": 60.0, "settled_temp_f": 58.0, "tau_hours": 30.0, "station_id": "KORD", "target_date": "2026-11-27"},
    ]
    result = E._point_accuracy(rows, "nbm_temp_f")
    # tau<6h: 2 rows, errs = +2.0, +1.0 → mae=1.5, bias=+1.5
    assert result["tau<6h"]["n"] == 2
    assert result["tau<6h"]["mae"] == pytest.approx(1.5)
    assert result["tau<6h"]["bias"] == pytest.approx(1.5)
    # 6-24h: 1 row, err = +5.0
    assert result["6-24h"]["n"] == 1
    assert result["6-24h"]["bias"] == pytest.approx(5.0)
    # tau>=24h: 1 row, err = +2.0
    assert result["tau>=24h"]["n"] == 1
    assert result["tau>=24h"]["bias"] == pytest.approx(2.0)


def test_point_accuracy_skips_missing_fields():
    rows = [
        {"nbm_temp_f": 50.0, "settled_temp_f": 48.0, "tau_hours": 3.0},
        {"nbm_temp_f": None, "settled_temp_f": 48.0, "tau_hours": 3.0},   # missing model
        {"nbm_temp_f": 55.0, "settled_temp_f": None, "tau_hours": 3.0},   # missing truth
    ]
    result = E._point_accuracy(rows, "nbm_temp_f")
    assert result["tau<6h"]["n"] == 1  # only first row valid


def test_point_accuracy_empty_band_has_n_zero():
    rows = [
        {"nbm_temp_f": 50.0, "settled_temp_f": 48.0, "tau_hours": 3.0},
    ]
    result = E._point_accuracy(rows, "nbm_temp_f")
    assert result["6-24h"] == {"n": 0}
    assert result["tau>=24h"] == {"n": 0}


# ---------------------------------------------------------------------------
# _metrics_block p_avg vs hit_rate calibration direction
# ---------------------------------------------------------------------------


def test_metrics_block_hit_rate_exceeds_p_avg_when_model_underconfident():
    """修前暴露的核心问题：p_avg << hit_rate → 模型系统性低估概率（过度自信不足）。

    _metrics_block 直接计算 p_avg_multi 和 hit_rate，此测试钉住两者差 > 0 时
    DM 的方向（模型跑输市场 → dm_stat < 0）。
    """
    # Need enough clusters with varying d_i so DM variance > 0 (not nan).
    # 4 different city-days, each with a unique pair so cluster_ss > 0.
    rows = [
        {"nbm": 0.10, "best_ask": 0.18, "y": 1, "p_gefs": 0.12,
         "station_id": "KORD", "target_date": "2026-11-27", "tau_hours": 3.0},
        {"nbm": 0.12, "best_ask": 0.15, "y": 0, "p_gefs": 0.12,
         "station_id": "KMIA", "target_date": "2026-11-27", "tau_hours": 3.0},
        {"nbm": 0.08, "best_ask": 0.16, "y": 1, "p_gefs": 0.12,
         "station_id": "KLGA", "target_date": "2026-11-27", "tau_hours": 3.0},
        {"nbm": 0.14, "best_ask": 0.12, "y": 0, "p_gefs": 0.12,
         "station_id": "KATL", "target_date": "2026-11-27", "tau_hours": 3.0},
    ]
    m = E._metrics_block(rows, "2.5", "nbm")
    # hit_rate = 2/4 = 0.50
    assert m["hit_rate"] == pytest.approx(0.50)
    # Market ask_avg (0.1525) close to hit_rate → better calibration
    # Model p_avg (0.11) < hit_rate → underconfident
    assert m["p_avg_multi"] < m["hit_rate"]
    assert m["ask_avg"] < m["brier_multi"]  # market loss < model loss
    # DM: dbar = mean(loss_ask - loss_multi) < 0 → dm_stat < 0
    assert m["dm_dbar"] < 0
    assert m["dm_stat"] < 0, f"dm_stat should be negative (model loses); got {m['dm_stat']}"


def test_metrics_block_no_model_rows_returns_empty():
    rows = [
        {"nbm": None, "best_ask": 0.15, "y": 1, "p_gefs": 0.12,
         "station_id": "KORD", "target_date": "2026-11-27", "tau_hours": 3.0},
    ]
    assert E._metrics_block(rows, "2.5", "nbm") == {"n": 0}


# ---------------------------------------------------------------------------
# score_rows: multi-source ensemble sigma + single-source equivalence edges
# ---------------------------------------------------------------------------


def test_score_rows_multi_source_sigma_uses_model_spread(monkeypatch):
    """Two models available → sigma = sqrt(prior^2 + var_models), NOT just prior."""

    # Fake args
    args = MagicMock()
    args.models = ["nbm", "hrrr", "ifs"]
    args.nbm_cycles = [12]
    args.hrrr_cycles = [0, 6, 12, 18]
    args.ifs_cycles = [0, 12]

    # One row: KORD 11-27
    row = E.QuoteRow(
        station_id="KORD", target_date="2026-11-27", bin_id="49-50F",
        hour_key="2026-11-27T13", scan_ts_utc=datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc),
        best_ask=0.30, p_gefs=0.25, tau_hours=12.0,
    )

    settlements = {
        ("KORD", "2026-11-27"): {
            "winning_bin_id": "49-50F",
            "settled_temp_f_exact": 49.5,
        }
    }

    # Both nbm and hrrr available, ifs missing
    init = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    key_ts = init.isoformat()  # "2026-11-27T12:00:00+00:00"
    cache = {
        f"nbm|KORD|2026-11-27|{key_ts}": {"tmax_f": 50.0, "complete": True},
        f"hrrr|KORD|2026-11-27|{key_ts}": {"tmax_f": 52.0, "complete": True},
    }

    # Force select_causal_init to always return init, so all three models have shot
    monkeypatch.setattr(E, "select_causal_init", lambda *_a, **_kw: init)

    out = E.score_rows([row], cache, args, settlements)
    assert len(out) == 1
    r = out[0]

    # nbm=50, hrrr=52 → mu_multi=51.0, var_models=((50-51)^2 + (52-51)^2)/2 = 1.0
    assert r["mu_multi"] == pytest.approx(51.0)
    assert r["var_models"] == pytest.approx(1.0)

    # With prior=2.5, spread=1.0 → sigma = sqrt(6.25 + 1.0) = sqrt(7.25) ≈ 2.6926
    # 2F ladder "49-50F": interval (48.5, 50.5). mu=51 (slightly right of interval center).
    import math as _math
    sigma_25 = _math.sqrt(2.5 ** 2 + 1.0)
    expected_p = E.bin_probability(51.0, sigma_25, "49-50F")
    assert r["p_multi_2.5"] == pytest.approx(expected_p)

    # Single-source nbm: sigma = DEFAULT_SIGMA_PRIOR (2.5 only, no spread)
    expected_single = E.bin_probability(50.0, 2.5, "49-50F")
    assert r["p_nbm"] == pytest.approx(expected_single)

    # ifs unavailable → tmax_ifs=None → p_ifs=None
    assert r["tmax_ifs"] is None
    assert r["p_ifs"] is None


def test_score_rows_single_source_when_only_one_model_available(monkeypatch):
    """len(avail)=1 → var_models=0 → sigma=prior (same as single-source)."""

    args = MagicMock()
    args.models = ["nbm", "hrrr", "ifs"]
    args.nbm_cycles = [12]
    args.hrrr_cycles = [0, 6, 12, 18]
    args.ifs_cycles = [0, 12]

    row = E.QuoteRow(
        station_id="KORD", target_date="2026-11-27", bin_id="49-50F",
        hour_key="2026-11-27T13", scan_ts_utc=datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc),
        best_ask=0.30, p_gefs=0.25, tau_hours=12.0,
    )
    settlements = {
        ("KORD", "2026-11-27"): {"winning_bin_id": "49-50F", "settled_temp_f_exact": 49.5},
    }

    init = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    key_ts = init.isoformat()
    # Only nbm available — hrrr and ifs missing from cache
    cache = {
        f"nbm|KORD|2026-11-27|{key_ts}": {"tmax_f": 50.0, "complete": True},
    }
    monkeypatch.setattr(E, "select_causal_init", lambda *_a, **_kw: init)

    out = E.score_rows([row], cache, args, settlements)
    r = out[0]
    assert r["mu_multi"] == pytest.approx(50.0)
    assert r["var_models"] == 0.0  # single model → no spread

    # Multi-source with single model should equal single-source nbm
    # (sigma = prior only, no spread contribution)
    assert r["p_multi_2.5"] == pytest.approx(r["p_nbm"])


def test_score_rows_returns_all_none_when_no_models_available(monkeypatch):
    args = MagicMock()
    args.models = ["nbm", "hrrr", "ifs"]
    args.nbm_cycles = [12]
    args.hrrr_cycles = [0, 6, 12, 18]
    args.ifs_cycles = [0, 12]

    row = E.QuoteRow(
        station_id="KORD", target_date="2026-11-27", bin_id="49-50F",
        hour_key="2026-11-27T13", scan_ts_utc=datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc),
        best_ask=0.30, p_gefs=0.25, tau_hours=12.0,
    )
    settlements = {
        ("KORD", "2026-11-27"): {"winning_bin_id": "49-50F", "settled_temp_f_exact": 49.5},
    }

    monkeypatch.setattr(E, "select_causal_init", lambda *_a, **_kw: None)

    out = E.score_rows([row], {}, args, settlements)
    r = out[0]
    assert r["mu_multi"] is None
    assert r["p_multi_2.5"] is None
    assert r["p_nbm"] is None
    assert r["y"] == 1  # but y = bin match should still work


def test_score_rows_y_is_binary_indicator():
    """y = 1 iff row.bin_id == winning_bin_id; independent of model availability."""
    args = MagicMock()
    args.models = ["nbm"]
    args.nbm_cycles = [12]
    args.hrrr_cycles = []
    args.ifs_cycles = []

    row_win = E.QuoteRow(
        station_id="KORD", target_date="2026-11-27", bin_id="50-51F",
        hour_key="2026-11-27T13", scan_ts_utc=datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc),
        best_ask=0.30, p_gefs=0.25, tau_hours=12.0,
    )
    row_lose = E.QuoteRow(
        station_id="KORD", target_date="2026-11-27", bin_id="49-50F",
        hour_key="2026-11-27T13", scan_ts_utc=datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc),
        best_ask=0.30, p_gefs=0.25, tau_hours=12.0,
    )
    settlements = {
        ("KORD", "2026-11-27"): {"winning_bin_id": "50-51F", "settled_temp_f_exact": 50.5},
    }

    out = E.score_rows([row_win, row_lose], {}, args, settlements)
    assert out[0]["y"] == 1   # bin match
    assert out[1]["y"] == 0   # no match (but y=0 doesn't mean model wrong, just bin miss)
