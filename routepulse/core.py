"""Probe, store and summarize network observations without third-party dependencies."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import platform
import re
import socket
import statistics
import subprocess
import time
from zoneinfo import ZoneInfo

FIELDS = ("timestamp", "label", "host", "method", "port", "status", "latency_ms", "detail")
VALID_STATUS = {"ok", "timeout", "error"}
HOSTNAME = re.compile(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")
PING_RTT = re.compile(r"time\s*(=|<)\s*(\d+(?:\.\d+)?)\s*ms", re.I)


@dataclass(frozen=True)
class Target:
    label: str
    host: str
    method: str
    port: int | None = None


@dataclass(frozen=True)
class Settings:
    targets: tuple[Target, ...]
    interval: float
    timeout: float
    timezone_name: str
    peak_start: int
    peak_end: int


def valid_host(value: str) -> bool:
    try:
        addr = ipaddress.ip_address(value)
        return not addr.is_unspecified and not addr.is_multicast
    except ValueError:
        return bool(HOSTNAME.fullmatch(value)) and all(
            part and len(part) <= 63 and not part.startswith("-") and not part.endswith("-")
            for part in value.split(".")
        )


def load_config(path: Path) -> Settings:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("config must be a JSON object")
    entries = data.get("targets", [])
    if not isinstance(entries, list) or not 1 <= len(entries) <= 20:
        raise ValueError("configure 1–20 targets")
    targets = []
    labels = set()
    for row in entries:
        if not isinstance(row, dict):
            raise ValueError("each target must be an object")
        label = row.get("label")
        host = row.get("host")
        method = row.get("method", "icmp")
        port = row.get("port")
        if not isinstance(label, str) or not label.strip() or len(label) > 80 or any(
            ord(ch) < 32 for ch in label
        ) or label in labels:
            raise ValueError("labels must be unique and contain 1–80 printable characters")
        if not isinstance(host, str) or not valid_host(host):
            raise ValueError(f"{label}: invalid host (use a hostname or IP, not a URL)")
        if method not in ("tcp", "icmp"):
            raise ValueError(f"{label}: method must be tcp or icmp")
        if method == "tcp" and (type(port) is not int or not 1 <= port <= 65535):
            raise ValueError(f"{label}: TCP requires a port 1–65535")
        if method == "icmp" and port is not None:
            raise ValueError(f"{label}: ICMP does not use a port")
        targets.append(Target(label, host, method, port))
        labels.add(label)
    interval = float(data.get("interval_seconds", 30))
    timeout = float(data.get("timeout_seconds", 3))
    if not math.isfinite(interval) or not 5 <= interval <= 3600:
        raise ValueError("interval_seconds must be 5–3600")
    if not math.isfinite(timeout) or not 0.2 <= timeout <= 15:
        raise ValueError("timeout_seconds must be 0.2–15")
    tz = data.get("timezone", "Asia/Shanghai")
    ZoneInfo(tz)
    start, end = data.get("peak_hours", [20, 22])
    if type(start) is not int or type(end) is not int or not (0 <= start < 24 and 0 <= end < 24) or start == end:
        raise ValueError("peak_hours must be two different hours from 0 to 23")
    return Settings(tuple(targets), interval, timeout, tz, start, end)


def row(target: Target, status: str, latency: float | None, detail: str = "") -> dict:
    return dict(zip(FIELDS, (
        datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        target.label, target.host, target.method, target.port or "",
        status, "" if latency is None else f"{latency:.3f}", detail,
    )))


def probe_tcp(target: Target, timeout: float) -> dict:
    # DNS runs before socket connection; DNS duration is included.
    start = time.perf_counter()
    try:
        with socket.create_connection((target.host, target.port), timeout=timeout):
            return row(target, "ok", (time.perf_counter() - start) * 1000)
    except TimeoutError:
        return row(target, "timeout", None, "TCP connection timeout")
    except OSError as exc:
        return row(target, "error", None, type(exc).__name__)


def ping_command(target: Target, timeout: float, system: str) -> list[str]:
    # Validate once more here so callers importing this function cannot inject flags.
    if not valid_host(target.host):
        raise ValueError("invalid ping destination")
    if system == "Darwin":
        binary = "ping6" if ":" in target.host else "ping"
        return [binary, "-n", "-c", "1", "-W", str(math.ceil(timeout * 1000)), target.host]
    if system == "Linux":
        return ["ping", "-n", "-c", "1", "-W", str(math.ceil(timeout)), target.host]
    raise ValueError("ICMP requires Linux or macOS ping; use TCP on other platforms")


def probe_icmp(target: Target, timeout: float) -> dict:
    try:
        command = ping_command(target, timeout, platform.system())
        result = subprocess.run(command, capture_output=True, text=True, errors="replace",
                                timeout=timeout + 1, env={**os.environ, "LC_ALL": "C"})
    except subprocess.TimeoutExpired:
        return row(target, "error", None, "ping process timed out; reply unknown")
    except (OSError, ValueError) as exc:
        return row(target, "error", None, type(exc).__name__ + ": ping unavailable")
    match = PING_RTT.search(result.stdout)
    if result.returncode == 0 and match:
        # "<1 ms" is an upper bound, not an exact RTT; use and flag the bound.
        return row(target, "ok", float(match.group(2)),
                   "RTT upper bound" if match.group(1) == "<" else "")
    if result.returncode != 0 and re.search(r"(?:100(?:\.0+)?% packet loss|Request timeout|no answer)", result.stdout, re.I):
        return row(target, "timeout", None, "no ICMP reply")
    return row(target, "error", None, "ping failed or output unrecognized")


def probe(target: Target, timeout: float) -> dict:
    return probe_tcp(target, timeout) if target.method == "tcp" else probe_icmp(target, timeout)


def append_rows(path: Path, observations: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size:
        with path.open(newline="", encoding="utf-8") as f:
            if tuple(next(csv.reader(f), ())) != FIELDS:
                raise ValueError("existing CSV schema differs")
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            writer.writeheader()
        writer.writerows(observations)
        f.flush()
        os.fsync(f.fileno())


def read_rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if tuple(reader.fieldnames or []) != FIELDS:
            raise ValueError("CSV schema differs")
        records = []
        for line, raw in enumerate(reader, 2):
            try:
                stamp = datetime.fromisoformat(raw["timestamp"])
                if stamp.tzinfo is None or raw["status"] not in VALID_STATUS:
                    raise ValueError("timestamp or status invalid")
                latency = float(raw["latency_ms"]) if raw["status"] == "ok" else None
                if latency is not None and (not math.isfinite(latency) or latency < 0):
                    raise ValueError("invalid RTT")
                if raw["method"] not in ("icmp", "tcp"):
                    raise ValueError("invalid probe type")
                records.append({**raw, "time": stamp, "rtt": latency})
            except (TypeError, KeyError, ValueError) as exc:
                raise ValueError(f"invalid CSV row {line}: {exc}") from exc
    return sorted(records, key=lambda r: r["time"])


def percentile(xs: list[float], pct: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    rank = (len(s) - 1) * pct / 100
    index = math.floor(rank)
    return s[index] + (s[min(index+1, len(s)-1)] - s[index]) * (rank-index)


def in_peak(stamp: datetime, config: Settings) -> bool:
    hour = stamp.astimezone(ZoneInfo(config.timezone_name)).hour
    a, b = config.peak_start, config.peak_end
    return a <= hour < b if a < b else hour >= a or hour < b


def metrics(rows: list[dict], max_gap_s: float) -> dict:
    rows = sorted(rows, key=lambda r:r["time"])
    rtts = [r["rtt"] for r in rows if r["status"] == "ok"]
    timeouts = sum(r["status"] == "timeout" for r in rows)
    errors = sum(r["status"] == "error" for r in rows)
    # Errors are kept separate from no replies; do not mislabel DNS/permissions as packet loss.
    eligible = len(rtts) + timeouts
    jitter = [abs(a["rtt"] - b["rtt"]) for a,b in zip(rows, rows[1:])
              if a["rtt"] is not None and b["rtt"] is not None
              and 0 < (b["time"] - a["time"]).total_seconds() <= max_gap_s]
    longest = run = 0
    prior = None
    for r in rows:
        if prior is not None and (r["time"]-prior).total_seconds() > max_gap_s:
            run = 0
        run = run+1 if r["status"] == "timeout" else 0
        longest = max(longest, run)
        prior = r["time"]
    return {
        "samples": len(rows), "ok": len(rtts), "timeout": timeouts, "error": errors,
        "timeout_rate": 100 * timeouts / eligible if eligible else None,
        "avg": statistics.fmean(rtts) if rtts else None,
        "p50": percentile(rtts, 50), "p95": percentile(rtts, 95),
        "max": max(rtts) if rtts else None,
        "jitter": statistics.fmean(jitter) if jitter else None, "longest_timeout_run": longest,
    }


def group_rows(records: list[dict], config: Settings) -> list[tuple[tuple, list, dict, dict, dict]]:
    groups: dict[tuple, list] = {}
    for r in records:
        key = (r["label"], r["host"], r["method"], r["port"])
        groups.setdefault(key, []).append(r)
    result=[]
    for key, group in sorted(groups.items()):
        peak = [x for x in group if in_peak(x["time"], config)]
        off = [x for x in group if not in_peak(x["time"], config)]
        gap = config.interval * 2.5 + config.timeout + 1
        result.append((key, group, metrics(group, gap), metrics(peak, gap), metrics(off, gap)))
    return result
