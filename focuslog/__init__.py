"""focuslog — Pomodoro focus timer with session logging.

Pure standard library. Sessions are stored as one JSON object per line in
``~/.focuslog/sessions.jsonl`` (override with ``--db PATH`` or the
``FOCUSLOG_DB`` environment variable).
"""

__version__ = "1.0.0"
