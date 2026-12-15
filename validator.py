"""Strict Phase 0 (Existence & History Completeness) + Phase 1 (Cent-Exact Math, Conflict & Price) gates."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional


@dataclass
class HistoryCompletenessResult:
    status: str  # COMPLETE_FULL | COMPLETE_YOUNG | INCOMPLETE_BACKFILL | GAP_DETECTED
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
) -> HistoryCompletenessResult:
    """Phase 0 Gate: Distinguish a young company from an older company missing historical filings."""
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

    if missing:
        return HistoryCompletenessResult(
            status="INCOMPLETE_BACKFILL",
            expected_years=expected_count,
            collected_years=len(collected_in_window),
            missing_years=missing,
            message=f"Collected {len(collected_in_window)}/{expected_count} expected years; backfill needed for {missing}.",
        )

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


def detect_fact_conflicts(
    incoming_exact: Dict[str, float],
    existing_exact: Optional[Dict[str, float]] = None,
    intra_filing_conflicts: Optional[Dict[str, List[float]]] = None,
    cent_tolerance: Decimal = Decimal("0.01"),
) -> List[str]:
    """Zero-conflict policy: if two sources or tags disagree by > 1 cent, the data is invalid."""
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
) -> ValidationGateResult:
    """Phase 1 Gate: Cent-exact accounting identities, zero-conflict check, scale guard, and currency lock."""
    errors: List[str] = []
    warnings: List[str] = []

    errors.extend(
        detect_fact_conflicts(
            facts_exact,
            existing_exact=existing_same_period,
            intra_filing_conflicts=intra_filing_conflicts,
            cent_tolerance=cent_tolerance,
        )
    )

    if filing_currency.upper() != expected_currency.upper():
        errors.append(f"CURRENCY_MISMATCH: got {filing_currency}, expected {expected_currency}")

    assets = _d(facts_exact.get("total_assets", 0.0))
    equity = _d(facts_exact.get("equity", 0.0))
    liabilities_raw = facts_exact.get("total_liabilities")
    revenue = _d(facts_exact.get("revenue", 0.0))

    if assets <= Decimal("0"):
        errors.append(f"INVALID_ASSETS: total_assets={assets}")

    if liabilities_raw is not None and assets > Decimal("0"):
        rhs = equity + _d(liabilities_raw)
        diff = abs(assets - rhs)
        if diff > cent_tolerance:
            errors.append(
                f"BALANCE_SHEET_MISMATCH: assets={assets:.2f} vs equity+liab={rhs:.2f} (diff={diff:.2f})"
            )
    elif assets > Decimal("0") and equity > assets + cent_tolerance:
        errors.append(f"EQUITY_EXCEEDS_ASSETS: equity={equity:.2f} > assets={assets:.2f}")

    if all(k in facts_exact for k in ("pbt", "tax_expense", "net_profit")):
        pbt = _d(facts_exact["pbt"])
        tax = _d(facts_exact["tax_expense"])
        net_p = _d(facts_exact["net_profit"])
        if abs((pbt - tax) - net_p) > cent_tolerance and abs((pbt + tax) - net_p) > cent_tolerance:
            errors.append(f"INCOME_IDENTITY_MISMATCH: pbt={pbt:.2f}, tax={tax:.2f}, net={net_p:.2f}")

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
    """Strict Website Gate: only publish ACTIVE companies with COMPLETE history and VERIFIED cent-exact math."""
    return (
        entity_status.upper() == "ACTIVE"
        and history_status in {"COMPLETE_FULL", "COMPLETE_YOUNG"}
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
