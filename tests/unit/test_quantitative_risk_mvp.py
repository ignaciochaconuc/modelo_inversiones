from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

import pytest
from pydantic import ValidationError

from investment_system.core.enums import RiskAction
from investment_system.portfolio.state import AllocationProposal
from investment_system.risk.manager import QuantitativeRiskContext, RiskManager
from investment_system.risk.rules import RiskLimits


NOW = datetime(2030, 1, 2, 21, tzinfo=timezone.utc)


def snapshot(**overrides):
    data = {
        "source_kind": "synthetic_fixture",
        "source_id": "portfolio-fixture-001",
        "decision_time": NOW,
        "available_at": NOW,
        "valid_until": NOW + timedelta(minutes=1),
        "portfolio": {
            "as_of": NOW,
            "cash_weight": 0.95,
            "positions": [{"ticker": "AAA", "weight": 0.05, "market_value": 50}],
        },
        "eligible_instruments": ["AAA", "BBB"],
        "cash_value": 950,
        "position_marks": {"AAA": {"units": 2, "unit_price": 25}},
        "drawdown": 0.02,
        "daily_loss": 0.01,
        "event_risk": {"AAA": 0.2, "BBB": 0.3},
    }
    return QuantitativeRiskContext.model_validate(data | overrides)


def proposal(weights=None, cash=0.9, generated_at=NOW):
    return AllocationProposal(generated_at=generated_at,
                              weights={"AAA": 0.1} if weights is None else weights,
                              cash_weight=cash)


def test_approve_and_reproduce():
    manager = RiskManager(RiskLimits())
    a = manager.evaluate_mvp(proposal({"AAA": 0.05, "BBB": 0.05}), snapshot())
    b = manager.evaluate_mvp(proposal({"BBB": 0.05, "AAA": 0.05}), snapshot())
    assert a == b and a.action == RiskAction.APPROVE
    assert a.approved_cash_weight == 0.9
    assert a.inputs["context"]["position_marks"]["AAA"]["units"] == 2
    assert a.fingerprint != manager.evaluate_mvp(
        proposal({"AAA": 0.05, "BBB": 0.05}), snapshot(daily_loss=0.02)
    ).fingerprint


def test_reduce_only_by_existing_position_cap():
    result = RiskManager(RiskLimits(minimum_cash_weight=0.9)).evaluate_mvp(
        proposal({"AAA": 0.2}, 0.8), snapshot()
    )
    assert result.action == RiskAction.REDUCE
    assert result.approved_weights == {"AAA": 0.1}
    assert result.approved_cash_weight == 0.9


@pytest.mark.parametrize(("weights", "cash", "limits", "rule"), [
    ({"AAA": 0.1}, 0.85, {}, "proposal_balance"),
    ({"AAA": -0.1}, 1.1, {}, "long_only"),
    ({"AAA": 0.1, "BBB": 0.1}, 0.8, {"minimum_cash_weight": 0.85}, "minimum_cash"),
    ({"AAA": 0.1, "BBB": 0.1}, 0.8, {"max_portfolio_exposure": 0.15}, "aggregate_exposure"),
    ({"AAA": 0.1, "BBB": 0.1}, 0.8, {"max_positions": 1}, "position_count"),
    ({"ALIEN": 0.1}, 0.9, {}, "instrument_identity"),
    ({"AAA": 0.1}, float("nan"), {}, "proposal_balance"),
])
def test_block_inadmissible_proposals(weights, cash, limits, rule):
    result = RiskManager(RiskLimits(**limits)).evaluate_mvp(proposal(weights, cash), snapshot())
    assert result.action == RiskAction.BLOCK
    assert result.approved_weights == {} and result.approved_cash_weight is None
    assert any(c.rule == rule and c.status == "violation" for c in result.checks)


@pytest.mark.parametrize(("overrides", "rule", "status"), [
    ({"event_risk": {}}, "event_risk:AAA", "unknown"),
    ({"event_risk": {"AAA": 0.81}}, "event_risk:AAA", "violation"),
    ({"drawdown": 0.16}, "drawdown", "violation"),
    ({"daily_loss": 0.04}, "daily_loss", "violation"),
    ({"daily_loss": None}, "daily_loss", "unknown"),
    ({"cash_value": None}, "unit_reconciliation", "unknown"),
    ({"cash_value": 900}, "unit_reconciliation", "violation"),
    ({"position_marks": {}}, "unit_reconciliation", "unknown"),
    ({"eligible_instruments": ["AAA", "AAA"]}, "unique_instruments", "violation"),
    ({"available_at": None}, "snapshot_validity", "unknown"),
    ({"available_at": NOW + timedelta(seconds=1)}, "snapshot_validity", "violation"),
    ({"valid_until": NOW}, "snapshot_validity", "unknown"),
])
def test_block_with_diagnostic(overrides, rule, status):
    result = RiskManager(RiskLimits()).evaluate_mvp(proposal(), snapshot(**overrides))
    assert result.action == RiskAction.BLOCK
    assert any(c.rule == rule and c.status == status for c in result.checks)


def test_duplicate_holdings_and_bad_marks():
    state = snapshot().portfolio.model_dump()
    state["positions"] *= 2
    result = RiskManager(RiskLimits()).evaluate_mvp(
        proposal(), snapshot(portfolio=state, position_marks={"AAA": {"units": 2, "unit_price": 24}})
    )
    failures = {c.rule for c in result.checks if c.status == "violation"}
    assert {"unique_instruments", "current_balance", "unit_reconciliation"} <= failures


def test_volatility_only_when_configured():
    manager = RiskManager(RiskLimits(max_asset_volatility=0.3))
    for values, status in [({}, "unknown"), ({"AAA": 0.4}, "violation"), ({"AAA": 0.3}, "pass")]:
        result = manager.evaluate_mvp(proposal(), snapshot(asset_volatility=values))
        assert next(c.status for c in result.checks if c.rule == "asset_volatility:AAA") == status
        assert result.action == (RiskAction.APPROVE if status == "pass" else RiskAction.BLOCK)


def test_news_fields_rejected_and_independent_import():
    with pytest.raises(ValidationError, match="extra_forbidden"):
        snapshot(news_score=0)
    with pytest.raises(ValidationError, match="synthetic_fixture"):
        snapshot(source_kind="experimental_news")
    src = Path(__file__).resolve().parents[2] / "src"
    # Exercise the production import and decision path with a fresh module graph.
    code = """
import runpy
import sys
sys.path.insert(0, sys.argv[1])
ns = runpy.run_path(sys.argv[2])
ns["test_approve_and_reproduce"]()
assert not any(name.startswith(("investment_system.agents", "investment_system.llm",
                                "investment_system.data", "investment_system.features"))
               for name in sys.modules)
"""
    subprocess.run([sys.executable, "-B", "-c", code, str(src), __file__], check=True)
