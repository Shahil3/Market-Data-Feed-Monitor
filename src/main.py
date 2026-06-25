"""
main.py
Entry point for the Market Data Feed Monitor.

Usage:
    python main.py                 # interactive terminal dashboard
    python main.py --headless 30   # run for 30s in headless mode, then print report
    python main.py --help
"""

import asyncio
import curses
import sys
import time
import argparse
import os

sys.path.insert(0, os.path.dirname(__file__))

from feed_simulator import FeedSimulator
from anomaly_detector import AnomalyDetector
from incident_reporter import IncidentReporter
from dashboard import Dashboard


SYMBOLS = ["AAPL", "MSFT", "GOOGL", "AMZN", "TSLA", "NVDA", "META"]
TICK_RATE_HZ = 8.0          # ticks/sec per symbol
WATCHDOG_INTERVAL = 0.5     # seconds between feed-drop checks
RENDER_INTERVAL = 0.2       # seconds between dashboard redraws


# ──────────────────────────────────────────────
# Headless mode (no curses, just logs + report)
# ──────────────────────────────────────────────

async def run_headless(duration_s: float):
    print(f"\n[HEADLESS] Running for {duration_s}s... (logs → logs/, report → reports/)\n")
    simulator = FeedSimulator(symbols=SYMBOLS, tick_rate_hz=TICK_RATE_HZ)
    detector  = AnomalyDetector(symbols=SYMBOLS)
    reporter  = IncidentReporter()

    tick_queue: asyncio.Queue = asyncio.Queue(maxsize=2000)
    start = time.time()

    async def feed_task():
        await simulator.stream(tick_queue)

    async def process_task():
        last_watchdog = time.time()
        while time.time() - start < duration_s:
            try:
                tick = await asyncio.wait_for(tick_queue.get(), timeout=0.1)
            except asyncio.TimeoutError:
                tick = None

            if tick:
                alerts = detector.process_tick(tick)
                for a in alerts:
                    reporter.log_alert(a)
                    print(f"  [{a.severity.value}] {a.symbol} {a.anomaly_type.value}: {a.message}")

            now = time.time()
            if now - last_watchdog > WATCHDOG_INTERVAL:
                for a in detector.check_feed_drops():
                    reporter.log_alert(a)
                    print(f"  [{a.severity.value}] {a.symbol} FEED_DROP: {a.message}")
                # log resolutions
                for a in detector.alert_history:
                    if a.resolved:
                        reporter.log_resolution(a)
                last_watchdog = now

        # Final report
        report = reporter.generate_report(detector.alert_history, detector.total_ticks_processed)
        print("\n" + report)

    feed_t = asyncio.create_task(feed_task())
    await process_task()
    feed_t.cancel()


# ──────────────────────────────────────────────
# Interactive curses dashboard mode
# ──────────────────────────────────────────────

async def run_interactive(stdscr):
    simulator = FeedSimulator(symbols=SYMBOLS, tick_rate_hz=TICK_RATE_HZ)
    detector  = AnomalyDetector(symbols=SYMBOLS)
    reporter  = IncidentReporter()
    dashboard = Dashboard(stdscr, SYMBOLS)

    tick_queue: asyncio.Queue = asyncio.Queue(maxsize=2000)
    running = True

    async def feed_task():
        await simulator.stream(tick_queue)

    async def main_loop():
        nonlocal running
        last_watchdog = time.time()
        last_render   = time.time()

        while running:
            # drain ticks
            processed = 0
            while not tick_queue.empty() and processed < 50:
                tick = tick_queue.get_nowait()
                alerts = detector.process_tick(tick)
                dashboard.update_tick(tick)
                for a in alerts:
                    dashboard.update_alert(a)
                    reporter.log_alert(a)
                processed += 1

            now = time.time()

            # watchdog
            if now - last_watchdog > WATCHDOG_INTERVAL:
                for a in detector.check_feed_drops():
                    dashboard.update_alert(a)
                    reporter.log_alert(a)
                for a in detector.alert_history:
                    if a.resolved:
                        reporter.log_resolution(a)
                last_watchdog = now

            # render
            if now - last_render > RENDER_INTERVAL:
                dashboard.render(detector.get_active_alerts(), detector.total_ticks_processed)
                last_render = now

            # keyboard input
            key = stdscr.getch()
            if key in (ord('q'), ord('Q')):
                running = False
            elif key in (ord('r'), ord('R')):
                # generate report mid-session
                report = reporter.generate_report(detector.alert_history, detector.total_ticks_processed)
                curses.endwin()
                print(report)
                input("\n[Press Enter to return to dashboard]")
                curses.doupdate()

            await asyncio.sleep(0.02)

        # on exit, print final report
        curses.endwin()
        report = reporter.generate_report(detector.alert_history, detector.total_ticks_processed)
        print(report)
        print(f"\nFull log: logs/{reporter.session_id}.jsonl")
        print(f"Report  : reports/{reporter.session_id}_report.txt")

    feed_t = asyncio.create_task(feed_task())
    await main_loop()
    feed_t.cancel()


def curses_main(stdscr):
    asyncio.run(run_interactive(stdscr))


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Market Data Feed Monitor — real-time HFT feed anomaly detection"
    )
    parser.add_argument(
        "--headless", type=float, metavar="SECONDS",
        help="Run in headless mode for N seconds then print report (no curses required)"
    )
    args = parser.parse_args()

    if args.headless:
        asyncio.run(run_headless(args.headless))
    else:
        try:
            curses.wrapper(curses_main)
        except KeyboardInterrupt:
            print("\nInterrupted.")


if __name__ == "__main__":
    main()
