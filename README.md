# focuslog — Pomodoro Focus Timer with Session Logging

A small, dependency-free Pomodoro timer for the terminal. Run a focus set
(25-minute focus blocks with short breaks and a long break at the end),
and every interval is logged automatically — so you can see how much
focused time you actually put in, per task and per day, and keep a streak
going.

```text
$ focus start "CMPUT 365 revision"
Starting 4 focus session(s) — 25m each, total 2h 10m including breaks.
Ctrl-C stops the current interval.

Focus 1 — CMPUT 365 revision: 24:59 remaining
...
Focus 1 — CMPUT 365 revision: done (25m)
  logged: Focus 1 — CMPUT 365 revision — 25m

$ focus stats today
Today (2026-12-08):
  focus sessions: 4 completed
  focus time:     1h 40m (100 min)
  break time:     30m
  days active:    1
  current streak: 1 day(s)
  longest streak: 1 day(s)
  by task:
    1h 40m  CMPUT 365 revision
```

## Install

Requires Python 3.9+ and nothing else — pure standard library.

```bash
pip install .
# or run it straight from a checkout:
python -m focuslog stats today
```

## Usage

Sessions are stored as one JSON object per line in
`~/.focuslog/sessions.jsonl`. Point at another file with `--db PATH`
(before the subcommand) or the `FOCUSLOG_DB` environment variable.

| Command | What it does |
|---|---|
| `focus start [TASK] [-w 25] [-s 5] [-l 15] [-c 4]` | Run a Pomodoro set: `c` focus blocks of `w` minutes, a `s`-minute short break after each one except the last, and a `l`-minute long break at the end. Logs every interval. |
| `focus log [TASK] -m MINUTES` | Record a focus session that already happened, without running the timer. |
| `focus stats [today\|week\|all] [--json]` | Focus time, completed vs interrupted sessions, days active, current/longest streak, and minutes by task. |
| `focus list [-n 20]` | List recent sessions, newest last. |
| `focus export FILE.csv` | Export all sessions to CSV. |

Pressing `Ctrl-C` mid-interval does not lose the session: it is logged as
interrupted with the minutes actually worked, and the set stops there.

## How streaks work

A "day active" is any day with at least one focus session. The current
streak counts consecutive active days back from today — or from yesterday
if today has no session yet, so a streak is not broken by a day that is
still in progress.

## File format

One JSON object per line, append-only:

```json
{"started": "2026-12-08T09:00:00", "ended": "2026-12-08T09:25:00", "planned_minutes": 25, "actual_minutes": 25.0, "kind": "focus", "task": "CMPUT 365 revision", "completed": true}
```

A corrupt or hand-edited line is skipped on load rather than wiping the
log. `kind` is `focus`, `short-break`, or `long-break`.

## Tests

```bash
python -m unittest discover -s tests -v
```

23 tests, covering plan building, session storage, streak math, CSV
export, the timer loop (with a fake clock, so tests run instantly), and
the CLI end to end as a subprocess.
