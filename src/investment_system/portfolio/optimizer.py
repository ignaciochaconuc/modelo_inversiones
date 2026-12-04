from abc import ABC, abstractmethod
from fractions import Fraction
from hashlib import sha256
import json
from math import isfinite
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from investment_system.portfolio.state import AllocationProposal, AssetForecast, PortfolioState

class BasePortfolioOptimizer(ABC):
    """Future objective: return - risk_aversion*risk - transaction costs."""
    @abstractmethod
    def optimize(self, forecasts: list[AssetForecast], current: PortfolioState) -> AllocationProposal: ...


class _FixtureContract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SyntheticForecast(AssetForecast):
    """Fractional return and risk on a common forecast horizon."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    schema_version: Literal["synthetic-allocation-forecast-v1"] = "synthetic-allocation-forecast-v1"
    source_kind: Literal["synthetic_fixture"]
    source_id: str = Field(min_length=1)
    observed_at: AwareDatetime
    available_at: AwareDatetime
    valid_until: AwareDatetime
    horizon_sessions: int = Field(gt=0)


class AllocationPolicy(_FixtureContract):
    policy_version: Literal["synthetic-long-cash-return-v1"] = "synthetic-long-cash-return-v1"
    max_position_weight: float = Field(gt=0, le=1)
    instrument_caps: dict[str, float] = Field(default_factory=dict)
    max_positions: int = Field(ge=0)
    max_portfolio_exposure: float = Field(ge=0, le=1)
    minimum_cash_weight: float = Field(ge=0, le=1)
    target_exposure: float | None = Field(default=None, ge=0, le=1)


class SyntheticAllocationRequest(_FixtureContract):
    schema_version: Literal["synthetic-allocation-request-v1"] = "synthetic-allocation-request-v1"
    source_kind: Literal["synthetic_fixture"]
    source_id: str = Field(min_length=1)
    universe: tuple[str, ...]
    forecasts: tuple[SyntheticForecast, ...]
    current: PortfolioState
    cash_value: float = Field(ge=0)
    decision_time: AwareDatetime
    portfolio_available_at: AwareDatetime
    portfolio_valid_until: AwareDatetime
    policy: AllocationPolicy


class AllocationResult(_FixtureContract):
    schema_version: Literal["synthetic-allocation-result-v1"] = "synthetic-allocation-result-v1"
    status: Literal["feasible", "infeasible", "invalid_input", "unrepresentable"]
    proposal: AllocationProposal | None
    objective: Literal["maximize_weighted_synthetic_return"] = "maximize_weighted_synthetic_return"
    applied_constraints: tuple[str, ...]
    binding_constraints: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    inputs: dict
    fingerprint: str


def _fraction(value: float) -> Fraction:
    return Fraction(str(value))


def _canonical_inputs(request: SyntheticAllocationRequest) -> dict:
    # Preserve malformed legacy floats as strings so the failure remains hashable.
    payload = request.model_dump(mode="json")
    payload["universe"].sort()
    for records in (payload["forecasts"], payload["current"]["positions"]):
        records.sort(key=lambda record: json.dumps(record, sort_keys=True))

    def finite_json(value):
        if isinstance(value, float) and not isfinite(value):
            return str(value)
        if isinstance(value, dict):
            return {key: finite_json(item) for key, item in value.items()}
        if isinstance(value, list):
            return [finite_json(item) for item in value]
        return value

    return finite_json(payload)


def _input_errors(request: SyntheticAllocationRequest) -> tuple[str, ...]:
    universe = set(request.universe)
    forecasts = {forecast.ticker: forecast for forecast in request.forecasts}
    positions = request.current.positions
    held = {position.ticker for position in positions}
    errors = []
    if any(not name or name.strip() != name for name in universe):
        errors.append("invalid_instrument_identity")
    if (len(universe) != len(request.universe) or len(forecasts) != len(request.forecasts)
            or len(held) != len(positions)):
        errors.append("duplicate_instrument")
    if not (forecasts.keys() | held | request.policy.instrument_caps.keys()) <= universe:
        errors.append("instrument_outside_universe")
    errors.extend(f"missing_forecast:{ticker}" for ticker in sorted(universe - forecasts.keys()))
    for ticker, forecast in sorted(forecasts.items()):
        if not forecast.observed_at <= forecast.available_at <= request.decision_time:
            errors.append(f"forecast_not_available:{ticker}")
        elif forecast.valid_until <= request.decision_time:
            errors.append(f"expired_forecast:{ticker}")
    if len({forecast.horizon_sessions for forecast in request.forecasts}) > 1:
        errors.append("mixed_forecast_horizons")
    if any(not isfinite(cap) or not 0 <= cap <= 1 for cap in request.policy.instrument_caps.values()):
        errors.append("invalid_instrument_cap")
    if (request.current.as_of.utcoffset() is None
            or not request.current.as_of <= request.portfolio_available_at <= request.decision_time):
        errors.append("portfolio_not_available")
    if request.portfolio_valid_until <= request.decision_time:
        errors.append("expired_portfolio")
    if any(not isfinite(position.market_value) for position in positions):
        errors.append("nonfinite_market_value")
    else:
        values = [_fraction(position.market_value) for position in positions]
        weights = [_fraction(position.weight) for position in positions]
        cash = _fraction(request.cash_value)
        nav = sum(values, cash)
        if (nav <= 0 or sum(weights, _fraction(request.current.cash_weight)) != 1
                or float(cash / nav) != request.current.cash_weight
                or any(float(value / nav) != position.weight for position, value in zip(positions, values))):
            errors.append("portfolio_cash_or_weights_not_reconciled")
    return tuple(errors)


class SyntheticPortfolioOptimizer:
    """Offline fixture optimizer with a versioned request and auditable result."""

    def optimize(self, request: SyntheticAllocationRequest) -> AllocationResult:
        policy = request.policy
        applied = (
            "long_only", "budget_identity", "instrument_caps", "max_positions",
            "max_portfolio_exposure", "minimum_cash_weight",
        )
        if policy.target_exposure is not None:
            applied += ("target_exposure",)

        def result(status, *, reasons=(), proposal=None, binding=()):
            record = AllocationResult(
                status=status, proposal=proposal, reasons=reasons,
                applied_constraints=applied, binding_constraints=binding,
                inputs=_canonical_inputs(request), fingerprint="",
            )
            canonical = json.dumps(record.model_dump(mode="json", exclude={"fingerprint"}),
                                   sort_keys=True, separators=(",", ":"), allow_nan=False)
            record.fingerprint = sha256(canonical.encode("utf-8")).hexdigest()
            return record

        errors = _input_errors(request)
        if errors:
            return result("invalid_input", reasons=errors)

        caps = {
            ticker: _fraction(min(policy.max_position_weight,
                                  policy.instrument_caps.get(ticker, policy.max_position_weight)))
            for ticker in request.universe
        }
        returns = {forecast.ticker: _fraction(forecast.expected_return) for forecast in request.forecasts}
        exposure_limit = min(_fraction(policy.max_portfolio_exposure), 1 - _fraction(policy.minimum_cash_weight))
        target = None if policy.target_exposure is None else _fraction(policy.target_exposure)
        if target is not None and target > exposure_limit:
            return result("infeasible", reasons=("target_exceeds_cash_or_exposure_limit",))

        # Per-instrument caps plus a cardinality limit would make simple sorting
        # insufficient. This policy supports caps with nonbinding cardinality,
        # or uniform positive caps when cardinality can bind.
        positive_caps = [cap for cap in caps.values() if cap > 0]
        capacity = sum(sorted(positive_caps, reverse=True)[:policy.max_positions])
        if target is not None and target > capacity:
            return result("infeasible", reasons=("target_exceeds_position_capacity",))
        budget = exposure_limit if target is None else target
        ranked = sorted((ticker for ticker in caps if caps[ticker] and
                         (target is not None or returns[ticker] > 0)),
                        key=lambda ticker: (-returns[ticker], ticker))
        if (0 < policy.max_positions < len(ranked)
                and len({caps[ticker] for ticker in ranked}) > 1
                and sum((caps[ticker] for ticker in ranked[:policy.max_positions])) < budget):
            return result("invalid_input", reasons=("heterogeneous_caps_with_binding_cardinality_unsupported",))

        remaining = budget
        weights = {}
        for ticker in ranked[:policy.max_positions]:
            if not remaining:
                break
            weights[ticker] = min(caps[ticker], remaining)
            remaining -= weights[ticker]

        exposure = sum(weights.values(), Fraction())
        cash = 1 - exposure
        proposed_weights = {ticker: float(weight) for ticker, weight in sorted(weights.items())}
        if (_fraction(float(cash)) != cash
                or any(_fraction(proposed_weights[ticker]) != weight for ticker, weight in weights.items())):
            return result("unrepresentable", reasons=("allocation_cannot_round_trip_to_legacy_weights",))
        binding = ["budget_identity"]
        if exposure == _fraction(policy.max_portfolio_exposure):
            binding.append("max_portfolio_exposure")
        if cash == _fraction(policy.minimum_cash_weight):
            binding.append("minimum_cash_weight")
        if len(weights) == policy.max_positions:
            binding.append("max_positions")
        if target is not None:
            binding.append("target_exposure")
        binding.extend(f"position_cap:{ticker}" for ticker in sorted(weights) if weights[ticker] == caps[ticker])
        binding.extend(f"long_only:{ticker}" for ticker in sorted(caps.keys() - weights.keys()))
        proposal = AllocationProposal(
            generated_at=request.decision_time, weights=proposed_weights, cash_weight=float(cash),
            objective_value=float(sum(weights[ticker] * returns[ticker] for ticker in weights)),
        )
        return result("feasible", proposal=proposal, binding=tuple(binding))
