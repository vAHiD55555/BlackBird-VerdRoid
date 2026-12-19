"""Funding/carry completeness rules for paper trade accounting."""

from __future__ import annotations

import math

FUNDING_INTERVAL_SECONDS = 8 * 60 * 60


def funding_cost_for_close(broker, opened, closed, swaps_before=None, swaps_after=None):
    """Return known funding/carry cost, or None when it cannot be proven."""
    if hasattr(broker, "swaps"):
        try:
            if swaps_before is None or swaps_after is None:
                return None
            value = float(swaps_after) - float(swaps_before)
            return value if math.isfinite(value) else None
        except (TypeError, ValueError, OverflowError):
            return None

    if getattr(broker, "name", "") == "paper":
        try:
            start, end = float(opened), float(closed)
            if not math.isfinite(start) or not math.isfinite(end) or start <= 0 or end < start:
                return None
            next_settlement = (math.floor(start / FUNDING_INTERVAL_SECONDS) + 1) * FUNDING_INTERVAL_SECONDS
            return 0.0 if next_settlement > end else None
        except (TypeError, ValueError, OverflowError):
            return None
    return None
