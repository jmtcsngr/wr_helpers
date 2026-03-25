#!/usr/bin/env python3
"""
wr_long_jobs.py – Report on long-running wr jobs.

Usage:
    python3 wr_long_jobs.py [--min-hours N] [--outlier-factor X]

Options:
    --min-hours N        Flag individual jobs running longer than N hours (default: 24)
    --outlier-factor X   Flag jobs whose runtime exceeds X * median of their rep_grp (default: 3.0)
    --no-colour          Disable coloured terminal output
"""

import argparse
import json
import os
import subprocess
import sys
import time
from collections import defaultdict
from statistics import median

# ── Colour helpers ────────────────────────────────────────────────────────────

RESET  = "\033[0m"
BOLD   = "\033[1m"
RED    = "\033[31m"
YELLOW = "\033[33m"
CYAN   = "\033[36m"
GREEN  = "\033[32m"

USE_COLOUR = True


def c(text, *codes):
    if not USE_COLOUR:
        return text
    return "".join(codes) + str(text) + RESET


# ── Fetch running jobs from wr ────────────────────────────────────────────────

def get_running_jobs() -> list[dict]:
    """
    Call `wr status --output json` and return only the running jobs.
    Falls back gracefully if wr is not on PATH.
    """
    cmd = ["wr", "status", "--running", "--limit=0", "--output", "json"]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=True,
        )
    except FileNotFoundError:
        sys.exit(
            "ERROR: 'wr' executable not found. "
            "Make sure wr is on your PATH and the manager is running."
        )
    except subprocess.CalledProcessError as exc:
        sys.exit(f"ERROR: wr status failed:\n{exc.stderr.strip()}")

    raw = result.stdout.strip()
    if not raw or raw == "null":
        return []

    try:
        jobs = json.loads(raw)
    except json.JSONDecodeError as exc:
        sys.exit(f"ERROR: Could not parse wr output as JSON: {exc}")

    # wr returns either a list or a single object
    if isinstance(jobs, dict):
        jobs = [jobs]

    return jobs


# ── Runtime helpers ───────────────────────────────────────────────────────────

_EPOCH_ZERO = -62135596800  # wr uses this sentinel for "not set"


def walltime_seconds(job: dict) -> float:
    """
    Return the current wall-clock runtime in seconds.

    wr populates 'Walltime' (in nanoseconds) for running jobs, but it may lag
    slightly. We prefer computing it from 'Started' when available.
    """
    started = job.get("Started", _EPOCH_ZERO)
    if started and started != _EPOCH_ZERO:
        return time.time() - started

    walltime_ns = job.get("Walltime", 0)
    if walltime_ns:
        return walltime_ns / 1e9

    return 0.0


def fmt_duration(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s   = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m}m {s:02d}s"


def fmt_cmd(cmd: str, width: int = 80) -> str:
    return cmd if len(cmd) <= width else cmd[: width - 3] + "..."


# ── Analysis ──────────────────────────────────────────────────────────────────

def analyse(jobs: list[dict], min_hours: float, outlier_factor: float):
    now = time.time()
    min_seconds = min_hours * 3600

    # Attach runtime to every job
    for job in jobs:
        job["_runtime"] = walltime_seconds(job)
        job["_rep_grp"] = job.get("RepGroup") or "(no rep_grp)"

    # ── Section 1: jobs exceeding the absolute threshold ─────────────────────
    long_jobs = [j for j in jobs if j["_runtime"] >= min_seconds]
    long_jobs.sort(key=lambda j: j["_runtime"], reverse=True)

    # ── Section 2: per-rep_grp outliers ──────────────────────────────────────
    by_grp: dict[str, list[dict]] = defaultdict(list)
    for j in jobs:
        by_grp[j["_rep_grp"]].append(j)

    outliers: list[tuple[dict, float, float]] = []   # (job, runtime, median_rt)
    for grp, grp_jobs in by_grp.items():
        if len(grp_jobs) < 2:
            continue  # can't compute meaningful outliers from a single job
        runtimes = [j["_runtime"] for j in grp_jobs]
        med = median(runtimes)
        if med == 0:
            continue
        for job in grp_jobs:
            ratio = job["_runtime"] / med
            if ratio >= outlier_factor:
                outliers.append((job, job["_runtime"], med))

    outliers.sort(key=lambda t: t[1] / t[2], reverse=True)

    return long_jobs, outliers, by_grp


# ── Reporting ─────────────────────────────────────────────────────────────────

def print_separator(char="─", width=90):
    print(char * width)


