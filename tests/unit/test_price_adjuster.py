"""Unit tests for as-of-correct price adjustment (no look-ahead)."""

import pytest
from datetime import date
from decimal import Decimal

from quant_next.truth.providers.base import RawObservation, CorporateActionEvent, ExchangeCode
from quant_next.truth.providers.price_adjuster import PriceAdjuster


def _obs(td, close):
    return RawObservation(
        exchange=ExchangeCode.NSE, symbol="ADJ", isin=None, trade_date=td,
        open=Decimal(close), high=Decimal(close), low=Decimal(close),
        close=Decimal(close), last=None, prev_close=None,
        volume=1000, turnover=Decimal("100000"), trades=None, series="EQ",
        provenance=None,
    )


def _ca(action, ex_date, num, den, announcement_date=date(2023, 1, 1)):
    return CorporateActionEvent(
        exchange=ExchangeCode.NSE, symbol="ADJ", isin=None,
        action_type=action, ex_date=ex_date, record_date=None,
        announcement_date=announcement_date,
        ratio_numerator=num, ratio_denominator=den,
        provenance=None,
    )


class TestSplitAdjustment:
    def test_post_split_prices_unadjusted_pre_split_halved(self):
        pa = PriceAdjuster()
        # Pre-split: 1000 on Jan 1-10; Post-split (2:1): 500 on Feb 1-10
        pre = [_obs(date(2024, 1, d), "1000") for d in range(1, 11)]
        post = [_obs(date(2024, 2, d), "500") for d in range(1, 11)]
        pa.add_observations("ADJ", pre + post)
        pa.add_corporate_actions("ADJ", [_ca("SPLIT", date(2024, 1, 15), 2, 1)])
        # Adjusted: pre-split * 0.5 = 500; post-split stays 500 → continuous
        result = pa.get_adjusted_prices("ADJ", as_of=date(2024, 3, 1),
                                        start_date=date(2024, 1, 1),
                                        end_date=date(2024, 2, 10))
        vals = [p for _, p in result]
        assert all(v == Decimal("500") for v in vals)

    def test_lookahead_prevented_by_as_of(self):
        """CA announced AFTER valuation date must NOT affect adjusted prices."""
        pa = PriceAdjuster()
        obs = [_obs(date(2024, 1, d), "1000") for d in range(1, 11)]
        pa.add_observations("ADJ", obs)
        # Split effective Feb 15 — but we ask as_of Jan 10 (before CA known)
        pa.add_corporate_actions("ADJ", [
            _ca("SPLIT", date(2024, 2, 15), 2, 1, announcement_date=date(2024, 1, 20))
        ])
        result = pa.get_adjusted_prices("ADJ", as_of=date(2024, 1, 10),
                                        start_date=date(2024, 1, 1),
                                        end_date=date(2024, 1, 10))
        vals = [p for _, p in result]
        # Since ex_date > as_of, factor not applied → raw 1000 preserved
        assert all(v == Decimal("1000") for v in vals)


class TestBonusAdjustment:
    def test_bonus_doubles_old_prices(self):
        pa = PriceAdjuster()
        old = [_obs(date(2023, 12, d), "200") for d in range(1, 6)]
        new = [_obs(date(2024, 1, d), "100") for d in range(1, 6)]
        pa.add_observations("ADJ", old + new)
        pa.add_corporate_actions("ADJ", [_ca("BONUS", date(2023, 12, 20), 1, 1)])
        result = pa.get_adjusted_prices("ADJ", as_of=date(2024, 2, 1),
                                        start_date=date(2023, 12, 1),
                                        end_date=date(2024, 1, 5))
        vals = dict(result)
        # A 1:1 bonus doubles share count, so pre-bonus prices halve.
        assert vals[date(2023, 12, 1)] == Decimal("100")
        assert vals[date(2024, 1, 1)] == Decimal("100")


class TestMultipleCAS:
    def test_two_splits_compound(self):
        pa = PriceAdjuster()
        jan = [_obs(date(2024, 1, d), "1000") for d in range(1, 4)]
        feb = [_obs(date(2024, 2, d), "500") for d in range(1, 4)]
        mar = [_obs(date(2024, 3, d), "250") for d in range(1, 4)]
        pa.add_observations("ADJ", jan + feb + mar)
        pa.add_corporate_actions("ADJ", [
            _ca("SPLIT", date(2024, 1, 15), 2, 1),
            _ca("SPLIT", date(2024, 2, 15), 2, 1),
        ])
        result = pa.get_adjusted_prices("ADJ", as_of=date(2024, 4, 1),
                                         start_date=date(2024, 1, 1),
                                         end_date=date(2024, 3, 3))
        vals = [float(p) for _, p in result]
        # All should normalize to 250-equivalent
        assert all(abs(v - 250.0) < 0.01 for v in vals)


