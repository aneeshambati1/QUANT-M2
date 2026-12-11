"""Whole-market opportunity hunter: asymmetry + boom detection.

Scans the ENTIRE universe (including high-volume penny stocks) for
asymmetric setups: expected_value = prob*upside - (1-prob)*downside.

BOOM DETECTION v3:
- Price-action boom detection remains active without news.
- Short/aggressive bucket now requires MULTI-SIGNAL confirmation:
  * volatility compression breakout
  * volume ignition
  * momentum acceleration
  * strong news impact
- A single weak signal is not enough for the short bucket.
- Penny-stock booms are demoted to mid unless confirmation is very strong.

HONEST SCOPE: prob_up here is a transparent heuristic baseline. It is
meant to be REPLACED by PredictiveEngine's calibrated probabilities.
Boom detection is structural, not a profit guarantee.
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
    horizon_bucket: str          # "short" / "mid" / "long"
    expected_return: float
    prob_up: float
    upside: float                # target move (positive)
    downside: float              # stop move (positive)
    asymmetry: float             # upside / downside
    boom_score: float            # 0..1 potential for a large move
    liquidity_score: float       # 0..1
    size_class: str              # "penny"/"small"/"mid"/"large"
    catalyst: str
    expected_value: float        # prob*upside - (1-prob)*downside


@dataclass
class StockData:
    prices: List[Tuple[date, float]]
    volumes: List[Tuple[date, int]]
    turnover: float              # latest daily turnover (rupees)
    news_impact: float = 0.0     # -1..1 from NewsEngine
    catalyst: str = ""


def _std(vals: List[float]) -> float:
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
    PENNY_TURNOVER_MIN = 50_000_000.0   # Rs 5 crore: high-volume gate
    MIN_TURNOVER = 10_000_000.0         # Rs 1 crore general liquidity floor
    MIN_EV = 0.0025                     # minimum expected value after rough cost
    MIN_OBS = 50                        # minimum trading days of history

    # v3 short-bucket gates
    SHORT_BOOM_THRESHOLD = 0.55
    SHORT_CONFIRMATIONS = 2
    SHORT_MIN_RAW_PROB = 0.58

    NEWS_BOOM_THRESHOLD = 0.50
    NEWS_BOOM_MIN_RAW_PROB = 0.60
    NEWS_STRONG_IMPACT = 0.35

    PENNY_SHORT_CONFIRMATIONS = 3
    PENNY_SHORT_TURNOVER_MIN = 100_000_000.0

    def classify_size(self, price: float) -> str:
        if price <= self.PENNY_PRICE_MAX:
            return "penny"
        if price <= self.SMALL_PRICE_MAX:
            return "small"
        if price >= self.LARGE_PRICE_MIN:
            return "large"
        return "mid"

    def scan(self, market: Dict[str, StockData], as_of: date,
             regime: str = "neutral") -> List[Opportunity]:
        out: List[Opportunity] = []
        for sym, data in market.items():
            opp = self._evaluate(sym, data, as_of, regime)
            if opp is not None:
                out.append(opp)
        out.sort(key=lambda o: o.expected_value, reverse=True)
        return out

    def _evaluate(self, sym, data, as_of, regime) -> Optional[Opportunity]:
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

        # ------------------------------------------------------------------
        # Boom components v3
        # ------------------------------------------------------------------
        compression_boom = 0.0
        if compression < 0.7 and mom20 > 0:
            compression_boom = (
                _clamp((0.7 - compression) / 0.4, 0.0, 1.0)
                * _clamp(mom20 / 0.05, 0.0, 1.0)
            )

        vol_ignition = _clamp((vol_surge - 2.0) / 3.0, 0.0, 1.0)

        mom5 = closes[-1] / closes[-6] - 1.0 if len(closes) >= 6 and closes[-6] > 0 else 0.0
        mom_accel = _clamp((mom5 - mom20 * 0.25) / 0.05, 0.0, 1.0) if mom20 != 0 else 0.0

        news_boost = abs(data.news_impact) * 0.4

        boom_score = _clamp(
            0.30 * compression_boom
            + 0.25 * vol_ignition
            + 0.25 * mom_accel
            + 0.20 * news_boost,
            0.0,
            1.0,
        )

        # Count independent confirmations. One signal is not enough for short bucket.
        confirmations = 0
        if compression_boom >= 0.35:
            confirmations += 1
        if vol_ignition >= 0.35:
            confirmations += 1
        if mom_accel >= 0.35:
            confirmations += 1
        if abs(data.news_impact) >= 0.25:
            confirmations += 1

        # Preliminary probability before bucket-specific adjustments.
        raw_prob = (
            0.5
            + 0.18 * _clamp(mom20 / 0.10, -1.0, 1.0)
            + 0.15 * data.news_impact
        )
        if regime == "bear":
            raw_prob -= 0.04
        elif regime == "bull":
            raw_prob += 0.03
        raw_prob = _clamp(raw_prob, 0.35, 0.78)

        # ------------------------------------------------------------------
        # Horizon bucket assignment v3
        # ------------------------------------------------------------------
        short_price_action = (
            boom_score >= self.SHORT_BOOM_THRESHOLD
            and confirmations >= self.SHORT_CONFIRMATIONS
            and raw_prob >= self.SHORT_MIN_RAW_PROB
        )

        short_news_confirmed = (
            abs(data.news_impact) >= self.NEWS_STRONG_IMPACT
            and boom_score >= self.NEWS_BOOM_THRESHOLD
            and confirmations >= self.SHORT_CONFIRMATIONS
            and raw_prob >= self.NEWS_BOOM_MIN_RAW_PROB
        )

        if short_price_action or short_news_confirmed:
            bucket, horizon = "short", 10

            # Penny booms are manipulation-prone. Demote unless very strong.
            if size_class == "penny" and (
                confirmations < self.PENNY_SHORT_CONFIRMATIONS
                or data.turnover < self.PENNY_SHORT_TURNOVER_MIN
            ):
                bucket, horizon = "mid", 60

        elif drawdown >= 0.25 and vol_surge >= 2.0:
            bucket, horizon = "long", 120
        else:
            bucket, horizon = "mid", 60

        # ------------------------------------------------------------------
        # Payoff estimation
        # ------------------------------------------------------------------
        boom_upside_bonus = 0.5 * boom_score if bucket == "short" else 0.25 * boom_score

        upside = max(
            0.05,
            daily_vol * math.sqrt(horizon) * (2.0 + boom_upside_bonus)
            + abs(data.news_impact) * 0.10
            + boom_score * 0.05,
        )
        downside = max(0.05, daily_vol * math.sqrt(horizon))
        asymmetry = upside / downside if downside > 0 else 1.0

        # Final probability
        prob = raw_prob
        if bucket == "long" and drawdown >= 0.25:
            prob = max(prob, 0.52)
        if bucket == "short":
            prob = min(0.78, prob + 0.04 * boom_score)

        prob = _clamp(prob, 0.35, 0.78)

        expected_return = prob * upside - (1.0 - prob) * downside
        ev = expected_return - 0.003  # rough cost buffer
        if ev < self.MIN_EV:
            return None

        liquidity_score = _clamp(data.turnover / 500_000_000.0, 0.0, 1.0)

        # Catalyst label
        if abs(data.news_impact) >= 0.25 and confirmations >= 2:
            catalyst = "news_plus_price_boom"
        elif confirmations >= 3:
            catalyst = "multi_signal_boom"
        elif compression_boom >= 0.35:
            catalyst = "vol_compression_breakout"
        elif vol_ignition >= 0.35:
            catalyst = "volume_ignition"
        elif mom_accel >= 0.35:
            catalyst = "momentum_acceleration"
        elif data.catalyst:
            catalyst = data.catalyst
        else:
            catalyst = "price_setup"

        return Opportunity(
            symbol=sym,
            as_of=as_of,
            horizon_bucket=bucket,
            expected_return=round(expected_return, 6),
            prob_up=round(prob, 4),
            upside=round(upside, 6),
            downside=round(downside, 6),
            asymmetry=round(asymmetry, 4),
            boom_score=round(boom_score, 4),
            liquidity_score=round(liquidity_score, 4),
            size_class=size_class,
            catalyst=catalyst,
            expected_value=round(ev, 6),
        )
