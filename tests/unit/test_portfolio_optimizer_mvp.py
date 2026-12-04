from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

import pytest
from pydantic import ValidationError

from investment_system.portfolio.optimizer import SyntheticAllocationRequest, SyntheticPortfolioOptimizer

NOW = datetime(2030, 1, 2, 21, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=1)


def fixture():
    return {
        "source_kind": "synthetic_fixture", "source_id": "allocation-demo",
        "universe": ["AAA", "BBB", "CCC"],
        "forecasts": [
            {"ticker": ticker, "expected_return": score, "risk": 0.1,
             "source_kind": "synthetic_fixture", "source_id": "forecast-demo",
             "observed_at": NOW, "available_at": NOW, "valid_until": LATER,
             "horizon_sessions": 10}
            for ticker, score in [("AAA", 0.3), ("BBB", 0.2), ("CCC", -0.1)]
        ],
        "current": {"as_of": NOW, "positions": [], "cash_weight": 1},
        "cash_value": 1000, "decision_time": NOW,
        "portfolio_available_at": NOW, "portfolio_valid_until": LATER,
        "policy": {"max_position_weight": 0.1, "max_positions": 15,
                   "max_portfolio_exposure": 0.15, "minimum_cash_weight": 0},
    }


def optimize(data):
    return SyntheticPortfolioOptimizer().optimize(SyntheticAllocationRequest.model_validate(data))


def test_valid_proposal_enforces_caps_exposure_and_long_only():
    result = optimize(fixture())
    assert result.status == "feasible"
    assert result.proposal.weights == {"AAA": 0.1, "BBB": 0.05}
    assert result.proposal.cash_weight == 0.85
    assert result.proposal.objective_value == 0.04
    assert {"position_cap:AAA", "max_portfolio_exposure", "long_only:CCC"} <= set(result.binding_constraints)


def test_all_cash_policy_and_returns():
    data = fixture()
    for forecast in data["forecasts"]:
        forecast["expected_return"] = -0.01
    result = optimize(data)
    assert result.status == "feasible"
    assert result.proposal.weights == {} and result.proposal.cash_weight == 1


def test_ties_and_fingerprint_are_independent_of_input_order():
    data = fixture()
    data["forecasts"][1]["expected_return"] = 0.3
    data["policy"]["max_positions"] = 1
    first = optimize(data)
    data["forecasts"].reverse()
    data["universe"].reverse()
    second = optimize(data)
    assert first == second
    assert first.proposal.weights == {"AAA": 0.1}
    data["forecasts"][0]["risk"] = 0.2
    assert optimize(data).fingerprint != first.fingerprint


def test_infeasible_target_and_supported_fixed_exposure():
    data = fixture()
    data["policy"]["target_exposure"] = 0.16
    result = optimize(data)
    assert result.status == "infeasible" and result.proposal is None
    assert result.reasons == ("target_exceeds_cash_or_exposure_limit",)
    data["policy"]["target_exposure"] = 0.1
    assert optimize(data).proposal.cash_weight == 0.9
    data["policy"]["max_positions"] = 0
    assert optimize(data).reasons == ("target_exceeds_position_capacity",)


def test_minimum_cash_and_instrument_cap():
    data = fixture()
    data["policy"].update(minimum_cash_weight=0.93, instrument_caps={"AAA": 0.02})
    result = optimize(data)
    assert result.proposal.weights == {"AAA": 0.02, "BBB": 0.05}
    assert result.proposal.cash_weight == 0.93
    assert "minimum_cash_weight" in result.binding_constraints


def test_never_return_a_suboptimal_heterogeneous_cardinality_solution():
    data = fixture()
    data["policy"].update(max_positions=1, instrument_caps={"AAA": 0.01})
    result = optimize(data)
    assert result.status == "invalid_input" and result.proposal is None


@pytest.mark.parametrize(("mutate", "reason"), [
    (lambda d: d["forecasts"].pop(), "missing_forecast:CCC"),
    (lambda d: d["forecasts"][0].update(valid_until=NOW), "expired_forecast:AAA"),
    (lambda d: d["forecasts"][0].update(available_at=LATER), "forecast_not_available:AAA"),
    (lambda d: d["universe"].append("AAA"), "duplicate_instrument"),
    (lambda d: d["forecasts"].append(d["forecasts"][0]), "duplicate_instrument"),
    (lambda d: d["current"].update(cash_weight=0.5), "portfolio_cash_or_weights_not_reconciled"),
    (lambda d: d.update(portfolio_valid_until=NOW), "expired_portfolio"),
    (lambda d: d["forecasts"][0].update(horizon_sessions=5), "mixed_forecast_horizons"),
    (lambda d: d["policy"].update(instrument_caps={"AAA": 1.1}), "invalid_instrument_cap"),
])
def test_invalid_inputs_have_no_proposal(mutate, reason):
    data = fixture()
    mutate(data)
    result = optimize(data)
    assert result.status == "invalid_input" and result.proposal is None
    assert reason in result.reasons


def test_nonfinite_forecast_and_news_fields_rejected():
    data = fixture()
    data["forecasts"][0]["expected_return"] = float("nan")
    with pytest.raises(ValidationError):
        optimize(data)
    data = fixture()
    data["forecasts"][0]["news_score"] = 0.1
    with pytest.raises(ValidationError):
        optimize(data)


def test_exact_budget_must_survive_float_serialization():
    data = fixture()
    data["policy"].update(max_position_weight=0.10000000000000002, max_positions=1)
    result = optimize(data)
    assert result.status == "unrepresentable" and result.proposal is None


def test_risk_accepts_structure_but_retains_independent_authority():
    from investment_system.risk.manager import QuantitativeRiskContext, RiskManager
    from investment_system.risk.rules import RiskLimits

    proposal = optimize(fixture()).proposal
    context = QuantitativeRiskContext(
        source_kind="synthetic_fixture", source_id="risk-demo", decision_time=NOW,
        available_at=NOW, valid_until=LATER, portfolio=fixture()["current"],
        cash_value=1000, eligible_instruments=("AAA", "BBB", "CCC"),
        drawdown=0.01, daily_loss=0.01,
    )
    risk = RiskManager(RiskLimits())
    blocked = risk.evaluate_mvp(proposal, context)
    assert blocked.action == "BLOCK"
    assert any(check.rule == "event_risk:AAA" and check.status == "unknown" for check in blocked.checks)
    assert risk.evaluate_mvp(
        proposal, context.model_copy(update={"event_risk": {"AAA": 0.1, "BBB": 0.1}})
    ).action == "APPROVE"


def test_optimizer_uses_no_agents_data_providers_or_executors():
    src = Path(__file__).resolve().parents[2] / "src"
    code = """
import runpy
import sys
sys.path.insert(0, sys.argv[1])
ns = runpy.run_path(sys.argv[2])
ns["test_valid_proposal_enforces_caps_exposure_and_long_only"]()
assert not any(name.startswith(("investment_system.agents", "investment_system.llm",
                                "investment_system.data", "investment_system.features",
                                "investment_system.execution", "investment_system.risk"))
               for name in sys.modules)
"""
    subprocess.run([sys.executable, "-B", "-c", code, str(src), __file__], check=True)
