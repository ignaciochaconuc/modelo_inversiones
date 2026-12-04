from collections.abc import Iterable
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
import json
from math import isfinite
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from investment_system.core.enums import RiskAction
from investment_system.portfolio.state import AllocationProposal, PortfolioState
from investment_system.risk.rules import RiskLimits

class RiskDecision(BaseModel):
    action: RiskAction
    approved_weights: dict[str, float] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)


class PositionMark(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    units: float = Field(gt=0)
    unit_price: float = Field(gt=0)


class QuantitativeRiskContext(BaseModel):
    """One externally assembled, same-currency snapshot with explicit validity."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    schema_version: Literal["quantitative-risk-context-v1"] = "quantitative-risk-context-v1"
    source_kind: Literal["synthetic_fixture"]
    source_id: str = Field(min_length=1)
    decision_time: AwareDatetime
    available_at: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    portfolio: PortfolioState
    eligible_instruments: tuple[str, ...]
    cash_value: float | None = Field(default=None, ge=0)
    position_marks: dict[str, PositionMark] = Field(default_factory=dict)
    drawdown: float | None = Field(default=None, ge=0, le=1)
    daily_loss: float | None = Field(default=None, ge=0, le=1)
    asset_volatility: dict[str, float] = Field(default_factory=dict)
    event_risk: dict[str, float] = Field(default_factory=dict)


class RiskCheck(BaseModel):
    rule: str
    status: Literal["pass", "violation", "unknown", "adjusted"]
    detail: str


class QuantitativeRiskDecision(RiskDecision):
    policy_version: Literal["quantitative-risk-policy-v1"] = "quantitative-risk-policy-v1"
    approved_cash_weight: float | None = None
    checks: list[RiskCheck]
    inputs: dict
    fingerprint: str


def _number(value: float) -> Fraction:
    return Fraction(str(value))


def _aware(value: datetime) -> bool:
    return value.utcoffset() is not None


def _balanced(weights: Iterable[float], cash: float) -> bool:
    numbers = [*weights, cash]
    return (
        all(isfinite(value) and 0 <= value <= 1 for value in numbers)
        and sum(map(_number, numbers)) == 1
    )


def _audit_input(model: BaseModel) -> dict:
    # Preserve invalid legacy float inputs distinctly in strictly valid JSON.
    def encode(value):
        if isinstance(value, float) and not isfinite(value):
            return str(value)
        if isinstance(value, dict):
            return {key: encode(item) for key, item in sorted(value.items())}
        if isinstance(value, (list, tuple)):
            return [encode(item) for item in value]
        return value

    return encode(model.model_dump(mode="json"))

class RiskManager:
    """Independent authority; execution accepts only its approved weights."""
    def __init__(self, limits: RiskLimits) -> None:
        self.limits = limits
    def evaluate(self, proposal: AllocationProposal) -> RiskDecision:
        reasons: list[str] = []
        if any(weight < 0 for weight in proposal.weights.values()) and self.limits.long_only:
            return RiskDecision(action=RiskAction.BLOCK, reasons=["short positions are forbidden"])
        positive = {ticker: weight for ticker, weight in proposal.weights.items() if weight > 0}
        if len(positive) > self.limits.max_positions:
            return RiskDecision(action=RiskAction.BLOCK, reasons=["maximum number of positions exceeded"])
        capped = {ticker: min(weight, self.limits.max_position_weight) for ticker, weight in positive.items()}
        if capped != positive:
            reasons.append("one or more positions were capped")
        exposure = sum(capped.values())
        if exposure > self.limits.max_portfolio_exposure:
            return RiskDecision(action=RiskAction.BLOCK, reasons=["maximum portfolio exposure exceeded"])
        action = RiskAction.REDUCE if reasons else RiskAction.APPROVE
        return RiskDecision(action=action, approved_weights=capped, reasons=reasons)

    def evaluate_mvp(
        self, proposal: AllocationProposal, context: QuantitativeRiskContext
    ) -> QuantitativeRiskDecision:
        """Evaluate an offline absolute allocation against a quantitative snapshot."""
        limits = self.limits
        checks: list[RiskCheck] = []

        def require(rule: str, condition: bool, failure: str) -> None:
            checks.append(RiskCheck(rule=rule, status="pass" if condition else "violation",
                                    detail="satisfied" if condition else failure))

        def unknown(rule: str, detail: str) -> None:
            checks.append(RiskCheck(rule=rule, status="unknown", detail=detail))

        def limit(rule: str, value: float | None, maximum: float, *, fraction: bool) -> None:
            if value is None:
                unknown(rule, "measurement_missing")
            else:
                valid = isfinite(value) and value >= 0 and (not fraction or value <= 1)
                require(rule, valid and value <= maximum,
                        "limit_exceeded" if valid else "invalid_measurement")

        state = context.portfolio
        decision_time = context.decision_time
        require("policy_scope", limits.long_only and not limits.leverage_allowed,
                "only_unleveraged_long_only_supported")
        require("proposal_time", _aware(proposal.generated_at) and proposal.generated_at <= decision_time,
                "proposal_time_naive_or_future")
        require("portfolio_time",
                _aware(state.as_of) and _aware(proposal.generated_at)
                and state.as_of <= proposal.generated_at <= decision_time,
                "portfolio_snapshot_not_eligible_for_proposal")
        if context.available_at is None or context.valid_until is None:
            unknown("snapshot_validity", "availability_or_expiry_missing")
        elif not (_aware(state.as_of) and state.as_of <= context.available_at <= decision_time):
            require("snapshot_validity", False, "future_or_inconsistent_availability")
        elif context.valid_until <= decision_time:
            unknown("snapshot_validity", "snapshot_expired")
        else:
            require("snapshot_validity", True, "")
        snapshot_usable = checks[-1].status == "pass"
        require("volatility_limit", limits.max_asset_volatility is None
                or (isfinite(limits.max_asset_volatility) and limits.max_asset_volatility >= 0),
                "invalid_volatility_limit")

        current_ids = [position.ticker for position in state.positions]
        universe = set(context.eligible_instruments)
        require("instrument_identity", all(ticker and ticker == ticker.strip() for ticker in universe)
                and (set(current_ids) | set(proposal.weights)) <= universe,
                "unknown_or_invalid_instrument")
        require("unique_instruments", len(current_ids) == len(set(current_ids))
                and len(context.eligible_instruments) == len(universe), "duplicate_instrument")
        require("position_marks_scope", set(context.position_marks) <= set(current_ids),
                "mark_without_position")
        current_balanced = _balanced((position.weight for position in state.positions), state.cash_weight)
        require("current_balance", current_balanced, "invalid_weights_or_cash_balance")
        proposal_balanced = _balanced(proposal.weights.values(), proposal.cash_weight)
        require("proposal_balance", proposal_balanced, "invalid_weights_or_cash_balance")
        require("long_only", all(weight >= 0 for weight in proposal.weights.values()), "negative_exposure")

        if context.cash_value is None or not set(current_ids) <= context.position_marks.keys():
            unknown("unit_reconciliation", "cash_value_or_position_mark_missing")
        else:
            values = {
                ticker: _number(mark.units) * _number(mark.unit_price)
                for ticker, mark in context.position_marks.items()
            }
            nav = _number(context.cash_value) + sum(values.values())
            require(
                "unit_reconciliation",
                nav > 0 and float(_number(context.cash_value) / nav) == state.cash_weight
                and all(isfinite(position.market_value)
                        and values[position.ticker] == _number(position.market_value)
                        and float(values[position.ticker] / nav) == position.weight
                        for position in state.positions),
                "units_prices_values_or_cash_inconsistent",
            )

        weights: dict[str, float] = {}
        cash = None
        if proposal_balanced:
            positive = {ticker: weight for ticker, weight in sorted(proposal.weights.items()) if weight > 0}
            require("position_count", len(positive) <= limits.max_positions, "position_count_exceeded")
            weights = {ticker: min(weight, limits.max_position_weight) for ticker, weight in positive.items()}
            capped = weights != positive
            checks.append(RiskCheck(rule="position_weight", status="adjusted" if capped else "pass",
                                    detail="cap_excess_to_cash" if capped else "satisfied"))
            exposure = sum(map(_number, weights.values()))
            residual = 1 - exposure
            cash = float(residual)
            require("aggregate_exposure", exposure <= _number(limits.max_portfolio_exposure),
                    "aggregate_exposure_exceeded")
            require("minimum_cash", residual >= _number(limits.minimum_cash_weight),
                    "minimum_cash_not_met")
            require("approved_balance", _number(cash) == residual, "cash_not_representable")
            for ticker in weights:
                limit(f"event_risk:{ticker}",
                      context.event_risk.get(ticker) if snapshot_usable else None, limits.max_event_risk,
                      fraction=True)
                if limits.max_asset_volatility is not None:
                    limit(f"asset_volatility:{ticker}",
                          context.asset_volatility.get(ticker) if snapshot_usable else None,
                          limits.max_asset_volatility, fraction=False)

        limit("drawdown", context.drawdown if snapshot_usable else None, limits.max_drawdown, fraction=True)
        limit("daily_loss", context.daily_loss if snapshot_usable else None, limits.max_daily_loss, fraction=True)

        blocked = any(check.status in {"violation", "unknown"} for check in checks)
        adjusted = any(check.status == "adjusted" for check in checks)
        action = RiskAction.BLOCK if blocked else RiskAction.REDUCE if adjusted else RiskAction.APPROVE
        inputs = {"proposal": _audit_input(proposal), "context": _audit_input(context),
                  "limits": _audit_input(limits)}
        decision = QuantitativeRiskDecision(
            action=action, approved_weights={} if blocked else weights,
            approved_cash_weight=None if blocked else cash, checks=checks, inputs=inputs,
            reasons=[f"{check.rule}: {check.detail}" for check in checks if check.status != "pass"],
            fingerprint="",
        )
        payload = decision.model_dump(mode="json", exclude={"fingerprint"})
        decision.fingerprint = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                                 allow_nan=False).encode()).hexdigest()
        return decision
