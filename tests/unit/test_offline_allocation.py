from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

import pytest
from pydantic import ValidationError

from investment_system.offline_allocation import (
    OfflineAllocationAudit,
    OfflineAllocationFixture,
    run_offline_allocation,
)

NOW = datetime(2030, 1, 2, 21, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=1)


def fixture(*, risk_cap=0.1, event_risk=0.1, target=None):
    portfolio = {"as_of": NOW, "cash_weight": 1, "positions": []}
    return OfflineAllocationFixture.model_validate({
        "allocation": {
            "source_kind": "synthetic_fixture", "source_id": "allocation-test",
            "decision_time": NOW, "portfolio_available_at": NOW, "portfolio_valid_until": LATER,
            "current": portfolio, "cash_value": 1000, "universe": ["AAA"],
            "forecasts": [{
                "source_kind": "synthetic_fixture", "source_id": "forecast-test",
                "ticker": "AAA", "expected_return": 0.05, "risk": 0.1, "horizon_sessions": 10,
                "observed_at": NOW, "available_at": NOW, "valid_until": LATER,
            }],
            "policy": {
                "max_position_weight": 0.1, "max_positions": 1, "max_portfolio_exposure": 0.1,
                "minimum_cash_weight": 0, "target_exposure": target,
            },
        },
        "risk_context": {
            "source_kind": "synthetic_fixture", "source_id": "risk-test",
            "decision_time": NOW, "portfolio": portfolio, "eligible_instruments": ["AAA"],
            "available_at": NOW, "valid_until": LATER, "cash_value": 1000,
            "drawdown": 0.02, "daily_loss": 0.01,
            "event_risk": {} if event_risk is None else {"AAA": event_risk},
        },
        "risk_limits": {"max_position_weight": risk_cap},
    })


@pytest.mark.parametrize(("risk_cap", "event_risk", "expected", "weights", "cash"), [
    (0.1, 0.1, "APPROVE", {"AAA": 0.1}, 0.9),
    (0.07, 0.1, "REDUCE", {"AAA": 0.07}, 0.93),
    (0.1, None, "BLOCK", {}, None),
])
def test_audited_outcomes(risk_cap, event_risk, expected, weights, cash):
    case = fixture(risk_cap=risk_cap, event_risk=event_risk)
    audit = run_offline_allocation(case)
    assert audit.status == "risk_audited"
    assert audit.optimizer.status == "feasible"
    assert audit.optimizer.proposal.weights == {"AAA": 0.1}
    assert audit.risk.action == expected
    assert audit.risk.approved_weights == weights
    assert audit.risk.approved_cash_weight == cash
    assert audit.risk.inputs["proposal"] == audit.optimizer.proposal.model_dump(mode="json")
    assert audit.inputs["risk_limits"]["max_position_weight"] == risk_cap
    assert audit.risk.policy_version == audit.risk_policy_version
    assert audit.optimizer.inputs["policy"]["policy_version"] == "synthetic-long-cash-return-v1"
    assert audit.verify_fingerprints()
    if expected == "BLOCK":
        assert any(check.rule == "event_risk:AAA" and check.status == "unknown"
                   for check in audit.risk.checks)
    elif expected == "REDUCE":
        assert any(check.rule == "position_weight" and check.status == "adjusted"
                   for check in audit.risk.checks)


