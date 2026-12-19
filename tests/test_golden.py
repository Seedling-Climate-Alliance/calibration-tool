"""Golden test cases: pin the engine's outputs so any change that moves them fails loudly.

Two kinds of check:
  * EXACT  - deterministic inputs checked against hand-calculated answers.
  * PINNED - seeded Monte Carlo outputs held within a small tolerance. The values
             were recorded on 2026-12-18 (numpy/scipy as in requirements.txt). If a
             pinned value changes, the PR must explain why before the pin is updated.

See docs/GOLDEN_CASES_PROPOSAL.md for the case list and rationale.
"""
from __future__ import annotations

import warnings

import numpy as np
import numpy_financial as npf
import pytest

import run_e2e
from calibration.portfolio.optimizer import PortfolioOptimizer
from calibration.project.models import ProjectInputs
from calibration.project.simulation import ProjectSimulator
from calibration.utils.irr import batch_irr, clean_irr, npv_loss
from calibration.vehicle.calibration import CalibratorConfig, CatalyticCalibrator
from calibration.vehicle.capital_stack import CapitalStack
from calibration.vehicle.risk_mitigants import CoverageType, GrantReserve, Guarantee

pytestmark = pytest.mark.filterwarnings("ignore::RuntimeWarning")

ALPHA_TOL = 0.005   # 0.5 percentage points
STAT_TOL = 0.005    # IRR statistics
PROB_TOL = 0.01     # loss probabilities


def _irr_stats(result):
    d = result.irr_distribution
    return (float(np.median(d)), float(np.percentile(d, 10)),
            float(np.percentile(d, 90)), result.loss_probability)


# --------------------------------------------------------------------------- #
# IRR utilities (EXACT)
# --------------------------------------------------------------------------- #

def test_i1_known_irr():
    """I1: -100 then +110 one year later is exactly a 10% IRR."""
    assert batch_irr(np.array([[-100.0, 110.0]]))[0] == pytest.approx(0.10, abs=1e-8)


def test_i2_total_loss_sentinel():
    """I2: an outflow with no inflows is the -1.0 total-loss sentinel."""
    assert batch_irr(np.array([[-100.0, 0.0, 0.0]]))[0] == -1.0


def test_i3_no_outflow_is_undefined():
    """I3: no investment outflow -> IRR undefined (NaN); clean_irr maps it to -1.0."""
    raw = batch_irr(np.array([[0.0, 100.0]]))
    assert np.isnan(raw[0])
    assert clean_irr(raw)[0] == -1.0


# --------------------------------------------------------------------------- #
# Project layer
# --------------------------------------------------------------------------- #

def test_p1_deterministic_project_matches_hand_calc():
    """P1 (EXACT): zero volatility -> CF = [-capex, price*yield - opex, ...]."""
    p = ProjectInputs(capex=1000, opex_annual=100, price=10, yield_=50, lifetime_years=5,
                      price_vol=0, yield_vol=0, inflation_rate=0, fx_vol=0, delay_prob=0)
    r = ProjectSimulator(p).run(n_sims=5, seed=0)
    expected = [-1000.0] + [10 * 50 - 100.0] * 5
    np.testing.assert_allclose(r.cashflows, np.tile(expected, (5, 1)))
    np.testing.assert_allclose(r.irr_distribution, npf.irr(expected), atol=1e-6)
    assert r.loss_probability == 0.0


def test_p2_gbm_revenue_mode_pinned():
    """P2 (PINNED): revenue/cost mode with GBM price shocks."""
    p = ProjectInputs(base_cashflows=[-1000.0], base_revenue=[300.0] * 6, base_costs=[50.0] * 6,
                      price_vol=0.2, yield_vol=0, fx_vol=0, inflation_rate=0)
    med, p10, p90, lp = _irr_stats(ProjectSimulator(p).run(n_sims=2000, seed=7))
    assert med == pytest.approx(0.1013, abs=STAT_TOL)
    assert p10 == pytest.approx(-0.0571, abs=STAT_TOL)
    assert p90 == pytest.approx(0.2726, abs=STAT_TOL)
    assert lp == pytest.approx(0.209, abs=PROB_TOL)


