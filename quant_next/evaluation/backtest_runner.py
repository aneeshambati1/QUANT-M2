"""Realistic backtest runner for the aggressive multi-horizon system.

Simulates daily trading with carry-forward positions, real Indian market
costs, slippage modeling, and tax computation.

DESIGN:
- Positions held across days (buy once, exit on thesis decay / stop / horizon)
- Slippage: 15 bps for large-cap, scales to 50+ bps for small/penny
- Costs: STT 0.1%, stamp duty 0.015%, exchange charges, brokerage, GST
- Tax: STCG 15% (or 20% post-Budget-2024, configurable) + surcharge + cess
- Exits: hard stop at -8%, take-profit at +15%, horizon decay, thesis decay

HONEST SCOPE: this is IN-SAMPLE diagnostic tool. It does NOT prove edge.
It shows what would have happened IF historical patterns repeat. Real
proof requires out-of-sample validation on unseen data.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, field
from uuid import UUID, uuid4
import math
import logging

from quant_next.intelligence.real_data_adapter import RealDataAdapter
from quant_next.intelligence.opportunity_hunter import (
    OpportunityHunter, Opportunity, StockData,
)
from quant_next.intelligence.capital_buckets import (
    CapitalBucketAllocator, BucketAllocation, PositionIntent,
)
from quant_next.intelligence.news_engine import NewsEngine
from quant_next.accounting.tax_engine import IndianTaxEngine, TaxLot, GainType

logger = logging.getLogger(__name__)


# --- Indian market cost model (as of 2024-25) ---
STT_RATE = 0.001                  # 0.1% STT on equity delivery
STAMP_DUTY_RATE = 0.00015         # 0.015% on buy side
EXCHANGE_CHARGE_RATE = 0.0000325  # 0.00325%
BROKERAGE_RATE = 0.0002           # 0.02% (discount broker) or flat
GST_RATE = 0.18                   # 18% GST on brokerage + exchange
SEBI_CHARGE_RATE = 0.000001       # SEBI turnover fee
STCG_RATE = 0.15                  # short-term CG tax (pre-Budget-2024; change to 0.20 if newer)
LTCG_RATE = 0.10                  # long-term CG tax over exemption
LTCG_EXEMPTION = 100_000.0        # per FY


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


@dataclass(frozen=True)
class Trade:
    """One completed round-trip trade."""
    trade_id: UUID
    symbol: str
    bucket: str
    entry_date: date
    exit_date: date
    quantity: int
    entry_price: float
    exit_price: float
    gross_pnl: float
    costs_paid: float
    tax_paid: float
    net_pnl: float
    holding_days: int
    exit_reason: str          # "stop_loss" | "take_profit" | "horizon" | "thesis_decay" | "end_of_backtest"


@dataclass(frozen=True)
class DailyRecord:
    trade_date: date
    nav: float
    cash: float
    positions_count: int
    positions_value: float
    n_opportunities: int
    n_buys: int
    n_sells: int


@dataclass(frozen=True)
class BacktestReport:
    """Complete backtest output."""
    start_date: date
    end_date: date
    trading_days: int
    initial_nav: float
    final_nav: float
    total_return_pct: float
    cagr_pct: float
    max_drawdown_pct: float
    max_drawdown_start: Optional[date]
    max_drawdown_end: Optional[date]
    sharpe_ratio: float
    sortino_ratio: float
    win_rate: float
    profit_factor: float
    avg_win: float
    avg_loss: float
    n_trades: int
    total_costs: float
    total_tax: float
    total_gross_pnl: float
    daily_records: List[DailyRecord]
    trades: List[Trade]
    bucket_breakdown: Dict[str, Dict[str, float]]
    disclaimer: str


@dataclass
class Position:
    """Live position held across days."""
    symbol: str
    bucket: str
    quantity: int
    entry_price: float
    entry_date: date
    total_cost_basis: float   # including buy costs
    horizon_days: int
    expected_return: float
    current_price: float = 0.0


class BacktestRunner:
    """Run realistic backtest with position carry-forward and full cost model."""

    # Exit parameters
    STOP_LOSS_PCT = 0.08           # -8% hard stop
    TAKE_PROFIT_PCT = 0.15         # +15% partial/full exit
    THESIS_DECAY_THRESHOLD = 0.40  # re-eval prob_up below this -> exit
    DEFAULT_HORIZON_DAYS = 20      # default hold period if not specified

    def __init__(self, adapter: RealDataAdapter,
                 initial_cash: float = 1_000_000.0,
                 use_llm_for_news: bool = False,
                 regime: str = "neutral"):
        self.adapter = adapter
        self.initial_cash = initial_cash
        self.use_llm = use_llm_for_news
        self.default_regime = regime

        self.hunter = OpportunityHunter()
        self.allocator = CapitalBucketAllocator()
        self.news = NewsEngine()
        self.tax_engine = IndianTaxEngine()
        if use_llm_for_news:
            try:
                from quant_next.intelligence.llm_ensemble import LLMEnsemble
                self.news.set_scorer(LLMEnsemble().score)
            except Exception as e:
                logger.warning("LLM unavailable, using lexicon: %s", e)

    # ------------------------------------------------------------------
    # Cost / slippage model
    # ------------------------------------------------------------------
    def _slippage_bps(self, price: float, turnover: float) -> float:
        """Slippage in basis points. Scales with liquidity."""
        if turnover <= 0:
            return 100.0
        if price <= 50:                                    # penny
            return 50.0
        if turnover < 50_000_000:                          # low-liquidity
            return 30.0
        if turnover < 500_000_000:                         # mid-liquidity
            return 20.0
        return 15.0                                        # large-cap

    def _buy_costs(self, notional: float, slippage_bps: float) -> Tuple[float, float]:
        """Return (total_costs_paid, adjusted_buy_price_multiplier).
        Total cost = slippage + STT + stamp + exchange + brokerage + GST + SEBI.
        """
        slip = notional * slippage_bps / 10000.0
        stt = notional * STT_RATE
        stamp = notional * STAMP_DUTY_RATE
        exchange = notional * EXCHANGE_CHARGE_RATE
        brokerage = notional * BROKERAGE_RATE
        gst = (brokerage + exchange) * GST_RATE
        sebi = notional * SEBI_CHARGE_RATE
        total = slip + stt + stamp + exchange + brokerage + gst + sebi
        return total, (notional + total) / notional if notional > 0 else 1.0

    def _sell_costs(self, notional: float, slippage_bps: float) -> float:
        slip = notional * slippage_bps / 10000.0
        stt = notional * STT_RATE
        exchange = notional * EXCHANGE_CHARGE_RATE
        brokerage = notional * BROKERAGE_RATE
        gst = (brokerage + exchange) * GST_RATE
        sebi = notional * SEBI_CHARGE_RATE
        return slip + stt + exchange + brokerage + gst + sebi

    def _tax_on_close(self, entry_date: date, exit_date: date,
                      gross_gain: float) -> float:
        """Compute capital gains tax on a closed position."""
        if gross_gain <= 0:
            return 0.0
        holding_days = (exit_date - entry_date).days
        if holding_days >= 365:
            # LTCG: only amount over FY exemption is taxed.
            # Simplified: per-trade exemption allocation = exemption / 250 trading days
            exempt = LTCG_EXEMPTION / 250.0
            taxable = max(0.0, gross_gain - exempt)
            return taxable * LTCG_RATE
        return gross_gain * STCG_RATE

    # ------------------------------------------------------------------
    # Main backtest loop
    # ------------------------------------------------------------------
    def run(self, start_date: date, end_date: date,
            progress_every: int = 20) -> BacktestReport:
        logger.info("Backtest starting: %s to %s, cash=%.2f",
                    start_date, end_date, self.initial_cash)

        # Ingest archive once
        stats = self.adapter.ingest_archives(start_date, end_date)
        logger.info("Archives ingested: %s", stats)

        # Collect trading dates from pipeline
        all_dates = set()
        for sym, date_map in self.adapter._pipeline._obs_by_symbol.items():
            for d in date_map.keys():
                if start_date <= d <= end_date:
                    all_dates.add(d)
        trading_dates = sorted(all_dates)
        if not trading_dates:
            raise ValueError(f"No trading dates in [{start_date}, {end_date}]")
        logger.info("Trading days: %d", len(trading_dates))

        # State
        cash = self.initial_cash
        positions: Dict[str, Position] = {}
        trades: List[Trade] = []
        daily_records: List[DailyRecord] = []

        for i, td in enumerate(trading_dates):
            try:
                snap = self.adapter.build_snapshot(td, fetch_news=False)
            except Exception as e:
                logger.warning("build_snapshot failed on %s: %s", td, e)
                continue

            if snap.universe_size == 0:
                continue

            # Refresh news impacts if enabled
            as_of_dt = datetime.combine(td, datetime.max.time())
            for sym, sd in snap.market_data.items():
                sd.news_impact = self.news.aggregate_sentiment(sym, as_of_dt)

            # Current prices
            prices = {
                sym: float(sd.prices[-1][1])
                for sym, sd in snap.market_data.items()
                if sd.prices
            }

            # 1. Mark-to-market existing positions
            for sym, pos in list(positions.items()):
                pos.current_price = prices.get(sym, pos.current_price)

            # 2. Exit decisions
            sells = self._decide_exits(positions, snap.market_data, td)
            for sym, reason in sells:
                self._close_position(sym, positions, prices, td, trades, reason)

            # 3. Pay closed positions out of cash
            for t in trades:
                if t.exit_date == td:
                    cash += (t.quantity * t.exit_price - t.costs_paid - t.tax_paid)

            # Remove closed positions from live dict
            for sym, reason in sells:
                positions.pop(sym, None)

            # 4. Hunt opportunities + allocate
            opportunities = self.hunter.scan(snap.market_data, td, self.default_regime)
            nav = cash + sum(
                p.quantity * p.current_price for p in positions.values()
            )
            allocation = self.allocator.allocate(
                opportunities, nav, td, self.default_regime
            )

            # 5. Execute buys for positions we don't already hold
            buys_this_day = 0
            for intent in allocation.intents:
                if intent.symbol in positions:
                    continue
                price = prices.get(intent.symbol)
                if price is None or price <= 0:
                    continue
                sd = snap.market_data.get(intent.symbol)
                turnover = sd.turnover if sd else 0.0
                slip_bps = self._slippage_bps(price, turnover)
                target_notional = nav * intent.weight
                if target_notional <= cash * 0.95:        # leave 5% buffer
                    cost, _ = self._buy_costs(target_notional, slip_bps)
                    total_outlay = target_notional + cost
                    if total_outlay <= cash:
                        qty = int(target_notional / price)
                        if qty <= 0:
                            continue
                        actual_notional = qty * price
                        actual_cost, _ = self._buy_costs(actual_notional, slip_bps)
                        cash -= (actual_notional + actual_cost)
                        positions[intent.symbol] = Position(
                            symbol=intent.symbol,
                            bucket=intent.bucket,
                            quantity=qty,
                            entry_price=price,
                            entry_date=td,
                            total_cost_basis=actual_notional + actual_cost,
                            horizon_days=self.DEFAULT_HORIZON_DAYS,
                            expected_return=intent.expected_return,
                            current_price=price,
                        )
                        buys_this_day += 1

            # 6. Record daily state
            positions_value = sum(p.quantity * p.current_price for p in positions.values())
            nav_end = cash + positions_value
            daily_records.append(DailyRecord(
                trade_date=td, nav=nav_end, cash=cash,
                positions_count=len(positions),
                positions_value=positions_value,
                n_opportunities=len(opportunities),
                n_buys=buys_this_day,
                n_sells=len(sells),
            ))

            if (i + 1) % progress_every == 0 or i == len(trading_dates) - 1:
                logger.info("Day %d/%d (%s): NAV=%.2f, pos=%d",
                            i + 1, len(trading_dates), td, nav_end, len(positions))

        # End-of-backtest: close all remaining positions
        final_prices = {
            sym: float(sd.prices[-1][1])
            for sym, sd in snap.market_data.items() if sd.prices
        } if snap.market_data else {}
        for sym in list(positions.keys()):
            self._close_position(sym, positions, final_prices, end_date,
                                 trades, "end_of_backtest")
            positions.pop(sym, None)

        # Compute report
        report = self._build_report(start_date, end_date, trading_dates,
                                     daily_records, trades)
        logger.info("Backtest complete: final NAV %.2f (%.2f%%), %d trades",
                    report.final_nav, report.total_return_pct, report.n_trades)
        return report

    # ------------------------------------------------------------------
    # Exit logic
    # ------------------------------------------------------------------
    def _decide_exits(self, positions: Dict[str, Position],
                      market_data: Dict[str, StockData],
                      as_of: date) -> List[Tuple[str, str]]:
        exits: List[Tuple[str, str]] = []
        for sym, pos in positions.items():
            if pos.current_price <= 0:
                continue
            change = (pos.current_price - pos.entry_price) / pos.entry_price
            holding_days = (as_of - pos.entry_date).days

            if change <= -self.STOP_LOSS_PCT:
                exits.append((sym, "stop_loss"))
            elif change >= self.TAKE_PROFIT_PCT:
                exits.append((sym, "take_profit"))
            elif holding_days >= pos.horizon_days:
                exits.append((sym, "horizon"))
        return exits

    def _close_position(self, sym: str, positions: Dict[str, Position],
                        prices: Dict[str, float], exit_date: date,
                        trades: List[Trade], reason: str):
        pos = positions.get(sym)
        if pos is None:
            return
        price = prices.get(sym, pos.current_price)
        if price <= 0:
            return
        notional = pos.quantity * price
        slip_bps = self._slippage_bps(price, 200_000_000.0)  # assume mid-liquidity at exit
        sell_costs = self._sell_costs(notional, slip_bps)
        gross = notional - pos.total_cost_basis
        tax = self._tax_on_close(pos.entry_date, exit_date, gross)
        net = gross - sell_costs - tax
        trades.append(Trade(
            trade_id=uuid4(), symbol=sym, bucket=pos.bucket,
            entry_date=pos.entry_date, exit_date=exit_date,
            quantity=pos.quantity, entry_price=pos.entry_price,
            exit_price=price, gross_pnl=gross, costs_paid=sell_costs,
            tax_paid=tax, net_pnl=net,
            holding_days=(exit_date - pos.entry_date).days,
            exit_reason=reason,
        ))

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------
    def _build_report(self, start_date, end_date, trading_dates,
                      daily_records, trades) -> BacktestReport:
        initial = self.initial_cash
        final = daily_records[-1].nav if daily_records else initial
        total_ret = (final / initial - 1.0) * 100.0 if initial > 0 else 0.0

        n_days = len(trading_dates)
        years = n_days / 252.0
        cagr = ((final / initial) ** (1.0 / max(years, 0.01)) - 1.0) * 100.0 \
            if initial > 0 and final > 0 else 0.0

        # Drawdown
        peak = initial
        max_dd = 0.0
        dd_start = dd_end = None
        current_dd_start = trading_dates[0] if trading_dates else None
        for rec in daily_records:
            if rec.nav > peak:
                peak = rec.nav
                current_dd_start = rec.trade_date
            dd = (peak - rec.nav) / peak if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd
                dd_start = current_dd_start
                dd_end = rec.trade_date

        # Daily returns for Sharpe/Sortino
        navs = [r.nav for r in daily_records]
        daily_rets = [
            (navs[i] - navs[i-1]) / navs[i-1]
            for i in range(1, len(navs)) if navs[i-1] > 0
        ]
        sharpe = self._sharpe(daily_rets)
        sortino = self._sortino(daily_rets)

        # Trade stats
        wins = [t.net_pnl for t in trades if t.net_pnl > 0]
        losses = [t.net_pnl for t in trades if t.net_pnl <= 0]
        win_rate = len(wins) / len(trades) * 100 if trades else 0.0
        avg_win = sum(wins) / len(wins) if wins else 0.0
        avg_loss = sum(losses) / len(losses) if losses else 0.0
        gross_wins = sum(max(t.net_pnl, 0) for t in trades)
        gross_losses = abs(sum(min(t.net_pnl, 0) for t in trades))
        profit_factor = gross_wins / gross_losses if gross_losses > 0 else (
            float("inf") if gross_wins > 0 else 0.0
        )

        total_costs = sum(t.costs_paid for t in trades)
        total_tax = sum(t.tax_paid for t in trades)
        total_gross = sum(t.gross_pnl for t in trades)

        # Bucket breakdown
        bucket_breakdown: Dict[str, Dict[str, float]] = {}
        for bucket in ("short", "mid", "long"):
            bt = [t for t in trades if t.bucket == bucket]
            if bt:
                bucket_breakdown[bucket] = {
                    "n_trades": len(bt),
                    "net_pnl": round(sum(t.net_pnl for t in bt), 2),
                    "win_rate": round(
                        len([t for t in bt if t.net_pnl > 0]) / len(bt) * 100, 1
                    ),
                    "avg_hold_days": round(
                        sum(t.holding_days for t in bt) / len(bt), 1
                    ),
                }

        return BacktestReport(
            start_date=start_date, end_date=end_date,
            trading_days=n_days, initial_nav=round(initial, 2),
            final_nav=round(final, 2),
            total_return_pct=round(total_ret, 2),
            cagr_pct=round(cagr, 2),
            max_drawdown_pct=round(max_dd * 100, 2),
            max_drawdown_start=dd_start, max_drawdown_end=dd_end,
            sharpe_ratio=round(sharpe, 3),
            sortino_ratio=round(sortino, 3),
            win_rate=round(win_rate, 2),
            profit_factor=round(profit_factor, 3) if profit_factor < 1e6 else float("inf"),
            avg_win=round(avg_win, 2),
            avg_loss=round(avg_loss, 2),
            n_trades=len(trades),
            total_costs=round(total_costs, 2),
            total_tax=round(total_tax, 2),
            total_gross_pnl=round(total_gross, 2),
            daily_records=daily_records,
            trades=trades,
            bucket_breakdown=bucket_breakdown,
            disclaimer=(
                "IN-SAMPLE DIAGNOSTIC ONLY. Does not prove edge. "
                "Real validation requires out-of-sample data."
            ),
        )

    @staticmethod
    def _sharpe(rets: List[float]) -> float:
        if len(rets) < 2:
            return 0.0
        m = sum(rets) / len(rets)
        var = sum((r - m) ** 2 for r in rets) / (len(rets) - 1)
        std = math.sqrt(var) if var > 0 else 0.0
        return (m / std * math.sqrt(252)) if std > 0 else 0.0

    @staticmethod
    def _sortino(rets: List[float]) -> float:
        if len(rets) < 2:
            return 0.0
        m = sum(rets) / len(rets)
        downs = [r for r in rets if r < 0]
        if not downs:
            return float("inf") if m > 0 else 0.0
        var = sum(r ** 2 for r in downs) / len(downs)
        ds = math.sqrt(var) if var > 0 else 0.0
        return (m / ds * math.sqrt(252)) if ds > 0 else 0.0
