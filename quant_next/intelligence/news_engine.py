"""News/event intelligence engine.

Ingests news events, scores their trading impact, tracks novelty decay,
and aggregates entity-level sentiment. This is the information-advantage
layer: faster and better interpretation of events than the crowd.

Design:
- Impact = sentiment x credibility x novelty x category_weight x time_decay
- Novelty: token-overlap vs recent coverage (duplicate stories decay fast)
- Decay: exponential half-life in hours (news is perishable)
- Pluggable scorer: default lexicon baseline; set_scorer() accepts an
  LLM-backed callable later. The lexicon is a BASELINE, not production NLP.

PIT guarantee: aggregate_sentiment(symbol, as_of) only uses events
published at or before as_of.
"""

from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple
from dataclasses import dataclass, field
import math
import logging

logger = logging.getLogger(__name__)

_POSITIVE = {
    "beat", "beats", "surge", "surges", "jump", "jumps", "rally", "upgrade",
    "record", "profit", "growth", "win", "wins", "approval", "approved",
    "launch", "breakthrough", "raises", "bullish", "outperform", "soar",
    "strong", "boost", "expansion", "order", "orders", "contract",
}
_NEGATIVE = {
    "miss", "misses", "plunge", "plunges", "crash", "downgrade", "loss",
    "fraud", "probe", "ban", "recall", "lawsuit", "bearish", "underperform",
    "warns", "warning", "cuts", "cut", "slump", "default", "scandal",
    "investigation", "penalty", "fine", "resign", "weak", "fall", "falls",
}

CATEGORY_WEIGHTS = {
    "earnings": 1.0, "guidance": 1.2, "regulatory": 1.1, "macro": 0.9,
    "product": 0.8, "m_and_a": 1.3, "scandal": 1.4, "governance": 1.3,
    "fraud": 1.5, "bankruptcy": 1.5, "order_win": 1.0, "analyst": 0.6,
    "general": 0.4,
}

STRUCTURAL_CATEGORIES = {"fraud", "bankruptcy", "governance", "scandal"}


@dataclass(frozen=True)
class NewsEvent:
    event_id: str
    headline: str
    source: str
    published_at: datetime
    entities: Tuple[str, ...]
    category: str = "general"
    sentiment: Optional[float] = None
    credibility: float = 0.5
    body: str = ""


def lexicon_sentiment(text: str) -> float:
    """Baseline lexicon scorer. Returns -1..1."""
    tokens = set(text.lower().replace(",", " ").replace(".", " ").split())
    pos = len(tokens & _POSITIVE)
    neg = len(tokens & _NEGATIVE)
    if pos + neg == 0:
        return 0.0
    return (pos - neg) / (pos + neg)


class NewsEngine:
    """Event ingestion, impact scoring, entity sentiment aggregation."""

    def __init__(self, half_life_hours: float = 12.0, novelty_memory: int = 20):
        self._events: List[NewsEvent] = []
        self._half_life = half_life_hours
        self._novelty_memory = novelty_memory
        self._scorer: Callable[[str], float] = lexicon_sentiment
        self._recent_tokens: Dict[str, List[set]] = {}

    def set_scorer(self, scorer: Callable[[str], float]) -> None:
        """Plug in an LLM-backed sentiment scorer (must return -1..1)."""
        self._scorer = scorer

    def ingest(self, event: NewsEvent) -> float:
        novelty = self._compute_novelty(event)
        self._events.append(event)
        tokens = set(event.headline.lower().split())
        for sym in event.entities:
            hist = self._recent_tokens.setdefault(sym, [])
            hist.append(tokens)
            if len(hist) > self._novelty_memory:
                hist.pop(0)
        return novelty

    def _compute_novelty(self, event: NewsEvent) -> float:
        tokens = set(event.headline.lower().split())
        if not tokens:
            return 0.0
        max_overlap = 0.0
        for sym in event.entities:
            for prev in self._recent_tokens.get(sym, []):
                if not prev:
                    continue
                overlap = len(tokens & prev) / len(tokens | prev)
                max_overlap = max(max_overlap, overlap)
        return 1.0 - max_overlap

    def event_sentiment(self, event: NewsEvent) -> float:
        if event.sentiment is not None:
            return max(-1.0, min(1.0, event.sentiment))
        return self._scorer(event.headline + " " + event.body)

    def impact_score(self, event: NewsEvent, as_of: datetime) -> float:
        """Signed impact at as_of. Zero for future events (PIT-safe)."""
        if event.published_at > as_of:
            return 0.0
        age_hours = (as_of - event.published_at).total_seconds() / 3600.0
        decay = math.exp(-age_hours * math.log(2) / self._half_life)
        novelty = self._compute_novelty_at(event)
        cat_w = CATEGORY_WEIGHTS.get(event.category, 0.4)
        return self.event_sentiment(event) * event.credibility * novelty * cat_w * decay

    def _compute_novelty_at(self, event: NewsEvent) -> float:
        """Novelty vs events published BEFORE this one (PIT-safe)."""
        tokens = set(event.headline.lower().split())
        if not tokens:
            return 0.0
        max_overlap = 0.0
        for other in self._events:
            if other.event_id == event.event_id:
                continue
            if other.published_at >= event.published_at:
                continue
            if not set(other.entities) & set(event.entities):
                continue
            prev = set(other.headline.lower().split())
            if prev:
                overlap = len(tokens & prev) / len(tokens | prev)
                max_overlap = max(max_overlap, overlap)
        return 1.0 - max_overlap

    def aggregate_sentiment(self, symbol: str, as_of: datetime,
                            window_hours: float = 72.0) -> float:
        """Decayed aggregate impact for one symbol, PIT-safe. Clamped -1..1."""
        cutoff = as_of - timedelta(hours=window_hours)
        total = 0.0
        for ev in self._events:
            if symbol in ev.entities and cutoff <= ev.published_at <= as_of:
                total += self.impact_score(ev, as_of)
        return max(-1.0, min(1.0, total))

    def detect_breaking(self, as_of: datetime, threshold: float = 0.35,
                        max_age_minutes: float = 30.0) -> List[NewsEvent]:
        """High-impact fresh events that should trigger intraday activation."""
        cutoff = as_of - timedelta(minutes=max_age_minutes)
        out = []
        for ev in self._events:
            if cutoff <= ev.published_at <= as_of:
                if abs(self.impact_score(ev, as_of)) >= threshold:
                    out.append(ev)
        return out

    def has_structural_negative(self, symbol: str, as_of: datetime,
                                window_hours: float = 168.0) -> bool:
        """True if recent structural-damage news (fraud/bankruptcy/etc)."""
        cutoff = as_of - timedelta(hours=window_hours)
        for ev in self._events:
            if (symbol in ev.entities and ev.category in STRUCTURAL_CATEGORIES
                    and cutoff <= ev.published_at <= as_of
                    and self.event_sentiment(ev) < -0.3):
                return True
        return False

    @property
    def event_count(self) -> int:
        return len(self._events)
