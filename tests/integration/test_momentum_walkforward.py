"""End-to-end integration: T2 signals → walk-forward → ZCB comparison.

Uses SYNTHETIC data only. Never claims empirical profitability from this test.
Validates structural correctness of the full pipeline.
"""

import pytest
from datetime import date, timedelta
from uuid import UUID, uuid5
from decimal import Decimal
from typing import Dict, List, Tuple

from quant_next.discovery.momentum_family import MomentumFamily
from quant_next.evaluation.walk_forward import WalkForwardValidator
from quant_next.evaluation.metrics import PerformanceMetrics
import numpy as np
import pandas as pd


TEST_INSTRUMENT_NAMESPACE = UUID("6f1c2a4e-9b7d-4e3a-8c5f-2d9a1b0c7e42")


def _with_test_ids(market_data):
    market_data["instrument_ids"] = {
        symbol: uuid5(TEST_INSTRUMENT_NAMESPACE, f"synthetic:{symbol}")
        for symbol in market_data.get("universe", set())
    }
    return market_data


def _weekday_series(start: date, n_weekdays: int):
    out = []
    d = start
    while len(out) < n_weekdays:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _generate_synthetic_universe(n_stocks=20, n_weekdays=450, seed=42):
    """Create correlated synthetic price series with embedded momentum regime."""
    rng = np.random.default_rng(seed)
    end_date = date(2024, 12, 31)
    dates = _weekday_series(end_date - timedelta(days=int(n_weekdays*1.5)), n_weekdays)
    dates = [d for d in dates if d <= end_date][-n_weekdays:]

    prices: Dict[str, List[Tuple[date, Decimal]]] = {}
    universe = set()

    for i in range(n_stocks):
        sym = f"SYN_{i:03d}"
        universe.add(sym)
        drift = 0.001 if i % 3 == 0 else (-0.0005 if i % 3 == 1 else 0.0002)
        vol = 0.02 + (i % 5) * 0.005
        log_ret = rng.normal(drift, vol, len(dates))
        cum = np.cumsum(log_ret)
        px = 100 * np.exp(cum)
        prices[sym] = list(zip(dates, [Decimal(str(round(p, 2))) for p in px]))

    return prices, universe, dates


class TestMomentumWalkForwardPipeline:
    def test_full_pipeline_completes_without_error(self):
        """Structural validation: scan → evaluate → compare. Not a performance claim."""
        prices, universe, dates = _generate_synthetic_universe(n_stocks=15, n_weekdays=400, seed=7)

        family = MomentumFamily()
        validator = WalkForwardValidator(train_days=120, test_days=30, step_days=30)

        all_signals = []
        eval_dates = dates[150:]

        for d in eval_dates[::10]:
            adj_slice = {sym: [(dt, p) for dt, p in series if dt <= d]
                         for sym, series in prices.items()}
            md = {"adjusted_prices": adj_slice, "universe": universe}
            sigs = family.scan(_with_test_ids(md), {}, d)
            all_signals.extend(sigs)

        daily_rets = []
        for sig in all_signals[:50]:
            sd = sig.signal_date
            sym_key = sig.causal_entity_id
            series = prices.get(sym_key, [])
            idx_map = {dt: i for i, (dt, _) in enumerate(series)}
            entry_i = idx_map.get(sd)
            if entry_i is None or entry_i + 20 >= len(series):
                continue
            r = float((series[min(entry_i+20, len(series)-1)][1] - series[entry_i][1]) / series[entry_i][1])
            daily_rets.append(r)

        if len(daily_rets) < 30:
            pytest.skip("Insufficient signals for WF split generation")

        ret_series = pd.Series(daily_rets, index=pd.RangeIndex(len(daily_rets)))
        wf_results = validator.run_validation(ret_series)
        summary = validator.summarize_results(wf_results)

        assert "oos_sharpe" in summary
        assert "num_splits" in summary
        assert summary["num_splits"] >= 1

    def test_zcb_comparison_structurally_valid(self):
        """Verify strategy metrics are computable; ZCB requires prices so we
        compute standalone metrics instead of instantiating ZeroComplexityBenchmark."""
        fake_rets = np.random.default_rng(1).normal(0.0005, 0.015, 252)
        strat_metrics = PerformanceMetrics.compute_all_metrics(fake_rets)
        assert "sharpe_ratio" in strat_metrics
        assert "max_drawdown" in strat_metrics

    def test_no_lookahead_in_scan_window(self):
        """Signals generated on date D must not use prices after D."""
        prices, universe, dates = _generate_synthetic_universe(n_stocks=5, n_weekdays=200, seed=99)
        family = MomentumFamily()
        cutoff = dates[150]

        truncated = {sym: [(dt, p) for dt, p in ser if dt <= cutoff]
                     for sym, ser in prices.items()}
        md = {"adjusted_prices": truncated, "universe": universe}
        sigs = family.scan(_with_test_ids(md), {}, cutoff)

        for s in sigs:
            assert s.signal_date <= cutoff
            for k, v in s.raw_features.items():
                assert not isinstance(v, date) or v <= cutoff
