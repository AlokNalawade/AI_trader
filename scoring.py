"""
Composite contract-level anomaly scoring and underlying context classification.
"""

import math
from providers import UnderlyingSnapshot


def compute_contract_anomaly_score(
    volume: int,
    open_interest: int,
    premium: float,
    bid: float,
    ask: float,
    implied_volatility: float = 0.0,
) -> float:
    """
    Compute a 0-100 composite anomaly score for a single option contract.

    Components:
    - Vol/OI ratio (up to 40 pts): rewards unusual turnover relative to existing OI.
    - Dollar premium (up to 35 pts): log-scaled institutional-sized notional flow.
    - Spread tightness (up to 15 pts): rewards liquid contracts with tight bid/ask.
    - Absolute volume (up to 10 pts): rewards deeper contract participation.
    """
    vol_oi = (volume / open_interest) if open_interest > 0 else float(volume)
    vol_oi_score = min(40.0, math.log1p(max(0.0, vol_oi)) * 12.0)

    premium_score = min(35.0, max(0.0, (math.log10(max(1.0, premium)) - 3.0) * 10.0))

    if ask > 0 and bid > 0 and ask >= bid:
        spread_pct = (ask - bid) / ask
        spread_score = max(0.0, 15.0 * (1.0 - min(spread_pct / 0.25, 1.0)))
    else:
        spread_score = 0.0

    volume_score = min(10.0, math.log10(max(1.0, float(volume))) * 2.5)

    total = vol_oi_score + premium_score + spread_score + volume_score
    return round(min(100.0, max(0.0, total)), 2)


def classify_underlying_context(snapshot: UnderlyingSnapshot) -> str:
    """
    Classify whether the underlying stock is already moving on unusual volume
    or is still quiet (making unusual options activity a potential leading signal).

    NOTE: This is context metadata only and must NOT gate options scanning.
    """
    rel_vol = snapshot.relative_volume
    if rel_vol >= 2.0:
        return "HIGH_REL_VOL"
    if rel_vol >= 1.3:
        return "ELEVATED_UNDERLYING"
    return "QUIET_UNDERLYING"
