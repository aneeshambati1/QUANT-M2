"""Pathwise tax calculator for scenario-based evaluation."""

from datetime import date
from decimal import Decimal
from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass
import logging

from quant_next.core.enums import HoldingPeriod
from quant_next.accounting.tax_lots import TaxLotLedger, Disposal
from quant_next.accounting.loss_pools import LossPoolManager

logger = logging.getLogger(__name__)

# Tax rates (verify against current law before production use)
STCG_RATE = Decimal('0.20')      # 20% short-term capital gains
LTCG_RATE = Decimal('0.125')     # 12.5% long-term capital gains
LTCG_THRESHOLD = Decimal('125000')  # ₹1.25 lakh exemption threshold
SURCHARGE_RATE = Decimal('0')    # Surcharge (varies by income slab)
CESS_RATE = Decimal('0.04')      # 4% health & education cess


@dataclass
class TaxCalculationResult:
    """Result of a tax calculation.
    
    Attributes:
        stcg_before_setoff: Short-term gains before loss setoff
        stcl_utilized: Short-term losses utilized
        stcg_taxable: Taxable short-term gains
        stcg_tax: Tax on short-term gains
        ltcg_before_setoff: Long-term gains before loss setoff
        ltcl_utilized: Long-term losses utilized
        ltcg_after_threshold: LTCG after threshold exemption
        ltcg_taxable: Taxable long-term gains
        ltcg_tax: Tax on long-term gains
        surcharge: Surcharge amount
        cess: Cess amount
        total_tax: Total tax liability
        effective_rate: Effective tax rate on total gains
    """
    stcg_before_setoff: Decimal
    stcl_utilized: Decimal
    stcg_taxable: Decimal
    stcg_tax: Decimal
    ltcg_before_setoff: Decimal
    ltcl_utilized: Decimal
    ltcg_after_threshold: Decimal
    ltcg_taxable: Decimal
    ltcg_tax: Decimal
    surcharge: Decimal
    cess: Decimal
    total_tax: Decimal
    effective_rate: Decimal


