"""Canonical broker contract-note fee reconciliation.

This records whether simulated charges agree with an imported broker note.
It never changes a FeeSchedule grade or declares a statutory rate legally
correct. Vendor-specific files must first be normalised into this contract.
"""
from __future__ import annotations

import csv
import json
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Iterable, Mapping

from quant_next.accounting.fee_schedule import FeeBreakdown, FeeSide


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class FeeReconciliationError(ValueError):
    """Raised when broker note evidence is incomplete or inconsistent."""


@dataclass(frozen=True)
class BrokerChargeLine:
    code: str
    amount: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("broker charge code must be non-empty")
        if not isinstance(self.amount, Decimal) or not self.amount.is_finite() or self.amount < 0:
            raise ValueError("broker charge amount must be a finite non-negative Decimal")


@dataclass(frozen=True)
class BrokerContractNote:
    broker_reference: str
    trade_reference: str
    trade_date: date
    exchange: str
    side: FeeSide
    quantity: Decimal
    price: Decimal
    charges: tuple[BrokerChargeLine, ...]
    source_id: str
    source_sha256: str

    def __post_init__(self) -> None:
        for name, value in (
            ("broker_reference", self.broker_reference),
            ("trade_reference", self.trade_reference),
            ("exchange", self.exchange),
            ("source_id", self.source_id),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if type(self.trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        if not isinstance(self.side, FeeSide) or self.side is FeeSide.BOTH:
            raise TypeError("side must be FeeSide.BUY or FeeSide.SELL")
        for name, value in (("quantity", self.quantity), ("price", self.price)):
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a positive finite Decimal")
        if not isinstance(self.charges, tuple) or not self.charges:
            raise ValueError("contract note must contain at least one charge line")
        if any(not isinstance(item, BrokerChargeLine) for item in self.charges):
            raise TypeError("charges must contain BrokerChargeLine values")
        codes = [item.code for item in self.charges]
        if len(codes) != len(set(codes)):
            raise ValueError("duplicate broker charge codes are not allowed")
        if not isinstance(self.source_sha256, str) or not _SHA256.fullmatch(self.source_sha256):
            raise ValueError("source_sha256 must be a lowercase SHA-256 digest")


@dataclass(frozen=True)
class FeeLineDifference:
    code: str
    expected: Decimal | None
    actual: Decimal | None
    difference: Decimal | None


@dataclass(frozen=True)
class FeeReconciliationResult:
    broker_reference: str
    trade_reference: str
    matched: bool
    expected_total: Decimal
    actual_total: Decimal
    total_difference: Decimal
    differences: tuple[FeeLineDifference, ...]
    note_source_sha256: str
    tolerance: Decimal

    def as_dict(self) -> dict:
        return {
            "broker_reference": self.broker_reference,
            "trade_reference": self.trade_reference,
            "matched": self.matched,
            "expected_total": str(self.expected_total),
            "actual_total": str(self.actual_total),
            "total_difference": str(self.total_difference),
            "note_source_sha256": self.note_source_sha256,
            "tolerance": str(self.tolerance),
            "differences": [
                {
                    "code": row.code,
                    "expected": str(row.expected) if row.expected is not None else None,
                    "actual": str(row.actual) if row.actual is not None else None,
                    "difference": str(row.difference) if row.difference is not None else None,
                }
                for row in self.differences
            ],
            "schedule_promotion": "not_automatic",
        }


def reconcile_fee_breakdown(
    expected: FeeBreakdown,
    actual: BrokerContractNote,
    *,
    line_tolerance: Decimal = Decimal("0.01"),
    total_tolerance: Decimal = Decimal("0.01"),
) -> FeeReconciliationResult:
    """Compare one simulated fee breakdown with one normalised broker note.

    Schedule grade is intentionally not promoted by this function. A reviewer
    must assess a sufficient set of notes, coverage and discrepancies.
    """
    if not isinstance(expected, FeeBreakdown):
        raise TypeError("expected must be a FeeBreakdown")
    if not isinstance(actual, BrokerContractNote):
        raise TypeError("actual must be a BrokerContractNote")
    for name, value in (("line_tolerance", line_tolerance), ("total_tolerance", total_tolerance)):
        if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
            raise ValueError(f"{name} must be a finite non-negative Decimal")
    identity_pairs = (
        ("trade date", expected.trade_date, actual.trade_date),
        ("exchange", expected.exchange.upper(), actual.exchange.upper()),
        ("side", expected.side, actual.side),
        ("quantity", expected.quantity, actual.quantity),
        ("price", expected.price, actual.price),
    )
    mismatches = [name for name, left, right in identity_pairs if left != right]
    if mismatches:
        raise FeeReconciliationError(
            "contract note trade identity mismatch: " + ", ".join(mismatches)
        )

    expected_lines = {row.code: row.amount for row in expected.lines}
    actual_lines = {row.code: row.amount for row in actual.charges}
    differences: list[FeeLineDifference] = []
    all_codes = sorted(set(expected_lines) | set(actual_lines))
    matched = True
    for code in all_codes:
        left = expected_lines.get(code)
        right = actual_lines.get(code)
        delta = left - right if left is not None and right is not None else None
        if left is None or right is None or abs(delta) > line_tolerance:
            matched = False
        differences.append(FeeLineDifference(code, left, right, delta))

    expected_total = expected.total
    actual_total = sum(actual_lines.values(), Decimal("0")).quantize(Decimal("0.01"))
    total_difference = expected_total - actual_total
    if abs(total_difference) > total_tolerance:
        matched = False
    return FeeReconciliationResult(
        broker_reference=actual.broker_reference,
        trade_reference=actual.trade_reference,
        matched=matched,
        expected_total=expected_total,
        actual_total=actual_total,
        total_difference=total_difference,
        differences=tuple(differences),
        note_source_sha256=actual.source_sha256,
        tolerance=max(line_tolerance, total_tolerance),
    )


def parse_normalized_contract_note_csv(
    content: bytes,
    *,
    source_id: str,
) -> tuple[BrokerContractNote, ...]:
    """Parse a vendor-normalised one-trade-per-charge-line CSV.

    Required headers: broker_reference, trade_reference, trade_date, exchange,
    side, quantity, price, charge_code, charge_amount. The returned note hash
    fingerprints the exact original bytes. A vendor adapter, not this parser,
    is responsible for mapping proprietary contract-note exports to this
    canonical format.
    """
    if not isinstance(content, bytes) or not content:
        raise FeeReconciliationError("contract note input must be non-empty bytes")
    if not isinstance(source_id, str) or not source_id.strip():
        raise FeeReconciliationError("source_id is required")
    digest = hashlib.sha256(content).hexdigest()
    try:
        decoded = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(decoded))
        required = {
            "broker_reference", "trade_reference", "trade_date", "exchange",
            "side", "quantity", "price", "charge_code", "charge_amount",
        }
        if reader.fieldnames is None or not required.issubset(set(reader.fieldnames)):
            raise FeeReconciliationError(
                "normalised contract note CSV is missing required columns"
            )
        groups: dict[tuple[str, str], list[dict[str, str]]] = {}
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise FeeReconciliationError("contract note CSV contains malformed rows")
            key = (row["broker_reference"].strip(), row["trade_reference"].strip())
            groups.setdefault(key, []).append(row)
    except UnicodeDecodeError as exc:
        raise FeeReconciliationError("contract note CSV must be UTF-8") from exc
    except csv.Error as exc:
        raise FeeReconciliationError("contract note CSV is malformed") from exc

    notes: list[BrokerContractNote] = []
    for (broker_ref, trade_ref), rows in sorted(groups.items()):
        try:
            identity = {
                "trade_date": date.fromisoformat(rows[0]["trade_date"].strip()),
                "exchange": rows[0]["exchange"].strip().upper(),
                "side": FeeSide(rows[0]["side"].strip().lower()),
                "quantity": Decimal(rows[0]["quantity"].strip()),
                "price": Decimal(rows[0]["price"].strip()),
            }
            if any(
                row["trade_date"].strip() != rows[0]["trade_date"].strip()
                or row["exchange"].strip().upper() != identity["exchange"]
                or row["side"].strip().lower() != identity["side"].value
                or Decimal(row["quantity"].strip()) != identity["quantity"]
                or Decimal(row["price"].strip()) != identity["price"]
                for row in rows
            ):
                raise FeeReconciliationError("charge lines in one trade have inconsistent identity")
            charges = tuple(
                BrokerChargeLine(
                    code=row["charge_code"].strip(),
                    amount=Decimal(row["charge_amount"].strip()),
                )
                for row in rows
            )
            notes.append(BrokerContractNote(
                broker_reference=broker_ref,
                trade_reference=trade_ref,
                source_id=source_id,
                source_sha256=digest,
                charges=charges,
                **identity,
            ))
        except (ValueError, ArithmeticError, KeyError) as exc:
            if isinstance(exc, FeeReconciliationError):
                raise
            raise FeeReconciliationError(
                f"invalid normalized contract note for {broker_ref}/{trade_ref}"
            ) from exc
    if not notes:
        raise FeeReconciliationError("contract note CSV contains no trade charge rows")
    return tuple(notes)


@dataclass(frozen=True)
class FeeBatchReconciliationReport:
    expected_trade_count: int
    actual_trade_count: int
    matched_trade_count: int
    missing_note_trade_references: tuple[str, ...]
    unexpected_note_trade_references: tuple[str, ...]
    mismatched_trade_references: tuple[str, ...]
    reconciliations: tuple[FeeReconciliationResult, ...]
    note_source_hashes: tuple[str, ...]

    @property
    def match_rate(self) -> Decimal:
        if self.expected_trade_count == 0:
            return Decimal("0")
        return Decimal(self.matched_trade_count) / Decimal(self.expected_trade_count)

    @property
    def fully_reconciled(self) -> bool:
        return (
            self.expected_trade_count > 0
            and self.expected_trade_count == self.actual_trade_count
            and self.matched_trade_count == self.expected_trade_count
            and not self.missing_note_trade_references
            and not self.unexpected_note_trade_references
            and not self.mismatched_trade_references
        )


def reconcile_fee_batch(
    expected_by_trade_reference: Mapping[str, FeeBreakdown],
    actual_notes: Iterable[BrokerContractNote],
    *,
    line_tolerance: Decimal = Decimal("0.01"),
    total_tolerance: Decimal = Decimal("0.01"),
) -> FeeBatchReconciliationReport:
    """Reconcile a complete simulated-trade set against broker contract notes.

    The result reports missing and unexpected notes explicitly; it does not
    drop trades without a broker note from the denominator, and it does not
    promote the source fee schedule automatically.
    """
    if not isinstance(expected_by_trade_reference, Mapping) or not expected_by_trade_reference:
        raise ValueError("expected_by_trade_reference must be a non-empty mapping")
    expected: dict[str, FeeBreakdown] = {}
    for reference, breakdown in expected_by_trade_reference.items():
        if not isinstance(reference, str) or not reference.strip():
            raise ValueError("expected trade references must be non-empty strings")
        if not isinstance(breakdown, FeeBreakdown):
            raise TypeError("expected trade values must be FeeBreakdown instances")
        expected[reference] = breakdown

    notes = tuple(actual_notes)
    if any(not isinstance(note, BrokerContractNote) for note in notes):
        raise TypeError("actual_notes must contain BrokerContractNote values")
    by_reference: dict[str, BrokerContractNote] = {}
    for note in notes:
        if note.trade_reference in by_reference:
            raise FeeReconciliationError(
                f"duplicate broker contract note for trade {note.trade_reference}"
            )
        by_reference[note.trade_reference] = note

    expected_refs = set(expected)
    actual_refs = set(by_reference)
    missing = tuple(sorted(expected_refs - actual_refs))
    unexpected = tuple(sorted(actual_refs - expected_refs))
    results: list[FeeReconciliationResult] = []
    mismatched: list[str] = []
    for reference in sorted(expected_refs & actual_refs):
        result = reconcile_fee_breakdown(
            expected[reference],
            by_reference[reference],
            line_tolerance=line_tolerance,
            total_tolerance=total_tolerance,
        )
        results.append(result)
        if not result.matched:
            mismatched.append(reference)
    return FeeBatchReconciliationReport(
        expected_trade_count=len(expected),
        actual_trade_count=len(notes),
        matched_trade_count=sum(1 for item in results if item.matched),
        missing_note_trade_references=missing,
        unexpected_note_trade_references=unexpected,
        mismatched_trade_references=tuple(sorted(mismatched)),
        reconciliations=tuple(results),
        note_source_hashes=tuple(sorted({note.source_sha256 for note in notes})),
    )


@dataclass(frozen=True)
class FeeScheduleReviewAssessment:
    status: str
    trade_count: int
    matched_trade_count: int
    minimum_trade_count: int
    reconciliation_sha256: str
    blocking_reasons: tuple[str, ...]
    automatic_schedule_promotion: bool = False
    independent_review_required: bool = True


def assess_fee_schedule_for_independent_review(
    report: FeeBatchReconciliationReport,
    *,
    minimum_trade_count: int = 100,
) -> FeeScheduleReviewAssessment:
    """Decide whether a reconciled fee schedule may enter independent review.

    Even a complete match does not promote a fee schedule. A reviewer must
    still verify contract-note representativeness, exchange/product coverage,
    source rights, effective dates and statutory applicability.
    """
    if not isinstance(report, FeeBatchReconciliationReport):
        raise TypeError("report must be a FeeBatchReconciliationReport")
    if (
        isinstance(minimum_trade_count, bool)
        or not isinstance(minimum_trade_count, int)
        or minimum_trade_count < 1
    ):
        raise ValueError("minimum_trade_count must be a positive integer")

    reasons: list[str] = []
    if report.expected_trade_count < minimum_trade_count:
        reasons.append("broker contract-note sample count is below policy minimum")
    if not report.fully_reconciled:
        reasons.append("broker contract-note batch is not fully reconciled")
    if not report.note_source_hashes:
        reasons.append("no source-hashed broker contract notes were supplied")

    canonical = {
        "expected_trade_count": report.expected_trade_count,
        "actual_trade_count": report.actual_trade_count,
        "matched_trade_count": report.matched_trade_count,
        "missing": report.missing_note_trade_references,
        "unexpected": report.unexpected_note_trade_references,
        "mismatched": report.mismatched_trade_references,
        "note_source_hashes": report.note_source_hashes,
        "reconciliations": [
            item.as_dict() for item in report.reconciliations
        ],
    }
    encoded = json.dumps(
        canonical, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    )
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return FeeScheduleReviewAssessment(
        status="ELIGIBLE_FOR_INDEPENDENT_REVIEW" if not reasons else "BLOCKED",
        trade_count=report.expected_trade_count,
        matched_trade_count=report.matched_trade_count,
        minimum_trade_count=minimum_trade_count,
        reconciliation_sha256=digest,
        blocking_reasons=tuple(reasons),
        automatic_schedule_promotion=False,
        independent_review_required=True,
    )

