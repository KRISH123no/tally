"""Where the samples live: one SQLite file, on your machine, and nowhere else.

Write-ahead logging is on, because the collector is writing every thirty
seconds while you run ``tally today`` in another window, and the default
journal makes those two fight.

Labels are written alongside each sample rather than worked out at read time,
so a report over a month does not re-run every regex over two million rows.
The cost of that is staleness when you edit the rules, which is what
:meth:`Store.relabel` is for.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from datetime import date, datetime, timedelta
from datetime import time as clock
from pathlib import Path

from .model import Sample

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts       REAL PRIMARY KEY,
    app      TEXT NOT NULL,
    bundle   TEXT,
    title    TEXT,
    idle     REAL NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    project  TEXT
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS samples_project ON samples(project);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def default_path() -> Path:
    return Path.home() / ".tally" / "tally.db"


def day_bounds(day: date) -> tuple[float, float]:
    """Local midnight to local midnight.

    Local, deliberately: a day is where you live, not where UTC is. This is
    also the only place the clock's timezone enters the program.
    """
    start = datetime.combine(day, clock.min).astimezone()
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


class Store:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else default_path()
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=10.0)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)
        if str(self.path) != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema', ?)",
            (str(SCHEMA_VERSION),),
        )
        self.db.commit()

    # ------------------------------------------------------------- writing

    def append(self, sample: Sample) -> None:
        self.extend([sample])

    def extend(self, samples: Iterable[Sample]) -> int:
        rows = [
            (s.ts, s.app, s.bundle, s.title, s.idle, s.category, s.project)
            for s in samples
        ]
        if not rows:
            return 0
        # REPLACE rather than IGNORE: if the collector is restarted inside the
        # same second, the newer reading is the truer one.
        self.db.executemany(
            "INSERT OR REPLACE INTO samples "
            "(ts, app, bundle, title, idle, category, project) VALUES (?,?,?,?,?,?,?)",
            rows,
        )
        self.db.commit()
        return len(rows)

    # ------------------------------------------------------------- reading

    def between(self, start: float, end: float) -> list[Sample]:
        cursor = self.db.execute(
            "SELECT * FROM samples WHERE ts >= ? AND ts < ? ORDER BY ts", (start, end)
        )
        return [_to_sample(row) for row in cursor]

    def day(self, when: date) -> list[Sample]:
        return self.between(*day_bounds(when))

    def days(self, first: date, last: date) -> Iterator[tuple[date, list[Sample]]]:
        """Every day in the range, including the empty ones.

        The empty ones matter — a week report with Tuesday silently missing
        reads as a week you did not work on Tuesday.
        """
        current = first
        while current <= last:
            yield current, self.day(current)
            current += timedelta(days=1)

    def count(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM samples").fetchone()[0])

    def span(self) -> tuple[float, float] | None:
        row = self.db.execute("SELECT MIN(ts), MAX(ts) FROM samples").fetchone()
        return (row[0], row[1]) if row[0] is not None else None

    # ---------------------------------------------------------- maintenance

    def relabel(self, rules, *, chunk: int = 20_000) -> int:
        """Re-run the rules over everything already recorded.

        Editing a rule should fix last week too, not just next week.
        """
        changed = 0
        offset = 0
        while True:
            batch = [
                _to_sample(row)
                for row in self.db.execute(
                    "SELECT * FROM samples ORDER BY ts LIMIT ? OFFSET ?", (chunk, offset)
                )
            ]
            if not batch:
                break
            updates = []
            for sample in batch:
                labelled = rules.apply(sample)
                if (labelled.category, labelled.project, labelled.title) != (
                    sample.category,
                    sample.project,
                    sample.title,
                ):
                    updates.append(
                        (labelled.category, labelled.project, labelled.title, sample.ts)
                    )
            if updates:
                self.db.executemany(
                    "UPDATE samples SET category=?, project=?, title=? WHERE ts=?",
                    updates,
                )
                changed += len(updates)
            offset += chunk
        self.db.commit()
        return changed

    def forget(self, pattern: str) -> int:
        """Delete every sample whose title or app matches a SQL LIKE pattern."""
        cursor = self.db.execute(
            "DELETE FROM samples WHERE title LIKE ? OR app LIKE ?", (pattern, pattern)
        )
        self.db.commit()
        return cursor.rowcount

    def prune(self, before: float) -> int:
        cursor = self.db.execute("DELETE FROM samples WHERE ts < ?", (before,))
        self.db.commit()
        return cursor.rowcount

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *_) -> None:
        self.close()


def _to_sample(row: sqlite3.Row) -> Sample:
    return Sample(
        ts=row["ts"],
        app=row["app"],
        bundle=row["bundle"],
        title=row["title"],
        idle=row["idle"],
        category=row["category"],
        project=row["project"],
    )
