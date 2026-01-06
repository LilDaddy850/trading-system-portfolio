#!/usr/bin/env python3
"""
Walk-Forward Validation Framework

Proper strategy validation using:
1. In-sample optimization (find best params)
2. Out-of-sample testing (unseen data)
3. Monte Carlo permutation (is it luck or skill?)

This catches overfitting that simple backtests miss.
"""
import numpy as np
import pandas as pd
import logging
import os
from typing import Dict, Any, Callable, Optional, List
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("walk_forward")


@dataclass
class ValidationResult:
    """Results from a validation run"""
    strategy_name: str
    is_pnl: float  # in-sample P&L
    wf_pnl: float  # walk-forward (out-of-sample) P&L
    degradation: float  # how much worse is WF vs IS
    p_value: float  # probability result is luck
    is_valid: bool  # passed all checks
    reason: str  # why it passed/failed


class StrategySimulator:
    """
    Runs a strategy on historical bars.

    Simulates realistic execution with:
    - Commission costs
    - Slippage
    - Fill delays (optional)
    """

    def __init__(
        self,
        commission_ticks: float = 0.4,
        slippage_ticks: float = 0.25,
    ):
        self.comm = commission_ticks
        self.slip = slippage_ticks

    def run(
        self,
        strategy_fn: Callable,
        bars: pd.DataFrame,
        tick_size: float = 0.25,
    ) -> Dict[str, Any]:
        """
        Run strategy on bars, return performance metrics.

        Args:
            strategy_fn: function(price, tick_size, current_pos) -> signal
            bars: DataFrame with columns [open, high, low, close, volume]
            tick_size: minimum price increment

        Returns:
            Dict with trades, pnl, metrics
        """
        trades = []
        pos = 0
        entry_px = 0.0

        for i, row in bars.iterrows():
            px = row["close"]

            # get signal
            try:
                sig = strategy_fn(px, tick_size, pos)
            except Exception:
                sig = 0

            # position change?
            if sig != pos:
                # close existing
                if pos != 0:
                    # slippage against us
                    exit_px = px - (self.slip * tick_size) if pos > 0 else px + (self.slip * tick_size)

                    if pos > 0:
                        ticks = (exit_px - entry_px) / tick_size
                    else:
                        ticks = (entry_px - exit_px) / tick_size

                    # subtract costs
                    ticks -= self.comm

                    trades.append({
                        "entry_px": entry_px,
                        "exit_px": exit_px,
                        "ticks": ticks,
                        "side": "LONG" if pos > 0 else "SHORT",
                    })

                # open new
                if sig != 0:
                    entry_px = px + (self.slip * tick_size) if sig > 0 else px - (self.slip * tick_size)
                    pos = sig

        # calc summary stats
        if trades:
            pnls = [t["ticks"] for t in trades]
            wins = [p for p in pnls if p > 0]
            losses = [p for p in pnls if p <= 0]

            return {
                "trades": trades,
                "total_pnl": sum(pnls),
                "num_trades": len(trades),
                "win_rate": len(wins) / len(trades) if trades else 0,
                "avg_win": np.mean(wins) if wins else 0,
                "avg_loss": np.mean(losses) if losses else 0,
                "profit_factor": abs(sum(wins) / sum(losses)) if losses and sum(losses) != 0 else 0,
                "max_drawdown": self._calc_max_dd(pnls),
            }

        return {
            "trades": [],
            "total_pnl": 0,
            "num_trades": 0,
            "win_rate": 0,
            "profit_factor": 0,
            "max_drawdown": 0,
        }

    def _calc_max_dd(self, pnls: List[float]) -> float:
        """Calculate max drawdown from P&L list"""
        if not pnls:
            return 0.0

        cumsum = np.cumsum(pnls)
        peak = np.maximum.accumulate(cumsum)
        dd = peak - cumsum
        return float(np.max(dd)) if len(dd) > 0 else 0.0


def permute_bars(bars: pd.DataFrame, seed: int = None) -> pd.DataFrame:
    """
    Create permuted version of bars for Monte Carlo testing.

    Preserves: overall distribution of returns
    Destroys: temporal patterns (trends, mean reversion)

    If strategy still works on permuted data, it's probably luck.
    """
    if seed is not None:
        np.random.seed(seed)

    # calc returns
    returns = bars["close"].pct_change().dropna().values

    # shuffle returns
    np.random.shuffle(returns)

    # reconstruct prices
    start_price = bars["close"].iloc[0]
    new_closes = [start_price]
    for r in returns:
        new_closes.append(new_closes[-1] * (1 + r))

    # rebuild bars
    perm = bars.copy()
    perm["close"] = new_closes[:len(bars)]

    # adjust OHLC to be consistent
    for i in range(1, len(perm)):
        prev_close = perm.iloc[i - 1]["close"]
        curr_close = perm.iloc[i]["close"]

        # scale OHLV proportionally
        orig_range = bars.iloc[i]["high"] - bars.iloc[i]["low"]
        if bars.iloc[i]["close"] != 0:
            scale = curr_close / bars.iloc[i]["close"]
        else:
            scale = 1.0

        perm.iloc[i, perm.columns.get_loc("open")] = prev_close
        perm.iloc[i, perm.columns.get_loc("high")] = curr_close + abs(orig_range * scale * 0.5)
        perm.iloc[i, perm.columns.get_loc("low")] = curr_close - abs(orig_range * scale * 0.5)

    return perm


