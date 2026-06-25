"""
dashboard.py
Real-time terminal dashboard using curses.
Shows live feed prices, latency stats, and active alerts.
Updates at ~5 Hz without flickering.
"""

import curses
import time
from collections import deque
from typing import Optional

from anomaly_detector import Alert, AlertSeverity, AnomalyType
from feed_simulator import Tick


SEVERITY_COLOR = {
    AlertSeverity.INFO: 3,   # yellow pair
    AlertSeverity.WARN: 3,
    AlertSeverity.CRIT: 2,   # red pair
}

ANOMALY_ICON = {
    AnomalyType.LATENCY_SPIKE: "⚡",
    AnomalyType.FEED_DROP:     "✗ ",
    AnomalyType.STALE_PRICE:   "⏸ ",
    AnomalyType.PRICE_JUMP:    "🔺",
    AnomalyType.NONE:          "  ",
}


class Dashboard:
    """
    Wraps a curses window and renders a continuously updated dashboard.
    Designed to be driven by the main monitoring loop.
    """

    RECENT_TICKS = 20    # scrolling ticker lines

    def __init__(self, stdscr, symbols: list[str]):
        self.stdscr = stdscr
        self.symbols = symbols
        self.last_ticks: dict[str, Optional[Tick]] = {s: None for s in symbols}
        self.recent_alerts: deque[Alert] = deque(maxlen=12)
        self.tick_count = 0
        self.alert_count = 0
        self.start_time = time.time()

        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_GREEN,  -1)   # green
        curses.init_pair(2, curses.COLOR_RED,    -1)   # red/crit
        curses.init_pair(3, curses.COLOR_YELLOW, -1)   # yellow/warn
        curses.init_pair(4, curses.COLOR_CYAN,   -1)   # cyan/header
        curses.init_pair(5, curses.COLOR_WHITE,  -1)   # white
        curses.init_pair(6, curses.COLOR_MAGENTA,-1)   # magenta

        curses.curs_set(0)
        self.stdscr.nodelay(True)

    def update_tick(self, tick: Tick):
        self.last_ticks[tick.symbol] = tick
        self.tick_count += 1

    def update_alert(self, alert: Alert):
        self.recent_alerts.appendleft(alert)
        self.alert_count += 1

    def _color(self, pair: int, bold: bool = False):
        attr = curses.color_pair(pair)
        if bold:
            attr |= curses.A_BOLD
        return attr

    def _safe_addstr(self, y, x, text, attr=0):
        h, w = self.stdscr.getmaxyx()
        if y >= h or x >= w:
            return
        max_len = w - x - 1
        if max_len <= 0:
            return
        try:
            self.stdscr.addstr(y, x, text[:max_len], attr)
        except curses.error:
            pass

    def render(self, active_alerts: list[Alert], total_ticks: int):
        self.stdscr.erase()
        h, w = self.stdscr.getmaxyx()
        now = time.time()
        elapsed = now - self.start_time

        # ── Header ──
        title = " MARKET DATA FEED MONITOR "
        self._safe_addstr(0, 0, "─" * w, self._color(4))
        self._safe_addstr(0, max(0, (w - len(title)) // 2), title, self._color(4, bold=True))
        self._safe_addstr(1, 2, f"Session: {elapsed:.0f}s   Ticks: {total_ticks:,}   Alerts fired: {self.alert_count}",
                          self._color(5))
        ts = time.strftime("%H:%M:%S")
        self._safe_addstr(1, w - 12, ts, self._color(4))

        # ── Active alert banner ──
        banner_text = f"  ACTIVE INCIDENTS: {len(active_alerts)}  "
        if active_alerts:
            self._safe_addstr(2, 0, " " * w, self._color(2))
            self._safe_addstr(2, 2, banner_text, self._color(2, bold=True))
        else:
            self._safe_addstr(2, 0, " " * w, self._color(1))
            self._safe_addstr(2, 2, "  ALL FEEDS NOMINAL  ", self._color(1, bold=True))

        # ── Price Table ──
        row = 4
        header = f"{'SYMBOL':<8} {'PRICE':>10} {'BID':>10} {'ASK':>10} {'LAT ms':>8} {'STATUS':<16}"
        self._safe_addstr(row, 2, header, self._color(4, bold=True))
        self._safe_addstr(row + 1, 2, "─" * min(70, w - 4), self._color(5))
        row += 2

        for sym in self.symbols:
            tick = self.last_ticks[sym]
            # check if this symbol has an active alert
            sym_alerts = [a for a in active_alerts if a.symbol == sym]
            if not tick:
                self._safe_addstr(row, 2, f"{sym:<8} {'—':>10} {'—':>10} {'—':>10} {'—':>8}  WAITING",
                                  self._color(3))
            else:
                if sym_alerts:
                    worst = max(sym_alerts, key=lambda a: a.severity.value)
                    color = SEVERITY_COLOR.get(worst.severity, 5)
                    icon = ANOMALY_ICON.get(worst.anomaly_type, "  ")
                    status = f"{icon} {worst.anomaly_type.value}"
                else:
                    color = 1
                    status = "OK"
                lat_color = 2 if tick.latency_ms > 50 else (3 if tick.latency_ms > 20 else 1)
                self._safe_addstr(row, 2,
                    f"{sym:<8} {tick.price:>10.2f} {tick.bid:>10.2f} {tick.ask:>10.2f}",
                    self._color(color))
                self._safe_addstr(row, 42, f"{tick.latency_ms:>7.1f}ms", self._color(lat_color, bold=True))
                self._safe_addstr(row, 52, f"  {status:<18}", self._color(color, bold=sym_alerts != []))
            row += 1

        # ── Alert Feed ──
        row += 1
        self._safe_addstr(row, 2, "── RECENT ALERTS ─────────────────────────────────────────────────",
                          self._color(4))
        row += 1
        if not self.recent_alerts:
            self._safe_addstr(row, 4, "No alerts yet.", self._color(5))
            row += 1
        for a in list(self.recent_alerts)[:min(10, h - row - 3)]:
            age = f"{a.age_s:5.1f}s ago"
            sev_color = SEVERITY_COLOR.get(a.severity, 5)
            sev_str = f"[{a.severity.value}]"
            resolved_str = " ✓" if a.resolved else "  "
            line = f"  {sev_str:<6} {a.symbol:<6} {a.anomaly_type.value:<16} {a.message[:38]:<38} {age}{resolved_str}"
            self._safe_addstr(row, 2, line, self._color(sev_color))
            row += 1
            if row >= h - 2:
                break

        # ── Footer ──
        footer = " [Q] Quit   [R] Generate Report "
        self._safe_addstr(h - 1, 0, "─" * w, self._color(4))
        self._safe_addstr(h - 1, max(0, (w - len(footer)) // 2), footer, self._color(4))

        self.stdscr.refresh()
