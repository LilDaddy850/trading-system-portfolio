#!/usr/bin/env python3
"""
Shadow Testing Engine - runs all strategies in parallel on live data.

This is the core of the strategy selection system. Instead of picking
one strategy and hoping it works, we run 80+ strategies simultaneously
on live market data (paper trading) and track their performance.

The best performer gets promoted to "champion" and handles real trades.
"""
import os
import csv
import time
import logging
from typing import List, Dict, Callable, Optional
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("shadow_engine")

# CME uses Central Time
_CT = ZoneInfo("America/Chicago")


def is_market_open(now: datetime = None) -> bool:
    """
    Check if CME Globex is open.

    Hours (Central Time):
    - Sunday 5pm to Friday 4pm (continuous)
    - Daily maintenance 4-5pm CT (Mon-Thu)

    We skip shadow trading when closed to avoid polluting
    rankings with fake signals on stale prices.
    """
    if now is None:
        now = datetime.now(timezone.utc)

    ct = now.astimezone(_CT)
    wd = ct.weekday()  # Mon=0, Sun=6
    hr = ct.hour

    if wd == 5:  # Saturday
        return False
    if wd == 6 and hr < 17:  # Sunday before 5pm
        return False
    if wd == 4 and hr >= 16:  # Friday after 4pm
        return False
    if wd in (0, 1, 2, 3) and hr == 16:  # maintenance window
        return False

    return True


class ShadowStrategy:
    """Tracks a single strategy's paper trading performance"""

    def __init__(self, name: str, signal_fn: Callable, slippage: float = 0.0):
        self.name = name
        self.signal_fn = signal_fn
        self.slippage = slippage

        # position state
        self.pos = 0
        self.entry_px = 0.0

        # performance tracking
        self.realized_ticks = 0.0
        self.wins = 0
        self.losses = 0
        self.flips = 0  # position changes
        self.max_dd_ticks = 0.0
        self.peak_equity = 0.0

        # OCO simulation (if enabled)
        self.use_oco = int(os.getenv("SHADOW_OCO_ENABLED", "0"))
        self.stop_ticks = int(os.getenv("STOP_TICKS", "16"))
        self.target_ticks = int(os.getenv("SHADOW_TARGET_TICKS", "32"))
        self.stop_px = 0.0
        self.target_px = 0.0

    def process_tick(self, px: float, tick_size: float = 0.25) -> Optional[Dict]:
        """
        Process a price tick. Returns trade info if position changed.
        """
        # check OCO stops/targets first
        if self.use_oco and self.pos != 0:
            hit = self._check_oco(px, tick_size)
            if hit:
                return hit

        # get strategy signal
        try:
            sig = self.signal_fn(px, tick_size, self.pos)
        except Exception as e:
            log.debug(f"{self.name} signal error: {e}")
            return None

        # no change
        if sig == self.pos:
            return None

        trade_info = None

        # close existing position
        if self.pos != 0:
            trade_info = self._close_position(px, "signal", tick_size)

        # open new position
        if sig != 0:
            self._open_position(sig, px, tick_size)
            self.flips += 1

        return trade_info

    def _open_position(self, side: int, px: float, tick_size: float):
        """Open a new position"""
        # apply slippage against us
        slip = self.slippage * tick_size
        self.entry_px = px + slip if side > 0 else px - slip
        self.pos = side

        # set OCO levels
        if self.use_oco:
            if side > 0:  # long
                self.stop_px = self.entry_px - (self.stop_ticks * tick_size)
                self.target_px = self.entry_px + (self.target_ticks * tick_size)
            else:  # short
                self.stop_px = self.entry_px + (self.stop_ticks * tick_size)
                self.target_px = self.entry_px - (self.target_ticks * tick_size)

    def _close_position(self, px: float, reason: str, tick_size: float) -> Dict:
        """Close position and record trade"""
        # apply slippage
        slip = self.slippage * tick_size
        exit_px = px - slip if self.pos > 0 else px + slip

        # calc P&L in ticks
        if self.pos > 0:
            ticks = (exit_px - self.entry_px) / tick_size
        else:
            ticks = (self.entry_px - exit_px) / tick_size

        self.realized_ticks += ticks

        if ticks > 0:
            self.wins += 1
        else:
            self.losses += 1

        # update drawdown
        if self.realized_ticks > self.peak_equity:
            self.peak_equity = self.realized_ticks
        dd = self.peak_equity - self.realized_ticks
        if dd > self.max_dd_ticks:
            self.max_dd_ticks = dd

        trade = {
            "strategy": self.name,
            "side": "LONG" if self.pos > 0 else "SHORT",
            "entry": self.entry_px,
            "exit": exit_px,
            "ticks": ticks,
            "reason": reason,
        }

        self.pos = 0
        self.entry_px = 0.0
        self.stop_px = 0.0
        self.target_px = 0.0

        return trade

    def _check_oco(self, px: float, tick_size: float) -> Optional[Dict]:
        """Check if stop or target hit"""
        if self.pos > 0:  # long
            if px <= self.stop_px:
                return self._close_position(self.stop_px, "stop", tick_size)
            if px >= self.target_px:
                return self._close_position(self.target_px, "target", tick_size)
        else:  # short
            if px >= self.stop_px:
                return self._close_position(self.stop_px, "stop", tick_size)
            if px <= self.target_px:
                return self._close_position(self.target_px, "target", tick_size)
        return None

    @property
    def win_rate(self) -> float:
        total = self.wins + self.losses
        return self.wins / total if total > 0 else 0.0


