"""Command-line interface for focuslog.

``focus start [TASK]`` runs a Pomodoro set (focus blocks with breaks) and
logs every interval. ``Ctrl-C`` mid-interval logs it as interrupted with
the minutes actually worked — the session is never lost.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import __version__
from .core import (
    DEFAULT_CYCLES,
    DEFAULT_LONG_BREAK_MINUTES,
    DEFAULT_SHORT_BREAK_MINUTES,
    DEFAULT_WORK_MINUTES,
    KIND_FOCUS,
    SessionStore,
    build_plan,
    compute_stats,
    default_db_path,
    export_csv,
    format_clock,
    format_minutes,
    plan_total_minutes,
    sessions_on,
    sessions_since,
)


def _bell() -> None:
    sys.stdout.write("\a")
    sys.stdout.flush()


def run_interval(minutes: float, label: str,
                 sleep: callable = time.sleep) -> bool:
    """Count down ``minutes`` printing a live MM:SS clock.

    Returns True when the interval ran to completion, False when it was
    interrupted (KeyboardInterrupt). ``sleep`` is injectable so tests can
    run the timer without waiting.
    """
    total = minutes * 60.0
    started_at = time.monotonic()
    try:
        while True:
            remaining = total - (time.monotonic() - started_at)
            # A sub-50 ms residue is finished: without this, floating-point
            # rounding can leave `remaining` a tiny positive number forever
            # while the clock no longer advances by that amount.
            if remaining <= 0.05:
                break
            sys.stdout.write(f"\r{label}: {format_clock(remaining)} remaining")
            sys.stdout.flush()
            sleep(min(1.0, remaining))
    except KeyboardInterrupt:
        sys.stdout.write("\n")
        return False
    sys.stdout.write(f"\r{label}: done ({format_minutes(minutes)})" + " " * 10 + "\n")
    return True


def run_plan(store: SessionStore, task: str, work: float, short_break: float,
             long_break: float, cycles: int,
             sleep: callable = time.sleep) -> int:
    """Run a full Pomodoro set, logging each interval. Returns sessions done."""
    plan = build_plan(task, work, short_break, long_break, cycles)
    print(f"Starting {cycles} focus session(s) — {format_minutes(work)} each, "
          f"total {format_minutes(plan_total_minutes(plan))} "
          f"including breaks. Ctrl-C stops the current interval.\n")
    done = 0
    for interval in plan:
        started = datetime.now()
        completed = run_interval(interval.minutes, interval.label(), sleep)
        ended = datetime.now()
        store.record(started, ended, interval.kind, interval.minutes,
                     task if interval.kind == KIND_FOCUS else "",
                     completed=completed)
        _bell()
        if completed:
            done += 1
            print(f"  logged: {interval.label()} — "
                  f"{format_minutes(interval.minutes)}")
        else:
            actual = (ended - started).total_seconds() / 60.0
            print(f"  interrupted after {format_minutes(actual)} — "
                  f"logged as an interrupted session.")
            break
        print()
    print(f"Set finished: {done} interval(s) logged.")
    return done


def cmd_start(args: argparse.Namespace) -> int:
    store = SessionStore(args.db)
    try:
        run_plan(store, args.task or "", args.work,
                 args.short_break, args.long_break, args.cycles)
        return 0
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def cmd_log(args: argparse.Namespace) -> int:
    """Record a focus session that already happened (no timer)."""
    store = SessionStore(args.db)
    ended = datetime.now()
    started = ended - timedelta(minutes=args.minutes)
    session = store.record(started, ended, KIND_FOCUS, args.minutes,
                           args.task or "", completed=True)
    print(f"logged {format_minutes(args.minutes)} of focus on "
          f"'{session.task or 'untitled'}' ({session.started[:10]})")
    return 0


def _print_stats(stats, title: str) -> None:
    print(title)
    print(f"  focus sessions: {stats.completed_focus_sessions} completed"
          + (f" (+{stats.interrupted_focus_sessions} interrupted)"
             if stats.interrupted_focus_sessions else ""))
    print(f"  focus time:     {format_minutes(stats.focus_minutes)} "
          f"({stats.focus_minutes:.0f} min)")
    print(f"  break time:     {format_minutes(stats.break_minutes)}")
    print(f"  days active:    {stats.days_active}")
    print(f"  current streak: {stats.current_streak_days} day(s)")
    print(f"  longest streak: {stats.longest_streak_days} day(s)")
    if stats.minutes_by_task:
        print("  by task:")
        for task, minutes in stats.minutes_by_task.items():
            print(f"    {format_minutes(minutes):>8}  {task}")


def cmd_stats(args: argparse.Namespace) -> int:
    store = SessionStore(args.db)
    sessions = store.load()
    if args.period == "today":
        sessions = sessions_on(sessions, date.today())
        title = f"Today ({date.today().isoformat()}):"
    elif args.period == "week":
        sessions = sessions_since(sessions, date.today() - timedelta(days=6))
        title = "Last 7 days:"
    else:
        title = "All time:"
    stats = compute_stats(sessions)
    if args.json:
        print(json.dumps(stats.to_dict(), indent=2))
    else:
        _print_stats(stats, title)
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    store = SessionStore(args.db)
    sessions = store.load()
    sessions.sort(key=lambda s: s.started)
    if args.limit:
        sessions = sessions[-args.limit:]
    if not sessions:
        print("No sessions logged yet. Run `focus start` to begin.")
        return 0
    for session in sessions:
        mark = "✓" if session.completed else "✗ interrupted"
        print(f"{session.started[:16]}  {session.kind:<11} "
              f"{format_minutes(session.actual_minutes):>8}  "
              f"{session.task or '-':<30} {mark}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    store = SessionStore(args.db)
    count = export_csv(store.load(), args.output)
    print(f"exported {count} session(s) to {args.output}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="focus",
        description="Pomodoro focus timer with session logging and stats.")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    parser.add_argument("--db", type=Path, default=None,
                        help="session file (default: %(default)s)"
                        .replace("%(default)s", str(default_db_path())))
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="run a Pomodoro set")
    p_start.add_argument("task", nargs="?", default="",
                         help="what you are focusing on")
    p_start.add_argument("-w", "--work", type=float, default=DEFAULT_WORK_MINUTES,
                         help=f"focus minutes per session (default {DEFAULT_WORK_MINUTES})")
    p_start.add_argument("-s", "--short-break", type=float,
                         default=DEFAULT_SHORT_BREAK_MINUTES,
                         help=f"short break minutes (default {DEFAULT_SHORT_BREAK_MINUTES})")
    p_start.add_argument("-l", "--long-break", type=float,
                         default=DEFAULT_LONG_BREAK_MINUTES,
                         help=f"long break minutes (default {DEFAULT_LONG_BREAK_MINUTES})")
    p_start.add_argument("-c", "--cycles", type=int, default=DEFAULT_CYCLES,
                         help=f"focus sessions per set (default {DEFAULT_CYCLES})")
    p_start.set_defaults(func=cmd_start)

    p_log = sub.add_parser("log", help="record a focus session already done")
    p_log.add_argument("task", nargs="?", default="")
    p_log.add_argument("-m", "--minutes", type=float, required=True,
                       help="minutes actually spent focusing")
    p_log.set_defaults(func=cmd_log)

    p_stats = sub.add_parser("stats", help="show focus stats")
    p_stats.add_argument("period", nargs="?", choices=["today", "week", "all"],
                         default="today", help="period (default: today)")
    p_stats.add_argument("--json", action="store_true",
                         help="print stats as JSON")
    p_stats.set_defaults(func=cmd_stats)

    p_list = sub.add_parser("list", help="list recent sessions")
    p_list.add_argument("-n", "--limit", type=int, default=20,
                        help="how many recent sessions to show (default 20)")
    p_list.set_defaults(func=cmd_list)

    p_export = sub.add_parser("export", help="export sessions to CSV")
    p_export.add_argument("output", type=Path, help="CSV file to write")
    p_export.set_defaults(func=cmd_export)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
