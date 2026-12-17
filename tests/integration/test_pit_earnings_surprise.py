"""Synthetic-only tests for the strict PIT earnings surprise / PEAD family."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import pytest

from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.source_registry import (
    SourcePermissionStatus,
    SourceRegistration,
    SourceRegistry,
    SourceUse,
)
from quant_next.discovery.pit_earnings_surprise import (
    EarningsEvidenceGrade,
    PITEarningsInputFiles,
    PITEarningsSourceFile,
    PITEarningsSurpriseFamily,
)

UTC = timezone.utc
IST = timezone(timedelta(hours=5, minutes=30))
INSTRUMENT = UUID("11111111-1111-4111-8111-111111111111")


def _register(registry, source_id, data_type, *, allow_backtest=True):
    now = datetime.now(UTC)
    uses = (SourceUse.RESEARCH, SourceUse.BACKTEST) if allow_backtest else (SourceUse.RESEARCH,)
    registry.register(SourceRegistration(
        source_id=source_id,
        provider_name=f"Synthetic test source {source_id}",
        source_type="synthetic_test_evidence",
        data_types=(data_type,),
        permission_status=SourcePermissionStatus.RESEARCH_ONLY,
        allowed_uses=uses,
        effective_from=datetime(2020, 1, 1, tzinfo=UTC),
        public_available_at=now,
        system_ingested_at=now + timedelta(seconds=1),
        revision_recorded_at=now + timedelta(seconds=2),
        source_timezone="Asia/Kolkata",
        timestamp_semantics="synthetic_point_in_time_fixture",
        terms_reference=f"fixture:terms:{source_id}",
        licence_document_sha256=sha256(source_id.encode()).hexdigest(),
        review_reference=f"fixture:review:{source_id}",
        reviewed_by="synthetic-unit-test-only",
        reviewed_at=now,
    ))


def _archive(store, registry, source_id, data_type, payload, public_available_at, grade, *, allow_backtest=True):
    _register(registry, source_id, data_type, allow_backtest=allow_backtest)
    digest = store.store_raw_file(
        payload.encode("utf-8"),
        source_id,
        f"{source_id.replace(':', '_')}.csv",
        license_tag="SYNTHETIC_TEST_FIXTURE",
        acquired_method="synthetic-unit-test",
    )
    return PITEarningsSourceFile(
        source_id=source_id,
        file_sha256=digest,
        public_available_at=public_available_at,
        grade=grade,
    )


def _fixture(
    tmp_path, *, actual_eps="1.80", estimate_rows=None,
    price_date_delta=0, split_adjusted="true", estimate_permission=True,
    announcement_hour=12,
):
    store = PersistentPITStore(tmp_path / "pit")
    registry = SourceRegistry(store)
    now = datetime.now(UTC)
    event_day = (now + timedelta(days=3)).astimezone(IST).date()
    announcement_at = datetime(
        event_day.year, event_day.month, event_day.day,
        announcement_hour, 0, tzinfo=IST,
    ).astimezone(UTC)
    decision_at = announcement_at + timedelta(minutes=30)
    session_dates = tuple(
        event_day + timedelta(days=offset)
        for offset in range(-5, 2)
    )
    calendar_csv = (
        "session_date,session_close_at\n"
        + "".join(
            f"{day.isoformat()},{datetime(day.year, day.month, day.day, 15, 30, tzinfo=IST).isoformat()}\n"
            for day in session_dates
        )
    )

    calendar_file = _archive(
        store, registry, "calendar:synthetic", "exchange_calendar",
        calendar_csv, now - timedelta(hours=1), EarningsEvidenceGrade.VERIFIED_EXCHANGE,
    )
    actual_csv = (
        "instrument_id,fiscal_period,revision_id,eps_actual,announcement_at,share_basis_id\n"
        f"{INSTRUMENT},Q3FY27,revision-1,{actual_eps},{announcement_at.isoformat()},basis-1\n"
    )
    actual_file = _archive(
        store, registry, "actuals:synthetic", "quarterly_eps_actuals",
        actual_csv, announcement_at, EarningsEvidenceGrade.VERIFIED_ISSUER,
    )

    if estimate_rows is None:
        estimate_rows = [
            ("analyst-1", "1.00", announcement_at - timedelta(days=30), now - timedelta(hours=1)),
            ("analyst-2", "1.10", announcement_at - timedelta(days=20), now - timedelta(hours=1)),
            ("analyst-3", "1.20", announcement_at - timedelta(days=10), now - timedelta(hours=1)),
        ]
    estimate_csv = (
        "instrument_id,fiscal_period,analyst_id,eps_estimate,issued_at,public_available_at,share_basis_id\n"
        + "".join(
            f"{INSTRUMENT},Q3FY27,{analyst},{eps},{issued.isoformat()},{public.isoformat()},basis-1\n"
            for analyst, eps, issued, public in estimate_rows
        )
    )
    estimate_file = _archive(
        store, registry, "estimates:synthetic", "analyst_eps_estimates",
        estimate_csv, now - timedelta(hours=1), EarningsEvidenceGrade.VERIFIED_VENDOR,
        allow_backtest=estimate_permission,
    )

    event_session_index = 5 if announcement_hour < 15 else 6
    price_date = session_dates[event_session_index - 5 + price_date_delta]
    price_csv = (
        "instrument_id,session_date,close_price,public_available_at,share_basis_id,split_adjusted\n"
        f"{INSTRUMENT},{price_date.isoformat()},100.00,{(now - timedelta(hours=1)).isoformat()},basis-1,{split_adjusted}\n"
    )
    price_file = _archive(
        store, registry, "prices:synthetic", "adjusted_prices",
        price_csv, now - timedelta(hours=1), EarningsEvidenceGrade.VERIFIED_EXCHANGE,
    )

    inputs = PITEarningsInputFiles(
        calendar=calendar_file,
        actuals=actual_file,
        estimates=estimate_file,
        prices=price_file,
    )
    family = PITEarningsSurpriseFamily(store, registry)
    market_data = {
        "decision_at": decision_at,
        "pit_earnings_files": inputs,
    }
    return store, family, event_day, decision_at, market_data


def test_price_scaled_sue_uses_median_latest_analyst_estimates_and_exact_t_minus_5(tmp_path):
    store, family, event_day, decision_at, market_data = _fixture(tmp_path)
    try:
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(),
            [INSTRUMENT],
            market_data,
            {},
            {},
        )
        assert len(result.signals) == 1
        signal = result.signals[0]
        # median(1.00, 1.10, 1.20) = 1.10; (1.80 - 1.10) / 100 = 0.007
        assert Decimal(signal.raw_features["price_scaled_sue"]) == Decimal("0.007")
        assert signal.raw_features["analyst_count"] == 3
        assert signal.raw_features["preannouncement_price_date"] == (
            event_day - timedelta(days=5)
        ).isoformat()
        assert signal.raw_features["research_only"] is True
        assert signal.estimated_edge is None
        assert signal.confidence_score is None
        assert signal.causal_event_date is not None
        assert result.report.allocation_eligible is False
        assert result.report.profitability_validated is False
        assert result.report.signals_emitted == 1
    finally:
        store.close()


def test_signal_identity_is_stable_on_repeated_scans(tmp_path):
    store, family, _event_day, decision_at, market_data = _fixture(tmp_path)
    try:
        scan_date = decision_at.astimezone(IST).date()
        first = family.scan(scan_date, [INSTRUMENT], market_data, {}, {})
        second = family.scan(scan_date, [INSTRUMENT], market_data, {}, {})
        assert len(first) == len(second) == 1
        assert first[0].signal_id == second[0].signal_id
    finally:
        store.close()


def test_does_not_emit_before_announcement_is_public(tmp_path):
    store, family, _event_day, decision_at, market_data = _fixture(tmp_path)
    try:
        before = decision_at - timedelta(hours=1)
        market_data = dict(market_data)
        market_data["decision_at"] = before
        result = family.scan_with_diagnostics(
            before.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert any("input_unverifiable" in reason for reason, _ in result.report.rejection_counts)
    finally:
        store.close()


def test_stale_and_post_announcement_estimates_are_not_used(tmp_path):
    now = datetime.now(UTC)
    announcement = now + timedelta(days=3)
    rows = [
        ("analyst-1", "1.00", announcement - timedelta(days=120), now - timedelta(hours=1)),
        ("analyst-2", "1.10", announcement - timedelta(days=20), now - timedelta(hours=1)),
        ("analyst-3", "1.20", announcement + timedelta(minutes=5), announcement + timedelta(minutes=5)),
    ]
    store, family, _event_day, decision_at, market_data = _fixture(
        tmp_path, estimate_rows=rows
    )
    try:
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert any("insufficient eligible analyst estimates" in reason for reason, _ in result.report.rejection_counts)
    finally:
        store.close()


def test_wrong_preannouncement_session_or_unadjusted_price_fails_closed(tmp_path):
    store, family, _event_day, decision_at, market_data = _fixture(
        tmp_path, price_date_delta=1
    )
    try:
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert any("exactly five sessions" in reason for reason, _ in result.report.rejection_counts)
    finally:
        store.close()

    store, family, _event_day, decision_at, market_data = _fixture(
        tmp_path / "unadjusted", split_adjusted="false"
    )
    try:
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert any("exactly five sessions" in reason for reason, _ in result.report.rejection_counts)
    finally:
        store.close()


def test_source_must_have_backtest_permission_not_merely_research_permission(tmp_path):
    store, family, _event_day, decision_at, market_data = _fixture(
        tmp_path, estimate_permission=False
    )
    try:
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert result.report.rejected_events >= 1
    finally:
        store.close()


def test_unarchived_or_mismatched_source_hash_is_rejected(tmp_path):
    store, family, _event_day, decision_at, market_data = _fixture(tmp_path)
    try:
        bundle = market_data["pit_earnings_files"]
        market_data = dict(market_data)
        market_data["pit_earnings_files"] = PITEarningsInputFiles(
            calendar=bundle.calendar,
            actuals=bundle.actuals,
            estimates=PITEarningsSourceFile(
                source_id=bundle.estimates.source_id,
                file_sha256="f" * 64,
                public_available_at=bundle.estimates.public_available_at,
                grade=bundle.estimates.grade,
            ),
            prices=bundle.prices,
        )
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert any("input_unverifiable" in reason for reason, _ in result.report.rejection_counts)
    finally:
        store.close()


def test_conflicting_latest_estimate_for_an_analyst_is_rejected(tmp_path):
    now = datetime.now(UTC)
    announcement = now + timedelta(days=3)
    same_time = announcement - timedelta(days=10)
    rows = [
        ("analyst-1", "1.00", same_time, now - timedelta(hours=1)),
        ("analyst-1", "1.20", same_time, now - timedelta(hours=1)),
        ("analyst-2", "1.10", announcement - timedelta(days=20), now - timedelta(hours=1)),
        ("analyst-3", "1.20", announcement - timedelta(days=25), now - timedelta(hours=1)),
    ]
    store, family, _event_day, decision_at, market_data = _fixture(
        tmp_path, estimate_rows=rows
    )
    try:
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert any("conflicting latest consensus estimates" in reason for reason, _ in result.report.rejection_counts)
    finally:
        store.close()


def test_caller_cannot_claim_verified_exchange_grade_for_vendor_estimates(tmp_path):
    store, family, _event_day, decision_at, market_data = _fixture(tmp_path)
    try:
        bundle = market_data["pit_earnings_files"]
        market_data = dict(market_data)
        market_data["pit_earnings_files"] = PITEarningsInputFiles(
            calendar=bundle.calendar,
            actuals=bundle.actuals,
            estimates=PITEarningsSourceFile(
                source_id=bundle.estimates.source_id,
                file_sha256=bundle.estimates.file_sha256,
                public_available_at=bundle.estimates.public_available_at,
                grade=EarningsEvidenceGrade.VERIFIED_EXCHANGE,
            ),
            prices=bundle.prices,
        )
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert any("input_unverifiable" in reason for reason, _ in result.report.rejection_counts)
    finally:
        store.close()


def test_insufficient_analyst_coverage_and_zero_price_scaled_surprise_are_not_signals(tmp_path):
    now = datetime.now(UTC)
    announcement = now + timedelta(days=3)
    rows = [
        ("analyst-1", "1.70", announcement - timedelta(days=20), now - timedelta(hours=1)),
        ("analyst-2", "1.70", announcement - timedelta(days=10), now - timedelta(hours=1)),
    ]
    store, family, _event_day, decision_at, market_data = _fixture(
        tmp_path, estimate_rows=rows
    )
    try:
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
    finally:
        store.close()

    store, family, _event_day, decision_at, market_data = _fixture(
        tmp_path / "no-surprise", actual_eps="1.10"
    )
    try:
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert any("below_positive_surprise_threshold" in reason for reason, _ in result.report.rejection_counts)
    finally:
        store.close()


def test_rejects_unresolved_noncanonical_instrument_identity(tmp_path):
    store, family, _event_day, decision_at, market_data = _fixture(tmp_path)
    try:
        result = family.scan(
            decision_at.astimezone(IST).date(), ["NOT-A-UUID"], market_data, {}, {}
        )
        assert result == []
    finally:
        store.close()


def test_raw_archive_ingested_after_announcement_cannot_backfill_a_prior_estimate(tmp_path):
    store, family, _event_day, decision_at, market_data = _fixture(tmp_path)
    try:
        event_at = decision_at - timedelta(minutes=30)
        estimate = market_data["pit_earnings_files"].estimates
        store.con.execute(
            "UPDATE fact_source_files SET ingested_at=? WHERE file_hash=? AND source_id=?",
            [event_at + timedelta(minutes=1), estimate.file_sha256, estimate.source_id],
        )
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(), [INSTRUMENT], market_data, {}, {}
        )
        assert result.signals == ()
        assert any("not ingested by the announcement" in reason for reason, _ in result.report.rejection_counts)
    finally:
        store.close()


def test_after_close_announcement_uses_next_tradable_session_for_p_minus_5(tmp_path):
    store, family, event_day, decision_at, market_data = _fixture(
        tmp_path, announcement_hour=16
    )
    try:
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(),
            [INSTRUMENT],
            market_data,
            {},
            {},
        )
        assert len(result.signals) == 1
        signal = result.signals[0]
        assert signal.raw_features["announcement_session_date"] == (
            event_day + timedelta(days=1)
        ).isoformat()
        assert signal.raw_features["preannouncement_price_date"] == (
            event_day - timedelta(days=4)
        ).isoformat()
    finally:
        store.close()


def test_actual_source_file_published_after_announcement_is_not_backfilled(tmp_path):
    store, family, _event_day, decision_at, market_data = _fixture(tmp_path)
    try:
        bundle = market_data["pit_earnings_files"]
        event_at = decision_at - timedelta(minutes=30)
        market_data = dict(market_data)
        market_data["pit_earnings_files"] = PITEarningsInputFiles(
            calendar=bundle.calendar,
            actuals=PITEarningsSourceFile(
                source_id=bundle.actuals.source_id,
                file_sha256=bundle.actuals.file_sha256,
                public_available_at=event_at + timedelta(minutes=10),
                grade=bundle.actuals.grade,
            ),
            estimates=bundle.estimates,
            prices=bundle.prices,
        )
        result = family.scan_with_diagnostics(
            decision_at.astimezone(IST).date(),
            [INSTRUMENT],
            market_data,
            {},
            {},
        )
        assert result.signals == ()
        assert any(
            "actual_source_file_was_not_public_by_announcement" in reason
            for reason, _ in result.report.rejection_counts
        )
    finally:
        store.close()
