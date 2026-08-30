"""A believable day, generated, so the reports can be seen before you have data.

A tracker is useless on the day you install it, which makes it a hard thing to
show anyone. This builds a day that behaves the way days behave — sittings
broken by glances at a phone app, a stretch where nobody touched the keyboard,
lunch with the lid shut — and hands it to the same reporting code your own
samples go through. Nothing here is special-cased downstream.

Deterministic: the same seed is the same day, so the output in the README is
the output you get.
"""

from __future__ import annotations

import random
from datetime import date, datetime
from datetime import time as clock

from .model import Sample
from .rules import Rules

INTERVAL = 30.0

#: (hour, minutes, app, title, chance a given sample is an interruption)
SCRIPT = [
    (9.5, 40, "zoom.us", "BSCCS2001 — DBMS lecture", 0.02),
    (10.25, 25, "Obsidian", "DBMS week 6 — normalisation", 0.05),
    (11.0, 95, "Code", "sessionize.py — tally — Visual Studio Code", 0.06),
    (12.75, 35, "Terminal", "tally — pytest", 0.03),
    (13.5, 45, "Prime Video", "Prime Video", 0.01),
    # lunch: the lid goes down, and nothing is recorded at all
    (15.5, 70, "Code", "crawler.ts — crawlrank — Visual Studio Code", 0.09),
    (16.75, 30, "Google Chrome", "overpass turbo", 0.04),
    (17.5, 20, "WhatsApp", "Peeyush", 0.0),
    (18.0, 105, "Code", "cpu.py — gameboy — Visual Studio Code", 0.05),
    (20.0, 25, "Spotify", "Spotify", 0.0),
]

DISTRACTIONS = [
    ("WhatsApp", "Peeyush"),
    ("Telegram", "saved messages"),
    ("Google Chrome", "instagram.com"),
]


def build_day(day: date | None = None, *, seed: int = 7) -> list[Sample]:
    """One day of samples, labelled by the shipped rules."""
    day = day or date.today()
    rng = random.Random(seed)
    rules = Rules.default()
    samples: list[Sample] = []

    def stamp(hour: float) -> float:
        whole = int(hour)
        return datetime.combine(
            day, clock(whole, round((hour - whole) * 60))
        ).astimezone().timestamp()

    for hour, minutes, app, title, distraction in SCRIPT:
        ts = stamp(hour)
        idle = 0.0
        # Somewhere in a long sitting, stop touching anything for a while:
        # reading, or watching. The report must not call that work.
        quiet_at = rng.randrange(minutes * 2) if minutes > 40 else -1

        for step in range(int(minutes * 60 / INTERVAL)):
            if quiet_at <= step < quiet_at + 14:
                idle += INTERVAL
            elif rng.random() < distraction:
                which = rng.choice(DISTRACTIONS)
                samples.append(
                    rules.apply(Sample(ts, which[0], None, which[1], rng.uniform(0, 8)))
                )
                ts += INTERVAL
                continue
            else:
                idle = rng.uniform(0, 12)

            samples.append(rules.apply(Sample(ts, app, None, title, idle)))
            ts += INTERVAL

    return samples
