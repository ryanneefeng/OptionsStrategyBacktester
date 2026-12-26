"""IV identification, numerical failure and repricing tests."""

import math
from statistics import NormalDist

import pytest

from src.pricing import Vanilla, implied_volatility


def test_independent_atm_inversion():
    # For S=K, r=q=0 the call price divided by S is 2 Phi(sigma sqrt(T)/2) - 1.
    expected = 2 * NormalDist().inv_cdf(.55) / math.sqrt(.5)
    result = implied_volatility(Vanilla("C", 100, 100, .5, 0, 0), 10)
    assert result.volatility == pytest.approx(expected, abs=1e-9)


def test_flat_tail_rejected_despite_small_residual():
    option = Vanilla("C", 100, 350, 1, .05, .02)
    result = implied_volatility(option, option.price(.2))
    assert result.status == "unidentifiable"
    assert result.volatility is None and "sensitivity" in result.reason


@pytest.mark.parametrize("right", ["C", "P"])
@pytest.mark.parametrize("strike, years, vol", [
    (100, 1, .2), (50, 1, .24), (250, 1, .2), (100, 1/365, .33),
    (100, 1/525600, .5), (100, 1, 6.5),
])
def test_bsm_recovery(right, strike, years, vol):
    option = Vanilla(right, 100, strike, years, .05, .02)
    result = implied_volatility(option, option.price(vol))
    assert result.status == "ok"
    assert result.volatility == pytest.approx(vol, abs=1e-9)
    assert abs(result.residual) <= 1e-8
    assert result.bracket[0] <= vol <= result.bracket[1]


@pytest.mark.parametrize("model", ["crr_european", "crr_american"])
@pytest.mark.parametrize("right, rate, dividend", [("C", .01, .08), ("P", .05, .01)])
def test_tree_recovery(model, right, rate, dividend):
    option = Vanilla(right, 100, 100, .5, rate, dividend)
    price = option.price(.313, model=model)
    result = implied_volatility(option, price, model=model)
    assert result.status == "ok"
    assert result.volatility == pytest.approx(.313, abs=1e-9)
    assert result.iterations > 0


def test_crr_avoids_invalid_low_vol_gap():
    option = Vanilla("P", 100, 100, 1, -.1, .05)
    price = option.price(.25, model="crr_american")
    result = implied_volatility(option, price, model="crr_american")
    assert result.volatility == pytest.approx(.25, abs=1e-9)


def test_coarse_grid_rejected_even_with_tiny_residual():
    option = Vanilla("P", 100, 100, 1, .05, .02)
    price = option.price(.2, model="crr_american", steps=4)
    result = implied_volatility(option, price, model="crr_american", steps=4)
    assert result.status == "nonconvergent"
    assert "refined tree" in result.reason
    assert abs(result.residual) < 1e-8
    assert result.volatility is None


def test_refinement_tolerance_is_independent_of_bisection_tolerance():
    option = Vanilla("P", 100, 100, 1, .05, .02)
    price = option.price(.2, model="crr_american")
    assert implied_volatility(option, price, model="crr_american").status == "ok"
    strict = implied_volatility(option, price, model="crr_american", tree_iv_tol=1e-7)
    assert strict.status == "nonconvergent" and strict.volatility is None


def test_exercise_plateau_and_model_specific_bounds():
    option = Vanilla("P", 50, 100, 1, .1, 0)
    assert option.price(.1, model="crr_american") == 50
    assert implied_volatility(option, 50, model="crr_american").status == "unidentifiable"
    assert implied_volatility(option, 49, model="crr_american").status == "invalid"
    assert implied_volatility(option, 49).status == "ok"
    assert implied_volatility(option, 95).status == "invalid"
    assert option.bounds("crr_american") == (50, 100)
    negative = Vanilla("P", 50, 100, 1, -.1, 0)
    assert negative.bounds("crr_american")[1] == pytest.approx(100*math.exp(.1))


def test_near_bounds_and_rounded_premiums():
    option = Vanilla("C", 100, 100, 1, 0, 0)
    for premium in (0, 100, 1e-14, 100 - 1e-14):
        result = implied_volatility(option, premium)
        assert result.status == "unidentifiable"
        assert result.volatility is None
    small = implied_volatility(option, 1e-5, price_tol=1e-12)
    assert small.volatility == pytest.approx(1e-5*math.sqrt(2*math.pi)/100, rel=1e-6)
    near_expiry = Vanilla("P", 10, 100, 1/365, 0, 0)
    assert implied_volatility(near_expiry, near_expiry.price(.3)).status == "unidentifiable"


@pytest.mark.parametrize("premium,status", [(0, "unidentifiable"), (1, "invalid")])
def test_no_expiry_iv(premium, status):
    result = implied_volatility(Vanilla("P", 100, 100, 0, 0, 0), premium)
    assert result.status == status
    assert result.volatility is None


@pytest.mark.parametrize("premium, kwargs, status", [
    (None, {}, "unavailable"), (-.01, {}, "invalid"), (101, {}, "invalid"),
    (math.nan, {}, "invalid"), (math.inf, {}, "invalid"), (True, {}, "invalid"),
    (10, {"model": "unknown"}, "invalid"), (10, {"price_tol": 0}, "invalid"),
    (10, {"vol_tol": math.nan}, "invalid"), (10, {"max_iterations": 0}, "invalid"),
    (10, {"steps": 0, "model": "crr_american"}, "invalid"),
    (10, {"max_vol": .1}, "nonconvergent"), (10, {"max_iterations": 1}, "nonconvergent"),
])
def test_failure_diagnostics(premium, kwargs, status):
    result = implied_volatility(Vanilla("P", 100, 100, 1, 0, 0), premium, **kwargs)
    assert result.status == status
    assert result.reason and result.volatility is None
    if status == "nonconvergent":
        assert result.bracket and result.residual is not None
