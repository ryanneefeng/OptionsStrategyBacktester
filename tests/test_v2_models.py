"""Independent formulas and no-arbitrage checks on synthetic model grids."""

import math

import numpy as np
import pytest

from src.pricing import Vanilla, bsm

MODELS = ("bsm", "crr_european", "crr_american")


@pytest.mark.parametrize("right, expected", [("C", 9.22700550815404), ("P", 6.33008062754992)])
def test_dividend_benchmark_and_tree_convergence(right, expected):
    option = Vanilla(right, 100, 100, 1, .05, .02)
    assert option.price(.2) == pytest.approx(expected, abs=1e-12)
    errors = [abs(option.price(.2, model="crr_european", steps=n) - expected)
              for n in (16, 64, 256, 1024)]
    assert errors == sorted(errors, reverse=True)
    assert errors[-1] < .002
    assert errors[0] > .1


def test_forward_at_the_money_closed_form_even_for_tiny_vol():
    vol = np.array([1e-12, .2, 2., 10.])
    expected = [100 * math.erf(v / math.sqrt(8)) for v in vol]
    np.testing.assert_allclose(bsm("C", 100, 100, 1, 0, 0, vol), expected, rtol=1e-13)


def test_broadcast_axes_expiry_zero_vol_and_tails():
    s = np.array([[90], [110]])
    prices = bsm("P", s, 100, [0, 1, 1], .05, .02, [.2, 0, .2])
    assert prices.shape == (2, 3)
    np.testing.assert_allclose(prices[:, 0], [10, 0])
    np.testing.assert_allclose(prices[:, 1], [100*math.exp(-.05) - 90*math.exp(-.02), 0])
    assert prices[1, 2] > 0
    assert 0 < bsm("C", 10, 100, 1, 0, 0, .2) < 1e-28
    assert isinstance(bsm("P", 110, 100, 1, .05, .02, .2), float)


@pytest.mark.parametrize("index, bad", [
    (0, "call"), (1, 0), (1, True), (2, -1), (3, -.1), (4, np.nan),
    (5, np.inf), (6, -1), (6, "0.2"), (6, None),
])
def test_input_validation(index, bad):
    args = ["C", 100, 100, 1, .04, .03, .2]
    args[index] = bad
    with pytest.raises(ValueError):
        bsm(*args)
    with pytest.raises(ValueError):
        Vanilla(*args[:-1]).price(args[-1], model="crr_american")


def test_vector_rejects_bad_element_and_incompatible_shapes():
    with pytest.raises(ValueError):
        bsm("C", [1, np.nan], 100, 1, 0, 0, .2)
    with pytest.raises(ValueError):
        bsm("P", [1, 2], [1, 2, 3], 1, 0, 0, .2)


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("right, intrinsic", [("C", 0), ("P", 20)])
def test_expiry_and_zero_vol(model, right, intrinsic):
    option = Vanilla(right, 80, 100, 0, .05, .02)
    assert option.bounds(model) == (intrinsic, intrinsic)
    assert option.price(.3, model=model) == option.price(0, model=model) == intrinsic
    option = Vanilla(right, 80, 100, 1, .05, .02)
    put = 20 if model == "crr_american" else 100*math.exp(-.05) - 80*math.exp(-.02)
    assert option.price(0, model=model) == pytest.approx(put if right == "P" else 0)


def test_deterministic_interior_exercise_date():
    # The derivative of discounted intrinsic changes sign at year one.
    option = Vanilla("C", 100, 50*math.exp(.1), 2, .2, .1)
    assert option.price(0, model="crr_american", steps=2) == pytest.approx(50*math.exp(-.1))


def test_hand_calculated_two_step_american_put():
    # u=2, d=1/2, growth=1.25, p=1/2. At S=50 exercise for 50 vs hold for 30.
    option = Vanilla("P", 100, 100, 2, math.log(1.25), 0)
    assert option.price(math.log(2), model="crr_european", steps=2) == pytest.approx(12)
    assert option.price(math.log(2), model="crr_american", steps=2) == pytest.approx(20)


def test_hand_calculated_two_step_dividend_call():
    # u=2, d=1/2, growth=.75, p=1/6. At S=200 exercise for 100 vs hold for 50.
    option = Vanilla("C", 100, 100, 2, 0, -math.log(.75))
    assert option.price(math.log(2), model="crr_european", steps=2) == pytest.approx(300/36)
    assert option.price(math.log(2), model="crr_american", steps=2) == pytest.approx(100/6)


@pytest.mark.parametrize("steps", [0, -3, True, 3.5])
def test_invalid_depth(steps):
    with pytest.raises(ValueError, match="steps"):
        Vanilla("C", 100, 100, 1, .05, 0).price(0, model="crr_european", steps=steps)


@pytest.mark.parametrize("rate", [.5, -.5, .2, -.2])
def test_probability_domain(rate):
    option = Vanilla("P", 100, 100, 1, rate, 0)
    with pytest.raises(ValueError, match="probability"):
        option.price(.2, model="crr_american", steps=1)
    assert option.price(.2, model="crr_american", steps=64) > 0


@pytest.mark.parametrize("r, q", [(.04, .02), (-.03, .01), (.02, -.04), (0, 0)])
@pytest.mark.parametrize("model", MODELS)
def test_model_grid_bounds_shape_parity_and_exercise(r, q, model):
    strikes = np.array([65, 75, 92, 100, 107, 125, 160])
    prices = {}
    for right in "CP":
        values = []
        for k in strikes:
            option = Vanilla(right, 100, k, .7, r, q)
            value = option.price(.32, model=model, steps=80)
            lo, hi = option.bounds(model)
            assert lo - 1e-10 <= value <= hi + 1e-10
            if model == "crr_american":
                euro = option.price(.32, model="crr_european", steps=80)
                assert value >= euro - 1e-10
                if right == "C" and q <= 0 <= r:
                    assert value == pytest.approx(euro, abs=1e-10)
            values.append(value)
        prices[right] = np.array(values)
        slopes = np.diff(values) / np.diff(strikes)
        assert np.all(slopes <= 1e-10) if right == "C" else np.all(slopes >= -1e-10)
        assert np.all(np.diff(slopes) >= -1e-10)
    if model != "crr_american":
        np.testing.assert_allclose(prices["C"] - prices["P"],
                                   100*math.exp(-q*.7) - strikes*math.exp(-r*.7),
                                   atol=1e-10, rtol=0)