@pytest.mark.parametrize(("operation", "status", "reason"), [
    ("infeasible", "infeasible", "target_exceeds_cash_or_exposure_limit"),
    ("missing", "invalid_input", "missing_forecast:AAA"),
    ("future", "invalid_input", "forecast_not_available:AAA"),
    ("expired", "invalid_input", "expired_forecast:AAA"),
    ("expired_portfolio", "invalid_input", "expired_portfolio"),
])
def test_no_proposal_never_calls_risk(monkeypatch, operation, status, reason):
    from investment_system.risk.manager import RiskManager

    def fail(*args):
        pytest.fail("risk must not evaluate without a proposal")

    monkeypatch.setattr(RiskManager, "evaluate_mvp", fail)
    case = fixture(target=0.2 if operation == "infeasible" else None)
    if operation == "missing":
        case.allocation.forecasts = ()
    elif operation == "future":
        case.allocation.forecasts[0].available_at = LATER
    elif operation == "expired":
        case.allocation.forecasts[0].valid_until = NOW
    elif operation == "expired_portfolio":
        case.allocation.portfolio_valid_until = NOW
    audit = run_offline_allocation(case)
    assert audit.status == "no_proposal"
    assert audit.optimizer.status == status and reason in audit.reasons
    assert audit.optimizer.proposal is audit.proposal_fingerprint is audit.risk is None
    assert audit.verify_fingerprints()


@pytest.mark.parametrize(("field", "value", "check"), [
    ("decision_time", LATER, "shared_cutoff"),
    ("eligible_instruments", ("BBB",), "shared_universe"),
    ("cash_value", 900, "shared_declared_cash"),
    ("available_at", None, "risk_timestamps_present"),
    ("available_at", LATER, "risk_snapshot_available"),
    ("valid_until", NOW, "risk_snapshot_unexpired"),
])
def test_reject_incoherent_context_before_optimization(monkeypatch, field, value, check):
    from investment_system.portfolio.optimizer import SyntheticPortfolioOptimizer

    def fail(*args):
        pytest.fail("optimizer must not evaluate an incoherent context")

    monkeypatch.setattr(SyntheticPortfolioOptimizer, "optimize", fail)
    case = fixture()
    setattr(case.risk_context, field, value)
    audit = run_offline_allocation(case)
    assert audit.status == "input_rejected" and check in audit.reasons
    assert audit.optimizer is audit.risk is None
    assert audit.verify_fingerprints()


def test_portfolio_mismatch_and_version_validation():
    case = fixture()
    case.risk_context.portfolio.cash_weight = 0.9
    assert "shared_portfolio" in run_offline_allocation(case).reasons
    case.allocation.forecasts[0].schema_version = "unrecognized"
    with pytest.raises(ValidationError, match="synthetic-allocation-forecast-v1"):
        run_offline_allocation(case)


def test_replay_fingerprints_and_tamper_detection():
    case = fixture()
    audit = run_offline_allocation(case)
    restored = OfflineAllocationAudit.model_validate_json(audit.model_dump_json())
    assert restored == audit == run_offline_allocation(case)
    assert restored.verify_fingerprints()
    restored.inputs["risk_context"]["drawdown"] = 0.03
    assert not restored.verify_fingerprints()
    restored = OfflineAllocationAudit.model_validate_json(audit.model_dump_json())
    restored.risk.approved_weights["AAA"] = 0.08
    assert not restored.verify_fingerprints()
    case.risk_context.drawdown = 0.03
    changed = run_offline_allocation(case)
    assert changed.input_fingerprint != audit.input_fingerprint
    assert changed.fingerprint != audit.fingerprint
    assert changed.proposal_fingerprint == audit.proposal_fingerprint


def test_no_external_imports_writes_or_input_mutation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = Path(__file__).resolve()
    src = path.parents[2] / "src"
    code = """
from pathlib import Path
import runpy
import sys
sys.path.insert(0, sys.argv[1])
ns = runpy.run_path(sys.argv[2])
fixture = ns["fixture"]()
before = fixture.model_dump_json()
audit = ns["run_offline_allocation"](fixture)
assert audit.verify_fingerprints() and audit.status == "risk_audited"
assert fixture.model_dump_json() == before
assert not any(Path.cwd().iterdir())
assert not any(name.startswith(("investment_system.agents", "investment_system.llm",
                                "investment_system.data", "investment_system.features",
                                "investment_system.execution", "investment_system.audit.logger"))
               for name in sys.modules)
"""
    subprocess.run([sys.executable, "-B", "-c", code, str(src), str(path)], check=True)