class TestEdgeCases:
    def test_no_ca_returns_raw(self):
        pa = PriceAdjuster()
        obs = [_obs(date(2024, 1, d), "100") for d in range(1, 4)]
        pa.add_observations("ADJ", obs)
        result = pa.get_adjusted_prices("ADJ", as_of=date(2024, 1, 3),
                                        start_date=date(2024, 1, 1),
                                        end_date=date(2024, 1, 3))
        assert [p for _, p in result] == [Decimal("100")] * 3

    def test_empty_symbol_returns_empty(self):
        pa = PriceAdjuster()
        result = pa.get_adjusted_prices("MISSING", as_of=date(2024, 1, 1),
                                        start_date=date(2024, 1, 1),
                                        end_date=date(2024, 1, 31))
        assert result == []

    def test_dividend_ignored_for_price_adjustment(self):
        pa = PriceAdjuster()
        obs = [_obs(date(2024, 1, d), "100") for d in range(1, 4)]
        pa.add_observations("ADJ", obs)
        pa.add_corporate_actions("ADJ", [_ca("DIVIDEND", date(2024, 1, 2), 1, 1)])
        result = pa.get_adjusted_prices("ADJ", as_of=date(2024, 1, 3),
                                        start_date=date(2024, 1, 1),
                                        end_date=date(2024, 1, 3))
        # Dividends have factor=1 → no change
        assert all(p == Decimal("100") for _, p in result)

def test_action_effective_before_cutoff_but_announced_after_is_excluded():
    pa = PriceAdjuster()
    pa.add_observations("ADJ", [_obs(date(2024, 1, 1), "1000")])
    pa.add_corporate_actions("ADJ", [
        _ca("SPLIT", date(2024, 1, 5), 2, 1, announcement_date=date(2024, 1, 20))
    ])
    result = pa.get_adjusted_prices(
        "ADJ", as_of=date(2024, 1, 10),
        start_date=date(2024, 1, 1), end_date=date(2024, 1, 1),
    )
    assert result == [(date(2024, 1, 1), Decimal("1000"))]


def test_action_without_public_announcement_date_is_excluded():
    pa = PriceAdjuster()
    pa.add_observations("ADJ", [_obs(date(2024, 1, 1), "1000")])
    pa.add_corporate_actions("ADJ", [
        _ca("SPLIT", date(2024, 1, 5), 2, 1, announcement_date=None)
    ])
    result = pa.get_adjusted_prices(
        "ADJ", as_of=date(2024, 1, 10),
        start_date=date(2024, 1, 1), end_date=date(2024, 1, 1),
    )
    assert result == [(date(2024, 1, 1), Decimal("1000"))]


def test_bonus_factor_uses_total_post_bonus_share_count():
    event = _ca("BONUS", date(2024, 1, 5), 1, 1)
    assert event.price_adjustment_factor == Decimal("0.5")


def test_provider_corporate_action_rejects_invalid_ratios():
    with pytest.raises(ValueError, match="positive integers"):
        _ca("SPLIT", date(2024, 1, 5), 1, 0)


def test_provider_corporate_action_rejects_record_date_before_ex_date():
    with pytest.raises(ValueError, match="record_date must be on or after ex_date"):
        CorporateActionEvent(
            exchange=ExchangeCode.NSE,
            symbol="ADJ",
            isin=None,
            action_type="DIVIDEND",
            ex_date=date(2024, 6, 2),
            record_date=date(2024, 6, 1),
            announcement_date=date(2024, 5, 15),
            provenance=None,
        )

def test_price_adjuster_rejects_future_requested_range_and_invalid_dates():
    pa = PriceAdjuster()
    with pytest.raises(ValueError, match="end_date cannot be after"):
        pa.get_adjusted_prices(
            "ADJ",
            as_of=date(2024, 1, 10),
            start_date=date(2024, 1, 1),
            end_date=date(2024, 1, 11),
        )
    with pytest.raises(ValueError, match="start_date cannot be after"):
        pa.get_adjusted_prices(
            "ADJ",
            as_of=date(2024, 1, 10),
            start_date=date(2024, 1, 9),
            end_date=date(2024, 1, 8),
        )
