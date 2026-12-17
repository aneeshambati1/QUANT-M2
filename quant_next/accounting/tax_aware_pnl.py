"""Tax-aware P&L computation using canonical TaxLotLedger + TaxCalculator.

Stage 2A-3: Replaces the duplicate FIFO deque and IndianTaxEngine with the
canonical TaxLotLedger (calendar-month holding periods) and TaxCalculator
(date-split rates, FY aggregation, capped surcharge, grandfathering).

All public APIs preserved exactly:
- ClosedTradePnL (frozen dataclass, 10 fields)
- PortfolioTaxSummary (frozen dataclass, 8 fields)
- TaxAwarePnLComputer(record_buy, record_sell, get_portfolio_summary,
    get_closed_trades, reset_fy, _fy_ltcg_gains)
- GainType enum re-exported from tax_engine for backward compatibility

Per-trade TaxComputation and get_portfolio_summary() are compatibility display
estimates; they do not perform complete annual loss set-off or carried-loss
reconciliation. Use get_authoritative_tax_for_period() with a reviewed bitemporal
policy registry for a strict full-financial-year result.
"""

from datetime import date
from decimal import Decimal
from typing import List, Optional, Dict
from uuid import UUID, uuid5, NAMESPACE_URL
from dataclasses import dataclass
import logging

from quant_next.accounting.tax_lots import TaxLotLedger, Disposal
from quant_next.accounting.tax_calculator import (
    stcg_rate_for, ltcg_rate_for, ltcg_threshold_for_fy,
    grandfathered_cost_of_acquisition, SURCHARGE_CAP_RATE, CESS_RATE,
    GRANDFATHERING_CUTOFF,
)
from quant_next.accounting.tax_policy import TaxPolicyGrade, TaxPolicyRegistry
from quant_next.core.exceptions import InsufficientFundsError
from quant_next.accounting.loss_pools import LossPoolManager
from quant_next.accounting.tax_engine import GainType, TaxComputation

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ClosedTradePnL:
    """One completed round-trip trade with tax computation."""
    symbol: str
    quantity: int
    entry_date: date
    entry_price: Decimal
    exit_date: date
    exit_price: Decimal
    gross_pnl: Decimal
    gain_type: GainType
    tax_computation: TaxComputation
    net_pnl_after_tax: Decimal


@dataclass(frozen=True)
class PortfolioTaxSummary:
    """Compatibility display summary; tax fields sum per-trade estimates."""
    total_gross_pnl: Decimal
    total_stcg_tax: Decimal
    total_ltcg_tax: Decimal
    total_tax: Decimal
    total_net_pnl: Decimal
    n_stcg_trades: int
    n_ltcg_trades: int
    fy_ltcg_utilized_exemption: Decimal


def _symbol_to_uuid(symbol: str) -> UUID:
    """Deterministic UUID from symbol string for TaxLotLedger compatibility."""
    return uuid5(NAMESPACE_URL, f"quant-m2:security:{symbol}")