def test_p3_cashflow_mode_pinned():
    """P3 (PINNED): cashflow mode with lognormal multipliers on positive periods."""
    p = ProjectInputs(base_cashflows=[-1000.0, 250, 250, 250, 250, 250],
                      price_vol=0.2, yield_vol=0.1, fx_vol=0, inflation_rate=0)
    med, p10, p90, lp = _irr_stats(ProjectSimulator(p).run(n_sims=2000, seed=7))
    assert med == pytest.approx(0.0606, abs=STAT_TOL)
    assert p10 == pytest.approx(-0.0675, abs=STAT_TOL)
    assert p90 == pytest.approx(0.2107, abs=STAT_TOL)
    assert lp == pytest.approx(0.2895, abs=PROB_TOL)


def test_p4_multi_year_capex_exact():
    """P4 (EXACT): two construction years are passed through untouched."""
    cf = [-500.0, -300.0, 0.0, 400.0, 400.0, 400.0]
    p = ProjectInputs(base_cashflows=cf, price_vol=0, yield_vol=0, fx_vol=0, inflation_rate=0)
    r = ProjectSimulator(p).run(n_sims=5, seed=0)
    np.testing.assert_allclose(r.cashflows[0], cf)
    assert r.irr_distribution[0] == pytest.approx(npf.irr(cf), abs=1e-6)


def test_p5_delay_raises_loss_probability():
    """P5 (PINNED): a 30% delay probability raises loss probability from 0 to ~12%."""
    base = dict(capex=1000, opex_annual=50, price=10, yield_=30, lifetime_years=10,
                price_vol=0.1, yield_vol=0.1, inflation_rate=0.02, fx_vol=0.05)
    lo = ProjectSimulator(ProjectInputs(**base, delay_prob=0.0)).run(n_sims=2000, seed=3)
    hi = ProjectSimulator(ProjectInputs(**base, delay_prob=0.3)).run(n_sims=2000, seed=3)
    assert lo.loss_probability == pytest.approx(0.0, abs=PROB_TOL)
    assert hi.loss_probability == pytest.approx(0.122, abs=PROB_TOL)


@pytest.mark.xfail(strict=True, reason=(
    "Known issue: IRR > 1000% has no root in the brentq bracket, returns NaN, and "
    "clean_irr maps NaN to -1.0 (total loss). Fix tracked separately; remove this "
    "marker in the fix PR."))
def test_p6_extreme_profit_not_reported_as_total_loss():
    """P6 (EXACT): an extremely profitable project must be capped at 10.0, not -1.0."""
    p = ProjectInputs(capex=100_000, opex_annual=5_000, price=100.0, yield_=50_000,
                      lifetime_years=10, price_vol=0.0, yield_vol=0.0,
                      inflation_rate=0.0, fx_vol=0.0, delay_prob=0.0)
    r = ProjectSimulator(p).run(n_sims=20, seed=0)
    assert np.all(r.irr_distribution == 10.0)


# --------------------------------------------------------------------------- #
# Vehicle waterfall (EXACT, hand-calculated)
#
# Stack: total 10.0m, grant reserve 0.2m, alpha 0.10 -> first-loss 0.8m,
# mezzanine 10% = 1.0m (12% coupon), senior 8.0m (8% coupon),
# guarantee 25% of senior = 2.0m.
# --------------------------------------------------------------------------- #

M = 1_000_000.0
ALPHA = 0.10


@pytest.fixture
def stack():
    return CapitalStack(
        total_capital=10 * M,
        grant_reserve=GrantReserve(0.2 * M),
        guarantee=Guarantee(0.25, CoverageType.PERCENTAGE),
        senior_coupon=0.08, mezzanine_coupon=0.12, mezzanine_fraction=0.10,
        lifetime_years=2,
    )


