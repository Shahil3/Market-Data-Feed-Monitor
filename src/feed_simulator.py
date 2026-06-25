"""
feed_simulator.py
Simulates a market data feed (like a real exchange WebSocket stream).
Produces tick-by-tick price/volume data and injects controlled anomalies
to test the monitoring engine.
"""

import asyncio
import random
import time
import math
from dataclasses import dataclass, field
from typing import Optional
from enum import Enum


class AnomalyType(Enum):
    NONE = "none"
    LATENCY_SPIKE = "latency_spike"
    FEED_DROP = "feed_drop"
    STALE_PRICE = "stale_price"
    PRICE_JUMP = "price_jump"


@dataclass
class Tick:
    symbol: str
    price: float
    volume: int
    bid: float
    ask: float
    timestamp: float          
    receive_time: float       
    sequence_num: int
    anomaly: AnomalyType = AnomalyType.NONE

    @property
    def latency_ms(self) -> float:
        return (self.receive_time - self.timestamp) * 1000

    @property
    def spread(self) -> float:
        return self.ask - self.bid


class FeedSimulator:
    """
    Simulates N symbols with mid-price random walks.
    Injects anomalies probabilistically so the monitor has something to catch.
    """

    SYMBOLS = ["AAPL", "MSFT", "GOOGL", "AMZN", "TSLA", "NVDA", "META"]

    BASE_PRICES = {
        "AAPL": 189.5,
        "MSFT": 415.2,
        "GOOGL": 178.3,
        "AMZN": 193.7,
        "TSLA": 245.1,
        "NVDA": 875.4,
        "META": 522.6,
    }

    def __init__(self, symbols: Optional[list] = None, tick_rate_hz: float = 10.0):
        self.symbols = symbols or self.SYMBOLS
        self.tick_rate_hz = tick_rate_hz          # ticks per second per symbol
        self.prices = {s: self.BASE_PRICES[s] for s in self.symbols}
        self.seq_nums = {s: 0 for s in self.symbols}
        self._drop_active = {s: False for s in self.symbols}
        self._drop_end_time = {s: 0.0 for s in self.symbols}
        self._stale_active = {s: False for s in self.symbols}
        self._stale_end_time = {s: 0.0 for s in self.symbols}

    def _next_price(self, symbol: str) -> float:
        """Geometric Brownian Motion step."""
        mu = 0.0        # drift (zero for simulation)
        sigma = 0.0008  # volatility per tick
        dt = 1.0 / self.tick_rate_hz
        price = self.prices[symbol]
        shock = random.gauss(0, 1)
        new_price = price * math.exp((mu - 0.5 * sigma ** 2) * dt + sigma * math.sqrt(dt) * shock)
        self.prices[symbol] = round(new_price, 2)
        return self.prices[symbol]

    def _inject_anomaly(self, symbol: str, price: float, send_time: float) -> tuple[float, float, AnomalyType]:
        """
        Returns (receive_time, effective_price, anomaly_type).
        Anomaly probabilities per tick (low but visible):
          - latency spike : 1.5%
          - feed drop     : 0.8%
          - stale price   : 0.5%
          - price jump    : 0.3%
        """
        now = time.time()

        # ── Feed drop: suppress ticks for 2-5 seconds ──
        if self._drop_active[symbol]:
            if now < self._drop_end_time[symbol]:
                return None, price, AnomalyType.FEED_DROP
            else:
                self._drop_active[symbol] = False

        # ── Stale price: freeze price for 3-8 seconds ──
        if self._stale_active[symbol]:
            if now < self._stale_end_time[symbol]:
                return send_time + random.uniform(0.001, 0.003), price, AnomalyType.STALE_PRICE
            else:
                self._stale_active[symbol] = False

        roll = random.random()

        if roll < 0.003:   # price jump
            jump_pct = random.uniform(0.005, 0.02) * random.choice([-1, 1])
            price = round(price * (1 + jump_pct), 2)
            self.prices[symbol] = price
            receive = send_time + random.uniform(0.001, 0.005)
            return receive, price, AnomalyType.PRICE_JUMP

        elif roll < 0.008:   # stale price onset
            self._stale_active[symbol] = True
            self._stale_end_time[symbol] = now + random.uniform(3, 8)
            receive = send_time + random.uniform(0.001, 0.004)
            return receive, price, AnomalyType.STALE_PRICE

        elif roll < 0.023:   # latency spike
            spike_ms = random.uniform(80, 400)
            receive = send_time + spike_ms / 1000.0
            return receive, price, AnomalyType.LATENCY_SPIKE

        elif roll < 0.031:   # feed drop onset
            self._drop_active[symbol] = True
            self._drop_end_time[symbol] = now + random.uniform(2, 5)
            return None, price, AnomalyType.FEED_DROP

        else:  # normal tick
            receive = send_time + random.uniform(0.0005, 0.004)
            return receive, price, AnomalyType.NONE

    def generate_tick(self, symbol: str) -> Optional[Tick]:
        """Generate one tick. Returns None if feed is dropped."""
        price = self._next_price(symbol)
        spread = price * random.uniform(0.0001, 0.0003)
        bid = round(price - spread / 2, 2)
        ask = round(price + spread / 2, 2)
        volume = random.randint(100, 10000)
        send_time = time.time()

        receive_time, effective_price, anomaly = self._inject_anomaly(symbol, price, send_time)

        if receive_time is None:  # dropped tick
            return None

        self.seq_nums[symbol] += 1
        return Tick(
            symbol=symbol,
            price=effective_price,
            volume=volume,
            bid=bid,
            ask=ask,
            timestamp=send_time,
            receive_time=receive_time,
            sequence_num=self.seq_nums[symbol],
            anomaly=anomaly,
        )

    async def stream(self, queue: asyncio.Queue):
        """Continuously push ticks from all symbols onto the queue."""
        interval = 1.0 / self.tick_rate_hz
        while True:
            for symbol in self.symbols:
                tick = self.generate_tick(symbol)
                if tick:
                    await queue.put(tick)
            await asyncio.sleep(interval)
