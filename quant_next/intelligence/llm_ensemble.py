"""Multi-LLM news/thesis ensemble: Groq + Gemini + OpenRouter consensus.

Multiple models interpret news independently; the ensemble takes a robust
consensus (median) and flags disagreement. Keys are read ONLY from
environment variables (GitHub Secrets / Colab Secrets) — never hardcoded,
never logged. Free-tier friendly: caching + graceful fallback.

Plug into NewsEngine via: news_engine.set_scorer(ensemble.score)

HONEST SCOPE: model names are env-configurable defaults — verify current
free-tier model availability. The ensemble improves robustness over a
single model; it does not guarantee correct interpretation.
"""

import os
import json
import re
import statistics
import urllib.request
from abc import ABC, abstractmethod
from typing import Dict, List, Optional
import logging

logger = logging.getLogger(__name__)

_PROMPT = (
    "You are a trading-news analyst. Analyze the news for short-term price "
    "impact on the mentioned stock(s). Respond with ONLY a JSON object: "
    '{"sentiment": <float -1 to 1>, "impact": <float 0 to 1>, "category": <string>}. '
    "News: "
)


def _extract_sentiment(content: str) -> Optional[float]:
    """Robustly pull a sentiment float from an LLM response."""
    if not content:
        return None
    m = re.search(r"\{.*\}", content, re.DOTALL)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        s = float(obj.get("sentiment"))
        return max(-1.0, min(1.0, s))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


class LLMProvider(ABC):
    name: str = "base"

    @abstractmethod
    def analyze(self, text: str) -> Optional[float]:
        """Return sentiment -1..1, or None on failure/no-key."""
        ...


class GroqProvider(LLMProvider):
    name = "groq"
    URL = "https://api.groq.com/openai/v1/chat/completions"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or os.environ.get("GROQ_API_KEY")
        self.model = model or os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")

    def _build_request(self, text: str):
        payload = {"model": self.model, "temperature": 0,
                   "messages": [{"role": "user", "content": _PROMPT + text}]}
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}
        return self.URL, headers, payload

    def analyze(self, text: str) -> Optional[float]:
        if not self.api_key:
            return None
        try:
            url, headers, payload = self._build_request(text)
            req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                         headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=20) as resp:
                obj = json.loads(resp.read().decode())
            return _extract_sentiment(obj["choices"][0]["message"]["content"])
        except Exception as e:
            logger.warning("Groq analyze failed: %s", e)
            return None


class OpenRouterProvider(LLMProvider):
    name = "openrouter"
    URL = "https://openrouter.ai/api/v1/chat/completions"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY")
        self.model = model or os.environ.get("OPENROUTER_MODEL",
                                             "meta-llama/llama-3.3-70b-instruct:free")

    def _build_request(self, text: str):
        payload = {"model": self.model, "temperature": 0,
                   "messages": [{"role": "user", "content": _PROMPT + text}]}
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}
        return self.URL, headers, payload

    def analyze(self, text: str) -> Optional[float]:
        if not self.api_key:
            return None
        try:
            url, headers, payload = self._build_request(text)
            req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                         headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=25) as resp:
                obj = json.loads(resp.read().decode())
            return _extract_sentiment(obj["choices"][0]["message"]["content"])
        except Exception as e:
            logger.warning("OpenRouter analyze failed: %s", e)
            return None


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY")
        self.model = model or os.environ.get("GEMINI_MODEL", "gemini-2.0-flash")

    def _build_request(self, text: str):
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{self.model}:generateContent?key={self.api_key}")
        payload = {"contents": [{"parts": [{"text": _PROMPT + text}]}],
                   "generationConfig": {"temperature": 0}}
        return url, {"Content-Type": "application/json"}, payload

    def analyze(self, text: str) -> Optional[float]:
        if not self.api_key:
            return None
        try:
            url, headers, payload = self._build_request(text)
            req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                         headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=25) as resp:
                obj = json.loads(resp.read().decode())
            text_out = obj["candidates"][0]["content"]["parts"][0]["text"]
            return _extract_sentiment(text_out)
        except Exception as e:
            logger.warning("Gemini analyze failed: %s", e)
            return None


class _FakeProvider(LLMProvider):
    """For tests: returns a fixed score."""
    def __init__(self, name, score):
        self.name = name
        self._score = score
    def analyze(self, text):
        return self._score


class LLMEnsemble:
    """Robust consensus across providers, with cache + fallback."""

    def __init__(self, providers: Optional[List[LLMProvider]] = None):
        self.providers = providers if providers is not None else [
            GroqProvider(), GeminiProvider(), OpenRouterProvider()]
        self._cache: Dict[str, float] = {}

    def analyze(self, text: str) -> Dict:
        scores = []
        per_provider = {}
        for p in self.providers:
            try:
                s = p.analyze(text)
            except Exception:
                s = None
            per_provider[p.name] = s
            if s is not None:
                scores.append(s)
        if not scores:
            return {"consensus": 0.0, "n": 0, "disagreement": 0.0,
                    "per_provider": per_provider, "fallback": True}
        consensus = statistics.median(scores)
        disagreement = max(scores) - min(scores)
        return {"consensus": consensus, "n": len(scores),
                "disagreement": disagreement, "per_provider": per_provider,
                "fallback": False}

    def score(self, text: str) -> float:
        """Callable compatible with NewsEngine.set_scorer()."""
        if text in self._cache:
            return self._cache[text]
        result = self.analyze(text)["consensus"]
        self._cache[text] = result
        return result
