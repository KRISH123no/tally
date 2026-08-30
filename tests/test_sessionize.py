"""The sessionizer: spans, idle correction, gaps and interruptions."""

import pytest
from conftest import INTERVAL, stream

from tally.model import LOCKED, Sample
from tally.sessionize import MAX_SPAN, infer_interval, sessionize, spans, totals

# ------------------------------------------------------------------- spans


def test_a_sample_owns_the_time_until_the_next_one():
    result = spans(stream(("Code", 3)))
    assert [s.seconds for s in result[:2]] == [INTERVAL, INTERVAL]


def test_the_last_sample_gets_one_interval_and_no_more():
    result = spans(stream(("Code", 3)))
    assert result[-1].seconds == INTERVAL


def test_a_sleeping_laptop_is_not_credited_with_the_nap():
    """Four hours between samples means the collector was not running."""
    samples = [*stream(("Safari", 1)), *stream(("Safari", 1), start=1_000_000.0 + 4 * 3600)]
    result = spans(samples)
    assert result[0].seconds == INTERVAL, "not four hours of Safari"
    assert result[0].gap_after is True


def test_a_gap_just_inside_the_limit_is_still_continuous():
    samples = [Sample(0, "Code", idle=1.0), Sample(MAX_SPAN - 1, "Code", idle=1.0)]
    assert spans(samples)[0].gap_after is False


def test_duplicate_timestamps_do_not_produce_negative_spans():
    samples = [Sample(100, "Code", idle=1.0), Sample(100, "Safari", idle=1.0)]
    assert all(s.seconds > 0 for s in spans(samples))


# ------------------------------------------------------------------- idle


def test_time_at_the_keyboard_is_fully_active():
    result = spans(stream(("Code", 4), idle=2.0))
    assert all(s.active == s.seconds for s in result)


def test_a_long_absence_is_not_counted_as_work():
    """The next sample's idle clock proves when you actually stopped."""
    samples = [*stream(("Code", 1)), Sample(1_000_000.0 + INTERVAL, "Code", idle=3600.0)]
    assert spans(samples, grace=0.0)[0].active == 0.0


def test_the_grace_period_covers_reading_and_watching():
    """Two minutes of not touching anything is still being there."""
    samples = [*stream(("Preview", 1)), Sample(1_000_000.0 + INTERVAL, "Preview", idle=100.0)]
    assert spans(samples, grace=150.0)[0].active == INTERVAL


def test_idle_is_clipped_partway_not_all_or_nothing():
    """You stopped 10s before the next reading, so 20 of the 30 count."""
    samples = [*stream(("Code", 1)), Sample(1_000_000.0 + INTERVAL, "Code", idle=10.0)]
    assert spans(samples, grace=0.0)[0].active == pytest.approx(20.0)


# ---------------------------------------------------------------- sessions


def test_one_long_run_is_one_session():
    sessions = sessionize(stream(("Code", 20)))
    assert len(sessions) == 1
    assert sessions[0].app == "Code"


def test_switching_apps_for_a_long_time_ends_the_session():
    sessions = sessionize(stream(("Code", 10), ("Safari", 10), ("Code", 10)))
    assert [s.app for s in sessions] == ["Code", "Safari", "Code"]


def test_a_glance_at_whatsapp_does_not_end_a_session():
    sessions = sessionize(stream(("Code", 20), ("WhatsApp", 1), ("Code", 20)))
    assert len(sessions) == 1, "one session with one interruption, not three sessions"
    assert len(sessions[0].interruptions) == 1
    assert sessions[0].interruptions[0].app == "WhatsApp"


def test_the_interrupted_session_keeps_its_full_length():
    sessions = sessionize(stream(("Code", 20), ("WhatsApp", 1), ("Code", 20)))
    assert sessions[0].seconds == pytest.approx(41 * INTERVAL)


def test_a_glance_between_two_different_apps_is_a_real_switch():
    """Nothing to fold back into — Code did not resume."""
    sessions = sessionize(stream(("Code", 20), ("WhatsApp", 1), ("Safari", 20)))
    assert [s.app for s in sessions] == ["Code", "WhatsApp", "Safari"]


def test_several_glances_are_all_folded_in():
    """One pass would leave the second excursion stranded."""
    sessions = sessionize(
        stream(("Code", 10), ("WhatsApp", 1), ("Code", 10), ("Telegram", 1), ("Code", 10))
    )
    assert len(sessions) == 1
    assert {c.app for c in sessions[0].interruptions} == {"WhatsApp", "Telegram"}


def test_interruptions_come_back_in_the_order_they_happened():
    sessions = sessionize(
        stream(("Code", 10), ("WhatsApp", 1), ("Code", 10), ("Telegram", 1), ("Code", 10))
    )
    starts = [c.start for c in sessions[0].interruptions]
    assert starts == sorted(starts)


def test_a_session_never_spans_a_gap():
    """Same app either side of lunch is two sittings, not one long one."""
    first = stream(("Code", 10))
    second = stream(("Code", 10), start=first[-1].ts + 3600)
    sessions = sessionize([*first, *second])
    assert len(sessions) == 2


