"""Coordinate a synthetic allocation and its independent risk review in memory."""

from datetime import datetime
from hashlib import sha256
import json
from math import isfinite
from typing import Literal

from pydantic import BaseModel, ConfigDict

from investment_system.portfolio.optimizer import (
    AllocationResult,
    SyntheticAllocationRequest,
    SyntheticPortfolioOptimizer,
)
from investment_system.risk.manager import QuantitativeRiskContext, QuantitativeRiskDecision, RiskManager
from investment_system.risk.rules import RiskLimits


class OfflineAllocationFixture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["offline-allocation-fixture-v1"] = "offline-allocation-fixture-v1"
    allocation: SyntheticAllocationRequest
    risk_context: QuantitativeRiskContext
    risk_limits: RiskLimits


def _json_values(value):
    """Keep invalid legacy numeric inputs distinguishable in valid audit JSON."""
    if isinstance(value, dict):
        return {key: _json_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_values(item) for item in value]
    if isinstance(value, float) and not isfinite(value):
        return str(value)
    return value


def _fingerprint(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


class OfflineAllocationAudit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["offline-allocation-audit-v1"] = "offline-allocation-audit-v1"
    status: Literal["input_rejected", "no_proposal", "risk_audited"]
    cutoff: datetime
    optimizer_id: Literal["SyntheticPortfolioOptimizer"] = "SyntheticPortfolioOptimizer"
    optimizer_result_version: Literal["synthetic-allocation-result-v1"] = "synthetic-allocation-result-v1"
    risk_policy_version: Literal["quantitative-risk-policy-v1"] = "quantitative-risk-policy-v1"
    inputs: dict
    input_fingerprint: str
    validations: dict[str, bool]
    reasons: tuple[str, ...]
    optimizer: AllocationResult | None
    proposal_fingerprint: str | None
    risk: QuantitativeRiskDecision | None
    fingerprint: str

    def verify_fingerprints(self) -> bool:
        """Check content digests, not authenticity or external anchoring."""
        proposal = self.optimizer.proposal if self.optimizer is not None else None
        try:
            return (
                self.input_fingerprint == _fingerprint(self.inputs)
                and self.proposal_fingerprint == (
                    _fingerprint(proposal.model_dump(mode="json")) if proposal is not None else None
                )
                and all(
                    record.fingerprint == _fingerprint(record.model_dump(mode="json", exclude={"fingerprint"}))
                    for record in (self.optimizer, self.risk) if record is not None
                )
                and self.fingerprint == _fingerprint(self.model_dump(mode="json", exclude={"fingerprint"}))
            )
        except (TypeError, ValueError):
            return False


def _context_checks(fixture: OfflineAllocationFixture) -> dict[str, bool]:
    allocation, risk = fixture.allocation, fixture.risk_context
    cutoff = allocation.decision_time
    return {
        "shared_cutoff": cutoff == risk.decision_time,
        "shared_portfolio": allocation.current == risk.portfolio,
        "shared_universe": allocation.universe == risk.eligible_instruments,
        "shared_declared_cash": risk.cash_value is None or allocation.cash_value == risk.cash_value,
        "risk_timestamps_present": risk.available_at is not None and risk.valid_until is not None,
        "risk_snapshot_available": risk.available_at is not None and risk.portfolio.as_of.utcoffset() is not None
        and risk.portfolio.as_of <= risk.available_at <= cutoff,
        "risk_snapshot_unexpired": risk.valid_until is not None and cutoff < risk.valid_until,
    }


def run_offline_allocation(fixture: OfflineAllocationFixture) -> OfflineAllocationAudit:
    """Validate the shared context, then delegate optimization and risk in that order."""
    # Revalidate nested versions and provenance, including fixtures edited after construction.
    fixture = OfflineAllocationFixture.model_validate(fixture.model_dump())
    fixture.allocation.universe = tuple(sorted(fixture.allocation.universe))
    fixture.risk_context.eligible_instruments = tuple(sorted(fixture.risk_context.eligible_instruments))
    fixture.allocation.forecasts = tuple(sorted(fixture.allocation.forecasts, key=lambda item: item.ticker))
    for portfolio in (fixture.allocation.current, fixture.risk_context.portfolio):
        portfolio.positions.sort(key=lambda position: position.ticker)

    inputs = _json_values(fixture.model_dump(mode="json"))
    checks = _context_checks(fixture)
    reasons = tuple(check for check, passed in checks.items() if not passed)
    optimizer = None
    risk = None
    proposal_fingerprint = None
    status = "input_rejected"
    if not reasons:
        optimizer = SyntheticPortfolioOptimizer().optimize(fixture.allocation)
        status = "no_proposal"
        reasons = optimizer.reasons
        if optimizer.proposal is not None:
            proposal_fingerprint = _fingerprint(optimizer.proposal.model_dump(mode="json"))
            risk = RiskManager(fixture.risk_limits).evaluate_mvp(optimizer.proposal, fixture.risk_context)
            status = "risk_audited"
            reasons = tuple(risk.reasons)

    audit = OfflineAllocationAudit(
        status=status, cutoff=fixture.allocation.decision_time, inputs=inputs,
        input_fingerprint=_fingerprint(inputs), validations=checks, reasons=reasons,
        optimizer=optimizer, proposal_fingerprint=proposal_fingerprint, risk=risk, fingerprint="",
    )
    audit.fingerprint = _fingerprint(audit.model_dump(mode="json", exclude={"fingerprint"}))
    return audit
