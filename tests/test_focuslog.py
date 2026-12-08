"""Tests for focuslog. Run with: python -m unittest discover -s tests -v"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from focuslog.core import (  # noqa: E402
    KIND_FOCUS,
    KIND_LONG_BREAK,
    KIND_SHORT_BREAK,
    Interval,
    Session,
    SessionStore,
    build_plan,
    compute_stats,
    export_csv,
    format_clock,
    format_minutes,
    plan_total_minutes,
    sessions_on,
    sessions_since,
)
from focuslog.cli import build_parser, main, run_interval, run_plan  # noqa: E402


def make_session(day: date, minutes: float = 25.0, task: str = "study",
                 kind: str = KIND_FOCUS, completed: bool = True) -> Session:
    started = datetime(day.year, day.month, day.day, 9, 0, 0)
    ended = started + timedelta(minutes=minutes)
    return Session(started.isoformat(timespec="seconds"),
                   ended.isoformat(timespec="seconds"),
                   planned_minutes=minutes, actual_minutes=minutes,
                   kind=kind, task=task, completed=completed)


class TestBuildPlan(unittest.TestCase):
    def test_default_plan(self):
        plan = build_plan("revise")
        kinds = [i.kind for i in plan]
        self.assertEqual(kinds, [KIND_FOCUS, KIND_SHORT_BREAK,
                                 KIND_FOCUS, KIND_SHORT_BREAK,
                                 KIND_FOCUS, KIND_SHORT_BREAK,
                                 KIND_FOCUS, KIND_LONG_BREAK])
        self.assertEqual(plan[0].task, "revise")
        self.assertEqual(plan_total_minutes(plan), 25 * 4 + 5 * 3 + 15)

    def test_single_cycle_has_only_long_break(self):
        plan = build_plan(cycles=1, work=10, short_break=2, long_break=8)
        self.assertEqual([(i.kind, i.minutes) for i in plan],
                         [(KIND_FOCUS, 10), (KIND_LONG_BREAK, 8)])

    def test_zero_breaks_omitted(self):
        plan = build_plan(cycles=2, work=10, short_break=0, long_break=0)
        self.assertEqual([i.kind for i in plan], [KIND_FOCUS, KIND_FOCUS])

    def test_invalid_inputs(self):
        for kwargs in ({"work": 0}, {"work": -5}, {"short_break": -1},
                       {"long_break": -1}, {"cycles": 0}):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                build_plan(**kwargs)


class TestSessionStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SessionStore(Path(self.tmp.name) / "sessions.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_loads_empty(self):
        self.assertEqual(self.store.load(), [])

    def test_round_trip(self):
        started = datetime(2026, 12, 8, 9, 0, 0)
        ended = datetime(2026, 12, 8, 9, 25, 0)
        session = self.store.record(started, ended, KIND_FOCUS, 25, "study")
        self.assertEqual(session.actual_minutes, 25.0)
        self.assertTrue(session.completed)
        loaded = self.store.load()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].to_dict(), session.to_dict())

    def test_interrupted_session_records_actual_minutes(self):
        started = datetime(2026, 12, 8, 9, 0, 0)
        ended = datetime(2026, 12, 8, 9, 12, 30)
        session = self.store.record(started, ended, KIND_FOCUS, 25,
                                    "study", completed=False)
        self.assertEqual(session.actual_minutes, 12.5)
        self.assertFalse(session.completed)

    def test_corrupt_line_is_skipped_not_fatal(self):
        self.store.path.write_text(
            '{"started": "bad"\n'
            + json.dumps(make_session(date(2026, 12, 8)).to_dict()) + "\n",
            encoding="utf-8")
        self.assertEqual(len(self.store.load()), 1)


class TestStats(unittest.TestCase):
    def test_empty_stats(self):
        stats = compute_stats([], today=date(2026, 12, 8))
        self.assertEqual(stats.focus_sessions, 0)
        self.assertEqual(stats.current_streak_days, 0)
        self.assertEqual(stats.longest_streak_days, 0)

    def test_aggregation_and_breaks(self):
        sessions = [
            make_session(date(2026, 12, 8), 25, "study"),
            make_session(date(2026, 12, 8), 25, "code", completed=False),
            make_session(date(2026, 12, 8), 5, "", KIND_SHORT_BREAK),
        ]
        stats = compute_stats(sessions, today=date(2026, 12, 8))
        self.assertEqual(stats.focus_sessions, 2)
        self.assertEqual(stats.completed_focus_sessions, 1)
        self.assertEqual(stats.interrupted_focus_sessions, 1)
        self.assertEqual(stats.focus_minutes, 50.0)
        self.assertEqual(stats.break_minutes, 5.0)
        self.assertEqual(stats.minutes_by_task, {"study": 25.0, "code": 25.0})
        self.assertEqual(stats.days_active, 1)
        self.assertEqual(stats.current_streak_days, 1)

    def test_streaks_with_gap(self):
        sessions = [make_session(d) for d in (
            date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3),
            date(2026, 12, 5), date(2026, 12, 6), date(2026, 12, 7),
            date(2026, 12, 8))]
        stats = compute_stats(sessions, today=date(2026, 12, 8))
        self.assertEqual(stats.longest_streak_days, 4)  # Dec 5–8
        self.assertEqual(stats.current_streak_days, 4)

    def test_streak_not_broken_by_today_yet(self):
        # Last session yesterday; today has none yet — streak still counts.
        sessions = [make_session(date(2026, 12, 7)),
                    make_session(date(2026, 12, 6))]
        stats = compute_stats(sessions, today=date(2026, 12, 8))
        self.assertEqual(stats.current_streak_days, 2)
        self.assertEqual(stats.longest_streak_days, 2)

    def test_streak_broken_by_missed_day(self):
        sessions = [make_session(date(2026, 12, 5)),
                    make_session(date(2026, 12, 8))]
        stats = compute_stats(sessions, today=date(2026, 12, 8))
        self.assertEqual(stats.current_streak_days, 1)
        self.assertEqual(stats.longest_streak_days, 1)

    def test_filters(self):
        sessions = [make_session(date(2026, 12, 7)),
                    make_session(date(2026, 12, 8))]
        self.assertEqual(len(sessions_on(sessions, date(2026, 12, 8))), 1)
        self.assertEqual(len(sessions_since(sessions, date(2026, 12, 8))), 1)


class TestFormatting(unittest.TestCase):
    def test_format_minutes(self):
        self.assertEqual(format_minutes(25), "25m")
        self.assertEqual(format_minutes(125), "2h 05m")
        self.assertEqual(format_minutes(12.5), "12m 30s")
        self.assertEqual(format_minutes(0), "0m")

    def test_format_clock(self):
        self.assertEqual(format_clock(1500), "25:00")
        self.assertEqual(format_clock(65), "01:05")
        self.assertEqual(format_clock(3661), "1:01:01")
        self.assertEqual(format_clock(0), "00:00")


class TestExport(unittest.TestCase):
    def test_csv_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.csv"
            sessions = [make_session(date(2026, 12, 8), 25, "study"),
                        make_session(date(2026, 12, 8), 5, "",
                                     KIND_SHORT_BREAK)]
            self.assertEqual(export_csv(sessions, out), 2)
            rows = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(rows), 3)  # header + 2
            self.assertTrue(rows[0].startswith("started,ended,kind"))
            self.assertIn("study", rows[1])
            self.assertIn("short-break", rows[2])


class TestTimer(unittest.TestCase):
    def test_run_interval_completes_with_fake_sleep(self):
        # Fake sleep that advances a fake clock instantly.
        now = [0.0]

        def fake_sleep(seconds):
            now[0] += seconds

        import focuslog.cli as cli
        real_monotonic = cli.time.monotonic
        cli.time.monotonic = lambda: now[0]
        try:
            self.assertTrue(run_interval(0.02, "Test", sleep=fake_sleep))
        finally:
            cli.time.monotonic = real_monotonic

    def test_run_plan_logs_all_intervals_with_fake_sleep(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / "sessions.jsonl")

            import focuslog.cli as cli
            real_monotonic = cli.time.monotonic
            counter = [0.0]
            cli.time.monotonic = lambda: counter[0]

            def advancing_sleep(seconds):
                counter[0] += seconds

            try:
                done = run_plan(store, "study", work=0.01, short_break=0.01,
                                long_break=0.01, cycles=2,
                                sleep=advancing_sleep)
            finally:
                cli.time.monotonic = real_monotonic
            # 2 cycles = focus, short break, focus, long break
            self.assertEqual(done, 4)
            sessions = store.load()
            self.assertEqual(len(sessions), 4)
            self.assertEqual(
                [s.kind for s in sessions],
                [KIND_FOCUS, KIND_SHORT_BREAK, KIND_FOCUS, KIND_LONG_BREAK])
            self.assertTrue(all(s.completed for s in sessions))


class TestCLIEndToEnd(unittest.TestCase):
    """Drive the real CLI as a subprocess against a temp db."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "sessions.jsonl")
        self.root = Path(__file__).resolve().parent.parent

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.root)
        return subprocess.run(
            [sys.executable, "-m", "focuslog", "--db", self.db, *args],
            capture_output=True, text=True, cwd=self.root, env=env)

    def test_log_stats_list_export_flow(self):
        r = self.run_cli("log", "write report", "-m", "25")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("logged 25m", r.stdout)

        r = self.run_cli("stats", "today")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("focus sessions: 1 completed", r.stdout)
        self.assertIn("write report", r.stdout)

        r = self.run_cli("stats", "today", "--json")
        data = json.loads(r.stdout)
        self.assertEqual(data["focus_sessions"], 1)
        self.assertEqual(data["focus_minutes"], 25.0)
        self.assertEqual(data["current_streak_days"], 1)

        r = self.run_cli("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("write report", r.stdout)

        out = Path(self.tmp.name) / "export.csv"
        r = self.run_cli("export", str(out))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(out.exists())
        self.assertIn("write report", out.read_text(encoding="utf-8"))

    def test_start_rejects_bad_durations(self):
        r = self.run_cli("start", "-w", "0")
        self.assertEqual(r.returncode, 2)
        self.assertIn("work minutes must be positive", r.stderr)

    def test_empty_stats_message(self):
        r = self.run_cli("stats", "today")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("focus sessions: 0 completed", r.stdout)

    def test_parser_defaults(self):
        args = build_parser().parse_args(["--db", "x.jsonl", "start", "t"])
        self.assertEqual(args.work, 25)
        self.assertEqual(args.short_break, 5)
        self.assertEqual(args.long_break, 15)
        self.assertEqual(args.cycles, 4)


if __name__ == "__main__":
    unittest.main()