def report(jobs, long_jobs, outliers, by_grp, min_hours, outlier_factor):
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    total   = len(jobs)

    print()
    print(c(f"  wr Long-Running Job Report  –  {now_str}", BOLD, CYAN))
    print_separator("═")
    print(f"  Total running jobs : {c(total, BOLD)}")
    print(f"  Absolute threshold : {c(f'{min_hours}h', BOLD)}")
    print(f"  Outlier factor     : {c(f'{outlier_factor}×', BOLD)} median of rep_grp")
    print()

    # ── Section 1 ─────────────────────────────────────────────────────────────
    print(c(f"  1.  Jobs running longer than {min_hours}h  ({len(long_jobs)} found)", BOLD))
    print_separator()

    if not long_jobs:
        print(c("  ✓  None.", GREEN))
    else:
        hdr = f"  {'RUNTIME':<14} {'REP_GRP':<30} {'HOST':<20} CMD"
        print(c(hdr, BOLD))
        print_separator("-")
        for job in long_jobs:
            rt    = job["_runtime"]
            grp   = job["_rep_grp"]
            host  = job.get("Host") or "—"
            cmd   = fmt_cmd(job.get("Cmd", ""), 60)
            colour = RED if rt >= 48 * 3600 else YELLOW
            print(f"  {c(f'{fmt_duration(rt):<14}', colour)} {grp:<30} {host:<20} {cmd}")

    print()

    # ── Section 2 ─────────────────────────────────────────────────────────────
    print(c(f"  2.  Per-rep_grp outliers  ({len(outliers)} found)", BOLD))
    print_separator()

    if not outliers:
        print(c("  ✓  None.", GREEN))
    else:
        hdr = f"  {'RUNTIME':<14} {'MEDIAN':<14} {'RATIO':>6}  {'REP_GRP':<30} CMD"
        print(c(hdr, BOLD))
        print_separator("-")
        for job, rt, med in outliers:
            ratio     = rt / med
            cmd       = fmt_cmd(job.get("Cmd", ""), 50)
            grp       = job["_rep_grp"]
            rt_str    = f"{fmt_duration(rt):<14}"
            ratio_str = f"{ratio:.1f}x"
            ratio_str = f"{ratio_str:>6}"
            print(
                f"  {c(rt_str, YELLOW)}"
                f" {fmt_duration(med):<14}"
                f" {c(ratio_str, RED)}"
                f"  {grp:<30} {cmd}"
            )

    print()

    # ── Section 3: rep_grp summary ────────────────────────────────────────────
    print(c("  3.  rep_grp summary", BOLD))
    print_separator()

    if not by_grp:
        print("  (no running jobs)")
    else:
        hdr = f"  {'REP_GRP':<35} {'JOBS':>5}  {'MIN':<14} {'MEDIAN':<14} {'MAX':<14}"
        print(c(hdr, BOLD))
        print_separator("-")
        rows = []
        for grp, grp_jobs in by_grp.items():
            rts = sorted(j["_runtime"] for j in grp_jobs)
            rows.append((grp, len(grp_jobs), rts[0], median(rts), rts[-1]))
        rows.sort(key=lambda r: r[4], reverse=True)  # sort by max runtime
        for grp, count, mn, med, mx in rows:
            print(
                f"  {grp:<35} {count:>5}"
                f"  {fmt_duration(mn):<14}"
                f" {fmt_duration(med):<14}"
                f" {fmt_duration(mx):<14}"
            )

    print()
    print_separator("═")
    print()


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    global USE_COLOUR

    parser = argparse.ArgumentParser(
        description="Report on long-running wr jobs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--min-hours", type=float, default=24,
        metavar="N",
        help="Flag jobs running longer than N hours (default: 24)",
    )
    parser.add_argument(
        "--outlier-factor", type=float, default=3.0,
        metavar="X",
        help="Flag jobs whose runtime exceeds X × median of their rep_grp (default: 3.0)",
    )
    parser.add_argument(
        "--no-colour", action="store_true",
        help="Disable coloured terminal output",
    )
    parser.add_argument(
        "--json-file", metavar="FILE",
        help="Read jobs from a JSON file instead of querying wr (for testing)",
    )

    args = parser.parse_args()

    if args.no_colour or not sys.stdout.isatty():
        USE_COLOUR = False

    # Fetch jobs
    if args.json_file:
        with open(args.json_file) as fh:
            jobs = json.load(fh)
        if isinstance(jobs, dict):
            jobs = [jobs]
    else:
        jobs = get_running_jobs()

    if not jobs:
        print("No running jobs found.")
        return

    long_jobs, outliers, by_grp = analyse(jobs, args.min_hours, args.outlier_factor)
    report(jobs, long_jobs, outliers, by_grp, args.min_hours, args.outlier_factor)


if __name__ == "__main__":
    main()