class TaxCalculator:
    """Pathwise tax calculator supporting scenario-based evaluation.
    
    Computes taxes on a complete scenario basis, respecting:
    - Annual aggregation thresholds
    - Loss setoff rules
    - Holding period classifications
    - Surcharge and cess
    
    Important: Tax is NOT additive across mechanisms. Each scenario
    must recompute the complete tax ledger.
    """
    
    def __init__(self, tax_lot_ledger: TaxLotLedger,
                loss_pool_manager: LossPoolManager):
        self.ledger = tax_lot_ledger
        self.loss_pools = loss_pool_manager
    
    def calculate_tax_for_period(self, start_date: date, end_date: date,
                                assessment_year: int,
                                other_income: Decimal = Decimal('0')) -> TaxCalculationResult:
        """Calculate tax for a specific period.
        
        Args:
            start_date: Period start date
            end_date: Period end date
            assessment_year: Assessment year for loss pool lookup
            other_income: Other taxable income (for exemption shortfall)
            
        Returns:
            Complete tax calculation result
        """
        # Get realized gains/losses for the period
        gains_losses = self.ledger.get_realized_gains_losses(
            start_date=start_date, end_date=end_date
        )
        
        stcg = gains_losses['short_term_gain']
        stcl = gains_losses['short_term_loss']
        ltcg = gains_losses['long_term_gain']
        ltcl = gains_losses['long_term_loss']
        
        # Net short-term
        net_stcg = stcg - stcl
        
        # Apply loss pool setoff for long-term
        # First, utilize existing loss pools against LTCG
        ltcg_after_pool = ltcg
        ltcl_utilized_from_pool = Decimal('0')
        
        if ltcg > 0:
            utilization = self.loss_pools.utilize_loss(
                ltcg, HoldingPeriod.LONG_TERM, assessment_year
            )
            ltcl_utilized_from_pool = utilization['utilized_ltcl']
            ltcg_after_pool = utilization['remaining_gain']
        
        # Apply LTCG threshold exemption
        # Consider exemption shortfall from other income
        exemption_available = LTCG_THRESHOLD
        if other_income < LTCG_THRESHOLD:
            # No shortfall adjustment needed for simplicity
            pass
        
        ltcg_after_threshold = max(Decimal('0'), ltcg_after_pool - exemption_available)
        
        # Calculate taxes
        stcg_tax = Decimal('0')
        if net_stcg > 0:
            stcg_tax = net_stcg * STCG_RATE
        
        ltcg_tax = ltcg_after_threshold * LTCG_RATE
        
        # Surcharge (simplified - actual depends on total income)
        total_gains = max(Decimal('0'), net_stcg) + ltcg_after_threshold
        surcharge = total_gains * SURCHARGE_RATE
        
        # Cess on tax + surcharge
        cess = (stcg_tax + ltcg_tax + surcharge) * CESS_RATE
        
        total_tax = stcg_tax + ltcg_tax + surcharge + cess
        
        # Effective rate
        total_gains_before_tax = max(Decimal('0'), net_stcg) + ltcg_after_threshold
        effective_rate = (
            total_tax / total_gains_before_tax 
            if total_gains_before_tax > 0 
            else Decimal('0')
        )
        
        return TaxCalculationResult(
            stcg_before_setoff=stcg,
            stcl_utilized=stcl,
            stcg_taxable=max(Decimal('0'), net_stcg),
            stcg_tax=stcg_tax,
            ltcg_before_setoff=ltcg,
            ltcl_utilized=ltcl + ltcl_utilized_from_pool,
            ltcg_after_threshold=ltcg_after_threshold,
            ltcg_taxable=ltcg_after_threshold,
            ltcg_tax=ltcg_tax,
            surcharge=surcharge,
            cess=cess,
            total_tax=total_tax,
            effective_rate=effective_rate
        )
    
    def calculate_scenario_tax(self, scenario_disposals: List[Disposal],
                              assessment_year: int,
                              existing_loss_pools: Optional[LossPoolManager] = None) -> TaxCalculationResult:
        """Calculate tax for a complete scenario.
        
        This method creates an isolated tax calculation for a scenario,
        without affecting the main ledger. Used for counterfactual analysis.
        
        Args:
            scenario_disposals: List of disposals in this scenario
            assessment_year: Assessment year
            existing_loss_pools: Optional existing loss pools to consider
            
        Returns:
            Tax calculation for the scenario
        """
        # Aggregate gains/losses by holding period
        stcg = Decimal('0')
        stcl = Decimal('0')
        ltcg = Decimal('0')
        ltcl = Decimal('0')
        
        for disposal in scenario_disposals:
            if disposal.holding_period == HoldingPeriod.SHORT_TERM:
                if disposal.realized_gain_loss >= 0:
                    stcg += disposal.realized_gain_loss
                else:
                    stcl += abs(disposal.realized_gain_loss)
            else:  # LONG_TERM
                if disposal.realized_gain_loss >= 0:
                    ltcg += disposal.realized_gain_loss
                else:
                    ltcl += abs(disposal.realized_gain_loss)
        
        # Net short-term
        net_stcg = stcg - stcl
        
        # Apply loss pools if provided
        ltcg_after_pool = ltcg
        ltcl_utilized = Decimal('0')
        
        if existing_loss_pools and ltcg > 0:
            utilization = existing_loss_pools.utilize_loss(
                ltcg, HoldingPeriod.LONG_TERM, assessment_year
            )
            ltcl_utilized = utilization['utilized_ltcl']
            ltcg_after_pool = utilization['remaining_gain']
        
        # Apply LTCG threshold
        ltcg_after_threshold = max(Decimal('0'), ltcg_after_pool - LTCG_THRESHOLD)
        
        # Calculate taxes
        stcg_tax = max(Decimal('0'), net_stcg) * STCG_RATE
        ltcg_tax = ltcg_after_threshold * LTCG_RATE
        surcharge = Decimal('0')  # Simplified
        cess = (stcg_tax + ltcg_tax + surcharge) * CESS_RATE
        total_tax = stcg_tax + ltcg_tax + surcharge + cess
        
        total_gains = max(Decimal('0'), net_stcg) + ltcg_after_threshold
        effective_rate = total_tax / total_gains if total_gains > 0 else Decimal('0')
        
        return TaxCalculationResult(
            stcg_before_setoff=stcg,
            stcl_utilized=stcl,
            stcg_taxable=max(Decimal('0'), net_stcg),
            stcg_tax=stcg_tax,
            ltcg_before_setoff=ltcg,
            ltcl_utilized=ltcl + ltcl_utilized,
            ltcg_after_threshold=ltcg_after_threshold,
            ltcg_taxable=ltcg_after_threshold,
            ltcg_tax=ltcg_tax,
            surcharge=surcharge,
            cess=cess,
            total_tax=total_tax,
            effective_rate=effective_rate
        )
    
    def estimate_tax_impact_of_disposal(self, security_id, quantity: Decimal,
                                       proceeds_per_unit: Decimal,
                                       disposal_date: date,
                                       assessment_year: int) -> Dict[str, Decimal]:
        """Estimate tax impact of a potential disposal.
        
        Does NOT execute the disposal - only estimates the tax consequence.
        
        Args:
            security_id: Security to dispose
            quantity: Quantity to dispose
            proceeds_per_unit: Expected sale price
            disposal_date: Planned disposal date
            assessment_year: Assessment year
            
        Returns:
            Estimated tax impact dictionary
        """
        # Get lots that would be disposed (FIFO)
        lots = self.ledger.get_lots_for_security(security_id)
        
        if not lots:
            return {'error': 'No lots available'}
        
        # Simulate disposal
        remaining = quantity
        estimated_stcg = Decimal('0')
        estimated_ltcg = Decimal('0')
        
        for lot in lots:
            if remaining <= 0:
                break
            
            dispose_qty = min(remaining, lot.remaining_quantity)
            cost_basis = lot.cost_basis_per_unit * dispose_qty
            proceeds = proceeds_per_unit * dispose_qty
            gain_loss = proceeds - cost_basis
            
            holding_period = lot.holding_period_classification(disposal_date)
            
            if holding_period == HoldingPeriod.SHORT_TERM:
                estimated_stcg += gain_loss
            else:
                estimated_ltcg += gain_loss
            
            remaining -= dispose_qty
        
        # Estimate tax
        net_stcg = estimated_stcg  # Simplified - doesn't account for existing losses
        ltcg_after_threshold = max(Decimal('0'), estimated_ltcg - LTCG_THRESHOLD)
        
        stcg_tax = max(Decimal('0'), net_stcg) * STCG_RATE
        ltcg_tax = ltcg_after_threshold * LTCG_RATE
        cess = (stcg_tax + ltcg_tax) * CESS_RATE
        total_tax = stcg_tax + ltcg_tax + cess
        
        return {
            'estimated_stcg': estimated_stcg,
            'estimated_ltcg': estimated_ltcg,
            'estimated_stcg_tax': stcg_tax,
            'estimated_ltcg_tax': ltcg_tax,
            'estimated_cess': cess,
            'estimated_total_tax': total_tax,
            'net_proceeds_after_tax': (proceeds_per_unit * quantity) - total_tax
        }
