"""Realistic backtest runner for the aggressive multi-horizon system.

Simulates daily trading with carry-forward positions, real Indian market
costs, slippage modeling, and TAX-AWARE HOLD PERIODS.

TAX-AWARE HOLDS:
- Positions approaching the 365-day LTCG boundary get extended holds
  when profitable, converting STCG (15%) into LTCG (10% over exemption).
- Hard stop-loss always overrides tax extension.
- Long bucket default horizon is increased to reduce churn.

HONEST SCOPE:
This is an IN-SAMPLE diagnostic tool. It does NOT prove edge.
Real validation requires out-of-sample testing.
"""

from datetime import date, datetime
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
from uuid import UUID, uuid4
import math
import logging

from quant_next.intelligence.real_data_adapter import RealDataAdapter
from quant_next.intelligence.opportunity_hunter import OpportunityHunter, StockData
from quant_next.intelligence.capital_buckets import CapitalBucketAllocator
from quant_next.intelligence.news_engine import NewsEngine
from quant_next.accounting.tax_calculator import (
    STCG_RATE_NEW, LTCG_RATE_NEW, LTCG_THRESHOLD_NEW,
    stcg_rate_for, ltcg_rate_for,
)
from quant_next.accounting.tax_lots import is_long_term_holding, days_until_ltcg

logger = logging.getLogger(__name__)

# ----------------------------------------------------------------------
# Indian market cost model (approximate retail discount-broker structure)
# ----------------------------------------------------------------------
STT_RATE = 0.001                  # 0.1%
STAMP_DUTY_RATE = 0.00015         # 0.015% buy side
EXCHANGE_CHARGE_RATE = 0.0000325  # 0.00325%
BROKERAGE_RATE = 0.0002           # 0.02%
GST_RATE = 0.18                   # 18% on brokerage + exchange
SEBI_CHARGE_RATE = 0.000001       # SEBI turnover fee

# Compatibility constants: current post-23-Jul-2024 schedule. The dated
# helper functions below are authoritative for actual sale-date calculation.
STCG_RATE = float(STCG_RATE_NEW)
LTCG_RATE = float(LTCG_RATE_NEW)
# Annual aggregate s.112A threshold; this legacy per-trade runner does not
# allocate it per disposal. It intentionally does NOT divide it across trades.
LTCG_EXEMPTION = float(LTCG_THRESHOLD_NEW)


def _clamp(x: float, lo: float, hi: float) -> float:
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
    exit_reason: str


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
    total_cost_basis: float
    horizon_days: int
    expected_return: float
    current_price: float = 0.0


