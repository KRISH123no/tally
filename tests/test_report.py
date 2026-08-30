"""Formatting, and the two numbers that must never be confused."""

from datetime import date, datetime
from datetime import time as clock

import pytest
from conftest import INTERVAL, stream

from tally.model import Sample
from tally.report import bar, day_report, hms, timeline, wall_and_active, week_report
from tally.sessionize import sessionize


@pytest.mark.parametrize(
    "seconds,text",
    [(0, "0s"), (45, "45s"), (60, "1m"), (600, "10m"), (3600, "1h00m"), (11400, "3h10m")],
)
def test_durations_read_the_way_people_say_them(seconds, text):
    assert hms(seconds) == text


def test_a_bar_is_always_the_width_asked_for():
    assert all(len(bar(f, 20)) == 20 for f in (0.0, 0.03, 0.5, 1.0))


def test_a_bar_distinguishes_small_numbers():
    """Rounding to whole blocks makes 3% and 9% look identical."""
    assert bar(0.03, 20) != bar(0.09, 20)


def test_a_bar_clamps_rather_than_overflowing():
    assert len(bar(5.0, 10)) == 10


# ------------------------------------------------- the two kinds of hours


def test_being_at_the_machine_is_not_the_same_as_working():
    """Twenty minutes away sits inside the wall clock, outside the active."""
    samples = [
        *stream(("Preview", 10)),
        Sample(1_000_000.0 + 10 * INTERVAL, "Preview", idle=1200.0, category="study"),
    ]
    at_machine, active = wall_and_active(samples, sessionize(samples))
    assert at_machine > active
    assert active < 10 * INTERVAL


def test_a_solid_stretch_has_no_gap_between_the_two():
    samples = stream(("Code", 20))
    at_machine, active = wall_and_active(samples, sessionize(samples))
    assert active == pytest.approx(at_machine)


def test_a_nap_is_not_counted_as_time_at_the_machine():
    samples = [*stream(("Code", 2)), *stream(("Code", 2), start=1_000_000.0 + 5 * 3600)]
    at_machine, _ = wall_and_active(samples, sessionize(samples))
    assert at_machine == pytest.approx(4 * INTERVAL)


# --------------------------------------------------------------- rendering


def test_the_timeline_is_exactly_as_wide_as_requested():
    day = date(2026, 8, 30)
    start = datetime.combine(day, clock(9, 0)).astimezone().timestamp()
    samples = stream(("Code", 40, {"category": "code"}), start=start)
    _, strip = timeline(samples, day, width=48)
    assert len(strip.strip("\n")) - 2 == 48


def test_the_timeline_puts_the_work_at_the_right_hour():
    day = date(2026, 8, 30)
    start = datetime.combine(day, clock(12, 0)).astimezone().timestamp()
    samples = stream(("Code", 120, {"category": "code"}), start=start)
    _, strip = timeline(samples, day, width=48)
    body = strip[2:]
    assert body[24] == "c", "noon is halfway across the day"
    assert body[0] == " ", "midnight is empty"


def test_a_day_with_nothing_recorded_says_so_instead_of_lying():
    text = day_report([], [], date(2026, 8, 30))
    assert "nothing recorded" in text


def test_a_day_report_names_the_apps_and_the_hours():
    samples = stream(("Code", 60, {"category": "code", "project": "tally"}))
    text = day_report(samples, sessionize(samples), date(2026, 8, 30), colour=False)
    assert "Code" in text and "tally" in text and "30m" in text


def test_a_week_report_shows_every_day_and_a_total():
    days = []
    for offset in range(7):
        day = date(2026, 8, 24 + offset)
        start = datetime.combine(day, clock(10, 0)).astimezone().timestamp()
        samples = stream(("Code", 20, {"category": "code"}), start=start)
        days.append((day, samples, sessionize(samples)))
    text = week_report(days, colour=False)
    assert text.count("\n") >= 8
    assert "total" in text and "a day across 7 days" in text


def test_a_week_with_one_working_day_averages_over_that_day_only():
    days = [(date(2026, 8, 24 + i), [], []) for i in range(6)]
    day = date(2026, 8, 30)
    start = datetime.combine(day, clock(10, 0)).astimezone().timestamp()
    samples = stream(("Code", 120, {"category": "code"}), start=start)
    days.append((day, samples, sessionize(samples)))
    assert "across 1 day" in week_report(days, colour=False)


def test_a_bar_borrows_the_colour_of_what_it_mostly_is():
    """WhatsApp should be the same orange as the comms row above it."""
    from tally.report import category_of

    samples = stream(
        ("Code", 20, {"category": "code"}), ("WhatsApp", 20, {"category": "comms"})
    )
    assert category_of(sessionize(samples), "app") == {"Code": "code", "WhatsApp": "comms"}


def test_a_browser_takes_the_colour_it_spent_longest_in():
    samples = stream(
        ("Chrome", 4, {"category": "browse"}), ("Chrome", 30, {"category": "media"})
    )
    from tally.report import category_of

    assert category_of(sessionize(samples), "app")["Chrome"] == "media"


def test_a_laptop_locked_overnight_is_not_eight_hours_at_the_desk():
    from tally.model import LOCKED

    samples = [*stream(("Code", 20)), *stream((LOCKED, 900), start=1_000_000.0 + 20 * 30)]
    at_machine, active = wall_and_active(samples, sessionize(samples))
    assert at_machine == pytest.approx(20 * INTERVAL)
    assert active == pytest.approx(20 * INTERVAL)
