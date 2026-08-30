"""Classification and, more importantly, redaction."""

import pytest

from tally.model import Sample
from tally.rules import Rules


def sample(app="Code", bundle=None, title=None):
    return Sample(ts=0.0, app=app, bundle=bundle, title=title, idle=0.0)


TOML = """
[[rule]]
app = '^Terminal$'
title = '^(?P<project>[a-z]+)'
category = "code"

[[rule]]
bundle = 'com\\.apple\\.Safari'
category = "browse"

[[rule]]
app = '^Terminal$'
category = "admin"

[[redact]]
pattern = '[\\w.]+@[\\w.]+'
with = "<email>"
"""


def test_a_rule_matches_on_the_app_name():
    assert Rules.parse(TOML).apply(sample("Terminal", title="tally x")).category == "code"


def test_a_rule_matches_on_the_bundle_id():
    got = Rules.parse(TOML).apply(sample("Safari", bundle="com.apple.Safari"))
    assert got.category == "browse"


def test_the_first_matching_rule_wins():
    """Both Terminal rules match; the specific one is written first."""
    rules = Rules.parse(TOML)
    assert rules.apply(sample("Terminal", title="tally")).category == "code"
    assert rules.apply(sample("Terminal", title="9999")).category == "admin"


def test_a_named_group_becomes_the_project():
    assert Rules.parse(TOML).apply(sample("Terminal", title="gameboy — zsh")).project == "gameboy"


def test_an_unmatched_sample_is_labelled_other_not_dropped():
    assert Rules.parse(TOML).apply(sample("Roblox")).category == "other"


def test_a_rule_needing_a_title_cannot_match_a_titleless_window():
    assert Rules.parse(TOML).apply(sample("Terminal", title=None)).category == "admin"


# ------------------------------------------------------------- redaction


def test_titles_are_redacted_before_they_are_stored():
    got = Rules.parse(TOML).apply(sample("Mail", title="from nikhil@example.com re: pay"))
    assert "nikhil@example.com" not in got.title
    assert "<email>" in got.title


def test_redaction_happens_before_matching():
    """A rule must never be able to match on the secret it was meant to hide."""
    rules = Rules.parse(
        """
        [[rule]]
        title = 'sk-live'
        category = "leaked"

        [[redact]]
        pattern = 'sk-\\S+'
        with = "<secret>"
        """
    )
    assert rules.apply(sample("Terminal", title="export KEY=sk-live-abc")).category == "other"


def test_the_shipped_rules_hide_keys_and_emails():
    got = Rules.default().apply(sample("Terminal", title="ghp_abcdef1234 me@x.io 918123456789"))
    assert "ghp_abcdef1234" not in got.title
    assert "me@x.io" not in got.title
    assert "918123456789" not in got.title


# ---------------------------------------------------------------- loading


def test_the_shipped_rules_parse():
    rules = Rules.default()
    assert rules.rules and rules.redactions


@pytest.mark.parametrize(
    "app,title,category",
    [
        ("WhatsApp", None, "comms"),
        ("Spotify", None, "media"),
        ("Obsidian", "Home", "write"),
        ("Safari", "docs.python.org", "browse"),
        ("Google Chrome", "youtube.com — lofi", "media"),
        ("Finder", None, "admin"),
    ],
)
def test_the_shipped_rules_cover_the_common_apps(app, title, category):
    assert Rules.default().apply(sample(app, title=title)).category == category


def test_a_broken_rules_file_says_what_is_wrong():
    with pytest.raises(ValueError, match="not valid TOML"):
        Rules.parse("[[rule]\napp = 'x'")


def test_a_bad_regex_names_the_rule():
    with pytest.raises(ValueError, match="rule 1"):
        Rules.parse("[[rule]]\napp = '(unclosed'")


def test_a_redaction_without_a_pattern_is_refused():
    with pytest.raises(ValueError, match="redaction 1"):
        Rules.parse("[[redact]]\nwith = 'x'")


def test_a_missing_file_falls_back_to_the_defaults(tmp_path):
    assert Rules.load(tmp_path / "nope.toml").rules == Rules.default().rules
