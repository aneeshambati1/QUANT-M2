"""Effective-dated, provenance-bearing execution fee schedules.

No statutory rates are embedded here. Operators must load a rate schedule from
primary exchange/legal sources and, before production paper sign-off, reconcile
the result against broker contract notes. This module only applies configured
rates; it does not assert their legal correctness.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Mapping, Optional, Tuple


_CENT = Decimal("0.01")


class FeeScheduleGrade(str, Enum):
    UNVERIFIED = "unverified"
    SOURCE_VERIFIED = "source_verified"
    BROKER_RECONCILED = "broker_reconciled"

    @property
    def rank(self) -> int:
        return {
            FeeScheduleGrade.UNVERIFIED: 0,
            FeeScheduleGrade.SOURCE_VERIFIED: 1,
            FeeScheduleGrade.BROKER_RECONCILED: 2,
        }[self]


class FeeSide(str, Enum):
    BUY = "buy"
    SELL = "sell"
    BOTH = "both"


class FeeBasis(str, Enum):
    NOTIONAL_PERCENT = "notional_percent"
    PER_ORDER = "per_order"
    PER_SHARE = "per_share"
    PERCENT_OF_CHARGES = "percent_of_charges"


class FeeScheduleError(RuntimeError):
    """Raised when fee schedule inputs are incomplete or insufficiently verified."""


@dataclass(frozen=True)
class FeeRate:
    code: str
    side: FeeSide
    effective_from: date
    rate: Decimal
    basis: FeeBasis
    source_ref: str
    taxable_for_gst: bool = False
    taxable_base_codes: Tuple[str, ...] = ()
    minimum: Optional[Decimal] = None
    maximum: Optional[Decimal] = None

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("fee code must be non-empty")
        if not isinstance(self.source_ref, str) or not self.source_ref.strip():
            raise ValueError("fee rate requires a source reference")
        if not isinstance(self.side, FeeSide):
            raise TypeError("fee side must be a FeeSide")
        if type(self.effective_from) is not date:
            raise TypeError("fee effective_from must be a datetime.date")
        if not isinstance(self.basis, FeeBasis):
            raise TypeError("fee basis must be a FeeBasis")
        if not isinstance(self.rate, Decimal) or not self.rate.is_finite() or self.rate < 0:
            raise ValueError("fee rate must be a finite non-negative Decimal")
        if not isinstance(self.taxable_for_gst, bool):
            raise TypeError("taxable_for_gst must be a boolean")
        if not isinstance(self.taxable_base_codes, tuple) or any(
            not isinstance(code, str) or not code.strip()
            for code in self.taxable_base_codes
        ):
            raise ValueError("taxable_base_codes must be a tuple of non-empty strings")
        for name, value in (("minimum", self.minimum), ("maximum", self.maximum)):
            if value is not None and (
                not isinstance(value, Decimal) or not value.is_finite() or value < 0
            ):
                raise ValueError(f"fee {name} must be a finite non-negative Decimal")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("fee minimum cannot exceed maximum")
        if self.basis is FeeBasis.PERCENT_OF_CHARGES and not self.taxable_base_codes:
            raise ValueError("percent-of-charges rate requires taxable_base_codes")


@dataclass(frozen=True)
class FeeChargeLine:
    code: str
    amount: Decimal
    source_ref: str
    basis: FeeBasis
    effective_from: date


@dataclass(frozen=True)
class FeeBreakdown:
    schedule_id: str
    schedule_grade: FeeScheduleGrade
    exchange: str
    side: FeeSide
    trade_date: date
    quantity: Decimal
    price: Decimal
    lines: Tuple[FeeChargeLine, ...]

    @property
    def total(self) -> Decimal:
        return sum((line.amount for line in self.lines), Decimal("0")).quantize(
            _CENT, rounding=ROUND_HALF_UP
        )

    def as_metadata(self) -> dict:
        """JSON-safe event metadata with each charge and source preserved."""
        return {
            "schedule_id": self.schedule_id,
            "schedule_grade": self.schedule_grade.value,
            "exchange": self.exchange,
            "side": self.side.value,
            "trade_date": self.trade_date.isoformat(),
            "quantity": str(self.quantity),
            "price": str(self.price),
            "total": str(self.total),
            "lines": [
                {
                    "code": line.code,
                    "amount": str(line.amount),
                    "source_ref": line.source_ref,
                    "basis": line.basis.value,
                    "effective_from": line.effective_from.isoformat(),
                }
                for line in self.lines
            ],
        }


@dataclass(frozen=True)
class FeeSchedule:
    """Immutable rate set for one exchange and product class."""

    schedule_id: str
    exchange: str
    product_type: str
    grade: FeeScheduleGrade
    rates: Tuple[FeeRate, ...]
    required_codes_buy: Tuple[str, ...] = ()
    required_codes_sell: Tuple[str, ...] = ()
    currency_quantum: Decimal = _CENT

    def __post_init__(self) -> None:
        if not isinstance(self.schedule_id, str) or not self.schedule_id.strip():
            raise ValueError("fee schedule ID must be non-empty")
        if not isinstance(self.exchange, str) or not self.exchange.strip():
            raise ValueError("fee schedule exchange must be non-empty")
        if not isinstance(self.product_type, str) or not self.product_type.strip():
            raise ValueError("fee schedule product_type must be non-empty")
        if not isinstance(self.grade, FeeScheduleGrade):
            try:
                object.__setattr__(self, "grade", FeeScheduleGrade(self.grade))
            except (TypeError, ValueError) as exc:
                raise ValueError("fee schedule grade is invalid") from exc
        if not isinstance(self.rates, tuple) or any(not isinstance(rate, FeeRate) for rate in self.rates):
            raise TypeError("rates must be a tuple of FeeRate entries")
        if (
            not isinstance(self.currency_quantum, Decimal)
            or not self.currency_quantum.is_finite()
            or self.currency_quantum <= 0
        ):
            raise ValueError("currency_quantum must be a positive finite Decimal")
        if not isinstance(self.required_codes_buy, tuple) or not isinstance(self.required_codes_sell, tuple):
            raise TypeError("required fee codes must be tuples")
        for code in self.required_codes_buy + self.required_codes_sell:
            if not isinstance(code, str) or not code.strip():
                raise ValueError("required fee codes must be non-empty strings")
        if not isinstance(self.schedule_id, str) or not isinstance(self.exchange, str):
            raise TypeError("fee schedule identity fields must be strings")
        object.__setattr__(self, "exchange", self.exchange.strip().upper())
        object.__setattr__(self, "product_type", self.product_type.strip())
        if not self.rates:
            raise ValueError("fee schedule must include at least one effective-dated rate")
        # Same code/side/date would make the selection ambiguous.
        keys = [(r.code, r.side, r.effective_from) for r in self.rates]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate fee rates for the same code, side and effective date")

    def calculate(
        self,
        side: FeeSide,
        trade_date: date,
        quantity: Decimal,
        price: Decimal,
        minimum_grade: FeeScheduleGrade = FeeScheduleGrade.UNVERIFIED,
    ) -> FeeBreakdown:
        if not isinstance(side, FeeSide) or side is FeeSide.BOTH:
            raise ValueError("trade side must be BUY or SELL")
        if type(trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        if not isinstance(minimum_grade, FeeScheduleGrade):
            raise TypeError("minimum_grade must be a FeeScheduleGrade")
        if (
            not isinstance(quantity, Decimal) or not quantity.is_finite()
            or quantity <= 0
        ):
            raise ValueError("quantity must be a positive finite Decimal")
        if (
            not isinstance(price, Decimal) or not price.is_finite()
            or price <= 0
        ):
            raise ValueError("price must be a positive finite Decimal")
        if self.grade.rank < minimum_grade.rank:
            raise FeeScheduleError(
                f"fee schedule grade {self.grade.value} is below required {minimum_grade.value}"
            )
        notional = quantity * price

        selected: dict[str, FeeRate] = {}
        # Exact-side rates take precedence over BOTH rates at the same effective date.
        for rate in self.rates:
            if rate.effective_from > trade_date or rate.side not in {side, FeeSide.BOTH}:
                continue
            existing = selected.get(rate.code)
            if existing is None:
                selected[rate.code] = rate
                continue
            if rate.effective_from > existing.effective_from:
                selected[rate.code] = rate
            elif rate.effective_from == existing.effective_from:
                if rate.side is side and existing.side is FeeSide.BOTH:
                    selected[rate.code] = rate
                elif rate.side is existing.side:
                    raise FeeScheduleError(f"ambiguous applicable rate for {rate.code}")

        required = self.required_codes_buy if side is FeeSide.BUY else self.required_codes_sell
        missing = sorted(set(required) - set(selected))
        if missing:
            raise FeeScheduleError(
                f"fee schedule has no effective rate for required charge codes: {', '.join(missing)}"
            )

        amounts: dict[str, Decimal] = {}
        lines: list[FeeChargeLine] = []
        # Calculate non-GST lines first so GST can reference exact taxable charges.
        ordered = sorted(
            selected.values(),
            key=lambda rate: (rate.basis is FeeBasis.PERCENT_OF_CHARGES, rate.code),
        )
        for rate in ordered:
            if rate.basis is FeeBasis.NOTIONAL_PERCENT:
                amount = notional * rate.rate
            elif rate.basis is FeeBasis.PER_ORDER:
                amount = rate.rate
            elif rate.basis is FeeBasis.PER_SHARE:
                amount = quantity * rate.rate
            elif rate.basis is FeeBasis.PERCENT_OF_CHARGES:
                missing_base = set(rate.taxable_base_codes) - set(amounts)
                if missing_base:
                    raise FeeScheduleError(
                        f"GST/charge rate {rate.code} references unavailable bases: "
                        f"{', '.join(sorted(missing_base))}"
                    )
                taxable_base = sum(
                    (amounts[code] for code in rate.taxable_base_codes),
                    Decimal("0"),
                )
                amount = taxable_base * rate.rate
            else:
                raise FeeScheduleError(f"unsupported fee basis: {rate.basis}")

            if rate.minimum is not None:
                amount = max(amount, rate.minimum)
            if rate.maximum is not None:
                amount = min(amount, rate.maximum)
            amount = amount.quantize(self.currency_quantum, rounding=ROUND_HALF_UP)
            amounts[rate.code] = amount
            lines.append(FeeChargeLine(
                code=rate.code,
                amount=amount,
                source_ref=rate.source_ref,
                basis=rate.basis,
                effective_from=rate.effective_from,
            ))

        return FeeBreakdown(
            schedule_id=self.schedule_id,
            schedule_grade=self.grade,
            exchange=self.exchange.upper(),
            side=side,
            trade_date=trade_date,
            quantity=quantity,
            price=price,
            lines=tuple(sorted(lines, key=lambda line: line.code)),
        )
