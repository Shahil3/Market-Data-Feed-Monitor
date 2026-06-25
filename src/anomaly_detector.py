"""
anomaly_detector.py
Statistical anomaly detection engine.
Maintains rolling windows per symbol and fires alerts when thresholds breach.

Detection methods:
  - Latency spike   : latency_ms > mean + N*sigma (Z-score) OR absolute cap
  - Stale price     : price unchanged for > STALE_THRESHOLD ticks
  - Feed drop       : no tick received for > DROP_TIMEOUT seconds
  - Price jump      : |price_change| / price > JUMP_PCT_THRESHOLD (Z-score)
"""

import time
import statistics
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from feed_simulator import Tick, AnomalyType


class AlertSeverity(Enum):
    INFO = "INFO"
    WARN = "WARN"
    CRIT = "CRIT"


@dataclass
class Alert:
    symbol: str
    anomaly_type: AnomalyType
    severity: AlertSeverity
    message: str
    timestamp: float = field(default_factory=time.time)
    tick: Optional[Tick] = None
    resolved: bool = False
    resolved_at: Optional[float] = None

    @property
    def age_s(self) -> float:
        return time.time() - self.timestamp


class SymbolStats:
    """Rolling statistics for one symbol."""

    WINDOW = 200          # ticks in rolling window
    LATENCY_Z_THRESH = 3.5
    LATENCY_ABS_CAP_MS = 50.0
    STALE_TICK_THRESH = 15   # unchanged price for this many ticks = stale
    DROP_TIMEOUT_S = 3.0
    JUMP_Z_THRESH = 4.0

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.latencies: deque[float] = deque(maxlen=self.WINDOW)
        self.prices: deque[float] = deque(maxlen=self.WINDOW)
        self.returns: deque[float] = deque(maxlen=self.WINDOW)
        self.last_tick_time: float = time.time()
        self.tick_count: int = 0
        self.stale_count: int = 0
        self.last_price: Optional[float] = None

    def update(self, tick: Tick):
        self.tick_count += 1
        self.latencies.append(tick.latency_ms)
        self.last_tick_time = tick.receive_time

        if self.last_price is not None:
            ret = (tick.price - self.last_price) / self.last_price
            self.returns.append(ret)
            if tick.price == self.last_price:
                self.stale_count += 1
            else:
                self.stale_count = 0
        else:
            self.stale_count = 0

        self.prices.append(tick.price)
        self.last_price = tick.price

    @property
    def mean_latency(self) -> Optional[float]:
        return statistics.mean(self.latencies) if len(self.latencies) > 2 else None

    @property
    def std_latency(self) -> Optional[float]:
        return statistics.stdev(self.latencies) if len(self.latencies) > 2 else None

    @property
    def mean_return(self) -> Optional[float]:
        return statistics.mean(self.returns) if len(self.returns) > 2 else None

    @property
    def std_return(self) -> Optional[float]:
        return statistics.stdev(self.returns) if len(self.returns) > 2 else None

    def seconds_since_last_tick(self) -> float:
        return time.time() - self.last_tick_time


class AnomalyDetector:
    """
    Subscribes to the tick stream.  For every tick it runs statistical checks
    and fires Alert objects into an alert queue.
    Also runs a background watchdog for feed-drop detection.
    """

    def __init__(self, symbols: list[str]):
        self.stats: dict[str, SymbolStats] = {s: SymbolStats(s) for s in symbols}
        self.active_alerts: dict[str, Alert] = {}   # keyed by symbol:anomaly_type
        self.alert_history: list[Alert] = []
        self.total_ticks_processed: int = 0
        self.total_alerts_fired: int = 0

    def _alert_key(self, symbol: str, anomaly: AnomalyType) -> str:
        return f"{symbol}:{anomaly.value}"

    def _fire_alert(self, alert: Alert):
        key = self._alert_key(alert.symbol, alert.anomaly_type)
        if key not in self.active_alerts:
            self.active_alerts[key] = alert
            self.alert_history.append(alert)
            self.total_alerts_fired += 1

    def _resolve_alert(self, symbol: str, anomaly: AnomalyType):
        key = self._alert_key(symbol, anomaly)
        if key in self.active_alerts:
            alert = self.active_alerts.pop(key)
            alert.resolved = True
            alert.resolved_at = time.time()

    def process_tick(self, tick: Tick) -> list[Alert]:
        """Run all detectors on a tick. Returns list of newly fired alerts."""
        before = self.total_alerts_fired
        s = self.stats[tick.symbol]
        s.update(tick)
        self.total_ticks_processed += 1

        fired = []

        # ── Latency spike ──
        if s.mean_latency and s.std_latency and s.std_latency > 0:
            z = (tick.latency_ms - s.mean_latency) / s.std_latency
            if z > SymbolStats.LATENCY_Z_THRESH or tick.latency_ms > SymbolStats.LATENCY_ABS_CAP_MS:
                severity = AlertSeverity.CRIT if tick.latency_ms > 150 else AlertSeverity.WARN
                a = Alert(
                    symbol=tick.symbol,
                    anomaly_type=AnomalyType.LATENCY_SPIKE,
                    severity=severity,
                    message=f"Latency {tick.latency_ms:.1f}ms (z={z:.1f}σ, mean={s.mean_latency:.1f}ms)",
                    tick=tick,
                )
                self._fire_alert(a)
                fired.append(a)
            else:
                self._resolve_alert(tick.symbol, AnomalyType.LATENCY_SPIKE)

        # ── Stale price ──
        if s.stale_count >= SymbolStats.STALE_TICK_THRESH:
            a = Alert(
                symbol=tick.symbol,
                anomaly_type=AnomalyType.STALE_PRICE,
                severity=AlertSeverity.WARN,
                message=f"Price frozen at {tick.price} for {s.stale_count} consecutive ticks",
                tick=tick,
            )
            self._fire_alert(a)
            fired.append(a)
        elif s.stale_count == 0:
            self._resolve_alert(tick.symbol, AnomalyType.STALE_PRICE)

        # ── Price jump ──
        if s.std_return and s.std_return > 0 and s.returns:
            last_ret = s.returns[-1]
            z = abs(last_ret / s.std_return) if s.std_return > 0 else 0
            if z > SymbolStats.JUMP_Z_THRESH:
                pct = last_ret * 100
                a = Alert(
                    symbol=tick.symbol,
                    anomaly_type=AnomalyType.PRICE_JUMP,
                    severity=AlertSeverity.CRIT,
                    message=f"Price jump {pct:+.3f}% (z={z:.1f}σ)",
                    tick=tick,
                )
                self._fire_alert(a)
                fired.append(a)

        # ── Feed drop (resolve when tick arrives) ──
        self._resolve_alert(tick.symbol, AnomalyType.FEED_DROP)

        return fired

    def check_feed_drops(self) -> list[Alert]:
        """Call periodically (not on tick). Detects missing symbols."""
        fired = []
        for symbol, s in self.stats.items():
            if s.tick_count > 0:
                gap = s.seconds_since_last_tick()
                if gap > SymbolStats.DROP_TIMEOUT_S:
                    a = Alert(
                        symbol=symbol,
                        anomaly_type=AnomalyType.FEED_DROP,
                        severity=AlertSeverity.CRIT,
                        message=f"No tick received for {gap:.1f}s (feed drop suspected)",
                    )
                    self._fire_alert(a)
                    fired.append(a)
        return fired

    @property
    def active_alert_count(self) -> int:
        return len(self.active_alerts)

    def get_active_alerts(self) -> list[Alert]:
        return sorted(self.active_alerts.values(), key=lambda a: a.timestamp, reverse=True)
