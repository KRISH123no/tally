"""The database, day boundaries, and the maintenance commands."""

from datetime import date, datetime, timedelta
from datetime import time as clock

import pytest
from conftest import stream

from tally.model import Sample
from tally.rules import Rules
from tally.store import Store, day_bounds


def at(day: date, hour: int, minute: int = 0) -> float:
    return datetime.combine(day, clock(hour, minute)).astimezone().timestamp()


def test_samples_come_back_as_they_went_in(store):
    store.append(Sample(1.0, "Code", "com.x", "main.py", 4.0, "code", "tally"))
    got = store.between(0, 10)[0]
    assert (got.app, got.bundle, got.title, got.idle) == ("Code", "com.x", "main.py", 4.0)
    assert (got.category, got.project) == ("code", "tally")


def test_samples_come_back_in_order(store):
    store.extend(reversed(stream(("Code", 5))))
    timestamps = [s.ts for s in store.between(0, 9e9)]
    assert timestamps == sorted(timestamps)


def test_a_repeated_timestamp_keeps_the_newer_reading(store):
    store.append(Sample(1.0, "Code", idle=0.0))
    store.append(Sample(1.0, "Safari", idle=0.0))
    assert store.count() == 1
    assert store.between(0, 10)[0].app == "Safari"


def test_a_day_runs_from_local_midnight_to_local_midnight(store):
    today = date(2026, 8, 30)
    store.extend(
        [
            Sample(at(today, 0, 1), "Early", idle=0.0),
            Sample(at(today, 23, 59), "Late", idle=0.0),
            Sample(at(today + timedelta(days=1), 0, 1), "Tomorrow", idle=0.0),
        ]
    )
    assert [s.app for s in store.day(today)] == ["Early", "Late"]


def test_midnight_belongs_to_the_day_it_starts(store):
    today = date(2026, 8, 30)
    start, end = day_bounds(today)
    assert end - start == pytest.approx(86400, abs=3600), "one day, allowing for DST"


def test_empty_days_are_still_reported(store):
    """A week report with a silent Tuesday reads as a Tuesday you did not work."""
    first, last = date(2026, 8, 24), date(2026, 8, 30)
    store.append(Sample(at(date(2026, 8, 26), 10), "Code", idle=0.0))
    days = list(store.days(first, last))
    assert len(days) == 7
    assert sum(1 for _, samples in days if samples) == 1


def test_span_and_count_describe_the_whole_database(store):
    store.extend(stream(("Code", 10)))
    assert store.count() == 10
    first, last = store.span()
    assert last - first == pytest.approx(9 * 30.0)


def test_an_empty_database_has_no_span(store):
    assert store.span() is None


# ----------------------------------------------------------- maintenance


def test_relabel_applies_edited_rules_to_old_data(store):
    store.extend(stream(("Roblox", 5)))
    assert {s.category for s in store.between(0, 9e9)} == {"other"}

    rules = Rules.parse("[[rule]]\napp = '^Roblox$'\ncategory = 'media'")
    assert store.relabel(rules) == 5
    assert {s.category for s in store.between(0, 9e9)} == {"media"}


def test_relabel_reports_nothing_when_nothing_moves(store):
    store.extend(stream(("Roblox", 5)))
    rules = Rules.parse("[[rule]]\napp = '^Roblox$'\ncategory = 'media'")
    store.relabel(rules)
    assert store.relabel(rules) == 0


def test_relabel_walks_past_one_chunk(store):
    store.extend(stream(("Roblox", 50)))
    rules = Rules.parse("[[rule]]\napp = '^Roblox$'\ncategory = 'media'")
    assert store.relabel(rules, chunk=7) == 50


def test_forget_deletes_by_title(store):
    store.extend(stream(("Safari", 3, {"title": "bank statement"}), ("Code", 3)))
    assert store.forget("%bank%") == 3
    assert store.count() == 3


def test_forget_deletes_by_app(store):
    store.extend(stream(("Roblox", 4), ("Code", 3)))
    assert store.forget("Roblox") == 4


def test_prune_drops_everything_older_than_a_cutoff(store):
    store.extend(stream(("Code", 10)))
    cutoff = store.span()[0] + 5 * 30.0
    assert store.prune(cutoff) == 5
    assert store.count() == 5


def test_a_file_backed_database_survives_being_reopened(tmp_path):
    path = tmp_path / "t.db"
    with Store(path) as first:
        first.extend(stream(("Code", 3)))
    with Store(path) as second:
        assert second.count() == 3