def test_two_projects_in_one_editor_are_two_sessions():
    sessions = sessionize(
        stream(("Code", 10, {"project": "gameboy"}), ("Code", 10, {"project": "tally"}))
    )
    assert [s.project for s in sessions] == ["gameboy", "tally"]


def test_the_busiest_title_is_the_one_reported():
    sessions = sessionize(
        stream(("Code", 3, {"title": "rare.py"}), ("Code", 20, {"title": "main.py"}))
    )
    assert sessions[0].title == "main.py"


def test_nothing_in_nothing_out():
    assert sessionize([]) == []


# --------------------------------------------------------------- the books


def test_the_day_adds_up():
    """Active time is conserved: nothing is invented, nothing goes missing.

    This is the invariant that folding interruptions into sessions could most
    easily break — the excursion's seconds must land on the app that took them.
    """
    samples = stream(
        ("Code", 20), ("WhatsApp", 1), ("Code", 15), ("Safari", 8), ("Code", 12)
    )
    sessions = sessionize(samples)
    from_sessions = sum(s.active for s in sessions) + sum(
        c.active for s in sessions for c in s.interruptions
    )
    assert from_sessions == pytest.approx(sum(s.active for s in spans(samples)))


def test_the_glance_is_charged_to_whatsapp_not_to_the_session():
    samples = stream(("Code", 20), ("WhatsApp", 1), ("Code", 20))
    by_app = totals(sessionize(samples), "app")
    assert by_app["WhatsApp"] == pytest.approx(INTERVAL)
    assert by_app["Code"] == pytest.approx(40 * INTERVAL)


def test_totals_rank_by_size():
    samples = stream(("Code", 20), ("Safari", 30))
    assert list(totals(sessionize(samples), "app")) == ["Safari", "Code"]


def test_projectless_time_is_reported_not_dropped():
    assert "—" in totals(sessionize(stream(("Safari", 5))), "project")


# ----------------------------------------------------------- the tick rate


def test_the_sampling_rate_is_read_off_the_data():
    assert infer_interval(stream(("Code", 20), interval=5.0)) == 5.0


def test_lunch_does_not_move_the_estimate():
    """The median sits among the ticks; breaks are the tails."""
    samples = [
        *stream(("Code", 20), interval=5.0),
        *stream(("Code", 20), interval=5.0, start=1_000_000.0 + 4 * 3600),
    ]
    assert infer_interval(samples) == 5.0


def test_too_little_data_falls_back_to_the_default():
    assert infer_interval([]) == INTERVAL
    assert infer_interval(stream(("Code", 1))) == INTERVAL


def test_the_last_sample_is_credited_at_the_real_rate_not_the_default():
    """Collecting every two seconds must not hand the final sample thirty."""
    result = spans(stream(("Code", 10), interval=2.0))
    assert result[-1].seconds == pytest.approx(2.0)


def test_a_slow_collector_is_not_mistaken_for_a_sleeping_laptop():
    """At one sample a minute, a 60-second gap is normal, not a nap."""
    result = spans(stream(("Code", 10), interval=60.0))
    assert not any(s.gap_after for s in result)
    assert sum(s.seconds for s in result) == pytest.approx(600.0)


def test_a_glance_keeps_its_own_category():
    """Two minutes of WhatsApp inside a coding session is still comms."""
    samples = stream(
        ("Code", 20, {"category": "code"}),
        ("WhatsApp", 1, {"category": "comms"}),
        ("Code", 20, {"category": "code"}),
    )
    by_category = totals(sessionize(samples), "category")
    assert by_category["comms"] == pytest.approx(INTERVAL)
    assert "other" not in by_category


def test_a_session_takes_the_category_it_spent_longest_in():
    """A browser that drifts into YouTube is media by the end, not browsing."""
    samples = stream(
        ("Chrome", 4, {"category": "browse"}), ("Chrome", 40, {"category": "media"})
    )
    assert sessionize(samples)[0].category == "media"


def test_a_short_first_stretch_does_not_define_the_whole_session():
    samples = stream(
        ("Code", 1, {"category": "other"}), ("Code", 60, {"category": "code"})
    )
    assert sessionize(samples)[0].category == "code"


# ------------------------------------------------------------------ locked


def test_a_locked_screen_is_never_active():
    """Lock the Mac ten seconds after typing and the idle clock still reads
    ten seconds — which the grace period would happily call work."""
    samples = stream((LOCKED, 20, {"idle": 5.0}))
    assert all(s.active == 0.0 for s in spans(samples))


def test_locking_ends_the_session_you_were_in():
    sessions = sessionize(stream(("Code", 20), (LOCKED, 20), ("Code", 20)))
    assert [s.app for s in sessions] == ["Code", LOCKED, "Code"]


def test_a_brief_lock_is_not_folded_into_the_session_as_a_glance():
    """Locking for a minute is leaving, not glancing at another window."""
    sessions = sessionize(stream(("Code", 20), (LOCKED, 1), ("Code", 20)))
    locked = [c for s in sessions for c in s.interruptions if c.app == LOCKED]
    assert all(c.active == 0.0 for c in locked)
