"""Bracketed scalar IV inversion. A failed result never carries a volatility."""

from dataclasses import dataclass
from math import sqrt, ulp
from typing import Literal

from .models import DEFAULT_STEPS, Model, Vanilla, finite


@dataclass(frozen=True)
class IVResult:
    status: Literal["ok", "invalid", "unavailable", "unidentifiable", "nonconvergent"]
    reason: str = ""
    volatility: float | None = None
    iterations: int = 0
    residual: float | None = None  # model minus observed, per share
    bracket: tuple[float, float] | None = None


def implied_volatility(option: Vanilla, premium: float | None, *, model: Model = "bsm",
                       steps: int = DEFAULT_STEPS, max_vol: float = 8.,
                       vol_tol: float = 1e-9, price_tol: float = 1e-8,
                       max_iterations: int = 100, tree_iv_tol: float = 0.002) -> IVResult:
    """Invert a per-share price. Require both price and IV convergence.

    For trees, also require the premium to remain bracketed within tree_iv_tol
    annual decimal volatility on even and odd refined grids.
    """
    if premium is None:
        return IVResult("unavailable", "missing premium")
    try:
        target = finite(premium, "premium")
        cap = finite(max_vol, "max_vol")
        vtol = finite(vol_tol, "vol_tol")
        ptol = finite(price_tol, "price_tol")
        refinement = finite(tree_iv_tol, "tree_iv_tol")
        if min(cap, vtol, ptol, refinement) <= 0:
            raise ValueError("Expected positive cap and tolerances")
        if type(max_iterations) is not int or max_iterations < 1:
            raise ValueError("Expected positive integer max_iterations")
        lower, upper = option.bounds(model)
        floor = option.price(0., model=model, steps=steps)
    except (ValueError, ArithmeticError) as exc:
        return IVResult("invalid", str(exc))

    # Separate numerical resolution from the requested residual tolerance.
    resolution = 16 * ulp(max(upper, option.strike, option.spot))
    if target < 0 or target < max(lower, floor) - resolution or target > upper + resolution:
        return IVResult("invalid", "outside model price bounds")
    if not option.years:
        return IVResult("unidentifiable", "expired")
    if target - floor <= resolution or upper - target <= resolution:
        return IVResult("unidentifiable", "at numerical bound or exercise plateau")

    tree = model != "bsm"
    # At the strict CRR probability boundary the path becomes deterministic.
    # Use this limit for bracketing only. Never price inside the invalid gap.
    def probability_limit(depth):
        return abs(option.rate - option.dividend_yield) * sqrt(option.years / depth)

    limit = probability_limit(steps) if tree else 0.
    lo = limit
    if lo >= cap:
        return IVResult("nonconvergent", "no admissible volatility below cap")
    hi = min(cap, max(0.5, 2 * lo))
    iteration, residual = 0, None

    def failure(reason):
        return IVResult("nonconvergent", reason, iterations=iteration,
                        residual=residual, bracket=(lo, hi))

    def error(vol, depth=steps):
        return option.price(vol, model=model, steps=depth) - target

    try:
        residual = error(hi)
        while residual < 0 and hi < cap:
            lo, hi = hi, min(cap, hi * 2)
            residual = error(hi)
        if residual < 0:
            return failure("premium not bracketed below volatility cap")
        for iteration in range(1, max_iterations + 1):
            mid = lo + (hi - lo) / 2
            if mid == lo or mid == hi:
                return failure("floating point bracket exhausted")
            residual = error(mid)
            if residual < 0:
                lo = mid
            else:
                hi = mid
            if hi - lo <= vtol and abs(residual) <= ptol:
                # A small price residual alone can conceal a flat objective.
                probe = max(4 * vtol, 1e-7)
                flat_below = mid - probe > limit and error(mid - probe) >= -resolution
                if flat_below or error(mid + probe) <= resolution:
                    return IVResult("unidentifiable", "insufficient price sensitivity",
                                    iterations=iteration, residual=residual, bracket=(lo, hi))
                if tree:
                    for n in (2 * steps, 2 * steps + 1):
                        bottom = max(0., mid - refinement)
                        low_price = error(bottom if bottom > probability_limit(n) else 0., n)
                        if low_price >= -resolution or error(mid + refinement, n) <= resolution:
                            return failure(f"IV unstable on refined tree ({n} steps)")
                return IVResult("ok", volatility=mid, iterations=iteration,
                                residual=residual, bracket=(lo, hi))
        return failure("iteration limit")
    except (ArithmeticError, ValueError) as exc:
        return failure(f"model evaluation failed: {exc}")
