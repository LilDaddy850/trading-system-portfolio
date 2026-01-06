#!/usr/bin/env python3
"""
Trading Bot Dashboard Backend

REST API + WebSocket for real-time monitoring.

Safety notes:
- Read-only by default (no direct bot control)
- Graceful degradation if Redis/bot unavailable
- Protected keys can't be modified via API
"""
import asyncio
import json
import logging
import os
from pathlib import Path
from typing import List, Optional, Dict, Any
from datetime import datetime

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import redis.asyncio as aioredis

log = logging.getLogger(__name__)

BOT_DIR = os.getenv("BOT_DIR", ".")


class BotState(BaseModel):
    timestamp: Optional[str] = None
    position_qty: int = 0
    position_side: str = "FLAT"
    entry_price: Optional[float] = None
    current_price: Optional[float] = None
    unrealized_pnl: Optional[float] = None
    daily_pnl: float = 0.0
    strategy: Optional[str] = None
    trades_today: int = 0
    is_halted: bool = False


class TradeRecord(BaseModel):
    timestamp: str
    side: str
    entry_price: float
    exit_price: float
    pnl_ticks: float
    strategy: str


class ShadowRanking(BaseModel):
    name: str
    score: float
    realized_ticks: float
    win_rate: float
    max_dd: float


class ApiResponse(BaseModel):
    success: bool
    message: str = ""
    data: Optional[Any] = None


class ConnectionManager:
    def __init__(self):
        self.active: List[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)
        log.info(f"WS connected (total: {len(self.active)})")

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)
        log.info(f"WS disconnected (remaining: {len(self.active)})")

    async def broadcast(self, data: dict):
        dead = []
        for ws in self.active:
            try:
                await ws.send_json(data)
            except Exception:
                dead.append(ws)

        for ws in dead:
            self.active.remove(ws)


class BotStateService:
    def __init__(self, bot_dir: str = None):
        self.bot_dir = Path(bot_dir or BOT_DIR)
        self.redis: Optional[aioredis.Redis] = None
        self.redis_available = False

    async def connect_redis(self, url: str = "redis://localhost:6379"):
        try:
            self.redis = aioredis.from_url(url)
            await self.redis.ping()
            self.redis_available = True
            log.info("Redis connected")
        except Exception as e:
            log.warning(f"Redis unavailable: {e}")
            self.redis_available = False

    async def get_state(self) -> Dict:
        """Get current bot state (Redis or fallback)"""

        # try Redis first
        if self.redis_available:
            try:
                data = await self.redis.get("bot:state:latest")
                if data:
                    state = json.loads(data)
                    state["source"] = "redis"
                    return state
            except Exception as e:
                log.warning(f"Redis read failed: {e}")

        # fallback to reading files
        return self._read_from_files()

    def _read_from_files(self) -> Dict:
        """Fallback: read state from CSV/JSON files"""
        state = {"source": "files", "timestamp": datetime.now().isoformat()}

        # read champion strategy
        champ_file = self.bot_dir / "reports" / "champion_apply.txt"
        if champ_file.exists():
            strategy = champ_file.read_text().strip()
            if strategy.startswith("rules."):
                strategy = strategy[6:]
            state["strategy"] = strategy

        # could add more file reads here (trades.csv, etc)

        return state

    async def get_trades(self, limit: int = 50) -> List[Dict]:
        """Get recent trades from CSV"""
        trades = []

        trades_file = self.bot_dir / "data" / "trades.csv"
        if not trades_file.exists():
            return trades

        try:
            import csv
            with open(trades_file) as f:
                reader = csv.DictReader(f)
                all_trades = list(reader)

            # return last N
            for row in all_trades[-limit:]:
                trades.append({
                    "timestamp": row.get("exit_ts", ""),
                    "side": row.get("side", ""),
                    "entry_price": float(row.get("entry_px", 0)),
                    "exit_price": float(row.get("exit_px", 0)),
                    "pnl_ticks": float(row.get("pnl_ticks", 0)),
                    "strategy": row.get("strategy", ""),
                })
        except Exception as e:
            log.error(f"Failed reading trades: {e}")

        return trades

    async def get_shadow_rankings(self) -> List[Dict]:
        """Get current shadow strategy rankings"""
        rankings = []

        rankings_file = self.bot_dir / "reports" / "shadow_rankings.csv"
        if not rankings_file.exists():
            return rankings

        try:
            import csv
            with open(rankings_file) as f:
                reader = csv.DictReader(f)
                rows = list(reader)

            # get latest row per strategy
            latest = {}
            for row in rows:
                name = row.get("name", "")
                latest[name] = row

            for name, row in latest.items():
                rankings.append({
                    "name": name,
                    "realized_ticks": float(row.get("realized", 0)),
                    "wins": int(row.get("wins", 0)),
                    "losses": int(row.get("losses", 0)),
                    "max_dd": float(row.get("max_dd", 0)),
                })

            # sort by realized
            rankings.sort(key=lambda x: x["realized_ticks"], reverse=True)

        except Exception as e:
            log.error(f"Failed reading rankings: {e}")

        return rankings


manager = ConnectionManager()
state_service = BotStateService()

app = FastAPI(
    title="Trading Bot Dashboard",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "https://localhost"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup():
    await state_service.connect_redis()


@app.get("/api/health")
async def health():
    return {
        "status": "healthy",
        "redis": state_service.redis_available,
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/api/state", response_model=ApiResponse)
async def get_state():
    state = await state_service.get_state()
    return ApiResponse(success=True, data=state)


@app.get("/api/trades", response_model=ApiResponse)
async def get_trades(limit: int = Query(default=50, ge=1, le=500)):
    trades = await state_service.get_trades(limit)
    return ApiResponse(success=True, data=trades)


@app.get("/api/shadow/rankings", response_model=ApiResponse)
async def get_shadow_rankings():
    rankings = await state_service.get_shadow_rankings()
    return ApiResponse(success=True, data=rankings)


@app.get("/api/shadow/champion")
async def get_champion():
    rankings = await state_service.get_shadow_rankings()
    if rankings:
        return {"champion": rankings[0]["name"]}
    return {"champion": None}


@app.websocket("/ws/state")
async def ws_state(ws: WebSocket):
    """Real-time state updates (500ms interval)"""
    await manager.connect(ws)

    try:
        while True:
            state = await state_service.get_state()
            await ws.send_json(state)
            await asyncio.sleep(0.5)
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(ws)


if __name__ == "__main__":
    import uvicorn
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(app, host="0.0.0.0", port=8000)