def run_walk_forward_test(
    strategy_name: str,
    strategy_fn: Callable,
    bars_is: pd.DataFrame,
    bars_wf: pd.DataFrame,
    num_permutations: int = 200,
    seed: int = 42,
) -> ValidationResult:
    """
    Full walk-forward validation with permutation test.

    Steps:
    1. Run strategy on in-sample data
    2. Run strategy on walk-forward (out-of-sample) data
    3. Check degradation (WF should be close to IS)
    4. Run permutation test (check if results are luck)

    Args:
        strategy_name: name for logging
        strategy_fn: the strategy function
        bars_is: in-sample bars
        bars_wf: out-of-sample bars
        num_permutations: number of Monte Carlo runs
        seed: random seed for reproducibility

    Returns:
        ValidationResult with pass/fail and metrics
    """
    log.info(f"Walk-forward test: {strategy_name}")
    log.info(f"  IS bars: {len(bars_is)}, WF bars: {len(bars_wf)}")

    sim = StrategySimulator()

    # in-sample run
    is_result = sim.run(strategy_fn, bars_is)
    is_pnl = is_result["total_pnl"]
    log.info(f"  IS P&L: {is_pnl:.1f} ticks ({is_result['num_trades']} trades)")

    # walk-forward (out-of-sample) run
    wf_result = sim.run(strategy_fn, bars_wf)
    wf_pnl = wf_result["total_pnl"]
    log.info(f"  WF P&L: {wf_pnl:.1f} ticks ({wf_result['num_trades']} trades)")

    # check how much worse WF is vs IS
    if is_pnl > 0:
        degradation = 1 - (wf_pnl / is_pnl)
    else:
        degradation = 1.0 if wf_pnl <= is_pnl else 0.0
    log.info(f"  Degradation: {degradation:.1%}")

    # permutation test - shuffle returns to destroy any real patterns
    log.info(f"  Running {num_permutations} permutations...")

    perm_pnls = []
    for i in range(num_permutations):
        perm_bars = permute_bars(bars_wf, seed=seed + i)
        perm_result = sim.run(strategy_fn, perm_bars)
        perm_pnls.append(perm_result["total_pnl"])

    # p-value: how often did random data beat real result?
    better_count = sum(1 for p in perm_pnls if p >= wf_pnl)
    p_value = better_count / num_permutations
    log.info(f"  p-value: {p_value:.3f}")

    # Validation decision
    # Fail if: degradation > 50%, or p-value > 0.05 (luck), or negative WF
    if wf_pnl <= 0:
        is_valid = False
        reason = "Negative WF P&L"
    elif degradation > 0.5:
        is_valid = False
        reason = f"Too much degradation ({degradation:.0%})"
    elif p_value > 0.05:
        is_valid = False
        reason = f"Not statistically significant (p={p_value:.3f})"
    else:
        is_valid = True
        reason = "Passed all checks"

    log.info(f"  Result: {'PASS' if is_valid else 'FAIL'} - {reason}")

    return ValidationResult(
        strategy_name=strategy_name,
        is_pnl=is_pnl,
        wf_pnl=wf_pnl,
        degradation=degradation,
        p_value=p_value,
        is_valid=is_valid,
        reason=reason,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    # demo with fake data and simple strategy
    np.random.seed(42)

    # generate fake bars
    n_bars = 1000
    prices = 21500 + np.cumsum(np.random.randn(n_bars) * 2)

    bars = pd.DataFrame({
        "open": prices,
        "high": prices + np.random.rand(n_bars) * 5,
        "low": prices - np.random.rand(n_bars) * 5,
        "close": prices,
        "volume": np.random.randint(100, 1000, n_bars),
    })

    # split 70/30
    split = int(len(bars) * 0.7)
    bars_is = bars.iloc[:split].reset_index(drop=True)
    bars_wf = bars.iloc[split:].reset_index(drop=True)

    # simple mean reversion strategy
    class MeanRevert:
        def __init__(self):
            self.prices = []

        def signal(self, px, tick, pos):
            self.prices.append(px)
            if len(self.prices) < 20:
                return 0

            ma = np.mean(self.prices[-20:])
            std = np.std(self.prices[-20:])

            if std == 0:
                return 0

            zscore = (px - ma) / std

            if zscore < -2:
                return 1  # buy
            elif zscore > 2:
                return -1  # sell
            elif abs(zscore) < 0.5:
                return 0  # exit
            else:
                return pos  # hold

    strat = MeanRevert()
    result = run_walk_forward_test(
        "mean_revert_demo",
        strat.signal,
        bars_is,
        bars_wf,
        num_permutations=100,
    )

    print(f"\nFinal: {result}")
