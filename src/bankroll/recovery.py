"""Read-only M7 audit-log recovery for `BankrollAccountManager` and `open_claims`."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, Optional, Set, Tuple

from src.audit.p10_reader import (
    P10Query,
    _iter_date_dirs,
    _open_jsonl_readonly,
    _resolve_stream_file,
    read_verified_jsonl_file,
)
from src.audit.p19_events import ExecutionMode

if TYPE_CHECKING:
    from src.settlement.m9_settler import MarketPositionClaim

_ZERO = Decimal("0")


@dataclass(frozen=True)
class RecoveredAuditState:
    """Recovered pre-restart state built purely read-only from `data/audit_logs/<MODE>/`."""

    seen_p17_ids: Set[str]
    settled_p9_keys: Set[Tuple[str, str, str]]
    open_claims: Dict[Tuple[str, str, str], Dict[str, MarketPositionClaim]]
    open_held_by_market: Dict[Tuple[str, str], Decimal]
    open_fee_by_market: Dict[Tuple[str, str], Decimal]
    total_fee_paid_usd: Decimal
    realized_pnl_by_station: Dict[str, Decimal]
    settled_attempt_ids: Set[str]
    settled_p15_ids: Dict[str, Decimal]
    tier_pool_usd: Optional[Decimal]
    light_status: Optional[str]
    settled_fee_by_station: Dict[str, Decimal] = field(default_factory=dict)
    net_realized_pnl_by_station: Dict[str, Decimal] = field(default_factory=dict)
    seen_decision_ids: Set[str] = field(default_factory=set)
    seen_attempt_ids: Set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _P9RecoveryIndex:
    by_decision: Dict[str, Dict[str, Any]]
    by_market: Dict[Tuple[str, str, str, str], Dict[str, Any]]
    fallback_by_day: Dict[Tuple[str, str, str], Dict[str, Any]]
    settled_day_keys: Set[Tuple[str, str, str]]


def _to_dec(val: Any) -> Decimal:
    if val is None or val == "":
        return _ZERO
    return Decimal(str(val))


def _index_p9_record(idx: _P9RecoveryIndex, rec: Dict[str, Any]) -> None:
    dkey = (str(rec["station_id"]), str(rec["target_date"]), str(rec["target_type"]))
    idx.settled_day_keys.add(dkey)
    mkt_id = str(rec.get("market_id") or "")
    if mkt_id:
        idx.by_market[(*dkey, mkt_id)] = rec
    if mkt_id.startswith("p9-"):
        idx.fallback_by_day[dkey] = rec
    for did in rec.get("settled_decision_ids") or ():
        if did:
            idx.by_decision[str(did)] = rec


def _find_p9_record(
    idx: _P9RecoveryIndex, decision_id: str, mkey: Tuple[str, str, str], market_id: str
) -> Optional[Dict[str, Any]]:
    return (
        idx.by_decision.get(decision_id)
        or idx.by_market.get((*mkey, market_id))
        or idx.fallback_by_day.get(mkey)
    )


def _scan_p17_p9_p19(
    date_dirs: Iterable[Path], *, execution_mode: ExecutionMode
) -> Tuple[Set[str], _P9RecoveryIndex, Optional[Decimal], Optional[str]]:
    seen_p17: Set[str] = set()
    p9_idx = _P9RecoveryIndex({}, {}, {}, set())
    tier_pool: Optional[Decimal] = None
    light: Optional[str] = None
    for ddir in date_dirs:
        for r in read_verified_jsonl_file(_resolve_stream_file(ddir, "p17_forecast_snapshots.jsonl"), verify_sha256=False).records:
            if r.get("execution_mode") == execution_mode and r.get("forecast_id"):
                seen_p17.add(str(r["forecast_id"]))
        for r in read_verified_jsonl_file(_resolve_stream_file(ddir, "p9_settlement_truths.jsonl"), verify_sha256=False).records:
            if r.get("execution_mode") == execution_mode:
                _index_p9_record(p9_idx, r)
        for r in read_verified_jsonl_file(_resolve_stream_file(ddir, "p19_capital_events.jsonl"), verify_sha256=False).records:
            if r.get("execution_mode") != execution_mode:
                continue
            if r.get("event_type") == "TIER_STEP_UP" and r.get("tier_pool_usd") is not None:
                tier_pool = _to_dec(r["tier_pool_usd"])
            if r.get("event_type") == "LIGHT_LEVEL_APPLIED" and r.get("light_status"):
                light = str(r["light_status"])
    return seen_p17, p9_idx, tier_pool, light


def _load_p3_attempts_and_ids(
    date_dirs: Iterable[Path], *, execution_mode: ExecutionMode
) -> Tuple[Dict[str, Dict[str, Any]], Set[str], Set[str]]:
    by_attempt: Dict[str, Dict[str, Any]] = {}
    seen_attempts: Set[str] = set()
    seen_decisions: Set[str] = set()
    for ddir in date_dirs:
        path = _resolve_stream_file(ddir, "p3_execution_attempts.jsonl")
        for r in read_verified_jsonl_file(path, verify_sha256=False).records:
            if r.get("execution_mode") != execution_mode or r.get("schema_version") == "p3.gateway.v1":
                continue
            aid, did = r.get("attempt_id"), r.get("decision_id")
            if aid:
                seen_attempts.add(str(aid))
            if did:
                seen_decisions.add(str(did))
            if _to_dec(r.get("filled_shares")) > _ZERO and aid:
                by_attempt[str(aid)] = r
    return by_attempt, seen_attempts, seen_decisions


def _stream_p1_metadata_and_ordered_ids(
    date_dirs: Iterable[Path], target_decision_ids: Set[str]
) -> Tuple[Dict[str, Tuple[str, str, str, str, str]], Set[str]]:
    meta: Dict[str, Tuple[str, str, str, str, str]] = {}
    ordered_ids: Set[str] = set()
    for ddir in date_dirs:
        path = _resolve_stream_file(ddir, "p1_scan_decisions.jsonl")
        if not path.exists():
            continue
        with _open_jsonl_readonly(path) as fh:
            for raw in fh:
                if not raw.endswith("\n") or not raw.strip():
                    continue
                is_ordered = '"ORDERED"' in raw
                if not is_ordered and (len(meta) == len(target_decision_ids) or not target_decision_ids):
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                did = str(obj.get("decision_id") or "")
                if obj.get("decision_outcome") == "ORDERED" and did:
                    ordered_ids.add(did)
                if did in target_decision_ids:
                    meta[did] = (
                        str(obj.get("station_id") or ""), str(obj.get("target_date") or ""),
                        str(obj.get("target_type") or "TMAX"), str(obj.get("market_id") or ""),
                        str(obj.get("bin_id") or ""),
                    )
    return meta, ordered_ids


def _accumulate_claim(
    open_claims: Dict[Tuple[str, str, str], Dict[str, MarketPositionClaim]],
    mkey: Tuple[str, str, str],
    market_id: str,
    bin_id: str,
    shares: Decimal,
    cost: Decimal,
    decision_id: Optional[str] = None,
) -> None:
    from src.settlement.m9_settler import MarketPositionClaim

    bucket = open_claims.setdefault(mkey, {})
    prev = bucket.get(market_id)
    raw_ids = list(prev.decision_ids if prev else ())
    if decision_id and decision_id in raw_ids:
        return
    new_shares = shares + (prev.held_shares if prev else _ZERO)
    new_cost = cost + (prev.cost_basis_usd or _ZERO if prev else _ZERO)
    if decision_id:
        raw_ids.append(decision_id)
    bucket[market_id] = MarketPositionClaim(market_id, bin_id, new_shares, new_cost, decision_ids=tuple(raw_ids))


def recover_bankroll_and_claims_from_audit(
    audit_root: Path, *, execution_mode: ExecutionMode = "PAPER"
) -> RecoveredAuditState:
    """Reconstruct open claims, held cost basis, cumulative fees, and realized PnL from M7 logs."""
    date_dirs = _iter_date_dirs(Path(audit_root) / execution_mode, P10Query(execution_mode=execution_mode))
    seen_p17, p9_idx, tier_pool, light = _scan_p17_p9_p19(date_dirs, execution_mode=execution_mode)
    filled_attempts, seen_atts, p3_decs = _load_p3_attempts_and_ids(date_dirs, execution_mode=execution_mode)
    dec_ids = {str(r.get("decision_id")) for r in filled_attempts.values() if r.get("decision_id")}
    p1_meta, ordered_decs = _stream_p1_metadata_and_ordered_ids(date_dirs, dec_ids)
    open_claims: Dict[Tuple[str, str, str], Dict[str, MarketPositionClaim]] = {}
    open_held, open_fee, pnl_st, fee_st, net_st, p15_ids, tot_fee = {}, {}, {}, {}, {}, {}, _ZERO
    for att in filled_attempts.values():
        did = str(att.get("decision_id") or "")
        info = p1_meta.get(did)
        if info is None:
            continue
        st_id, t_date, t_type, mkt_id, bin_id = info
        shares, filled_usd, fee_usd = _to_dec(att.get("filled_shares")), _to_dec(att.get("filled_usd")), _to_dec(att.get("fee_paid_usd"))
        tot_fee += fee_usd
        mkey = (st_id, t_date, t_type)
        p9 = _find_p9_record(p9_idx, did, mkey, mkt_id)
        if p9 is not None:
            pnl = (shares if bin_id == p9.get("winning_bin_id") else _ZERO) - filled_usd
            pnl_st[st_id] = pnl_st.get(st_id, _ZERO) + pnl
            fee_st[st_id] = fee_st.get(st_id, _ZERO) + fee_usd
            net_st[st_id] = net_st.get(st_id, _ZERO) + (pnl - fee_usd)
            if p9.get("settlement_id"):
                sid = str(p9["settlement_id"])
                p15_ids[sid] = p15_ids.get(sid, _ZERO) + pnl
        else:
            mk = (st_id, mkt_id)
            open_held[mk] = open_held.get(mk, _ZERO) + filled_usd
            open_fee[mk] = open_fee.get(mk, _ZERO) + fee_usd
            _accumulate_claim(open_claims, mkey, mkt_id, bin_id, shares, filled_usd, decision_id=did)
    return RecoveredAuditState(
        seen_p17_ids=seen_p17, settled_p9_keys=p9_idx.settled_day_keys, open_claims=open_claims,
        open_held_by_market=open_held, open_fee_by_market=open_fee, total_fee_paid_usd=tot_fee,
        realized_pnl_by_station=pnl_st, settled_attempt_ids=set(filled_attempts.keys()),
        settled_p15_ids=p15_ids, tier_pool_usd=tier_pool, light_status=light,
        settled_fee_by_station=fee_st, net_realized_pnl_by_station=net_st,
        seen_decision_ids=(p3_decs | ordered_decs), seen_attempt_ids=seen_atts,
    )