class TaxAwarePnLComputer:
    """Compute FIFO realized P&L with explicitly non-authoritative trade estimates."""

    def __init__(self, total_income_excluding_cg: Decimal = Decimal("0"),
                 tax_lot_ledger: Optional[TaxLotLedger] = None,
                 loss_pool_manager: Optional[LossPoolManager] = None,
                 surcharge_rate: Decimal = Decimal("0")):
        for name, value in (
            ("total_income_excluding_cg", total_income_excluding_cg),
            ("surcharge_rate", surcharge_rate),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if total_income_excluding_cg < 0:
            raise ValueError("total_income_excluding_cg cannot be negative")
        if not Decimal("0") <= surcharge_rate <= SURCHARGE_CAP_RATE:
            raise ValueError("surcharge_rate must be between zero and the statutory cap")
        self._total_income = total_income_excluding_cg
        self._surcharge_rate = surcharge_rate
        self.ledger = tax_lot_ledger or TaxLotLedger()
        self._loss_pools = loss_pool_manager or LossPoolManager()
        self._closed_trades: List[ClosedTradePnL] = []
        self._sale_ref_cache: Dict[str, tuple] = {}
        self._fmv_map: Dict[UUID, Decimal] = {}
        self._fy_ltcg_gains: Decimal = Decimal("0")

    @property
    def fy_ltcg_gains(self) -> Decimal:
        return self._fy_ltcg_gains

    def record_buy(self, symbol: str, trade_date: date, quantity: int,
                   price_per_share: Decimal,
                   fmv_on_grandfathering: Optional[Decimal] = None,
                   reference_id: Optional[str] = None) -> None:
        """Record a buy; callers should pass the immutable source fill ID.

        The fallback key preserves compatibility and includes price to avoid
        colliding distinct same-day fills with different execution prices.
        Identical fills require a caller-supplied unique reference to distinguish
        legitimate separate executions from retries.
        """
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol must be a non-empty string")
        if type(trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("quantity must be a positive integer")
        if not isinstance(price_per_share, Decimal) or not price_per_share.is_finite() or price_per_share <= 0:
            raise ValueError("price_per_share must be a positive finite Decimal")
        if reference_id is not None and (
            not isinstance(reference_id, str) or not reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")
        if fmv_on_grandfathering is not None and (
            not isinstance(fmv_on_grandfathering, Decimal)
            or not fmv_on_grandfathering.is_finite()
            or fmv_on_grandfathering < 0
        ):
            raise ValueError("fmv_on_grandfathering must be a finite non-negative Decimal")
        sec_id = _symbol_to_uuid(symbol.strip().upper())
        ref = reference_id or (
            f"legacy:{symbol.strip().upper()}:{trade_date.isoformat()}:{quantity}:{price_per_share}"
        )
        lot = self.ledger.acquire(
            sec_id, trade_date, price_per_share, Decimal(quantity), reference_id=ref
        )
        if fmv_on_grandfathering is not None:
            previous_fmv = self._fmv_map.get(lot.lot_id)
            if previous_fmv is not None and previous_fmv != fmv_on_grandfathering:
                raise ValueError("grandfathering FMV conflicts with the existing fill reference")
            self._fmv_map[lot.lot_id] = fmv_on_grandfathering

    def record_sell(self, symbol: str, trade_date: date, quantity: int,
                    price_per_share: Decimal,
                    reference_id: Optional[str] = None) -> List[ClosedTradePnL]:
        """Record a sell against the ledger; compatibility API for direct callers."""
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol must be a non-empty string")
        if type(trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("quantity must be a positive integer")
        if not isinstance(price_per_share, Decimal) or not price_per_share.is_finite() or price_per_share <= 0:
            raise ValueError("price_per_share must be a positive finite Decimal")
        if reference_id is not None and (
            not isinstance(reference_id, str) or not reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")
        payload = (symbol.strip().upper(), trade_date, Decimal(quantity), price_per_share)
        if reference_id is not None and reference_id in self._sale_ref_cache:
            old_payload, old_closed = self._sale_ref_cache[reference_id]
            if old_payload != payload:
                raise ValueError(f"sale fill reference {reference_id!r} was reused with a different payload")
            return list(old_closed)
        try:
            disposals = self.ledger.dispose(
                _symbol_to_uuid(symbol.strip().upper()), trade_date, Decimal(quantity),
                price_per_share, reference_id=reference_id,
            )
        except InsufficientFundsError:
            if reference_id is not None:
                self._sale_ref_cache[reference_id] = (payload, [])
            return []
        return self.record_accepted_disposals(
            symbol, trade_date, Decimal(quantity), price_per_share,
            disposals, reference_id=reference_id,
        )

    def record_accepted_disposals(
        self, symbol: str, trade_date: date, quantity: Decimal,
        price_per_share: Decimal, disposals,
        reference_id: Optional[str] = None,
    ) -> List[ClosedTradePnL]:
        """Project accepted ledger disposals without booking them a second time."""
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol must be a non-empty string")
        if type(trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        for name, value in (("quantity", quantity), ("price_per_share", price_per_share)):
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a positive finite Decimal")
        if reference_id is not None and (
            not isinstance(reference_id, str) or not reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")
        payload = (symbol.strip().upper(), trade_date, quantity, price_per_share)
        if reference_id is not None:
            if not reference_id.strip():
                raise ValueError("reference_id must be non-empty when supplied")
            previous = self._sale_ref_cache.get(reference_id)
            if previous is not None:
                if previous[0] != payload:
                    raise ValueError(f"sale fill reference {reference_id!r} was reused with a different payload")
                return list(previous[1])
        expected = Decimal(quantity)
        if expected <= 0:
            raise ValueError("accepted disposal quantity must be positive")
        disposals = list(disposals)
        actual = sum((d.quantity for d in disposals), Decimal("0"))
        if (
            not disposals
            or not actual.is_finite()
            or actual != expected
            or any(not isinstance(disposal, Disposal) for disposal in disposals)
        ):
            raise ValueError(f"accepted disposal quantity {actual} does not match fill {expected}")
        for disposal in disposals:
            if (
                not isinstance(disposal.quantity, Decimal)
                or not disposal.quantity.is_finite()
                or disposal.quantity <= 0
                or not disposal.realized_gain_loss.is_finite()
            ):
                raise ValueError("accepted disposal contains invalid financial values")
            if disposal.disposal_date != trade_date or disposal.proceeds_per_unit != price_per_share:
                raise ValueError("accepted disposal payload does not match fill")
            if reference_id is not None and disposal.reference_id != reference_id:
                raise ValueError("accepted disposal reference does not match fill reference")

        closed: List[ClosedTradePnL] = []
        projected_fy_ltcg_gains = self._fy_ltcg_gains
        for disposal in disposals:
            lot = self.ledger._lots.get(disposal.lot_id)
            if lot is None:
                raise ValueError(f"accepted disposal references unknown tax lot {disposal.lot_id}")
            gross = disposal.realized_gain_loss
            is_lt = disposal.holding_period.value == "long_term"
            gain_type = GainType.LTCG if is_lt else GainType.STCG
            proceeds = disposal.total_proceeds
            if is_lt and lot.acquisition_date < GRANDFATHERING_CUTOFF:
                statutory_cost = grandfathered_cost_of_acquisition(
                    disposal.cost_basis, self._fmv_map.get(lot.lot_id), proceeds
                )
                taxable_gain = max(Decimal("0"), proceeds - statutory_cost)
            else:
                taxable_gain = max(Decimal("0"), gross)
            if is_lt:
                rate = ltcg_rate_for(trade_date)
                fy_year = trade_date.year if trade_date.month >= 4 else trade_date.year - 1
                threshold = ltcg_threshold_for_fy(fy_year)
                cumulative = projected_fy_ltcg_gains + taxable_gain
                taxed_gain = (
                    Decimal("0") if cumulative <= threshold else
                    taxable_gain if projected_fy_ltcg_gains >= threshold else
                    cumulative - threshold
                )
                projected_fy_ltcg_gains += taxable_gain
            else:
                rate = stcg_rate_for(trade_date)
                taxed_gain = taxable_gain
            tax_before_surcharge = (taxed_gain * rate).quantize(Decimal("0.01"))
            surcharge = (tax_before_surcharge * self._surcharge_rate).quantize(Decimal("0.01"))
            cess = ((tax_before_surcharge + surcharge) * CESS_RATE).quantize(Decimal("0.01"))
            total_tax = tax_before_surcharge + surcharge + cess
            net_after_tax = gross - total_tax
            tc = TaxComputation(
                gain_type=gain_type, gross_gain=gross, taxable_gain=taxed_gain,
                tax_before_surcharge=tax_before_surcharge, surcharge=surcharge,
                cess=cess, total_tax=total_tax, net_gain_after_tax=net_after_tax,
                effective_tax_rate=(
                    (total_tax / gross).quantize(Decimal("0.0001"))
                    if gross > 0 else Decimal("0")
                ),
            )
            closed.append(ClosedTradePnL(
                symbol=symbol, quantity=int(disposal.quantity),
                entry_date=lot.acquisition_date, entry_price=lot.acquisition_price,
                exit_date=trade_date, exit_price=price_per_share,
                gross_pnl=gross, gain_type=gain_type,
                tax_computation=tc, net_pnl_after_tax=net_after_tax,
            ))
        # Publish the FY accumulator only after every accepted disposal has
        # passed validation and its projection has completed successfully.
        self._fy_ltcg_gains = projected_fy_ltcg_gains
        self._closed_trades.extend(closed)
        if reference_id is not None:
            self._sale_ref_cache[reference_id] = (payload, list(closed))
        return closed

    def get_portfolio_summary(self) -> PortfolioTaxSummary:
        """Return a compatibility display, not authoritative annual tax.

        Per-trade taxes are summed without complete-year loss set-off or
        carried-forward losses. The exemption-utilization field is a gross
        LTCG display estimate for the most recent FY represented.
        """
        total_gross = sum(t.gross_pnl for t in self._closed_trades)
        stcg_trades = [t for t in self._closed_trades
                       if t.gain_type == GainType.STCG]
        ltcg_trades = [t for t in self._closed_trades
                       if t.gain_type == GainType.LTCG]
        total_stcg_tax = sum(t.tax_computation.total_tax for t in stcg_trades)
        total_ltcg_tax = sum(t.tax_computation.total_tax for t in ltcg_trades)
        total_tax = total_stcg_tax + total_ltcg_tax
        total_net = total_gross - total_tax
        if self._closed_trades:
            latest_day = max(trade.exit_date for trade in self._closed_trades)
            latest_fy = latest_day.year if latest_day.month >= 4 else latest_day.year - 1
            latest_fy_ltcg = [
                trade for trade in ltcg_trades
                if (trade.exit_date.year if trade.exit_date.month >= 4
                    else trade.exit_date.year - 1) == latest_fy
            ]
            threshold = ltcg_threshold_for_fy(latest_fy)
        else:
            latest_fy_ltcg = []
            threshold = Decimal("0")
        utilized = min(sum(max(t.gross_pnl, Decimal("0")) for t in latest_fy_ltcg), threshold)
        return PortfolioTaxSummary(
            total_gross_pnl=total_gross,
            total_stcg_tax=total_stcg_tax,
            total_ltcg_tax=total_ltcg_tax,
            total_tax=total_tax,
            total_net_pnl=total_net,
            n_stcg_trades=len(stcg_trades),
            n_ltcg_trades=len(ltcg_trades),
            fy_ltcg_utilized_exemption=utilized,
        )

    def get_authoritative_tax_for_period(
        self,
        start_date: date,
        end_date: date,
        assessment_year: int,
        tax_policy_registry: TaxPolicyRegistry,
        knowledge_cutoff,
        minimum_policy_grade: TaxPolicyGrade = TaxPolicyGrade.PROFESSIONAL_REVIEWED,
    ):
        """Calculate a complete FY using the bitemporal policy registry.

        Unlike per-trade display estimates, this path applies annual set-off
        and threshold rules and fails closed on absent, ambiguous or insufficiently
        reviewed tax policy. It does not mutate loss pools; call the separate
        explicit finalization path in accounting when carry-forward state is ready.
        """
        from quant_next.accounting.policy_tax_calculator import PolicyDrivenTaxCalculator

        calculator = PolicyDrivenTaxCalculator(
            self.ledger,
            self._loss_pools,
            tax_policy_registry,
            knowledge_cutoff=knowledge_cutoff,
            surcharge_rate=self._surcharge_rate,
            minimum_policy_grade=minimum_policy_grade,
        )
        return calculator.calculate_tax_for_period(
            start_date=start_date,
            end_date=end_date,
            assessment_year=assessment_year,
        )

    def get_closed_trades(self) -> List[ClosedTradePnL]:
        return list(self._closed_trades)

    def reset_fy(self) -> None:
        self._fy_ltcg_gains = Decimal("0")