class BacktestRunner:
    """Run realistic backtest with position carry-forward and full cost model."""

    STOP_LOSS_PCT = 0.08
    TAKE_PROFIT_PCT = 0.15
    THESIS_DECAY_THRESHOLD = 0.40

    LTCG_BOUNDARY_DAYS = 365
    LTCG_EXTENSION_WINDOW = 30

    DEFAULT_HORIZON_SHORT = 10
    DEFAULT_HORIZON_MID = 20
    DEFAULT_HORIZON_LONG = 90

    def __init__(
        self,
        adapter: RealDataAdapter,
        initial_cash: float = 1_000_000.0,
        use_llm_for_news: bool = False,
        regime: str = "neutral",
    ):
        self.adapter = adapter
        self.initial_cash = float(initial_cash)
        self.use_llm = use_llm_for_news
        self.default_regime = regime

        self.hunter = OpportunityHunter()
        self.allocator = CapitalBucketAllocator()
        self.news = NewsEngine()

        if use_llm_for_news:
            try:
                from quant_next.intelligence.llm_ensemble import LLMEnsemble
                self.news.set_scorer(LLMEnsemble().score)
                logger.info("LLM ensemble scorer attached to backtest NewsEngine")
            except Exception as e:
                logger.warning("LLM unavailable, using lexicon: %s", e)

    # ------------------------------------------------------------------
    # Horizon helpers
    # ------------------------------------------------------------------
    def _horizon_for_bucket(self, bucket: str) -> int:
        if bucket == "short":
            return self.DEFAULT_HORIZON_SHORT
        if bucket == "long":
            return self.DEFAULT_HORIZON_LONG
        return self.DEFAULT_HORIZON_MID

    # ------------------------------------------------------------------
    # Cost / slippage model
    # ------------------------------------------------------------------
    def _slippage_bps(self, price: float, turnover: float) -> float:
        """Slippage in basis points. Scales inversely with liquidity."""
        if turnover <= 0:
            return 100.0
        if price <= 50:
            return 50.0
        if turnover < 50_000_000:
            return 30.0
        if turnover < 500_000_000:
            return 20.0
        return 15.0

    def _buy_costs(self, notional: float, slippage_bps: float) -> Tuple[float, float]:
        """Return (total_costs_paid, gross_multiplier)."""
        slip = notional * slippage_bps / 10_000.0
        stt = notional * STT_RATE
        stamp = notional * STAMP_DUTY_RATE
        exchange = notional * EXCHANGE_CHARGE_RATE
        brokerage = notional * BROKERAGE_RATE
        gst = (brokerage + exchange) * GST_RATE
        sebi = notional * SEBI_CHARGE_RATE

        total = slip + stt + stamp + exchange + brokerage + gst + sebi
        multiplier = (notional + total) / notional if notional > 0 else 1.0
        return total, multiplier

    def _sell_costs(self, notional: float, slippage_bps: float) -> float:
        slip = notional * slippage_bps / 10_000.0
        stt = notional * STT_RATE
        exchange = notional * EXCHANGE_CHARGE_RATE
        brokerage = notional * BROKERAGE_RATE
        gst = (brokerage + exchange) * GST_RATE
        sebi = notional * SEBI_CHARGE_RATE
        return slip + stt + exchange + brokerage + gst + sebi

    def _tax_on_close(self, entry_date: date, exit_date: date, gross_gain: float) -> float:
        """Compute capital gains tax on a closed position."""
        if gross_gain <= 0:
            return 0.0

        # Use the central calendar-month/+2-day classification and transfer-date
        # rates. This legacy diagnostic has no FY-wide loss/set-off ledger, so it
        # deliberately does not prorate the annual s.112A exemption per trade.
        # It therefore applies tax conservatively to each positive LTCG disposal.
        if is_long_term_holding(entry_date, exit_date):
            return gross_gain * float(ltcg_rate_for(exit_date))
        return gross_gain * float(stcg_rate_for(exit_date))

    # ------------------------------------------------------------------
    # Exit logic
    # ------------------------------------------------------------------
    def _decide_exits(
        self,
        positions: Dict[str, Position],
        market_data: Dict[str, StockData],
        as_of: date,
    ) -> List[Tuple[str, str]]:
        exits: List[Tuple[str, str]] = []

        for sym, pos in positions.items():
            if pos.current_price <= 0:
                continue

            change = (pos.current_price - pos.entry_price) / pos.entry_price
            holding_days = (as_of - pos.entry_date).days
            days_to_ltcg = days_until_ltcg(pos.entry_date, as_of)

            # Hard stop always fires, even during tax extension window.
            if change <= -self.STOP_LOSS_PCT:
                exits.append((sym, "stop_loss"))
                continue

            # Tax-aware hold:
            # If profitable and close to 365-day LTCG boundary, hold through it.
            if change > 0 and 0 < days_to_ltcg <= self.LTCG_EXTENSION_WINDOW:
                continue

            if change >= self.TAKE_PROFIT_PCT:
                exits.append((sym, "take_profit"))
            elif holding_days >= pos.horizon_days:
                exits.append((sym, "horizon"))

        return exits

    def _close_position(
        self,
        sym: str,
        positions: Dict[str, Position],
        prices: Dict[str, float],
        exit_date: date,
        reason: str,
        turnover: float = 0.0,
    ) -> Optional[Trade]:
        pos = positions.get(sym)
        if pos is None:
            return None

        price = prices.get(sym, pos.current_price)
        if price <= 0:
            return None

        notional = pos.quantity * price
        slip_bps = self._slippage_bps(price, turnover)
        sell_costs = self._sell_costs(notional, slip_bps)

        gross = notional - pos.total_cost_basis
        tax = self._tax_on_close(pos.entry_date, exit_date, gross)
        net = gross - sell_costs - tax

        return Trade(
            trade_id=uuid4(),
            symbol=sym,
            bucket=pos.bucket,
            entry_date=pos.entry_date,
            exit_date=exit_date,
            quantity=pos.quantity,
            entry_price=pos.entry_price,
            exit_price=price,
            gross_pnl=gross,
            costs_paid=sell_costs,
            tax_paid=tax,
            net_pnl=net,
            holding_days=(exit_date - pos.entry_date).days,
            exit_reason=reason,
        )

    # ------------------------------------------------------------------
    # Main backtest loop
    # ------------------------------------------------------------------
    def run(
        self,
        start_date: date,
        end_date: date,
        progress_every: int = 20,
        ingest_start: Optional[date] = None,
    ) -> BacktestReport:
        """Run backtest.

        Args:
            start_date: First trading day to simulate.
            end_date: Last trading day to simulate.
            progress_every: Log progress every N days.
            ingest_start: If provided, ingest archives from this earlier date
                for seasoning/history, but only trade from start_date onward.
                Use this for out-of-sample tests that need prior history.
        """
        actual_ingest_start = ingest_start or start_date
        logger.info(
            "Backtest: trade %s to %s (ingest from %s), cash=%.2f",
            start_date, end_date, actual_ingest_start, self.initial_cash,
        )

        stats = self.adapter.ingest_archives(actual_ingest_start, end_date)
        logger.info("Archives ingested: %s", stats)

        all_dates = set()
        for sym, date_map in self.adapter._pipeline._obs_by_symbol.items():
            for d in date_map.keys():
                if start_date <= d <= end_date:
                    all_dates.add(d)

        trading_dates = sorted(all_dates)
        if not trading_dates:
            raise ValueError(f"No trading dates found in [{start_date}, {end_date}]")

        logger.info("Trading days: %d", len(trading_dates))

        cash = self.initial_cash
        positions: Dict[str, Position] = {}
        trades: List[Trade] = []
        daily_records: List[DailyRecord] = []
        last_snap = None

        for i, td in enumerate(trading_dates):
            try:
                snap = self.adapter.build_snapshot(td, fetch_news=False)
            except Exception as e:
                logger.warning("build_snapshot failed on %s: %s", td, e)
                continue

            last_snap = snap

            if snap.universe_size == 0:
                continue

            as_of_dt = datetime.combine(td, datetime.max.time())

            for sym, sd in snap.market_data.items():
                sd.news_impact = self.news.aggregate_sentiment(sym, as_of_dt)

            prices = {
                sym: float(sd.prices[-1][1])
                for sym, sd in snap.market_data.items()
                if sd.prices
            }

            # 1. Mark-to-market existing positions.
            for sym, pos in positions.items():
                pos.current_price = prices.get(sym, pos.current_price)

            # 2. Decide exits.
            sells = self._decide_exits(positions, snap.market_data, td)
            sells_today = 0

            for sym, reason in sells:
                sd = snap.market_data.get(sym)
                turnover = float(sd.turnover) if sd is not None else 0.0

                trade = self._close_position(
                    sym=sym,
                    positions=positions,
                    prices=prices,
                    exit_date=td,
                    reason=reason,
                    turnover=turnover,
                )

                if trade is None:
                    continue

                trades.append(trade)
                cash += trade.quantity * trade.exit_price - trade.costs_paid - trade.tax_paid
                positions.pop(sym, None)
                sells_today += 1

            # 3. Hunt opportunities.
            opportunities = self.hunter.scan(snap.market_data, td, self.default_regime)

            # 4. Allocate across buckets.
            nav = cash + sum(p.quantity * p.current_price for p in positions.values())
            allocation = self.allocator.allocate(opportunities, nav, td, self.default_regime)

            # 5. Execute buys.
            buys_today = 0

            for intent in allocation.intents:
                if intent.symbol in positions:
                    continue

                price = prices.get(intent.symbol)
                if price is None or price <= 0:
                    continue

                sd = snap.market_data.get(intent.symbol)
                turnover = float(sd.turnover) if sd is not None else 0.0
                slip_bps = self._slippage_bps(price, turnover)

                target_notional = nav * intent.weight
                if target_notional <= 0:
                    continue

                if target_notional > cash * 0.95:
                    continue

                cost, _ = self._buy_costs(target_notional, slip_bps)
                total_outlay = target_notional + cost

                if total_outlay > cash:
                    continue

                qty = int(target_notional / price)
                if qty <= 0:
                    continue

                actual_notional = qty * price
                actual_cost, _ = self._buy_costs(actual_notional, slip_bps)
                actual_outlay = actual_notional + actual_cost

                if actual_outlay > cash:
                    continue

                cash -= actual_outlay

                horizon = self._horizon_for_bucket(intent.bucket)

                positions[intent.symbol] = Position(
                    symbol=intent.symbol,
                    bucket=intent.bucket,
                    quantity=qty,
                    entry_price=price,
                    entry_date=td,
                    total_cost_basis=actual_outlay,
                    horizon_days=horizon,
                    expected_return=intent.expected_return,
                    current_price=price,
                )

                buys_today += 1

            # 6. Record daily state.
            positions_value = sum(p.quantity * p.current_price for p in positions.values())
            nav_end = cash + positions_value

            daily_records.append(
                DailyRecord(
                    trade_date=td,
                    nav=nav_end,
                    cash=cash,
                    positions_count=len(positions),
                    positions_value=positions_value,
                    n_opportunities=len(opportunities),
                    n_buys=buys_today,
                    n_sells=sells_today,
                )
            )

            if (i + 1) % progress_every == 0 or i == len(trading_dates) - 1:
                logger.info(
                    "Day %d/%d (%s): NAV=%.2f, pos=%d, buys=%d, sells=%d",
                    i + 1,
                    len(trading_dates),
                    td,
                    nav_end,
                    len(positions),
                    buys_today,
                    sells_today,
                )

        # ------------------------------------------------------------------
        # End-of-backtest: liquidate remaining positions
        # ------------------------------------------------------------------
        final_prices: Dict[str, float] = {}
        final_turnovers: Dict[str, float] = {}

        if last_snap is not None:
            final_prices = {
                sym: float(sd.prices[-1][1])
                for sym, sd in last_snap.market_data.items()
                if sd.prices
            }
            final_turnovers = {
                sym: float(sd.turnover)
                for sym, sd in last_snap.market_data.items()
            }

        final_sells = 0

        for sym in list(positions.keys()):
            pos = positions.get(sym)
            if pos is None:
                continue

            price = final_prices.get(sym, pos.current_price)
            turnover = final_turnovers.get(sym, 0.0)

            trade = self._close_position(
                sym=sym,
                positions=positions,
                prices={sym: price},
                exit_date=end_date,
                reason="end_of_backtest",
                turnover=turnover,
            )

            if trade is None:
                continue

            trades.append(trade)
            cash += trade.quantity * trade.exit_price - trade.costs_paid - trade.tax_paid
            positions.pop(sym, None)
            final_sells += 1

        if daily_records and daily_records[-1].trade_date == end_date:
            last = daily_records.pop()
            daily_records.append(
                DailyRecord(
                    trade_date=last.trade_date,
                    nav=cash,
                    cash=cash,
                    positions_count=0,
                    positions_value=0.0,
                    n_opportunities=last.n_opportunities,
                    n_buys=last.n_buys,
                    n_sells=last.n_sells + final_sells,
                )
            )
        else:
            daily_records.append(
                DailyRecord(
                    trade_date=end_date,
                    nav=cash,
                    cash=cash,
                    positions_count=0,
                    positions_value=0.0,
                    n_opportunities=0,
                    n_buys=0,
                    n_sells=final_sells,
                )
            )

        report = self._build_report(
            start_date=start_date,
            end_date=end_date,
            trading_dates=trading_dates,
            daily_records=daily_records,
            trades=trades,
        )

        logger.info(
            "Backtest complete: final NAV %.2f (%.2f%%), %d trades",
            report.final_nav,
            report.total_return_pct,
            report.n_trades,
        )

        return report

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------
    def _build_report(
        self,
        start_date: date,
        end_date: date,
        trading_dates: List[date],
        daily_records: List[DailyRecord],
        trades: List[Trade],
    ) -> BacktestReport:
        initial = self.initial_cash
        final = daily_records[-1].nav if daily_records else initial

        total_ret = (final / initial - 1.0) * 100.0 if initial > 0 else 0.0

        n_days = len(trading_dates)
        years = n_days / 252.0

        if initial > 0 and final > 0 and years > 0:
            cagr = ((final / initial) ** (1.0 / max(years, 0.01)) - 1.0) * 100.0
        else:
            cagr = 0.0

        peak = initial
        max_dd = 0.0
        dd_start: Optional[date] = None
        dd_end: Optional[date] = None
        current_dd_start: Optional[date] = trading_dates[0] if trading_dates else None

        for rec in daily_records:
            if rec.nav > peak:
                peak = rec.nav
                current_dd_start = rec.trade_date

            dd = (peak - rec.nav) / peak if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd
                dd_start = current_dd_start
                dd_end = rec.trade_date

        navs = [r.nav for r in daily_records]
        daily_rets: List[float] = []

        for i in range(1, len(navs)):
            if navs[i - 1] > 0:
                daily_rets.append((navs[i] - navs[i - 1]) / navs[i - 1])

        sharpe = self._sharpe(daily_rets)
        sortino = self._sortino(daily_rets)

        wins = [t.net_pnl for t in trades if t.net_pnl > 0]
        losses = [t.net_pnl for t in trades if t.net_pnl <= 0]

        win_rate = (len(wins) / len(trades) * 100.0) if trades else 0.0
        avg_win = (sum(wins) / len(wins)) if wins else 0.0
        avg_loss = (sum(losses) / len(losses)) if losses else 0.0

        gross_wins = sum(max(t.net_pnl, 0.0) for t in trades)
        gross_losses = abs(sum(min(t.net_pnl, 0.0) for t in trades))

        if gross_losses > 0:
            profit_factor = gross_wins / gross_losses
        elif gross_wins > 0:
            profit_factor = float("inf")
        else:
            profit_factor = 0.0

        total_costs = sum(t.costs_paid for t in trades)
        total_tax = sum(t.tax_paid for t in trades)
        total_gross = sum(t.gross_pnl for t in trades)

        bucket_breakdown: Dict[str, Dict[str, float]] = {}

        for bucket in ("short", "mid", "long"):
            bt = [t for t in trades if t.bucket == bucket]
            if bt:
                bucket_breakdown[bucket] = {
                    "n_trades": float(len(bt)),
                    "net_pnl": round(sum(t.net_pnl for t in bt), 2),
                    "win_rate": round(
                        len([t for t in bt if t.net_pnl > 0]) / len(bt) * 100.0,
                        1,
                    ),
                    "avg_hold_days": round(
                        sum(t.holding_days for t in bt) / len(bt),
                        1,
                    ),
                }

        return BacktestReport(
            start_date=start_date,
            end_date=end_date,
            trading_days=n_days,
            initial_nav=round(initial, 2),
            final_nav=round(final, 2),
            total_return_pct=round(total_ret, 2),
            cagr_pct=round(cagr, 2),
            max_drawdown_pct=round(max_dd * 100.0, 2),
            max_drawdown_start=dd_start,
            max_drawdown_end=dd_end,
            sharpe_ratio=round(sharpe, 3),
            sortino_ratio=round(sortino, 3),
            win_rate=round(win_rate, 2),
            profit_factor=(
                round(profit_factor, 3)
                if profit_factor != float("inf")
                else float("inf")
            ),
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
                "LEGACY IN-SAMPLE DIAGNOSTIC ONLY. Simplified tax path; "
                "does not allocate the annual s.112A exemption or perform "
                "complete loss set-off. Not canonical tax/backtest evidence."
            ),
        )

    @staticmethod
    def _sharpe(rets: List[float]) -> float:
        if len(rets) < 2:
            return 0.0

        m = sum(rets) / len(rets)
        var = sum((r - m) ** 2 for r in rets) / (len(rets) - 1)
        std = math.sqrt(var) if var > 0 else 0.0

        if std <= 0:
            return 0.0

        return m / std * math.sqrt(252.0)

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

        if ds <= 0:
            return 0.0

        return m / ds * math.sqrt(252.0)