class ShadowEngine:
    """
    Runs multiple strategies in parallel, tracks performance, outputs rankings.

    Usage:
        engine = ShadowEngine()
        engine.add_strategy("ema_cross", ema_signal_fn)
        engine.add_strategy("mean_revert", mr_signal_fn)

        # on each tick:
        engine.process_tick(price)

        # get rankings:
        rankings = engine.get_rankings()
    """

    def __init__(self, output_dir: str = "reports"):
        self.strategies: Dict[str, ShadowStrategy] = {}
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.last_write = 0.0
        self.write_interval = float(os.getenv("SHADOW_WRITE_INTERVAL", "2.0"))

        self.session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.tick_count = 0

    def add_strategy(self, name: str, signal_fn: Callable, slippage: float = 0.0):
        """Register a strategy for shadow testing"""
        self.strategies[name] = ShadowStrategy(name, signal_fn, slippage)
        log.info(f"Added shadow strategy: {name}")

    def process_tick(self, px: float, tick_size: float = 0.25):
        """Process tick through all strategies"""
        if not is_market_open():
            return

        self.tick_count += 1

        for strat in self.strategies.values():
            strat.process_tick(px, tick_size)

        # periodic write
        now = time.time()
        if now - self.last_write >= self.write_interval:
            self._write_csv()
            self.last_write = now

    def get_rankings(self) -> List[Dict]:
        """Get strategies ranked by performance"""
        rankings = []

        for name, s in self.strategies.items():
            # simple score: realized - drawdown penalty
            score = s.realized_ticks - (s.max_dd_ticks * 0.5)

            rankings.append({
                "name": name,
                "score": score,
                "realized_ticks": s.realized_ticks,
                "win_rate": s.win_rate,
                "wins": s.wins,
                "losses": s.losses,
                "max_dd": s.max_dd_ticks,
                "flips": s.flips,
                "position": s.pos,
            })

        rankings.sort(key=lambda x: x["score"], reverse=True)
        return rankings

    def get_champion(self) -> Optional[str]:
        """Get the top-ranked strategy name"""
        rankings = self.get_rankings()
        if rankings:
            return rankings[0]["name"]
        return None

    def _write_csv(self):
        """Write current state to CSV"""
        outfile = self.output_dir / "shadow_rankings.csv"
        ts = datetime.now().isoformat()

        rows = []
        for name, s in self.strategies.items():
            rows.append({
                "ts": ts,
                "session": self.session_id,
                "name": name,
                "pos": s.pos,
                "realized": s.realized_ticks,
                "wins": s.wins,
                "losses": s.losses,
                "max_dd": s.max_dd_ticks,
                "flips": s.flips,
            })

        # append mode
        write_header = not outfile.exists()
        with open(outfile, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys())
            if write_header:
                writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    # demo with dummy strategies
    def always_long(px, tick, pos):
        return 1

    def always_flat(px, tick, pos):
        return 0

    engine = ShadowEngine()
    engine.add_strategy("always_long", always_long)
    engine.add_strategy("always_flat", always_flat)

    # simulate some ticks
    import random
    price = 21500.0
    for _ in range(100):
        price += random.uniform(-2, 2)
        engine.process_tick(price)

    print("\nRankings:")
    for r in engine.get_rankings():
        print(f"  {r['name']}: score={r['score']:.1f}, wr={r['win_rate']:.0%}")
