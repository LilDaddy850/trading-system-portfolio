#!/usr/bin/env python3
"""
Daily risk management and guard system.

Enforces:
- Daily loss limits
- Trade count limits
- Drawdown protection
- Circuit breaker functionality
"""
import os
import json
import logging
from pathlib import Path
from typing import Dict, Tuple, Optional
from datetime import datetime
from dataclasses import dataclass

log = logging.getLogger("risk_manager")


@dataclass
class DailyStats:
    """Daily trading statistics"""
    date: str
    pnl: float = 0.0
    trades: int = 0
    max_drawdown: float = 0.0
    peak_pnl: float = 0.0
    fees: float = 0.0

    def to_dict(self) -> Dict:
        return {
            "date": self.date,
            "pnl": self.pnl,
            "trades": self.trades,
            "max_drawdown": self.max_drawdown,
            "peak_pnl": self.peak_pnl,
            "fees": self.fees
        }

    @classmethod
    def from_dict(cls, data: Dict) -> 'DailyStats':
        # backward compat for older saves without fees
        if 'fees' not in data:
            data['fees'] = 0.0
        if 'peak_pnl' not in data:
            data['peak_pnl'] = 0.0
        return cls(**data)


class DailyRiskGuard:
    """
    Daily risk management - independent safety layer.

    This runs separately from position-level stops. Even if individual
    trades have stops, this catches the case where you have many small
    losses that add up to a bad day.
    """

    def __init__(self, data_dir: str = "data"):
        self.data_file = Path(data_dir) / "daily_risk.json"
        self.data_file.parent.mkdir(parents=True, exist_ok=True)

        self.stats: Optional[DailyStats] = None
        self.is_blocked = False
        self.block_reason = ""

        # Load limits from env (allows tuning without code changes)
        self.max_daily_loss = float(os.getenv("RISK_MAX_DAILY_LOSS", "-500"))
        self.max_daily_trades = int(os.getenv("RISK_MAX_DAILY_TRADES", "50"))
        self.max_drawdown = float(os.getenv("RISK_MAX_DRAWDOWN", "-300"))

        self._init_daily_stats()
        log.info(f"RiskGuard ready: max_loss={self.max_daily_loss}, max_trades={self.max_daily_trades}")

    def _init_daily_stats(self):
        """Load today's stats or start fresh"""
        today = datetime.now().strftime("%Y-%m-%d")

        if self.data_file.exists():
            try:
                with open(self.data_file) as f:
                    data = json.load(f)

                if data.get("date") == today:
                    self.stats = DailyStats.from_dict(data)
                    log.info(f"Loaded stats: pnl={self.stats.pnl:.2f}, trades={self.stats.trades}")
                    return
                else:
                    # new day - archive yesterday
                    self._archive(data)
            except Exception as e:
                log.warning(f"Failed loading stats: {e}")

        self.stats = DailyStats(date=today)
        self._save()

    def _archive(self, old_data: Dict):
        """Archive previous day to reports/"""
        try:
            archive_dir = Path("reports/risk_archive")
            archive_dir.mkdir(parents=True, exist_ok=True)

            old_date = old_data.get("date", "unknown")
            with open(archive_dir / f"risk_{old_date}.json", "w") as f:
                json.dump(old_data, f, indent=2)
        except Exception as e:
            log.warning(f"Archive failed: {e}")

    def _save(self):
        try:
            with open(self.data_file, "w") as f:
                json.dump(self.stats.to_dict(), f, indent=2)
        except Exception as e:
            log.error(f"Save failed: {e}")

    def record_trade(self, pnl: float, fees: float = 0.0) -> None:
        """Record completed trade, update stats, check limits."""
        self.stats.trades += 1
        self.stats.pnl += pnl
        self.stats.fees += fees

        # track peak for drawdown calc
        if self.stats.pnl > self.stats.peak_pnl:
            self.stats.peak_pnl = self.stats.pnl

        # drawdown from peak
        dd = self.stats.pnl - self.stats.peak_pnl
        if dd < self.stats.max_drawdown:
            self.stats.max_drawdown = dd

        self._save()
        self._check_limits()

        log.info(f"Trade #{self.stats.trades}: pnl={pnl:+.2f}, daily={self.stats.pnl:+.2f}")

    def _check_limits(self):
        """Check all limit conditions"""
        if self.is_blocked:
            return

        if self.stats.pnl <= self.max_daily_loss:
            self._block(f"Daily loss limit: {self.stats.pnl:.2f} <= {self.max_daily_loss}")
            return

        if self.stats.trades >= self.max_daily_trades:
            self._block(f"Trade limit reached: {self.stats.trades}")
            return

        if self.stats.max_drawdown <= self.max_drawdown:
            self._block(f"Max drawdown: {self.stats.max_drawdown:.2f}")

    def _block(self, reason: str):
        self.is_blocked = True
        self.block_reason = reason
        log.warning(f"TRADING BLOCKED: {reason}")

    def allows_trade(self) -> Tuple[bool, str]:
        """
        Check if trading is allowed.

        Returns (allowed, reason)
        """
        if self.is_blocked:
            return False, self.block_reason

        # proactive check - block if approaching limits
        if self.stats.pnl <= self.max_daily_loss * 0.8:
            return False, f"Near daily loss limit ({self.stats.pnl:.2f})"

        if self.stats.trades >= self.max_daily_trades - 2:
            return False, f"Near trade limit ({self.stats.trades})"

        return True, "OK"

    def get_status(self) -> Dict:
        """Status for monitoring/dashboard"""
        return {
            "date": self.stats.date,
            "pnl": self.stats.pnl,
            "trades": self.stats.trades,
            "max_drawdown": self.stats.max_drawdown,
            "is_blocked": self.is_blocked,
            "block_reason": self.block_reason,
            "remaining_loss": self.max_daily_loss - self.stats.pnl,
            "remaining_trades": self.max_daily_trades - self.stats.trades,
        }


# quick test
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    guard = DailyRiskGuard()

    # simulate some trades
    for pnl in [50, -30, 40, -80, 20, -100]:
        ok, reason = guard.allows_trade()
        if ok:
            guard.record_trade(pnl)
        else:
            print(f"Blocked: {reason}")
            break

    print(f"\nFinal: {guard.get_status()}")