def _losses(stack, loss):
    out = stack._loss_waterfall(np.array([loss]), ALPHA)
    return {k: float(v[0]) for k, v in out.items()}


def test_v1_no_loss(stack):
    """V1: no loss -> no layer absorbs anything."""
    assert all(v == 0.0 for v in _losses(stack, 0.0).values())


def test_v2_loss_within_first_loss(stack):
    """V2: 0.5m loss -> reserve 0.2m, first-loss 0.3m, nothing beyond."""
    got = _losses(stack, 0.5 * M)
    assert got == pytest.approx({"grant_reserve": 0.2 * M, "first_loss": 0.3 * M,
                                 "mezzanine": 0.0, "guarantee": 0.0, "senior": 0.0})


def test_v3_loss_reaches_mezzanine(stack):
    """V3: 1.5m loss -> reserve 0.2m, first-loss 0.8m, mezzanine 0.5m."""
    got = _losses(stack, 1.5 * M)
    assert got == pytest.approx({"grant_reserve": 0.2 * M, "first_loss": 0.8 * M,
                                 "mezzanine": 0.5 * M, "guarantee": 0.0, "senior": 0.0})


def test_v4_guarantee_wraps_senior_after_subordination(stack):
    """V4: 5.0m loss -> subordination 2.0m, guarantee capped at 2.0m, senior 1.0m."""
    got = _losses(stack, 5.0 * M)
    assert got == pytest.approx({"grant_reserve": 0.2 * M, "first_loss": 0.8 * M,
                                 "mezzanine": 1.0 * M, "guarantee": 2.0 * M,
                                 "senior": 1.0 * M})


def test_v5_grant_reserve_absorbs_first(stack):
    """V5: 0.1m loss is fully absorbed by the grant reserve."""
    got = _losses(stack, 0.1 * M)
    assert got["grant_reserve"] == pytest.approx(0.1 * M)
    assert got["first_loss"] == 0.0


def test_v6_discounted_loss_exceeds_undiscounted():
    """V6: [-100, 30, 30, 30] -> undiscounted loss 10; at 10% the loss is 25.394."""
    cf = np.array([[-100.0, 30.0, 30.0, 30.0]])
    assert npv_loss(cf, 0.0)[0] == pytest.approx(10.0)
    assert npv_loss(cf, 0.10)[0] == pytest.approx(100 - 30 * (1 / 1.1 + 1 / 1.1**2 + 1 / 1.1**3))


def test_v7_cashflow_waterfall_priority(stack):
    """V7: coupons paid senior -> mezzanine -> first-loss residual; principal at T."""
    cfs = np.array([[-10 * M, 1.0 * M, 10.0 * M]])
    out = stack._cashflow_waterfall(cfs, ALPHA)
    np.testing.assert_allclose(out["senior"][0], [-8.0 * M, 0.64 * M, 8.64 * M])
    np.testing.assert_allclose(out["mezzanine"][0], [-1.0 * M, 0.12 * M, 1.12 * M])
    np.testing.assert_allclose(out["first_loss"][0], [-1.0 * M, 0.24 * M, 0.24 * M])


# --------------------------------------------------------------------------- #
# Calibration (sample vehicle 0 from run_e2e, 200 sims, seed 42)
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def sample():
    inputs = run_e2e._built_in_inputs(200, 42)
    opt = PortfolioOptimizer(inputs)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        cfs = opt._simulate_vehicle(0, seed_offset=0)
    return inputs, opt, cfs


def _calibrator(sample, **cfg_updates):
    inputs, opt, cfs = sample
    cfg = inputs.calibrator_config.model_copy(update=cfg_updates)
    return CatalyticCalibrator(opt._build_capital_stack(0), cfs, cfg)


