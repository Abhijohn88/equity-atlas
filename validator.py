"""Strict Phase 0 (Existence & History Completeness) + Phase 1 (IFRS 5 Math, Rounding Precision, Conflict & Price) gates."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional


LAUNCH_ELIGIBLE_HISTORY_STATUSES = {
    "COMPLETE_FULL",
    "COMPLETE_YOUNG",
    "VERIFIED_AVAILABLE_2020_PLUS",
}


@dataclass
class HistoryCompletenessResult:
    status: str  # COMPLETE_FULL | COMPLETE_YOUNG | VERIFIED_AVAILABLE_2020_PLUS | INCOMPLETE_BACKFILL | GAP_DETECTED
    expected_years: int
    collected_years: int
    missing_years: List[int] = field(default_factory=list)
    gap_years: List[int] = field(default_factory=list)
    message: str = ""


@dataclass
class ValidationGateResult:
    passed: bool
    status: str  # VERIFIED | QUARANTINED
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def _d(val: float) -> Decimal:
    return Decimal(str(val))


def evaluate_history_completeness(
    ipo_year: Optional[int],
    collected_fiscal_years: List[int],
    target_end_year: int = 2025,
    window_years: int = 10,
    launch_min_start_year: int = 2020,
    fye_month: int = 12,
) -> HistoryCompletenessResult:
    """Phase 0 Gate: Distinguish full 10Y history, young issuers, verified 2020+ launch-ready history, and gaps."""
    unique_years = sorted(set(y for y in collected_fiscal_years if y <= target_end_year))
    if not ipo_year:
        ipo_year = target_end_year - window_years + 1

    window_start = max(ipo_year, target_end_year - window_years + 1)
    expected_seq = list(range(window_start, target_end_year + 1))
    expected_count = len(expected_seq)
    collected_in_window = [y for y in unique_years if y >= window_start]
    missing = [y for y in expected_seq if y not in collected_in_window]

    gaps: List[int] = []
    if len(collected_in_window) >= 2:
        for i in range(1, len(collected_in_window)):
            prev_y, curr_y = collected_in_window[i - 1], collected_in_window[i]
            if curr_y - prev_y > 1:
                gaps.extend(range(prev_y + 1, curr_y))

    is_young = (target_end_year - ipo_year + 1) < 5
    if gaps:
        return HistoryCompletenessResult(
            status="GAP_DETECTED",
            expected_years=expected_count,
            collected_years=len(collected_in_window),
            missing_years=missing,
            gap_years=gaps,
            message=f"Internal fiscal year gap(s): {gaps}. Multi-year CAGR blocked.",
        )

    if not missing:
        status = "COMPLETE_YOUNG" if is_young else "COMPLETE_FULL"
        msg = (
            f"Young issuer ({len(collected_in_window)}/{expected_count} years since {ipo_year} IPO)."
            if is_young
            else f"Full {expected_count}/{expected_count} year history verified."
        )
        return HistoryCompletenessResult(
            status=status,
            expected_years=expected_count,
            collected_years=len(collected_in_window),
            message=msg,
        )

    # Launch-ready tier: continuous verified history from 2020 onwards (or IPO year if later)
    # while pre-2020 PDF/OCR backfill continues in parallel.
    effective_min_start = max(ipo_year, 2021 if fye_month == 6 else launch_min_start_year)
    collected_2020_plus = [y for y in collected_in_window if y >= effective_min_start]
    if collected_2020_plus and len(missing) > 0:
        has_only_pre_2020_missing = all(y < effective_min_start for y in missing)
        if has_only_pre_2020_missing:
            return HistoryCompletenessResult(
                status="VERIFIED_AVAILABLE_2020_PLUS",
                expected_years=expected_count,
                collected_years=len(collected_in_window),
                missing_years=missing,
                message=(
                    f"Verified continuous {min(collected_2020_plus)}-{max(collected_2020_plus)} ESEF history "
                    f"({len(collected_in_window)}/{expected_count} years); pre-2020 backfill pending for {missing}."
                ),
            )

    return HistoryCompletenessResult(
        status="INCOMPLETE_BACKFILL",
        expected_years=expected_count,
        collected_years=len(collected_in_window),
        missing_years=missing,
        message=f"Collected {len(collected_in_window)}/{expected_count} expected years; backfill needed for {missing}.",
    )


def detect_fact_conflicts(
    incoming_exact: Dict[str, float],
    existing_exact: Optional[Dict[str, float]] = None,
    intra_filing_conflicts: Optional[Dict[str, List[float]]] = None,
    cent_tolerance: Decimal = Decimal("0.01"),
) -> List[str]:
    """Zero-conflict policy: if two sources or tags disagree beyond filing precision tolerance, flag conflict."""
    errors: List[str] = []
    if intra_filing_conflicts:
        for key, vals in intra_filing_conflicts.items():
            uniq = sorted(set(round(v, 2) for v in vals))
            if len(uniq) > 1 and (_d(max(uniq)) - _d(min(uniq))) > cent_tolerance:
                errors.append(f"CONFLICT_INTRA_FILING_{key.upper()}: values={uniq}")

    if existing_exact:
        for key, new_val in incoming_exact.items():
            if key in existing_exact:
                diff = abs(_d(new_val) - _d(existing_exact[key]))
                if diff > cent_tolerance:
                    errors.append(
                        f"CONFLICT_CROSS_FILING_{key.upper()}: existing={existing_exact[key]:.2f} vs incoming={new_val:.2f}"
                    )
    return errors


def validate_filing_batch(
    facts_exact: Dict[str, float],
    filing_currency: str,
    expected_currency: str,
    prior_facts: Optional[Dict[str, float]] = None,
    existing_same_period: Optional[Dict[str, float]] = None,
    intra_filing_conflicts: Optional[Dict[str, List[float]]] = None,
    cent_tolerance: Decimal = Decimal("0.01"),
    declared_rounding_unit: Decimal = Decimal("0"),
) -> ValidationGateResult:
    """Phase 1 Gate: IFRS 5 accounting identities, filing-declared rounding precision, conflict check, and currency lock."""
    errors: List[str] = []
    warnings: List[str] = []

    # Account for filing-declared rounding (e.g., thousands rounding allows up to 1.0 unit per term = 1000 EUR).
    # Defaults strictly to 0.01 (cent-exact) when no coarser unit is declared.
    effective_tol = max(cent_tolerance, declared_rounding_unit)

    # 1. Zero-Conflict Gate
    errors.extend(
        detect_fact_conflicts(
            facts_exact,
            existing_exact=existing_same_period,
            intra_filing_conflicts=intra_filing_conflicts,
            cent_tolerance=effective_tol,
        )
    )

    # 2. Strict Currency Lock
    if filing_currency.upper() != expected_currency.upper():
        errors.append(f"CURRENCY_MISMATCH: got {filing_currency}, expected {expected_currency}")

    # 3. Core non-null / positive assets
    assets = _d(facts_exact.get("total_assets", 0.0))
    equity = _d(facts_exact.get("equity", 0.0))
    liabilities_raw = facts_exact.get("total_liabilities")
    revenue = _d(facts_exact.get("revenue", 0.0))

    if assets <= Decimal("0"):
        errors.append(f"INVALID_ASSETS: total_assets={assets}")

    # 4. Balance Sheet Identity: Assets == Equity + Liabilities (within effective precision tolerance)
    nci_eq_raw = facts_exact.get("noncontrolling_equity")
    eq_own_raw = facts_exact.get("equity_owners")
    if nci_eq_raw is not None and eq_own_raw is not None and abs(equity - _d(eq_own_raw)) <= effective_tol:
        equity = _d(eq_own_raw) + _d(nci_eq_raw)
        warnings.append("CONSOLIDATED_EQUITY_RECONCILED_WITH_NCI")
    if liabilities_raw is not None and assets > Decimal("0"):
        rhs = equity + _d(liabilities_raw)
        diff = abs(assets - rhs)
        if diff > effective_tol:
            errors.append(
                f"BALANCE_SHEET_MISMATCH: assets={assets:.2f} vs equity+liab={rhs:.2f} (diff={diff:.2f}, tol={effective_tol:.2f})"
            )
    elif assets > Decimal("0") and equity > assets + effective_tol:
        errors.append(f"EQUITY_EXCEEDS_ASSETS: equity={equity:.2f} > assets={assets:.2f}")

    # 5. Income Statement Identity (IFRS 5 aware):
    # If discontinued operations are reported: continuing_profit + discontinued_operations == net_profit
    # Otherwise fallback to PBT - Tax == Net Profit (or PBT + Tax == Net Profit for signed tax reporting).
    if all(k in facts_exact for k in ("continuing_profit", "discontinued_operations", "net_profit")):
        cont_p = _d(facts_exact["continuing_profit"])
        disc_p = _d(facts_exact["discontinued_operations"])
        net_p = _d(facts_exact["net_profit"])
        if abs((cont_p + disc_p) - net_p) > effective_tol:
            errors.append(
                f"IFRS5_INCOME_IDENTITY_MISMATCH: cont={cont_p:.2f}, disc={disc_p:.2f}, net={net_p:.2f}"
            )
        else:
            warnings.append("IFRS5_DISCONTINUED_OPS_RECONCILED")
    elif all(k in facts_exact for k in ("pbt", "tax_expense", "net_profit")):
        pbt = _d(facts_exact["pbt"])
        tax = _d(facts_exact["tax_expense"])
        net_p = _d(facts_exact["net_profit"])
        nci_p_raw = facts_exact.get("noncontrolling_profit")
        own_p_raw = facts_exact.get("net_profit_owners")
        if nci_p_raw is not None and own_p_raw is not None and abs(net_p - _d(own_p_raw)) <= effective_tol:
            net_p = _d(own_p_raw) + _d(nci_p_raw)
            warnings.append("CONSOLIDATED_NET_PROFIT_RECONCILED_WITH_NCI")
        if abs((pbt - tax) - net_p) > effective_tol and abs((pbt + tax) - net_p) > effective_tol:
            errors.append(f"INCOME_IDENTITY_MISMATCH: pbt={pbt:.2f}, tax={tax:.2f}, net={net_p:.2f}")

    # 6. Scale Anomaly Guard (catches 1,000x unit/scale bugs against prior verified period)
    if prior_facts:
        for key in ("revenue", "total_assets"):
            curr_val = abs(facts_exact.get(key, 0.0))
            prev_val = abs(prior_facts.get(key, 0.0))
            if curr_val > 0 and prev_val > 0:
                ratio = curr_val / prev_val
                if ratio > 5.0 or ratio < 0.2:
                    errors.append(
                        f"SCALE_ANOMALY_{key.upper()}: current={curr_val:.2f} vs prior={prev_val:.2f} (ratio={ratio:.2f}x)"
                    )

    if revenue <= Decimal("0"):
        warnings.append("ZERO_OR_NEGATIVE_REVENUE: verify if holding/bank/REIT")

    return ValidationGateResult(
        passed=len(errors) == 0,
        status="VERIFIED" if not errors else "QUARANTINED",
        errors=errors,
        warnings=warnings,
    )


def evaluate_publish_readiness(
    entity_status: str,
    history_status: str,
    validation_status: str,
) -> bool:
    """Website Gate: publish ACTIVE companies with VERIFIED math and launch-eligible history (full, young, or verified 2020+)."""
    return (
        entity_status.upper() == "ACTIVE"
        and history_status in LAUNCH_ELIGIBLE_HISTORY_STATUSES
        and validation_status == "VERIFIED"
    )


def validate_eod_price(
    close_price: float,
    prev_close: Optional[float],
    price_date: date,
    reference_date: date,
    corporate_action_split: bool = False,
) -> ValidationGateResult:
    """Daily EOD price guard against zero/negative ticks, >35% unverified spikes, and stale feeds."""
    errors: List[str] = []
    warnings: List[str] = []

    if close_price <= 0:
        errors.append(f"INVALID_PRICE: close={close_price}")

    if prev_close and prev_close > 0 and not corporate_action_split:
        pct_move = abs(close_price - prev_close) / prev_close
        if pct_move > 0.35:
            errors.append(
                f"PRICE_SPIKE_GUARD: move={pct_move*100:.1f}% ({prev_close} -> {close_price}) without split flag"
            )

    age_days = (reference_date - price_date).days
    if age_days > 3:
        warnings.append(f"STALE_PRICE: {age_days} days old (last={price_date.isoformat()})")

    return ValidationGateResult(
        passed=len(errors) == 0,
        status="VERIFIED" if not errors else "QUARANTINED",
        errors=errors,
        warnings=warnings,
    )
