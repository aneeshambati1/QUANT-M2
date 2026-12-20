"""Source-attributed market restrictions for paper execution."""
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.execution.events import OrderSide, OrderType
from quant_next.paper.broker import PaperBroker, PaperBrokerConfig
from quant_next.paper.market_restrictions import (
    MarketExecutionRestrictions,
    restriction_rejection_reason,
)


TRADE_DATE = date(2026, 12, 17)


def _restrictions(**overrides):
    values = dict(
        trade_date=TRADE_DATE,
        market_status="OPEN",
        buy_allowed=True,
        sell_allowed=True,
        source_ref="exchange-circular-fixture",
        source_sha256="b" * 64,
        public_available_at=datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc),
        system_ingested_at=datetime(2026, 12, 17, 9, 1, tzinfo=timezone.utc),
        lower_price_band=Decimal("90"),
        upper_price_band=Decimal("110"),
    )
    values.update(overrides)
    return MarketExecutionRestrictions(**values)


def _broker(**overrides):
    values = dict(
        market_fill_probability=Decimal("1"),
        partial_fill_probability=Decimal("0"),
        base_spread_bps=Decimal("0"),
        base_slippage_bps=Decimal("0"),
        slippage_uncertainty_bps=Decimal("0"),
        impact_coefficient=Decimal("0"),
        random_seed=11,
        require_market_restrictions=True,
    )
    values.update(overrides)
    return PaperBroker(PaperBrokerConfig(**values))


def _fill(broker, *, side=OrderSide.BUY, restrictions=None, reference_price=Decimal("100")):
    return broker.simulate_fill(
        security_id=uuid4(),
        side=side,
        order_type=OrderType.MARKET,
        quantity=Decimal("10"),
        limit_price=None,
        reference_price=reference_price,
        daily_volume=100_000,
        volatility=Decimal("0"),
        trade_date=TRADE_DATE,
        exchange="NSE",
        market_restrictions=restrictions,
    )


def test_required_official_restriction_snapshot_fails_closed_when_missing():
    broker = _broker()
    result = _fill(broker)

    assert result["filled"] is False
    assert "restriction snapshot is required" in result["reason"]
    assert broker.get_fill_statistics() == {"total_fills": 0}


def test_closed_suspended_and_unknown_market_states_never_fill():
    for status in ("CLOSED", "SUSPENDED", "UNKNOWN"):
        result = _fill(_broker(), restrictions=_restrictions(market_status=status))
        assert result["filled"] is False
        assert status in result["reason"]


def test_official_buy_and_sell_permissions_are_applied_by_side():
    restricted = _restrictions(buy_allowed=False, surveillance_code="ASM")
    buy = _fill(_broker(), side=OrderSide.BUY, restrictions=restricted)
    sell = _fill(_broker(), side=OrderSide.SELL, restrictions=restricted)

    assert buy["filled"] is False
    assert "blocks buys" in buy["reason"]
    assert sell["filled"] is True
    assert sell["market_restriction_ref"] == "exchange-circular-fixture"
    assert sell["market_restriction_sha256"] == "b" * 64
    assert sell["market_restriction_public_available_at"] == "2026-12-17T09:00:00+00:00"
    assert sell["market_restriction_system_ingested_at"] == "2026-12-17T09:01:00+00:00"


def test_auction_only_instrument_requires_auction_execution_data():
    result = _fill(_broker(), restrictions=_restrictions(auction_only=True))
    assert result["filled"] is False
    assert "auction execution data" in result["reason"]


def test_reference_price_outside_official_band_is_rejected_before_rng():
    broker = _broker()
    result = _fill(
        broker,
        restrictions=_restrictions(upper_price_band=Decimal("100.50")),
        reference_price=Decimal("101"),
    )
    assert result["filled"] is False
    assert "above the official upper price band" in result["reason"]
    assert broker.get_fill_statistics() == {"total_fills": 0}


def test_malformed_market_restriction_evidence_is_rejected():
    with pytest.raises(ValueError, match="SHA-256"):
        _restrictions(source_sha256="not-a-hash")
    with pytest.raises(ValueError, match="lower_price_band"):
        _restrictions(lower_price_band=Decimal("NaN"))


def test_restriction_validator_checks_session_and_side():
    restriction = _restrictions()
    reason = restriction_rejection_reason(
        restriction,
        trade_date=date(2026, 12, 18),
        side=OrderSide.BUY,
        reference_price=Decimal("100"),
    )
    assert reason == "market restriction date does not match the execution session"


