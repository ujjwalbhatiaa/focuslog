"""Core logic for focuslog: session storage, Pomodoro plans, stats.

Everything here is pure and testable — no sleeps, no prints, no I/O beyond
the JSONL session file. The timer loop lives in :mod:`focuslog.cli` and
drives this module through the small ``sleep`` / ``tick`` hooks.
"""

from __future__ import annotations

import csv
import json
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_WORK_MINUTES = 25
DEFAULT_SHORT_BREAK_MINUTES = 5
DEFAULT_LONG_BREAK_MINUTES = 15
DEFAULT_CYCLES = 4  # a long break follows every 4th focus session

KIND_FOCUS = "focus"
KIND_SHORT_BREAK = "short-break"
KIND_LONG_BREAK = "long-break"


def default_db_path() -> Path:
    """Where sessions live unless ``--db`` / ``FOCUSLOG_DB`` says otherwise."""
    env = os.environ.get("FOCUSLOG_DB")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".focuslog" / "sessions.jsonl"


@dataclass
class Session:
    """One timed interval, focus or break, completed or interrupted."""

    started: str  # ISO 8601 local datetime
    ended: str  # ISO 8601 local datetime
    planned_minutes: float
    actual_minutes: float
    kind: str = KIND_FOCUS
    task: str = ""
    completed: bool = True

    def to_dict(self) -> dict:
        return {
            "started": self.started,
            "ended": self.ended,
            "planned_minutes": self.planned_minutes,
            "actual_minutes": self.actual_minutes,
            "kind": self.kind,
            "task": self.task,
            "completed": self.completed,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Session":
        return cls(
            started=data["started"],
            ended=data["ended"],
            planned_minutes=float(data["planned_minutes"]),
            actual_minutes=float(data["actual_minutes"]),
            kind=data.get("kind", KIND_FOCUS),
            task=data.get("task", ""),
            completed=bool(data.get("completed", True)),
        )

    @property
    def day(self) -> date:
        return datetime.fromisoformat(self.started).date()


@dataclass
class Interval:
    """One step of a Pomodoro plan: a focus block or a break."""

    kind: str
    minutes: float
    task: str = ""
    cycle: int = 1  # which focus session of the set this interval belongs to

    def label(self) -> str:
        if self.kind == KIND_FOCUS:
            return f"Focus {self.cycle} — {self.task or 'untitled'}"
        if self.kind == KIND_LONG_BREAK:
            return "Long break"
        return "Short break"


def build_plan(task: str = "", work: float = DEFAULT_WORK_MINUTES,
               short_break: float = DEFAULT_SHORT_BREAK_MINUTES,
               long_break: float = DEFAULT_LONG_BREAK_MINUTES,
               cycles: int = DEFAULT_CYCLES) -> list[Interval]:
    """Build the interval list for one Pomodoro set.

    ``cycles`` focus blocks, a short break after each one except the last,
    and a long break at the end. Raises ValueError on non-positive inputs.
    """
    if work <= 0:
        raise ValueError("work minutes must be positive")
    if short_break < 0 or long_break < 0:
        raise ValueError("break minutes must not be negative")
    if cycles < 1:
        raise ValueError("cycles must be at least 1")

    plan: list[Interval] = []
    for cycle in range(1, cycles + 1):
        plan.append(Interval(KIND_FOCUS, work, task, cycle))
        if cycle < cycles:
            if short_break > 0:
                plan.append(Interval(KIND_SHORT_BREAK, short_break, "", cycle))
        elif long_break > 0:
            plan.append(Interval(KIND_LONG_BREAK, long_break, "", cycle))
    return plan


def plan_total_minutes(plan: list[Interval]) -> float:
    return sum(item.minutes for item in plan)


class SessionStore:
    """Append-only JSONL store of :class:`Session` records."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else default_db_path()

    def load(self) -> list[Session]:
        if not self.path.exists():
            return []
        sessions: list[Session] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                sessions.append(Session.from_dict(json.loads(line)))
            except (json.JSONDecodeError, KeyError, ValueError):
                # A hand-edited or truncated line never wipes the log.
                continue
        return sessions

    def append(self, session: Session) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(session.to_dict()) + "\n")

    def record(self, started: datetime, ended: datetime, kind: str,
               planned_minutes: float, task: str = "",
               completed: bool = True) -> Session:
        """Create, persist and return a session from two datetimes."""
        actual = max(0.0, (ended - started).total_seconds() / 60.0)
        session = Session(
            started=started.isoformat(timespec="seconds"),
            ended=ended.isoformat(timespec="seconds"),
            planned_minutes=planned_minutes,
            actual_minutes=round(actual, 2),
            kind=kind,
            task=task,
            completed=completed,
        )
        self.append(session)
        return session


@dataclass
class Stats:
    """Aggregated numbers over a set of sessions."""

    focus_sessions: int = 0
    completed_focus_sessions: int = 0
    interrupted_focus_sessions: int = 0
    focus_minutes: float = 0.0
    break_minutes: float = 0.0
    days_active: int = 0
    current_streak_days: int = 0
    longest_streak_days: int = 0
    minutes_by_task: dict[str, float] = field(default_factory=dict)
    minutes_by_day: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "focus_sessions": self.focus_sessions,
            "completed_focus_sessions": self.completed_focus_sessions,
            "interrupted_focus_sessions": self.interrupted_focus_sessions,
            "focus_minutes": round(self.focus_minutes, 2),
            "break_minutes": round(self.break_minutes, 2),
            "days_active": self.days_active,
            "current_streak_days": self.current_streak_days,
            "longest_streak_days": self.longest_streak_days,
            "minutes_by_task": {k: round(v, 2)
                                for k, v in self.minutes_by_task.items()},
            "minutes_by_day": {k: round(v, 2)
                               for k, v in self.minutes_by_day.items()},
        }


def _streaks(active_days: set[date], today: date) -> tuple[int, int]:
    """(current, longest) streaks of consecutive active days.

    The current streak counts back from today, or from yesterday if today
    has no session yet (a streak is not broken by a day still in progress).
    """
    if not active_days:
        return 0, 0
    ordered = sorted(active_days)
    longest = run = 1
    for prev, day in zip(ordered, ordered[1:]):
        run = run + 1 if (day - prev).days == 1 else 1
        longest = max(longest, run)
    anchor = today if today in active_days else today - timedelta(days=1)
    current = 0
    while anchor in active_days:
        current += 1
        anchor -= timedelta(days=1)
    return current, longest


def compute_stats(sessions: list[Session],
                  today: date | None = None) -> Stats:
    """Aggregate stats over sessions (focus sessions only for most counts)."""
    today = today or date.today()
    stats = Stats()
    active_days: set[date] = set()
    for session in sessions:
        if session.kind == KIND_FOCUS:
            stats.focus_sessions += 1
            stats.focus_minutes += session.actual_minutes
            if session.completed:
                stats.completed_focus_sessions += 1
            else:
                stats.interrupted_focus_sessions += 1
            active_days.add(session.day)
            key = session.task or "(no task)"
            stats.minutes_by_task[key] = (
                stats.minutes_by_task.get(key, 0.0) + session.actual_minutes
            )
            day_key = session.started[:10]
            stats.minutes_by_day[day_key] = (
                stats.minutes_by_day.get(day_key, 0.0) + session.actual_minutes
            )
        else:
            stats.break_minutes += session.actual_minutes
    stats.days_active = len(active_days)
    stats.current_streak_days, stats.longest_streak_days = _streaks(
        active_days, today)
    stats.minutes_by_task = dict(
        sorted(stats.minutes_by_task.items(), key=lambda item: -item[1]))
    stats.minutes_by_day = dict(sorted(stats.minutes_by_day.items()))
    return stats


def sessions_on(sessions: list[Session], day: date) -> list[Session]:
    return [s for s in sessions if s.day == day]


def sessions_since(sessions: list[Session], start: date) -> list[Session]:
    return [s for s in sessions if s.day >= start]


def export_csv(sessions: list[Session], path: Path | str) -> int:
    """Write sessions to CSV; returns the number of rows written."""
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["started", "ended", "kind", "task",
                         "planned_minutes", "actual_minutes", "completed"])
        for session in sessions:
            writer.writerow([
                session.started, session.ended, session.kind, session.task,
                session.planned_minutes, session.actual_minutes,
                "yes" if session.completed else "no",
            ])
    return len(sessions)


def format_minutes(minutes: float) -> str:
    """'125' -> '2h 05m'; '25' -> '25m'; '12.5' -> '12m 30s'."""
    total_seconds = int(round(minutes * 60))
    hours, rem = divmod(total_seconds, 3600)
    mins, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {mins:02d}m"
    if secs:
        return f"{mins}m {secs:02d}s"
    return f"{mins}m"


def format_clock(total_seconds: float) -> str:
    """Remaining-seconds countdown as MM:SS (or H:MM:SS past an hour)."""
    seconds = max(0, int(total_seconds))
    hours, rem = divmod(seconds, 3600)
    mins, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"