def test_c1_sample_vehicle_alpha_pinned(sample):
    """C1 (PINNED): East Africa sample vehicle calibrates to alpha* = 15.9%."""
    assert _calibrator(sample).calibrate() == pytest.approx(0.1593, abs=ALPHA_TOL)


def test_c2_monotone_case_uses_brent(sample, monkeypatch):
    """C2: the sample vehicle is monotone, so the grid fallback must not run."""
    cal = _calibrator(sample)

    def _fail():
        raise AssertionError("grid search fallback was used")

    monkeypatch.setattr(cal, "_grid_search", _fail)
    cal.calibrate()


def test_c3_grid_fallback_pinned(sample):
    """C3 (PINNED): forcing the non-monotone path gives a grid answer close to Brent's."""
    alpha = _calibrator(sample, monotonicity_epsilon=-1.0).calibrate()
    assert alpha == pytest.approx(0.1600, abs=ALPHA_TOL)


def test_c4_infeasible_raises(sample):
    """C4: a 500% hurdle cannot be met at any alpha -> ValueError."""
    with pytest.raises(ValueError):
        _calibrator(sample, investor_hurdle_irr=5.0).calibrate()


def test_c4b_hurdle_above_senior_coupon_raises(sample):
    """C4b: senior IRR cannot exceed its 8% coupon, so a 9% hurdle -> ValueError."""
    with pytest.raises(ValueError, match="infeasible"):
        _calibrator(sample, investor_hurdle_irr=0.09).calibrate()


def test_c4c_no_senior_tranche_is_infeasible(sample):
    """C4c: above 1 - mezzanine_fraction there is no senior tranche; h must be < 0."""
    cal = _calibrator(sample)
    assert cal._h(0.95) < 0


def test_c5_higher_hurdle_never_lowers_alpha(sample):
    """C5 (PROPERTY): alpha* is non-decreasing in the hurdle IRR."""
    # 0.05-0.08 only: above the 8% senior coupon the hurdle is unreachable (see C4b).
    alphas = [_calibrator(sample, investor_hurdle_irr=h).calibrate()
              for h in (0.05, 0.06, 0.07, 0.08)]
    assert all(b >= a - 1e-6 for a, b in zip(alphas, alphas[1:]))


# --------------------------------------------------------------------------- #
# Portfolio (sample portfolio from run_e2e, 200 sims, seed 42)
# --------------------------------------------------------------------------- #

def _run(**updates):
    inputs = run_e2e._built_in_inputs(200, 42).model_copy(update=updates)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return PortfolioOptimizer(inputs).run()


def test_f1_sample_portfolio_pinned():
    """F1 (PINNED): the README sample run: alphas 15.9% / 17.0%, leverage 5.03x."""
    r = _run()
    assert r.status == "optimal"
    assert r.catalytic_fractions[0] == pytest.approx(0.1593, abs=ALPHA_TOL)
    assert r.catalytic_fractions[1] == pytest.approx(0.1702, abs=ALPHA_TOL)
    assert r.allocations[0] == pytest.approx(4_000_000, rel=1e-3)
    assert r.allocations[1] == pytest.approx(6_000_000, rel=1e-3)
    assert r.leverage_ratio == pytest.approx(5.03, abs=0.05)


def test_f2_catalytic_budget_binding():
    """F2: with a 1.0m catalytic budget, catalytic capital used equals the budget."""
    r = _run(catalytic_budget=1_000_000)
    assert r.status == "optimal"
    assert sum(r.catalytic_allocations.values()) == pytest.approx(1_000_000, rel=1e-3)


def test_f3_infeasible_status_reported():
    """F3: a minimum deployment above the total budget reports 'infeasible'."""
    assert _run(min_deployment=20_000_000).status == "infeasible"


def test_f4_min_deployment_respected():
    """F4: total deployment is at least min_deployment when one is set."""
    r = _run(catalytic_budget=1_000_000, min_deployment=5_000_000)
    assert r.status == "optimal"
    assert sum(r.allocations.values()) >= 5_000_000 * (1 - 1e-6)
