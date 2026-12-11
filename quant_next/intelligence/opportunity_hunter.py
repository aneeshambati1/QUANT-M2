"""Whole-market opportunity hunter: asymmetry + boom detection.

BOOM DETECTION v2: works WITHOUT news via pure price-action signals:
- Volatility compression breakout (short vol << long vol + price surge)
- Volume ignition (volume > 3x average + price gap up)
- Momentum acceleration (5d return accelerating vs 20d trend)
News still boosts boom_score when present.
"""

from datetime import date
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
import math
import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Opportunity:
    symbol: str
    as_of: date
    horizon_bucket: str
    expected_return: float
    prob_up: float
    upside: float
    downside: float
    asymmetry: float
    boom_score: float
    liquidity_score: float
    size_class: str
    catalyst: str
    expected_value: float


@dataclass
class StockData:
    prices: List[Tuple[date, float]]
    volumes: List[Tuple[date, int]]
    turnover: float
    news_impact: float = 0.0
    catalyst: str = ""


def _std(vals):
    if len(vals) < 2:
        return 0.0
    m = sum(vals) / len(vals)
    return math.sqrt(sum((v - m) ** 2 for v in vals) / (len(vals) - 1))


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


class OpportunityHunter:
    PENNY_PRICE_MAX = 50.0
    SMALL_PRICE_MAX = 200.0
    LARGE_PRICE_MIN = 1000.0
    PENNY_TURNOVER_MIN = 50_000_000.0
    MIN_TURNOVER = 10_000_000.0
    MIN_EV = 0.0025
    MIN_OBS = 50

    def classify_size(self, price):
        if price <= self.PENNY_PRICE_MAX: return "penny"
        if price <= self.SMALL_PRICE_MAX: return "small"
        if price >= self.LARGE_PRICE_MIN: return "large"
        return "mid"

    def scan(self, market, as_of, regime="neutral"):
        out = []
        for sym, data in market.items():
            opp = self._evaluate(sym, data, as_of, regime)
            if opp is not None:
                out.append(opp)
        out.sort(key=lambda o: o.expected_value, reverse=True)
        return out

    def _evaluate(self, sym, data, as_of, regime):
        avail = [(d, float(p)) for d, p in data.prices if d <= as_of]
        if len(avail) < self.MIN_OBS:
            return None
        closes = [p for _, p in avail]
        price = closes[-1]
        if price <= 0:
            return None

        size_class = self.classify_size(price)
        if size_class == "penny" and data.turnover < self.PENNY_TURNOVER_MIN:
            return None
        if data.turnover < self.MIN_TURNOVER:
            return None

        rets = [(closes[i] - closes[i-1]) / closes[i-1]
                for i in range(1, len(closes)) if closes[i-1] > 0]
        daily_vol = _std(rets[-20:]) if len(rets) >= 20 else 0.02
        daily_vol = max(daily_vol, 0.008)
        mom20 = closes[-1] / closes[-21] - 1.0 if closes[-21] > 0 else 0.0
        peak60 = max(closes[-60:])
        drawdown = (peak60 - price) / peak60 if peak60 > 0 else 0.0

        vols = [v for d, v in data.volumes if d <= as_of]
        vol_surge = 1.0
        if len(vols) >= 30:
            avg = sum(vols[-30:-1]) / 29.0
            vol_surge = vols[-1] / avg if avg > 0 else 1.0

        short_vol = _std(rets[-10:]) if len(rets) >= 10 else daily_vol
        long_vol = _std(rets[-60:]) if len(rets) >= 60 else daily_vol
        compression = short_vol / long_vol if long_vol > 1e-9 else 1.0

        # BOOM SCORE v2: price-action based (works without news)
        compression_boom = 0.0
        if compression < 0.7 and mom20 > 0:
            compression_boom = _clamp((0.7 - compression) / 0.4, 0, 1) * _clamp(mom20 / 0.05, 0, 1)
        vol_ignition = _clamp((vol_surge - 2.0) / 3.0, 0, 1)
        mom5 = closes[-1] / closes[-6] - 1.0 if len(closes) >= 6 and closes[-6] > 0 else 0.0
        mom_accel = _clamp((mom5 - mom20 * 0.25) / 0.05, 0, 1) if mom20 != 0 else 0.0
        news_boost = abs(data.news_impact) * 0.4
        boom_score = _clamp(
            0.30 * compression_boom + 0.25 * vol_ignition
            + 0.25 * mom_accel + 0.20 * news_boost,
            0.0, 1.0)

        # Horizon bucket: short/aggressive via price-action OR news
        if boom_score >= 0.45:
            bucket, horizon = "short", 10
        elif drawdown >= 0.25 and vol_surge >= 2.0:
            bucket, horizon = "long", 120
        else:
            bucket, horizon = "mid", 60

        upside = max(0.05, daily_vol * math.sqrt(horizon) * 2.0
                     + abs(data.news_impact) * 0.10 + boom_score * 0.05)
        downside = max(0.05, daily_vol * math.sqrt(horizon))
        asymmetry = upside / downside

        prob = 0.5 + 0.18 * _clamp(mom20 / 0.10, -1, 1) + 0.15 * data.news_impact
        if regime == "bear": prob -= 0.04
        elif regime == "bull": prob += 0.03
        if bucket == "long" and drawdown >= 0.25: prob = max(prob, 0.52)
        if bucket == "short" and boom_score >= 0.55: prob = max(prob, 0.55)
        prob = _clamp(prob, 0.35, 0.78)

        expected_return = prob * upside - (1 - prob) * downside
        ev = expected_return - 0.003
        if ev < self.MIN_EV:
            return None

        liquidity_score = _clamp(data.turnover / 500_000_000.0, 0.0, 1.0)

        if abs(data.news_impact) > 0.2:
            catalyst = "news_driven"
        elif compression_boom > 0.3:
            catalyst = "vol_compression_breakout"
        elif vol_ignition > 0.3:
            catalyst = "volume_ignition"
        elif mom_accel > 0.3:
            catalyst = "momentum_acceleration"
        else:
            catalyst = data.catalyst or "price_setup"

        return Opportunity(
            symbol=sym, as_of=as_of, horizon_bucket=bucket,
            expected_return=round(expected_return, 6), prob_up=round(prob, 4),
            upside=round(upside, 6), downside=round(downside, 6),
            asymmetry=round(asymmetry, 4), boom_score=round(boom_score, 4),
            liquidity_score=round(liquidity_score, 4), size_class=size_class,
            catalyst=catalyst, expected_value=round(ev, 6))
