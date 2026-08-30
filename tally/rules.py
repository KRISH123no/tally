"""Deciding what a window *is*.

An app name alone is thin. "Terminal, 4h10m" tells you nothing you did not
already suspect; "gameboy, 3h10m — and 40 minutes of it in Terminal, the rest
in the editor" is the sentence you actually wanted. Getting there means
reading the window title, and the window title is free-form text, so the rules
are regexes and they live in a file you own.

Titles also leak. They carry document names, customer names, the subject line
of an email, sometimes a token pasted into a shell. Redaction runs on the way
in, before anything reaches the database, because a tracker that quietly
accumulates a searchable history of everything you looked at is a liability
and not a tool.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .model import Sample

DEFAULT_CATEGORY = "other"


@dataclass(slots=True)
class Rule:
    """One line of the rules file. Every pattern given must match."""

    category: str = DEFAULT_CATEGORY
    project: str | None = None
    app: re.Pattern[str] | None = None
    bundle: re.Pattern[str] | None = None
    title: re.Pattern[str] | None = None

    def match(self, sample: Sample) -> tuple[str, str | None] | None:
        captured: str | None = None

        for pattern, value in (
            (self.app, sample.app),
            (self.bundle, sample.bundle),
            (self.title, sample.title),
        ):
            if pattern is None:
                continue
            if value is None:
                return None
            found = pattern.search(value)
            if found is None:
                return None
            # A rule can name the project instead of hard-coding it, which is
            # what makes one rule cover every repository you will ever open.
            group = found.groupdict().get("project")
            if group:
                captured = group

        return self.category, captured or self.project


#: Shipped as a starting point. `tally rules init` copies these to
#: ~/.tally/rules.toml, where they stop being ours and become yours.
DEFAULT_RULES = """\
# tally rules — first match wins.
#
#   app / bundle / title   regexes; every one you give must match
#   category               what bucket the time lands in
#   project                a literal name, or leave it out and capture a
#                          named group (?P<project>...) in the title instead
#
# Titles are matched after redaction.

[[rule]]                            # the screen was locked; not a real app
app = '''^\\(locked\\)$'''
category = "away"

[[rule]]                            # editors: the project is in the title
title = '''(?:^|[-—|] )(?P<project>[A-Za-z0-9_.-]+)(?:\\s*[-—|]\\s*(?:Visual Studio Code|Cursor|Zed))'''
category = "code"

[[rule]]
bundle = '''com\\.(microsoft\\.VSCode|todesktop|zed\\.Zed|jetbrains)'''
category = "code"

[[rule]]                            # terminals: the folder is in the title
app = '''^(Terminal|iTerm2?|Ghostty|Alacritty|Warp)$'''
title = '''^(?P<project>[A-Za-z0-9_.-]+)\\s*[-—|]'''
category = "code"

[[rule]]
app = '''^(Terminal|iTerm2?|Ghostty|Alacritty|Warp|Antigravity IDE)$'''
category = "code"

[[rule]]
app = '''^Claude'''
category = "code"

[[rule]]
app = '''^(Obsidian|Notes|Microsoft Word|Pages|Grammarly)'''
category = "write"

[[rule]]
app = '''^(WhatsApp|Telegram|Messages|Mail|Slack|Discord|zoom\\.us|Microsoft Teams)'''
category = "comms"

[[rule]]
app = '''^(Spotify|Music|Prime Video|Netflix|VLC|QuickTime Player)$'''
category = "media"

[[rule]]
title = '''(?i)(youtube|instagram|reddit|twitter|x\\.com|netflix)'''
category = "media"

[[rule]]
app = '''^(Duolingo|Preview|Books)'''
category = "study"

[[rule]]
app = '''^(Safari|Google Chrome|Firefox|Arc|Brave)'''
category = "browse"

[[rule]]
app = '''^(Finder|System Settings|Activity Monitor|App Store)$'''
category = "admin"

# --- redaction: applied to every title before it is stored ----------------

[[redact]]
pattern = '''[\\w.+-]+@[\\w-]+\\.[\\w.]+'''
with = "<email>"

[[redact]]
pattern = '''(?i)\\b(sk-|ghp_|gho_|api[_-]?key|secret|password|token)\\S*'''
with = "<secret>"

[[redact]]
pattern = '''\\b\\d{9,}\\b'''
with = "<number>"
"""


@dataclass(slots=True)
class Rules:
    rules: list[Rule]
    redactions: list[tuple[re.Pattern[str], str]]

    # ------------------------------------------------------------- loading

    @classmethod
    def parse(cls, text: str) -> Rules:
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as error:
            raise ValueError(f"rules file is not valid TOML: {error}") from error

        rules: list[Rule] = []
        for index, entry in enumerate(data.get("rule", []), start=1):
            try:
                rules.append(
                    Rule(
                        category=entry.get("category", DEFAULT_CATEGORY),
                        project=entry.get("project"),
                        app=_compile(entry.get("app")),
                        bundle=_compile(entry.get("bundle")),
                        title=_compile(entry.get("title")),
                    )
                )
            except re.error as error:
                raise ValueError(f"rule {index}: bad regex — {error}") from error

        redactions: list[tuple[re.Pattern[str], str]] = []
        for index, entry in enumerate(data.get("redact", []), start=1):
            if "pattern" not in entry:
                raise ValueError(f"redaction {index}: no pattern")
            try:
                redactions.append(
                    (re.compile(entry["pattern"]), entry.get("with", "<redacted>"))
                )
            except re.error as error:
                raise ValueError(f"redaction {index}: bad regex — {error}") from error

        return cls(rules, redactions)

    @classmethod
    def default(cls) -> Rules:
        return cls.parse(DEFAULT_RULES)

    @classmethod
    def load(cls, path: Path | None) -> Rules:
        """The user's file if there is one, otherwise the shipped rules."""
        if path is None or not path.exists():
            return cls.default()
        return cls.parse(path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------ applying

    def redact(self, title: str | None) -> str | None:
        if not title:
            return title
        for pattern, replacement in self.redactions:
            title = pattern.sub(replacement, title)
        return title

    def apply(self, sample: Sample) -> Sample:
        """Redact the title, then label the sample. Never raises."""
        sample = sample if sample.title is None else _retitled(sample, self.redact(sample.title))
        for rule in self.rules:
            hit = rule.match(sample)
            if hit is not None:
                return sample.labelled(*hit)
        return sample.labelled(DEFAULT_CATEGORY, None)


def _compile(pattern: str | None) -> re.Pattern[str] | None:
    return None if pattern is None else re.compile(pattern)


def _retitled(sample: Sample, title: str | None) -> Sample:
    from dataclasses import replace

    return replace(sample, title=title)
