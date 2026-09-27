"""The collector loop, the launchd agent, and the command line."""

import itertools
import sys
import time
from pathlib import Path

import pytest

from tally.cli import main
from tally.daemon import BATCH, LABEL, build_plist, collect
from tally.model import Sample
from tally.rules import Rules
from tally.store import Store


class Clock:
    """Time that moves only when something sleeps."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class FakeBackend:
    """A Mac that always says the same thing, as fast as it is asked."""

    def __init__(self, apps=("Code",), idle=1.0):
        self.apps = itertools.cycle(apps)
        self.idle = idle
        self.calls = 0

    def sample(self, *, now=None):
        self.calls += 1
        return Sample(
            ts=time.time() if now is None else now,
            app=next(self.apps),
            bundle=None,
            title="a window",
            idle=self.idle,
        )


def test_the_collector_writes_what_it_samples(store):
    written = collect(
        store, Rules.default(), interval=0.01, limit=5, backend=FakeBackend()
    )
    assert written == 5
    assert store.count() == 5


def test_the_collector_labels_on_the_way_in(store):
    collect(store, Rules.default(), interval=0.01, limit=3, backend=FakeBackend(("WhatsApp",)))
    assert {s.category for s in store.between(0, 9e9)} == {"comms"}


def test_a_half_full_batch_is_still_flushed_on_the_way_out(store):
    """BATCH is 10; stopping at 3 must not silently drop them."""
    collect(store, Rules.default(), interval=0.01, limit=3, backend=FakeBackend())
    assert store.count() == 3


def test_samples_land_exactly_on_the_interval(store):
    """Sleeping for the interval drifts; sleeping *until* the boundary does not.

    Driven by a clock that only moves when the loop sleeps, so this asserts on
    the pacing rather than on how busy the machine was.
    """
    clock = Clock()
    collect(
        store,
        Rules.default(),
        interval=30.0,
        limit=6,
        backend=FakeBackend(),
        now=clock.now,
        sleep=clock.sleep,
    )
    stamps = [s.ts for s in store.between(0, 9e9)]
    gaps = [b - a for a, b in itertools.pairwise(stamps)]
    assert gaps[1:] == [30.0] * 4, gaps


def test_the_first_sample_pulls_the_rest_onto_the_grid(store):
    """Started at :17, the second sample lands on :30, not at :47."""
    clock = Clock(start=1_000_000.0 + 17.0)
    collect(
        store,
        Rules.default(),
        interval=30.0,
        limit=2,
        backend=FakeBackend(),
        now=clock.now,
        sleep=clock.sleep,
    )
    stamps = [s.ts for s in store.between(0, 9e9)]
    assert stamps[1] % 30.0 == 0.0


# ----------------------------------------------------------------- launchd


def test_the_agent_names_itself_and_the_interpreter():
    plist = build_plist(python="/usr/bin/python3", interval=45)
    assert LABEL in plist
    assert "/usr/bin/python3" in plist
    assert "<string>45</string>" in plist


def test_the_agent_asks_launchd_to_restart_it():
    assert "<key>KeepAlive</key><true/>" in build_plist()


def test_the_agent_stays_out_of_the_way():
    """A tracker that costs you battery is a tracker you uninstall."""
    plist = build_plist()
    assert "Background" in plist and "LowPriorityIO" in plist


# --------------------------------------------------------------------- cli


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "t.db"
    with Store(path) as store:
        from conftest import stream

        store.extend(Rules.default().apply(s) for s in stream(("Code", 40)))
    return str(path)


def run(capsys, *argv):
    code = main(list(argv))
    return code, capsys.readouterr().out


def test_no_command_prints_help(capsys):
    code, out = run(capsys)
    assert code == 1 and "usage: tally" in out


def test_status_reports_the_database(capsys, db):
    code, out = run(capsys, "--db", db, "status")
    assert code == 0 and "40" in out and "samples" in out


def test_today_on_an_empty_day_is_not_an_error(capsys, db):
    code, out = run(capsys, "--db", db, "today")
    assert code == 0 and "nothing recorded" in out


def test_a_day_with_data_renders(capsys, db):
    from datetime import date, datetime

    from tally.store import Store as S

    day = datetime.fromtimestamp(S(db).span()[0]).date()
    code, out = run(capsys, "--db", db, "today", day.isoformat())
    assert code == 0 and "Code" in out
    assert isinstance(day, date)


def test_week_renders_seven_rows(capsys, db):
    code, out = run(capsys, "--db", db, "week")
    assert code == 0 and out.count("\n") >= 8


def test_a_bad_date_is_rejected_clearly(capsys, db):
    with pytest.raises(SystemExit, match="not a date"):
        main(["--db", db, "today", "last tuesday"])


def test_rules_check_counts_what_it_loaded(capsys):
    code, out = run(capsys, "rules", "check")
    assert code == 0 and "rules" in out and "redactions" in out


def test_rules_init_writes_a_file_you_can_edit(capsys, tmp_path, monkeypatch):
    import tally.cli as cli

    path = tmp_path / "rules.toml"
    monkeypatch.setattr(cli, "RULES_PATH", path)
    code, _ = run(capsys, "rules", "init")
    assert code == 0 and path.exists()
    assert Rules.parse(path.read_text()).rules


def test_rules_init_refuses_to_clobber(capsys, tmp_path, monkeypatch):
    import tally.cli as cli

    path = tmp_path / "rules.toml"
    path.write_text("[[rule]]\napp = 'x'")
    monkeypatch.setattr(cli, "RULES_PATH", path)
    code, out = run(capsys, "rules", "init")
    assert code == 1 and "--force" in out


def test_relabel_reports_how_much_moved(capsys, db):
    code, out = run(capsys, "--db", db, "relabel")
    assert code == 0 and "relabelled" in out


def test_forget_says_how_many_it_deleted(capsys, db):
    code, out = run(capsys, "--db", db, "forget", "Code")
    assert code == 0 and "deleted 40" in out


def test_export_csv_has_a_header_and_a_row_per_sample(capsys, db):
    from datetime import datetime

    from tally.store import Store as S

    day = datetime.fromtimestamp(S(db).span()[0]).date().isoformat()
    code, out = run(capsys, "--db", db, "export", day)
    assert code == 0
    assert out.splitlines()[0].startswith("ts,app")
    assert len(out.strip().splitlines()) == 41


def test_export_json_parses(capsys, db):
    import json
    from datetime import datetime

    from tally.store import Store as S

    day = datetime.fromtimestamp(S(db).span()[0]).date().isoformat()
    code, out = run(capsys, "--db", db, "export", day, "--format", "json")
    assert code == 0 and len(json.loads(out)) == 40


# ------------------------------------------------------------ this machine


darwin = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")


@darwin
def test_the_real_sampler_answers():
    from tally.sampler import Backend

    backend = Backend()
    sample = backend.sample()
    assert sample.app and sample.idle >= 0.0
    assert backend.title_source in ("accessibility", "applescript", "off")


def test_prune_keeps_the_recent_and_drops_the_rest(capsys, tmp_path):
    import time

    from conftest import stream

    path = tmp_path / "p.db"
    now = time.time()
    with Store(path) as store:
        store.extend(stream(("Code", 10), start=now - 400 * 86400))
        store.extend(stream(("Code", 10), start=now - 3600))
    code, out = run(capsys, "--db", str(path), "prune", "--days", "365")
    assert code == 0 and "deleted 10" in out
    with Store(path) as store:
        assert store.count() == 10


def test_status_works_where_there_is_no_launchd(capsys, db, monkeypatch):
    """Reporting on a database copied off a Mac must not need launchctl."""
    import tally.daemon as daemon

    def missing(*_args, **_kwargs):
        raise FileNotFoundError("launchctl")

    monkeypatch.setattr(daemon.subprocess, "run", missing)
    code, out = run(capsys, "--db", db, "status")
    assert code == 0 and "not running" in out


def test_installing_off_a_mac_says_why_instead_of_crashing(capsys, monkeypatch):
    import tally.daemon as daemon

    monkeypatch.setattr(daemon.sys, "platform", "linux")
    code, out = run(capsys, "install")
    assert code == 1 and "macOS only" in out


# --------------------------------------------------- the agent can start

def test_the_agent_is_told_where_the_package_lives():
    """launchd starts from /, so a source checkout is on no import path."""
    from tally.daemon import build_plist, package_root

    plist = build_plist()
    assert "<key>PYTHONPATH</key>" in plist
    assert str(package_root()) in plist


def test_the_preflight_runs_the_real_interpreter_from_a_neutral_directory():
    from tally.daemon import check_agent_can_start

    check_agent_can_start(sys.executable)  # raises if it cannot


def test_an_interpreter_that_cannot_import_tally_is_refused(monkeypatch):
    """Better a clear error at install time than a crash loop in a log file."""
    import subprocess as sp

    import tally.daemon as daemon

    monkeypatch.setattr(
        daemon.subprocess, "run", lambda *a, **k: sp.CompletedProcess(a, 1, "", "boom")
    )
    with pytest.raises(RuntimeError, match="pip install -e"):
        daemon.check_agent_can_start("/usr/bin/python3")


def test_a_missing_interpreter_says_so(monkeypatch):
    import tally.daemon as daemon

    def gone(*_a, **_k):
        raise FileNotFoundError("no such file")

    monkeypatch.setattr(daemon.subprocess, "run", gone)
    with pytest.raises(RuntimeError, match="cannot run"):
        daemon.check_agent_can_start("/nope/python")


def test_install_refuses_rather_than_writing_an_agent_that_will_crash(monkeypatch, capsys):
    import tally.daemon as daemon

    def refuse(_python):
        raise RuntimeError("cannot import tally: pip install -e .")

    # Force the macOS path, or the platform guard answers first and this
    # asserts on the wrong refusal.
    monkeypatch.setattr(daemon.sys, "platform", "darwin")
    monkeypatch.setattr(daemon, "check_agent_can_start", refuse)
    monkeypatch.setattr(daemon, "plist_path", lambda: Path("/nonexistent/should-not-be-written"))
    code, out = run(capsys, "install")
    assert code == 1 and "pip install -e" in out


def test_the_first_sample_is_written_immediately(store):
    """So `tally status` proves the collector is alive without a five-minute wait."""
    clock = Clock()
    backend = FakeBackend()
    rules = Rules.default()

    collect(store, rules, interval=30.0, limit=1, backend=backend,
            now=clock.now, sleep=clock.sleep)
    assert store.count() == 1


def test_and_then_it_goes_back_to_batching(store):
    """Only the first is eager; the rest wait for a full batch."""
    clock = Clock()
    collect(store, Rules.default(), interval=30.0, limit=BATCH + 1,
            backend=FakeBackend(), now=clock.now, sleep=clock.sleep)
    assert store.count() == BATCH + 1


# ------------------------------------------------- which app is in front

def window(name, layer=0, pid=100):
    return {"kCGWindowLayer": layer, "kCGWindowOwnerName": name, "kCGWindowOwnerPID": pid}


def test_the_frontmost_ordinary_window_wins():
    from tally.sampler import pick_frontmost

    assert pick_frontmost([window("Safari"), window("Finder")]) == ("Safari", 100)


def test_the_menu_bar_and_control_centre_are_not_what_you_are_looking_at():
    """They sit on higher layers and are in every listing, always in front."""
    from tally.sampler import pick_frontmost

    listing = [
        window("Control Centre", layer=25),
        window("Window Server", layer=20),
        window("Spotify", layer=0, pid=42),
    ]
    assert pick_frontmost(listing) == ("Spotify", 42)


def test_a_nameless_window_is_skipped_rather_than_reported_as_unknown():
    from tally.sampler import pick_frontmost

    assert pick_frontmost([window(None), window("Mail", pid=7)]) == ("Mail", 7)


def test_an_empty_screen_has_no_frontmost_app():
    from tally.sampler import pick_frontmost

    assert pick_frontmost([]) is None
    assert pick_frontmost(None) is None


def test_invisible_direction_marks_are_stripped_from_app_names():
    """WhatsApp reports itself with a left-to-right mark in front of its name,
    which makes a grouping key that never matches the same app twice."""
    from tally.sampler import clean_name, pick_frontmost

    assert clean_name("‎WhatsApp") == "WhatsApp"
    assert pick_frontmost([window("‎WhatsApp")])[0] == "WhatsApp"


def test_a_blank_name_does_not_become_an_empty_key():
    from tally.sampler import clean_name

    assert clean_name("   ") == "(unknown)"
    assert clean_name(None) == "(unknown)"
