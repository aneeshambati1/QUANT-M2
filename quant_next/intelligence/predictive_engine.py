"""Online-learning predictive engine with calibrated probabilities.

Per-horizon logistic models (SGD) that learn P(price up) from PIT-safe
features, plus a linear head for expected return and residual-quantile
prediction intervals. This is the analytical-advantage layer.

Leakage guards:
- update() requires the label window to be fully in the past
- features must be computed only from data <= as_of
- calibration tracked on RESOLVED out-of-sample predictions only

HONEST SCOPE: online linear baseline, not a deep model. The correct first
predictive layer: interpretable, leak-resistant, upgradable. Whether it
has edge is an empirical question for walk-forward.
"""

from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field
from collections import deque
import math
import logging

logger = logging.getLogger(__name__)

FEATURE_NAMES = (
    "mom_20d", "mom_60d", "vol_ratio", "dist_ma50", "autocorr_5d",
    "news_impact", "regime_trend", "regime_highvol", "rsi_14", "volume_z",
)
N_FEATURES = len(FEATURE_NAMES)


@dataclass(frozen=True)
class Prediction:
    symbol: str
    as_of: date
    horizon_days: int
    prob_up: float
    expected_return: float
    interval_low: float
    interval_high: float
    n_train: int
    confidence: float


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


class _OnlineLogistic:
    def __init__(self, lr: float = 0.05, l2: float = 1e-4):
        self.w = [0.0] * N_FEATURES
        self.b = 0.0
        self.lr = lr
        self.l2 = l2
        self.n = 0
        self.mean = [0.0] * N_FEATURES
        self.m2 = [0.0] * N_FEATURES

    def _standardize(self, x: List[float]) -> List[float]:
        out = []
        for i in range(N_FEATURES):
            var = self.m2[i] / max(self.n - 1, 1) if self.n > 1 else 1.0
            std = math.sqrt(var) if var > 1e-12 else 1.0
            out.append((x[i] - self.mean[i]) / std)
        return out

    def partial_fit(self, x: List[float], y: int) -> None:
        self.n += 1
        for i in range(N_FEATURES):
            delta = x[i] - self.mean[i]
            self.mean[i] += delta / self.n
            self.m2[i] += delta * (x[i] - self.mean[i])
        z = self._standardize(x)
        p = _sigmoid(sum(wi * zi for wi, zi in zip(self.w, z)) + self.b)
        err = p - y
        for i in range(N_FEATURES):
            self.w[i] -= self.lr * (err * z[i] + self.l2 * self.w[i])
        self.b -= self.lr * err

    def predict_proba(self, x: List[float]) -> float:
        if self.n < 10:
            return 0.5
        z = self._standardize(x)
        return _sigmoid(sum(wi * zi for wi, zi in zip(self.w, z)) + self.b)


class _OnlineLinear:
    def __init__(self, lr: float = 0.02):
        self.w = [0.0] * N_FEATURES
        self.b = 0.0
        self.lr = lr
        self.n = 0

    def partial_fit(self, x: List[float], y: float) -> None:
        self.n += 1
        pred = sum(wi * xi for wi, xi in zip(self.w, x)) + self.b
        err = pred - y
        scale = self.lr / math.sqrt(self.n)
        for i in range(N_FEATURES):
            self.w[i] -= scale * err * x[i]
        self.b -= scale * err

    def predict(self, x: List[float]) -> float:
        if self.n < 10:
            return 0.0
        return sum(wi * xi for wi, xi in zip(self.w, x)) + self.b


