"""
incident_reporter.py
Auto-generates structured incident reports from the alert history.
Simulates the post-trade analysis workflow:
  - Aggregates all alerts within a session
  - Groups by symbol and anomaly type
  - Calculates MTTR (mean time to recovery) for resolved incidents
  - Writes a timestamped JSON log AND a human-readable .txt report
"""

import json
import time
import os
from datetime import datetime, timezone
from collections import defaultdict
from typing import Optional

from anomaly_detector import Alert, AlertSeverity, AnomalyType


REPORT_DIR = os.path.join(os.path.dirname(__file__), "..", "reports")
LOG_DIR    = os.path.join(os.path.dirname(__file__), "..", "logs")


def _ensure_dirs():
    os.makedirs(REPORT_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)


def _ts(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class IncidentReporter:
    """
    Writes a structured log entry for every alert and a summary report
    at the end of the session.
    """

    def __init__(self, session_id: Optional[str] = None):
        _ensure_dirs()
        self.session_id = session_id or datetime.utcnow().strftime("session_%Y%m%d_%H%M%S")
        self._log_path = os.path.join(LOG_DIR, f"{self.session_id}.jsonl")
        self._report_path = os.path.join(REPORT_DIR, f"{self.session_id}_report.txt")
        self._session_start = time.time()
        self._logged_ids: set[int] = set()   # avoid duplicate log entries

    def log_alert(self, alert: Alert):
        """Append a JSON log line for each new alert."""
        aid = id(alert)
        if aid in self._logged_ids:
            return
        self._logged_ids.add(aid)

        entry = {
            "session": self.session_id,
            "event": "ALERT_FIRED",
            "timestamp": _ts(alert.timestamp),
            "symbol": alert.symbol,
            "anomaly_type": alert.anomaly_type.value,
            "severity": alert.severity.value,
            "message": alert.message,
            "latency_ms": round(alert.tick.latency_ms, 3) if alert.tick else None,
            "price": alert.tick.price if alert.tick else None,
        }
        with open(self._log_path, "a") as f:
            f.write(json.dumps(entry) + "\n")

    def log_resolution(self, alert: Alert):
        """Log when an alert is resolved (feed recovered, latency back to normal, etc.)."""
        if not alert.resolved or alert.resolved_at is None:
            return
        mttr_s = alert.resolved_at - alert.timestamp
        entry = {
            "session": self.session_id,
            "event": "ALERT_RESOLVED",
            "timestamp": _ts(alert.resolved_at),
            "symbol": alert.symbol,
            "anomaly_type": alert.anomaly_type.value,
            "mttr_seconds": round(mttr_s, 3),
        }
        with open(self._log_path, "a") as f:
            f.write(json.dumps(entry) + "\n")

    def generate_report(self, alert_history: list[Alert], total_ticks: int) -> str:
        """
        Produces a full post-session incident report and writes it to disk.
        Returns the report text.
        """
        session_duration = time.time() - self._session_start

        # ── Aggregate ──
        by_type: dict[str, list[Alert]] = defaultdict(list)
        by_symbol: dict[str, list[Alert]] = defaultdict(list)
        resolved = [a for a in alert_history if a.resolved and a.resolved_at]
        mttrs: list[float] = [(a.resolved_at - a.timestamp) for a in resolved]

        for a in alert_history:
            by_type[a.anomaly_type.value].append(a)
            by_symbol[a.symbol].append(a)

        avg_mttr = sum(mttrs) / len(mttrs) if mttrs else 0
        crit_count = sum(1 for a in alert_history if a.severity == AlertSeverity.CRIT)
        warn_count = sum(1 for a in alert_history if a.severity == AlertSeverity.WARN)

        lines = []
        lines.append("=" * 70)
        lines.append("  MARKET DATA FEED MONITOR — POST-SESSION INCIDENT REPORT")
        lines.append("=" * 70)
        lines.append(f"  Session ID      : {self.session_id}")
        lines.append(f"  Report Generated: {_ts(time.time())}")
        lines.append(f"  Session Duration: {session_duration:.1f}s")
        lines.append(f"  Ticks Processed : {total_ticks:,}")
        lines.append(f"  Ticks/Second    : {total_ticks / max(session_duration, 1):.1f}")
        lines.append("")

        lines.append("── EXECUTIVE SUMMARY ────────────────────────────────────────────")
        lines.append(f"  Total Incidents : {len(alert_history)}")
        lines.append(f"  Critical        : {crit_count}")
        lines.append(f"  Warning         : {warn_count}")
        lines.append(f"  Resolved        : {len(resolved)}")
        lines.append(f"  Active (open)   : {len(alert_history) - len(resolved)}")
        lines.append(f"  Mean TTR        : {avg_mttr:.2f}s")
        lines.append("")

        lines.append("── INCIDENTS BY TYPE ────────────────────────────────────────────")
        for atype, alerts in sorted(by_type.items()):
            mttr_vals = [(a.resolved_at - a.timestamp) for a in alerts if a.resolved and a.resolved_at]
            avg = sum(mttr_vals) / len(mttr_vals) if mttr_vals else None
            mttr_str = f"{avg:.2f}s avg MTTR" if avg else "unresolved"
            lines.append(f"  {atype:<20} {len(alerts):>4} incidents   {mttr_str}")
        lines.append("")

        lines.append("── INCIDENTS BY SYMBOL ──────────────────────────────────────────")
        for sym, alerts in sorted(by_symbol.items(), key=lambda x: -len(x[1])):
            crit = sum(1 for a in alerts if a.severity == AlertSeverity.CRIT)
            lines.append(f"  {sym:<8} {len(alerts):>3} total   {crit:>2} CRIT")
        lines.append("")

        lines.append("── INCIDENT LOG (most recent 30) ────────────────────────────────")
        for a in sorted(alert_history, key=lambda x: x.timestamp, reverse=True)[:30]:
            status = "✓ RESOLVED" if a.resolved else "● ACTIVE  "
            sev_str = f"[{a.severity.value}]"
            lines.append(f"  {_ts(a.timestamp)}  {sev_str:<6} {a.symbol:<6} {a.anomaly_type.value:<16} {a.message}")
            if a.resolved and a.resolved_at:
                mttr = a.resolved_at - a.timestamp
                lines.append(f"                              {status}  MTTR={mttr:.2f}s")
        lines.append("")

        lines.append("── SELF-HEALING EVENTS ──────────────────────────────────────────")
        healed = [a for a in alert_history if a.resolved and a.anomaly_type == AnomalyType.FEED_DROP]
        if healed:
            for a in healed:
                mttr = (a.resolved_at - a.timestamp) if a.resolved_at else 0
                lines.append(f"  {a.symbol:<8} Feed recovered after {mttr:.2f}s")
        else:
            lines.append("  No feed-drop recovery events this session.")
        lines.append("")

        lines.append("── LOG FILE ─────────────────────────────────────────────────────")
        lines.append(f"  {os.path.abspath(self._log_path)}")
        lines.append("=" * 70)

        report_text = "\n".join(lines)
        with open(self._report_path, "w") as f:
            f.write(report_text)

        return report_text
