"""CLI entry points. One collector per CSV; run only against authorized targets."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import time
from . import __version__
from .core import append_rows, group_rows, load_config, probe, read_rows
from .report import fmt, render


def main(argv=None):
    parser = argparse.ArgumentParser(description="RoutePulse network quality monitor")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("collect", help="sample configured targets")
    run.add_argument("--config", type=Path, required=True)
    run.add_argument("--csv", type=Path, default=Path("data/observations.csv"))
    run.add_argument("--rounds", type=int, default=0, help="0 = until Ctrl+C")
    report = sub.add_parser("report", help="create an offline HTML report")
    report.add_argument("--config", type=Path, required=True)
    report.add_argument("--csv", type=Path, default=Path("data/observations.csv"))
    report.add_argument("--output", type=Path, default=Path("data/report.html"))
    report.add_argument("--hours", type=float, default=24, help="0 = all data")
    args = parser.parse_args(argv)
    try:
        config=load_config(args.config)
        if args.command == "collect":
            if args.rounds < 0: raise ValueError("rounds cannot be negative")
            count = 0
            with ThreadPoolExecutor(max_workers=min(len(config.targets), 8)) as pool:
                while args.rounds == 0 or count < args.rounds:
                    started=time.monotonic()
                    samples=list(pool.map(lambda t:probe(t, config.timeout), config.targets))
                    append_rows(args.csv, samples)
                    for r in samples:
                        print(f"{r['timestamp']} {r['label']}: {r['status']} {r['latency_ms']} {r['detail']}", flush=True)
                    count += 1
                    if args.rounds and count >= args.rounds: break
                    time.sleep(max(0, config.interval-(time.monotonic()-started)))
            return 0
        if not 0 <= args.hours < 1e7: raise ValueError("hours must be 0–9999999")
        if args.csv.resolve() == args.output.resolve(): raise ValueError("report and CSV cannot be the same file")
        rows=read_rows(args.csv)
        if args.hours:
            cutoff=datetime.now(timezone.utc)-timedelta(hours=args.hours)
            rows=[r for r in rows if r["time"]>=cutoff]
        render(rows,config,args.output)
        for key,_,summary,_,_ in group_rows(rows,config):
            print(f"{key[0]}: {summary['samples']} samples, avg {fmt(summary['avg'])} ms, "
                  f"p95 {fmt(summary['p95'])} ms, timeout {fmt(summary['timeout_rate'])}%, errors {summary['error']}")
        print(f"Report: {args.output} ({len(rows)} observations)")
        return 0
    except KeyboardInterrupt:
        print("\nStopped; completed rounds saved.", file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError, TypeError) as err:
        print(f"RoutePulse: {err}", file=sys.stderr)
        return 2
