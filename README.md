# Algorithmic Trading System

Production-grade trading infrastructure for futures markets. This repo showcases the architecture and engineering behind the system without revealing proprietary strategies.

**Full system stats:** 11,000+ line main engine, 80+ strategies, 11 safety layers, 200+ files

[LinkedIn](https://www.linkedin.com/in/edimilson-pereira/) | [Screenshots](#screenshots)

## What This Is

An algorithmic trading bot that:
- Trades MNQ futures on TopStepX
- Runs 80+ strategies in parallel (shadow testing)
- Auto-selects the best performer as "champion"
- Has 11 independent safety systems
- Real-time dashboard for monitoring

The production system handles ~20 quotes/second with sub-second execution latency.

## Three Core Systems

### 1. Trading Engine

The main bot (`bot_hybrid.py`, 11,000+ lines) handles:

- **Real-time data** via SignalR WebSocket
- **Strategy execution** with OCO bracket orders (stop + target)
- **Position management** with breakeven stops, trailing stops
- **Hot-swap** - switch strategies without restart

```
Market Tick → Update Caches → Run Shadow Engine → Get Champion Signal
     → Check Regime Filter → Execute Trade → Manage Brackets → Log
```

Key safety features:
- Kill switch (file-based emergency stop)
- Daily loss limits with auto-halt
- Position size caps
- Rate limiting for API calls
- Session guards (no trading outside hours)

See: [`src/core/risk_manager.py`](src/core/risk_manager.py)

### 2. Shadow Testing Engine

Instead of picking one strategy and hoping, we run all 80+ strategies on live data simultaneously:

```
Live Tick ─┬─► Strategy 1 ──► Track P&L, win rate, drawdown
           ├─► Strategy 2 ──► Track P&L, win rate, drawdown
           ├─► Strategy 3 ──► ...
           └─► Strategy N ──► ...
                    │
                    ▼
             Champion Selection (best scorer trades real money)
```

Each strategy is scored on:
- Realized P&L
- Win rate (only if profitable)
- Maximum drawdown (penalized)
- Flip rate (over-trading penalized)
- Regime compatibility

See: [`src/core/shadow_engine.py`](src/core/shadow_engine.py)

### 3. Walk-Forward Validation

Before any strategy goes live, it passes through validation:

1. **In-sample test** - run on historical data
2. **Out-of-sample test** - run on unseen data
3. **Degradation check** - OOS shouldn't be much worse than IS
4. **Monte Carlo permutation** - prove it's not luck

```python
result = run_walk_forward_test(
    strategy_name="mean_revert",
    strategy_fn=strategy.signal,
    bars_is=training_data,
    bars_wf=test_data,
    num_permutations=200,
)

if result.p_value > 0.05:
    print("Strategy might just be luck")
```

See: [`src/validation/walk_forward.py`](src/validation/walk_forward.py)

## Dashboard

Real-time monitoring with FastAPI backend + Next.js frontend:

- Live position and P&L
- Shadow strategy rankings
- Trade history
- Config editor (with safety levels)
- Regime analysis

Backend pushes updates via WebSocket every 500ms. Falls back to REST polling if WebSocket unavailable.

See: [`src/dashboard/api.py`](src/dashboard/api.py)

## Tech Stack

| Component | Tech |
|-----------|------|
| Core engine | Python 3.11, asyncio, threading |
| Real-time data | SignalR (WebSocket) |
| Dashboard backend | FastAPI, Redis, Pydantic |
| Dashboard frontend | Next.js, React, TypeScript, TailwindCSS |
| Data processing | NumPy, Pandas |
| Testing | pytest (73+ test files) |
| Deployment | Bash scripts, systemd, nginx |

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    TopStep API                              │
│              (REST + SignalR WebSocket)                     │
└─────────────────────────┬───────────────────────────────────┘
                          │
┌─────────────────────────▼───────────────────────────────────┐
│                   TRADING ENGINE                            │
│                                                             │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐     │
│  │ Realtime │  │ Strategy │  │  Order   │  │ Position │     │
│  │  Client  │  │  Engine  │  │ Manager  │  │ Tracker  │     │
│  └──────────┘  └──────────┘  └──────────┘  └──────────┘     │
│                                                             │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐     │
│  │  Shadow  │  │  Regime  │  │   Risk   │  │   Fill   │     │
│  │  Engine  │  │ Analyzer │  │  Guards  │  │ Capture  │     │
│  └──────────┘  └──────────┘  └──────────┘  └──────────┘     │
└─────────────────────────┬───────────────────────────────────┘
                          │
           ┌──────────────┴──────────────┐
           │                             │
           ▼                             ▼
    ┌─────────────┐              ┌─────────────┐
    │    Redis    │              │  CSV Logs   │
    │  (pub/sub)  │              │             │
    └──────┬──────┘              └─────────────┘
           │
           ▼
    ┌─────────────┐              ┌─────────────┐
    │   FastAPI   │◄────────────►│   Next.js   │
    │   Backend   │   WebSocket  │  Frontend   │
    └─────────────┘              └─────────────┘
```

## Safety Systems

| Layer | What it does |
|-------|--------------|
| Account guard | Only allows practice accounts |
| Kill switch | File-based emergency stop |
| Daily risk | Halts after loss limit hit |
| Position limits | Max 3 contracts |
| Rate limiting | Respects API limits |
| Session guards | No trading outside hours |
| News halts | Stops for economic events |
| Regime filter | Blocks trades in bad conditions |
| OCO watchdog | Ensures stops are in place |
| Emergency flatten | One-click close all |
| Health monitor | Checks 9 categories |

## Screenshots

*Coming soon - dashboard screenshots showing live trading view, shadow rankings, and regime analysis*

## Project Scale

| Metric | Count |
|--------|-------|
| Main engine | 11,000+ lines |
| Total files | 200+ |
| Strategies | 80+ |
| Test files | 73 |
| Utility modules | 73 |
| Scripts | 100+ |
| Safety layers | 11 |

## Note

This repo shows architecture and engineering patterns only. Actual trading strategies and their parameters are not included.

## Contact

**Edimilson Pereira**
[LinkedIn](https://www.linkedin.com/in/edimilson-pereira/)

## License

MIT - see [LICENSE](LICENSE)
