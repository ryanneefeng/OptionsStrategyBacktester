"""Contract selection uses a single observed chain and the exchange calendar."""

from collections import Counter, defaultdict
from datetime import date
from itertools import product

from src.engine import Contract, Leg, Order, Session
from src.engine.expiry import UnsupportedExpiry, spy_pm_reference

from .config import Settings
from .strategies import Strategy


class Unavailable(ValueError):
    """An intention could not be constructed from this session."""


def reference_for_listing(c: Contract) -> date:
    """Validate supplied cutoffs against the standard terms supported by replay."""
    if c.multiplier != 100 or c.settlement != "physical" or c.exercise != "A" or c.timing != "PM":
        raise UnsupportedExpiry("incompatible terms")
    reference = spy_pm_reference(c.expiry)
    if c.valuation_date not in (None, reference):
        raise UnsupportedExpiry("inconsistent PM valuation date")
    if c.last_trading_day not in (None, reference):
        raise UnsupportedExpiry("unsupported last trading day for standard PM terms")
    return reference


def _strikes(strategy, books, spot, tolerance):
    """Match ATM legs jointly. For verticals optimize each side over ordered pairs."""
    if strategy.legs[0][1] == 100:
        common = set.intersection(*(set(book) for book in books))
        if not common:
            return None
        strike = min(common, key=lambda k: (abs(k - spot), k))
        if abs(strike - spot) > tolerance:
            return None
        return [book[strike] for book in books]

    chosen = [None] * len(books)
    for right in ("C", "P"):
        indices = [i for i, leg in enumerate(strategy.legs) if leg[0] == right]
        if not indices:
            continue
        targets = [spot * strategy.legs[i][1] / 100 for i in indices]
        candidates = [[k for k in books[i] if abs(k - target) <= tolerance
                       and (k > spot if right == "C" else k < spot)]
                      for i, target in zip(indices, targets)]
        # V1 describes the inner strike first on each wing.
        ordered = (ks for ks in product(*candidates)
                   if len(ks) == 1 or abs(ks[0] - spot) < abs(ks[1] - spot))
        best = min(ordered, key=lambda ks: (sum(abs(k - t) for k, t in zip(ks, targets)), ks),
                   default=None)
        if best is None:
            return None
        for i, k in zip(indices, best):
            chosen[i] = books[i][k]
    return chosen


def select(strategy: Strategy, session: Session, settings: Settings,
           next_day: date, exchange_dates: set[date]) -> Order:
    if strategy.shares and not settings.stock_close_proxy:
        raise Unavailable("stock close proxy disabled")
    spot = session.underlying_close
    if spot is None:
        raise Unavailable("missing underlying")
    rejected = Counter()
    chain = defaultdict(dict)
    # Group and rank by the original legal expiration. Different legal dates
    # can share a reference close, which cannot form a calendar spread.
    references = {}
    for quote in session.quotes:
        c = quote.contract
        reason = quote.problem(session.day)
        if not reason:
            try:
                reference = reference_for_listing(c)
            except UnsupportedExpiry as exc:
                reason = str(exc)
            else:
                if reference not in exchange_dates:
                    reason = "PM reference session absent from exchange calendar"
                elif reference <= next_day:
                    reason = "next execution at or after PM valuation cutoff"
        if not reason and not settings.quality(quote):
            reason = "quote quality"
        if reason:
            rejected[reason] += 1
            continue
        references[c.expiry] = reference
        book = chain[c.expiry, c.right]
        if c.strike not in book or c.option_id < book[c.strike]:
            book[c.strike] = c.option_id
    if not references:
        raise Unavailable(f"no eligible contracts: {dict(sorted(rejected.items()))}")

    def tenors(target):
        return sorted((abs((expiry - session.day).days - target), expiry)
                      for expiry in references
                      if abs((expiry - session.day).days - target) <= settings.tolerance_days)

    near = tenors(settings.near_days)
    if strategy.calendar:
        far = tenors(settings.far_days)
        pairs = sorted((a+b, left, right) for a, left in near
                       for b, right in far
                       if left < right and references[left] < references[right])
        if not pairs and near and far:
            raise Unavailable("calendar requires strictly increasing expirations and PM reference dates")
    else:
        pairs = [(distance, expiry, expiry) for distance, expiry in near]
    if not pairs:
        detail = f" (exclusions {dict(sorted(rejected.items()))})" if rejected else ""
        raise Unavailable(f"no eligible expiration within tolerance{detail}")
    for _, first, last in pairs:
        books = [chain[first if i == 0 else last, right]
                 for i, (right, _, _) in enumerate(strategy.legs)]
        keys = _strikes(strategy, books, spot, settings.strike_tolerance * spot)
        if keys is not None:
            legs = tuple(Leg(key, signed * settings.lots, "open")
                         for key, (_, _, signed) in zip(keys, strategy.legs))
            return Order(legs, strategy.shares * settings.lots)
    raise Unavailable("no complete matched strikes within tolerance")