def test_normalized_market_restriction_csv_builds_hashed_per_instrument_snapshots():
    from hashlib import sha256
    from quant_next.paper.market_restrictions import parse_normalized_market_restrictions_csv

    instrument = uuid4()
    payload = (
        "instrument_id,trade_date,market_status,buy_allowed,sell_allowed,source_ref,"
        "public_available_at,system_ingested_at,lower_price_band,upper_price_band,"
        "auction_only,surveillance_code\n"
        f"{instrument},2026-12-17,OPEN,true,true,exchange:circular-1,"
        "2026-12-17T09:00:00+05:30,2026-12-17T09:01:00+05:30,90,110,false,NONE\n"
    ).encode("utf-8")
    restrictions, digest = parse_normalized_market_restrictions_csv(payload)

    assert digest == sha256(payload).hexdigest()
    assert set(restrictions) == {instrument}
    assert restrictions[instrument].market_status == "OPEN"
    assert restrictions[instrument].buy_allowed is True
    assert restrictions[instrument].upper_price_band == Decimal("110")
    assert restrictions[instrument].public_available_at.isoformat() == "2026-12-17T09:00:00+05:30"


def test_normalized_market_restriction_csv_rejects_bad_permissions_duplicate_rows_and_naive_times():
    from quant_next.paper.market_restrictions import parse_normalized_market_restrictions_csv

    instrument = uuid4()
    header = (
        "instrument_id,trade_date,market_status,buy_allowed,sell_allowed,source_ref,"
        "public_available_at,system_ingested_at,lower_price_band,upper_price_band,"
        "auction_only,surveillance_code\n"
    )
    good = (
        f"{instrument},2026-12-17,OPEN,true,true,exchange:circular-1,"
        "2026-12-17T09:00:00+05:30,2026-12-17T09:01:00+05:30,,,false,NONE\n"
    )
    with pytest.raises(ValueError, match="must be true or false"):
        parse_normalized_market_restrictions_csv(
            (header + good.replace(",true,true,", ",yes,true,")).encode()
        )
    with pytest.raises(ValueError, match="timezone offset"):
        parse_normalized_market_restrictions_csv(
            (header + good.replace("2026-12-17T09:00:00+05:30", "2026-12-17T09:00:00")).encode()
        )
    with pytest.raises(ValueError, match="duplicate market restriction"):
        parse_normalized_market_restrictions_csv((header + good + good).encode())



def test_normalized_market_restriction_csv_supports_multiple_instrument_sessions():
    from quant_next.paper.market_restrictions import parse_normalized_market_restrictions_csv_by_session

    first = uuid4()
    second = uuid4()
    header = (
        "instrument_id,trade_date,market_status,buy_allowed,sell_allowed,source_ref,"
        "public_available_at,system_ingested_at,lower_price_band,upper_price_band,"
        "auction_only,surveillance_code\n"
    )
    rows = [
        f"{first},2026-12-16,OPEN,true,true,exchange:circular-1,2026-12-16T09:00:00+05:30,2026-12-16T09:01:00+05:30,,,false,NONE\n",
        f"{first},2026-12-17,SUSPENDED,false,false,exchange:circular-2,2026-12-17T09:00:00+05:30,2026-12-17T09:01:00+05:30,,,false,GSM\n",
        f"{second},2026-12-17,OPEN,true,true,exchange:circular-2,2026-12-17T09:00:00+05:30,2026-12-17T09:01:00+05:30,,,false,NONE\n",
    ]
    records, digest = parse_normalized_market_restrictions_csv_by_session(
        (header + "".join(rows)).encode("utf-8")
    )

    assert len(records) == 3
    assert records[(first, date(2026, 12, 16))].market_status == "OPEN"
    assert records[(first, date(2026, 12, 17))].market_status == "SUSPENDED"
    assert records[(second, date(2026, 12, 17))].buy_allowed is True
    assert all(row.source_sha256 == digest for row in records.values())


def test_single_session_restriction_parser_rejects_mixed_session_archive():
    from quant_next.paper.market_restrictions import parse_normalized_market_restrictions_csv

    instrument = uuid4()
    header = (
        "instrument_id,trade_date,market_status,buy_allowed,sell_allowed,source_ref,"
        "public_available_at,system_ingested_at,lower_price_band,upper_price_band,"
        "auction_only,surveillance_code\n"
    )
    first = (
        f"{instrument},2026-12-16,OPEN,true,true,exchange:circular-1,"
        "2026-12-16T09:00:00+05:30,2026-12-16T09:01:00+05:30,,,false,NONE\n"
    )
    second = (
        f"{instrument},2026-12-17,OPEN,true,true,exchange:circular-2,"
        "2026-12-17T09:00:00+05:30,2026-12-17T09:01:00+05:30,,,false,NONE\n"
    )
    with pytest.raises(ValueError, match="multiple trade dates"):
        parse_normalized_market_restrictions_csv((header + first + second).encode("utf-8"))
