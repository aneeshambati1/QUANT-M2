"""Contrarian detector: profit from overreaction, not structural decline.

The behavioral-advantage layer. Markets overreact to bad news because of
forced selling, career risk, and panic. This module identifies panic
signatures that are LIKELY overreactions and screens OUT value traps
(fraud, bankruptcy, governance damage).

Philosophy: the trade everyone laughs at is profitable only when the
crowd's reason for selling is emotional/forced, not informational.
We require: price climax + volume climax + sentiment extreme + NO
structural damage news. Invalidation is explicit and pre-registered.
"""

from datetime import date, datetime
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
import math
import logging

from quant_next.intelligence.news_engine import NewsEngine

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ContrarianSignal:
    symbol: str
    as_of: date
    overreaction_score: float
    drawdown_from_peak: float
    volume_climax_ratio: float
    sentiment_extreme: float
    thesis: str
    invalidation: str
    reversion_target: float
    structural_risk: bool


class ContrarianDetector:
    DROP_VOL_MULTIPLE = 3.0
    VOLUME_CLIMAX = 2.5
    SENTIMENT_EXTREME = -0.3
    MIN_DRAWDOWN = 0.15
    MIN_OBS = 70

    def __init__(self, news_engine: Optional[NewsEngine] = None):
        self._news = news_engine

    def detect(self, symbol, price_series, volume_series, as_of,
               as_of_dt=None) -> Optional[ContrarianSignal]:
        avail = [(d, float(p)) for d, p in price_series if d <= as_of]
        if len(avail) < self.MIN_OBS:
            return None
        closes = [p for _, p in avail]

        peak60 = max(closes[-60:])
        drawdown = (peak60 - closes[-1]) / peak60 if peak60 > 0 else 0.0
        if drawdown < self.MIN_DRAWDOWN:
            return None

        ret5 = closes[-1] / closes[-6] - 1.0 if closes[-6] > 0 else 0.0
        rets = [(closes[i] - closes[i-1]) / closes[i-1]
                for i in range(1, len(closes)) if closes[i-1] > 0]
        daily_vol = _std(rets[-20:]) if len(rets) >= 20 else 0.02
        drop_threshold = self.DROP_VOL_MULTIPLE * daily_vol * math.sqrt(5)
        if ret5 > -drop_threshold:
            return None

        vol_avail = [v for d, v in volume_series if d <= as_of]
        if len(vol_avail) < 30:
            return None
        avg_vol = sum(vol_avail[-30:-1]) / 29.0
        climax = vol_avail[-1] / avg_vol if avg_vol > 0 else 0.0
        if climax < self.VOLUME_CLIMAX:
            return None

        sentiment = 0.0
        structural = False
        if self._news is not None and as_of_dt is not None:
            sentiment = self._news.aggregate_sentiment(symbol, as_of_dt)
            structural = self._news.has_structural_negative(symbol, as_of_dt)

        if structural:
            return ContrarianSignal(
                symbol=symbol, as_of=as_of, overreaction_score=0.0,
                drawdown_from_peak=round(drawdown, 4),
                volume_climax_ratio=round(climax, 4),
                sentiment_extreme=round(sentiment, 4),
                thesis="REJECTED: structural damage news present",
                invalidation="Structural decline is NOT overreaction. Do not catch.",
                reversion_target=0.0, structural_risk=True)

        if sentiment > self.SENTIMENT_EXTREME:
            return None

        score = self._score(drawdown, climax, sentiment)
        return ContrarianSignal(
            symbol=symbol, as_of=as_of, overreaction_score=round(score, 4),
            drawdown_from_peak=round(drawdown, 4),
            volume_climax_ratio=round(climax, 4),
            sentiment_extreme=round(sentiment, 4),
            thesis=(f"Panic climax: {drawdown:.0%} off peak, {climax:.1f}x volume, "
                    f"sentiment {sentiment:.2f}. Forced/emotional selling likely."),
            invalidation=("If next 5 sessions make new lows on rising volume with "
                          "negative structural news, exit immediately. This is a trap."),
            reversion_target=0.5, structural_risk=False)

    @staticmethod
    def _score(drawdown, climax, sentiment):
        d = min(1.0, drawdown / 0.40)
        c = min(1.0, (climax - 2.0) / 4.0)
        s = min(1.0, abs(sentiment))
        return 0.4 * d + 0.3 * c + 0.3 * s


def _std(vals):
    if len(vals) < 2:
        return 0.0
    m = sum(vals) / len(vals)
    return math.sqrt(sum((v - m) ** 2 for v in vals) / (len(vals) - 1))
