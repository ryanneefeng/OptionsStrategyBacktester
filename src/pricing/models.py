"""Continuous-carry vanilla models. All prices are per share, time is ACT/365F
in years and r, q and volatility are annual decimals. C = call, P = put.
"""

from dataclasses import dataclass
from decimal import Decimal
from math import erf, erfc, exp, expm1, isfinite, sqrt
from numbers import Real
from typing import Literal

import numpy as np

Model = Literal["bsm", "crr_european", "crr_american"]
DEFAULT_STEPS = 256


def finite(value, name):
    if not isinstance(value, (Real, Decimal)) or isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    value = float(value)
    if not isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


def _sign(right):
    if not isinstance(right, str) or right not in ("C", "P"):
        raise ValueError("Expected C or P")
    return 1 if right == "C" else -1


def _array(value):
    if isinstance(value, Decimal):
        value = finite(value, "input")
    a = np.asarray(value)
    if a.dtype.kind not in "iuf" or not np.isfinite(a).all():
        raise ValueError("Expected finite real inputs")
    return a.astype(float, copy=False)


# NumPy alone has no erfc ufunc. Keep tail accuracy without a SciPy dependency.
_erfc = np.vectorize(erfc, otypes=[float])
_erf = np.vectorize(erf, otypes=[float])


def bsm(right, spot, strike, years, rate, dividend_yield, volatility):
    """European premium as float or ndarray. Numeric arguments broadcast."""
    sign = _sign(right)
    s, k, t, r, q, vol = np.broadcast_arrays(*map(
        _array, (spot, strike, years, rate, dividend_yield, volatility)))
    if (s <= 0).any() or (k <= 0).any() or (t < 0).any() or (vol < 0).any():
        raise ValueError("Require positive spot/strike and nonnegative time/volatility")

    with np.errstate(over="raise", invalid="raise", divide="raise", under="ignore"):
        a, b = s * np.exp(-q * t), k * np.exp(-r * t)
        if (a == 0).any() or (b == 0).any():
            raise ValueError("Discounted input underflow")
        width = vol * np.sqrt(t)
        # Evaluate the OTM side directly, then use parity for the ITM side.
        # The same expression handles calls and puts by exchanging a and b.
        small, large = np.minimum(a, b), np.maximum(a, b)
        # log1p preserves near-equality. Use separate logs for extreme ratios.
        near = small >= 0.5 * large
        relative = np.divide(small - large, large, out=np.zeros_like(large), where=near)
        m = np.where(near, np.log1p(relative), np.log(small) - np.log(large))
        z = np.divide(m, width, out=np.zeros_like(width), where=width > 0)
        d1, d2 = (z + width / 2) / sqrt(2), (z - width / 2) / sqrt(2)
        otm = 0.5 * (small * _erfc(-d1) - large * _erfc(-d2))
        # Avoid subtracting nearly equal CDFs close to the forward at tiny vol.
        central = 0.5 * ((small - large) + small * _erf(d1) - large * _erf(d2))
        otm = np.where((abs(d1) < 0.5) & (abs(d2) < 0.5), central, otm)
        price = np.maximum(sign * (a - b), 0) + np.where(width > 0, np.maximum(otm, 0), 0)
    return float(price) if price.ndim == 0 else price


@dataclass(frozen=True)
class Vanilla:
    """Scalar inputs shared by the pricing models and inversion."""

    right: Literal["C", "P"]
    spot: float
    strike: float
    years: float
    rate: float
    dividend_yield: float

    def __post_init__(self):
        _sign(self.right)
        for name in ("spot", "strike", "years", "rate", "dividend_yield"):
            object.__setattr__(self, name, finite(getattr(self, name), name))
        if self.spot <= 0 or self.strike <= 0 or self.years < 0:
            raise ValueError("Require positive spot/strike and nonnegative time")

    def bounds(self, model: Model = "bsm") -> tuple[float, float]:
        """Necessary bounds. American upper bounds also allow negative carry rates."""
        if not isinstance(model, str) or model not in ("bsm", "crr_european", "crr_american"):
            raise ValueError("Unknown pricing model")
        sign = _sign(self.right)
        exercise = max(sign * (self.spot - self.strike), 0.)
        if self.years == 0:
            return exercise, exercise
        a = self.spot * exp(-self.dividend_yield * self.years)
        b = self.strike * exp(-self.rate * self.years)
        if not (0 < a < float("inf") and 0 < b < float("inf")):
            raise ValueError("Discounted inputs outside numeric range")
        lower = max(sign * (a - b), 0.)
        upper = a if sign == 1 else b
        if model == "crr_american":
            lower = max(lower, exercise)
            upper = max(upper, self.spot if sign == 1 else self.strike)
        return lower, upper

    def price(self, volatility: float, *, model: Model = "bsm",
              steps: int = DEFAULT_STEPS) -> float:
        """Theoretical premium. CRR uses equally spaced exercise dates through expiry."""
        vol = finite(volatility, "volatility")
        if vol < 0:
            raise ValueError("Negative volatility")
        if isinstance(model, str) and model == "bsm":
            return bsm(self.right, self.spot, self.strike, self.years,
                       self.rate, self.dividend_yield, vol)
        lower, _ = self.bounds(model)
        if type(steps) is not int or steps < 1:
            raise ValueError("Expected positive integer steps")
        if not self.years:
            return lower
        american = model == "crr_american"
        sign = _sign(self.right)
        s, k, r, q = self.spot, self.strike, self.rate, self.dividend_yield
        if not vol:
            if not american:
                return lower
            # The best deterministic exercise date can be interior.
            t = np.linspace(0, self.years, steps + 1)
            discounted = s * np.exp(-q * t) - k * np.exp(-r * t)
            return max(lower, float(np.max(sign * discounted)))

        dt = self.years / steps
        x, drift = vol * sqrt(dt), (r - q) * dt
        if not -x < drift < x:
            raise ValueError("Invalid CRR probability: increase steps or check carry/volatility")
        p = expm1(drift + x) / expm1(2 * x)
        if not 0 < p < 1:
            raise ValueError("Degenerate CRR probability")
        discount = exp(-r * dt)
        with np.errstate(over="raise", invalid="raise"):
            # Every layer selects a stride-two slice from the same payoff grid.
            nodes = s * np.exp(x * np.arange(-steps, steps + 1))
            if nodes[0] == 0:
                raise ValueError("CRR node underflow")
            payoff = np.maximum(sign * (nodes - k), 0.)
            values = payoff[::2]
            for i in range(steps - 1, -1, -1):
                values = discount * ((1 - p) * values[:-1] + p * values[1:])
                if american:
                    np.maximum(values, payoff[steps-i:steps+i+1:2], out=values)
        return float(values[0])
