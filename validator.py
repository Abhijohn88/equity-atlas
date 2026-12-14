"""Phase 0 (Age & History Completeness) + Phase 1 (Accounting, Scale, Currency & Price) validation gates."""

from dataclasses import dataclass, field
from datetime import date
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

    # Detect internal gaps between the earliest and latest collected years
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


def validate_filing_batch(
    facts: Dict[str, float],
    filing_currency: str,
    expected_currency: str,
    prior_facts: Optional[Dict[str, float]] = None,
) -> ValidationGateResult:
    """Phase 1 Gate: Hard math, scale-jump, and currency checks before promoting to production."""
    errors: List[str] = []
    warnings: List[str] = []

    # 1. Currency lock
    if filing_currency.upper() != expected_currency.upper():
        errors.append(f"CURRENCY_MISMATCH: got {filing_currency}, expected {expected_currency}")

    # 2. Core non-null / non-zero sanity
    assets = facts.get("total_assets", 0.0)
    equity = facts.get("equity", 0.0)
    liabilities = facts.get("total_liabilities")
    revenue = facts.get("revenue", 0.0)

    if assets <= 0:
        errors.append(f"INVALID_ASSETS: total_assets={assets}")

    # 3. Balance Sheet Identity: Assets == Equity + Liabilities (+/- 1.5% rounding tolerance)
    if liabilities is not None and assets > 0:
        rhs = equity + liabilities
        diff_pct = abs(assets - rhs) / assets
        if diff_pct > 0.015:
            errors.append(
                f"BALANCE_SHEET_MISMATCH: assets={assets:.2f} vs equity+liab={rhs:.2f} (diff={diff_pct*100:.2f}%)"
            )
    elif assets > 0 and equity > assets * 1.015:
        errors.append(f"EQUITY_EXCEEDS_ASSETS: equity={equity:.2f} > assets={assets:.2f}")

    # 4. Scale Anomaly Guard (catches 1,000x iXBRL unit/scale bugs against prior verified period)
    if prior_facts:
        for key in ("revenue", "total_assets"):
            curr_val = abs(facts.get(key, 0.0))
            prev_val = abs(prior_facts.get(key, 0.0))
            if curr_val > 0 and prev_val > 0:
                ratio = curr_val / prev_val
                if ratio > 5.0 or ratio < 0.2:
                    errors.append(
                        f"SCALE_ANOMALY_{key.upper()}: current={curr_val:.2f} vs prior={prev_val:.2f} (ratio={ratio:.2f}x)"
                    )

    if revenue <= 0:
        warnings.append("ZERO_OR_NEGATIVE_REVENUE: verify if holding/bank/REIT")

    return ValidationGateResult(
        passed=len(errors) == 0,
        status="VERIFIED" if not errors else "QUARANTINED",
        errors=errors,
        warnings=warnings,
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
