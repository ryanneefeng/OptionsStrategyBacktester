"""Standard physical SPY PM terms. No inference from observed quote dates."""

from datetime import date, timedelta
from functools import lru_cache


class UnsupportedExpiry(ValueError):
    """The supplied terms do not establish a supported SPY PM close."""


# Cboe RG13-118 and MIAX's September 19, 2013 listing alert (see docs/phase-4.md).
_GRANDFATHERED_SPY = frozenset({date(2015, 12, 19)})


@lru_cache(maxsize=32)
def _sessions(year: int) -> frozenset[date]:
    # Keep Phase 2 independent of the optional historical calendar dependency.
    import exchange_calendars as xc

    calendar = xc.get_calendar("XNYS", start=date(year, 1, 1), end=date(year, 12, 31))
    return frozenset(calendar.sessions.date)


def is_spy_session(day: date) -> bool:
    return day in _sessions(day.year)


@lru_cache(maxsize=8192)
def spy_pm_reference(expiry: date) -> date:
    """Last session and PM valuation close for a verified standard SPY listing.

    Use the full exchange schedule, independent of replay window boundaries or
    gaps in the feed. Only the documented Saturday convention can roll back.
    """
    if expiry.weekday() == 6:
        raise UnsupportedExpiry("unsupported Sunday expiration")
    if expiry.weekday() != 5:
        if not is_spy_session(expiry):
            raise UnsupportedExpiry("weekday expiration on an exchange closure")
        return expiry

    friday = expiry - timedelta(days=1)
    if not 15 <= friday.day <= 21:
        raise UnsupportedExpiry("Saturday does not follow the third Friday")
    if expiry >= date(2015, 2, 1) and expiry not in _GRANDFATHERED_SPY:
        raise UnsupportedExpiry("unverified grandfathered Saturday expiration for SPY")
    # The third Friday and its prior sessions are in the same calendar year.
    return max(day for day in _sessions(expiry.year) if day <= friday)