class PredictiveEngine:
    HORIZONS = (1, 5, 20)

    def __init__(self):
        self._logistic = {h: _OnlineLogistic() for h in self.HORIZONS}
        self._linear = {h: _OnlineLinear() for h in self.HORIZONS}
        self._residuals = {h: deque(maxlen=500) for h in self.HORIZONS}
        self._resolved: List[Tuple[float, int]] = []
        self._pending: Dict[Tuple[str, int, date], float] = {}

    def update(self, features: List[float], feature_as_of: date,
               realized_return: float, horizon_days: int, label_date: date) -> None:
        if horizon_days not in self.HORIZONS:
            raise ValueError(f"Unsupported horizon {horizon_days}")
        if label_date <= feature_as_of:
            raise ValueError("label_date must be after feature_as_of (leakage guard)")
        if (label_date - feature_as_of).days < horizon_days:
            raise ValueError("label window not fully elapsed (leakage guard)")
        y = 1 if realized_return > 0 else 0
        self._logistic[horizon_days].partial_fit(features, y)
        self._linear[horizon_days].partial_fit(features, realized_return)

    def predict(self, symbol: str, features: List[float], as_of: date,
                horizon_days: int = 5) -> Prediction:
        if horizon_days not in self.HORIZONS:
            raise ValueError(f"Unsupported horizon {horizon_days}")
        if len(features) != N_FEATURES:
            raise ValueError(f"Expected {N_FEATURES} features, got {len(features)}")
        model = self._logistic[horizon_days]
        p = model.predict_proba(features)
        mu = self._linear[horizon_days].predict(features)
        lo, hi = self._interval(horizon_days, mu)
        self._pending[(symbol, horizon_days, as_of)] = p
        conf = self._confidence(model.n)
        return Prediction(
            symbol=symbol, as_of=as_of, horizon_days=horizon_days,
            prob_up=round(p, 4), expected_return=round(mu, 6),
            interval_low=round(lo, 6), interval_high=round(hi, 6),
            n_train=model.n, confidence=round(conf, 4))

    def resolve(self, symbol: str, horizon_days: int, as_of: date,
                realized_return: float) -> None:
        key = (symbol, horizon_days, as_of)
        if key in self._pending:
            p = self._pending.pop(key)
            self._resolved.append((p, 1 if realized_return > 0 else 0))
            self._residuals[horizon_days].append(realized_return)

    def _interval(self, horizon: int, mu: float) -> Tuple[float, float]:
        res = list(self._residuals[horizon])
        if len(res) < 20:
            width = 0.02 * math.sqrt(horizon)
            return mu - width, mu + width
        res.sort()
        lo = res[int(0.10 * (len(res) - 1))]
        hi = res[int(0.90 * (len(res) - 1))]
        return min(lo, mu), max(hi, mu)

    def _confidence(self, n_train: int) -> float:
        sample_factor = min(1.0, n_train / 300.0)
        brier = self.brier_score()
        cal_factor = max(0.0, 1.0 - max(0.0, brier - 0.20) * 4.0) if brier is not None else 0.5
        return sample_factor * cal_factor

    def brier_score(self) -> Optional[float]:
        if len(self._resolved) < 20:
            return None
        return sum((p - y) ** 2 for p, y in self._resolved) / len(self._resolved)

    def calibration_report(self) -> Dict[str, float]:
        return {
            "n_resolved": len(self._resolved),
            "brier_score": self.brier_score() if self.brier_score() is not None else -1.0,
            "n_train_1d": self._logistic[1].n,
            "n_train_5d": self._logistic[5].n,
            "n_train_20d": self._logistic[20].n,
        }


def build_features(price_series, as_of, news_impact=0.0, regime_trend=0.0,
                   regime_highvol=0.0, volumes=None) -> List[float]:
    """PIT-safe feature vector. Only uses data <= as_of."""
    avail = [(d, p) for d, p in price_series if d <= as_of]
    closes = [float(p) for _, p in avail]
    n = len(closes)
    if n < 61:
        return [0.0] * N_FEATURES

    mom20 = closes[-1] / closes[-21] - 1.0 if closes[-21] > 0 else 0.0
    mom60 = closes[-1] / closes[-61] - 1.0 if closes[-61] > 0 else 0.0

    rets = [(closes[i] - closes[i-1]) / closes[i-1]
            for i in range(1, n) if closes[i-1] > 0]
    short = rets[-20:]
    long_ = rets[-120:] if len(rets) >= 120 else rets
    sv = _std(short)
    lv = _std(long_)
    vol_ratio = sv / lv if lv > 1e-9 else 1.0

    ma50 = sum(closes[-50:]) / 50.0
    dist_ma = closes[-1] / ma50 - 1.0 if ma50 > 0 else 0.0
    ac = _autocorr(rets[-30:], 5) if len(rets) >= 30 else 0.0
    rsi = _rsi(closes, 14)

    vol_z = 0.0
    if volumes:
        va = [v for d, v in volumes if d <= as_of]
        if len(va) >= 30:
            recent = va[-1]
            base = va[-30:-1]
            m = sum(base) / len(base)
            sd = _std([float(x) for x in base])
            vol_z = (recent - m) / sd if sd > 1e-9 else 0.0

    return [mom20, mom60, vol_ratio, dist_ma, ac,
            news_impact, regime_trend, regime_highvol, rsi, vol_z]


def _std(vals):
    if len(vals) < 2:
        return 0.0
    m = sum(vals) / len(vals)
    return math.sqrt(sum((v - m) ** 2 for v in vals) / (len(vals) - 1))


def _autocorr(vals, lag):
    n = len(vals)
    if n <= lag + 2:
        return 0.0
    m = sum(vals) / n
    num = sum((vals[i] - m) * (vals[i-lag] - m) for i in range(lag, n))
    den = sum((v - m) ** 2 for v in vals)
    return num / den if den > 1e-12 else 0.0


def _rsi(closes, period):
    if len(closes) < period + 1:
        return 50.0
    gains, losses = 0.0, 0.0
    for i in range(len(closes) - period, len(closes)):
        ch = closes[i] - closes[i-1]
        if ch > 0:
            gains += ch
        else:
            losses -= ch
    if losses == 0:
        return 100.0
    rs = gains / losses
    return 100.0 - 100.0 / (1.0 + rs)
