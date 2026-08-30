"""Turning a stream of instants into a story about your day.

This is the part worth reading. A sampler produces a point every thirty
seconds; on its own that is twenty thousand rows and no meaning. Three
problems stand between those rows and "you worked on gameboy for 3h10m across
six sittings":

**A sample is a point, not a duration.** It says what was in front *then*. The
time it stands for is the distance to the next sample, and no further — if the
laptop slept for four hours, the sample before the nap must not be credited
with four hours of Safari.

**Being at the machine is not the same as using it.** The idle clock says how
long since you last touched anything, which lets us work backwards: a sample
with an idle of 90 seconds proves you stopped 90 seconds ago, so the tail of
the previous span was not active. A grace period keeps reading and watching
from being scored as absence.

**A three-second glance at WhatsApp is not the end of a session.** It is an
interruption. Ending the session there would report twelve fragments where
there was one long stretch with twelve interruptions — which is a different
claim about your day, and the wrong one.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from statistics import median

from .model import LOCKED, Interruption, Sample, Session

#: How often the collector is meant to fire.
INTERVAL = 30.0
#: No-input time still counted as present. Reading a page, watching a lecture
#: and thinking all look identical to the idle clock, so this cannot be small.
GRACE = 150.0
#: A gap wider than this means the machine slept or the collector was down.
#: Nothing is invented across it.
MAX_SPAN = 90.0
#: An excursion shorter than this interrupts a session instead of ending it.
MIN_SWITCH = 90.0


def infer_interval(
    samples: Sequence[Sample], *, max_span: float = MAX_SPAN, default: float = INTERVAL
) -> float:
    """How often this data was actually sampled.

    Asked rather than assumed, because the answer is written into the data and
    guessing it wrong bends every total. The last sample of a run has nothing
    after it to measure against, so it is credited with one interval — and if
    the collector was running every two seconds while the constant says thirty,
    that single sample arrives twenty-eight seconds overweight.

    The median ignores the gaps: a day is mostly regular ticks with a handful
    of lunch breaks in it, and the middle value never lands on a break.
    """
    gaps = [
        later.ts - earlier.ts
        for earlier, later in pairwise(sorted(samples, key=lambda s: s.ts))
        if 0 < later.ts - earlier.ts <= max_span
    ]
    return float(median(gaps)) if gaps else default


def default_key(sample: Sample) -> str:
    """What counts as "the same thing".

    The project, when one is known, so that two repositories in the same editor
    are two sessions rather than one long blur.
    """
    return f"{sample.app}\x00{sample.project or ''}"


@dataclass(slots=True)
class Span:
    """One sample's slice of the clock, after the corrections above."""

    sample: Sample
    start: float
    end: float
    active: float
    gap_after: bool = False

    @property
    def seconds(self) -> float:
        return self.end - self.start


def spans(
    samples: Sequence[Sample],
    *,
    interval: float | None = None,
    grace: float = GRACE,
    max_span: float | None = None,
) -> list[Span]:
    """Give every sample the stretch of clock it is entitled to, and no more.

    ``interval`` and ``max_span`` are inferred from the data when not given,
    so a database recorded at one rate still reads correctly at another.
    """
    ordered = sorted(samples, key=lambda s: s.ts)
    if interval is None:
        interval = infer_interval(ordered, max_span=max_span or MAX_SPAN)
    if max_span is None:
        # Enough slack to ride out a late tick, but not a coffee break.
        max_span = max(MAX_SPAN, interval * 2.5)
    out: list[Span] = []

    for index, sample in enumerate(ordered):
        following = ordered[index + 1] if index + 1 < len(ordered) else None
        gap_after = False

        if following is None:
            width = interval
        else:
            raw = following.ts - sample.ts
            if raw <= 0:
                continue  # a duplicate timestamp; the later row wins
            if raw > max_span:
                # The collector was not running. All we can honestly claim is
                # that the machine was in this state when we looked.
                width = interval
                gap_after = True
            else:
                width = raw

        end = sample.ts + width

        if sample.app == LOCKED:
            # A locked screen is absence, whatever the idle clock reads. Lock
            # the Mac ten seconds after typing and the idle clock is still
            # inside the grace period, which would otherwise score the whole
            # night as work.
            active = 0.0
        elif following is not None and not gap_after:
            # The next reading pins down the last moment of real input:
            # it was `idle` seconds before that reading was taken.
            last_input = following.ts - following.idle
            active = min(max(last_input + grace - sample.ts, 0.0), width)
        else:
            # Nothing after this to correct with, so trust the sample itself.
            active = width if sample.idle <= grace else 0.0

        out.append(Span(sample, sample.ts, end, active, gap_after))

    return out


@dataclass(slots=True)
class _Block:
    key: str
    sample: Sample
    start: float
    end: float
    active: float
    titles: dict[str, float]
    categories: dict[str, float]
    interruptions: list[Interruption]

    @property
    def seconds(self) -> float:
        return self.end - self.start

    def busiest(self, weights: dict[str, float], fallback: str) -> str:
        return max(weights.items(), key=lambda kv: kv[1])[0] if weights else fallback


def _blocks(run: list[Span], key_of: Callable[[Sample], str]) -> list[_Block]:
    """Collapse a gap-free run of spans into runs of the same key."""
    blocks: list[_Block] = []
    for span in run:
        key = key_of(span.sample)
        weight = max(span.active, span.seconds * 1e-6)  # ties broken by presence
        if blocks and blocks[-1].key == key:
            block = blocks[-1]
            block.end = span.end
            block.active += span.active
            if span.sample.title:
                block.titles[span.sample.title] = (
                    block.titles.get(span.sample.title, 0.0) + weight
                )
            block.categories[span.sample.category] = (
                block.categories.get(span.sample.category, 0.0) + weight
            )
        else:
            titles = {span.sample.title: weight} if span.sample.title else {}
            blocks.append(
                _Block(
                    key,
                    span.sample,
                    span.start,
                    span.end,
                    span.active,
                    titles,
                    {span.sample.category: weight},
                    [],
                )
            )
    return blocks


def _absorb(blocks: list[_Block], min_switch: float) -> list[_Block]:
    """Fold brief excursions back into the block they interrupted.

    Repeated rather than done in one pass on purpose: absorbing one excursion
    can bring two blocks together that were not adjacent before, and those may
    themselves surround a short third. One pass leaves that unmerged.
    """
    changed = True
    while changed and len(blocks) >= 3:
        changed = False
        for i in range(1, len(blocks) - 1):
            middle, before, after = blocks[i], blocks[i - 1], blocks[i + 1]
            if middle.seconds >= min_switch or before.key != after.key:
                continue

            before.interruptions.append(
                Interruption(
                    app=middle.sample.app,
                    title=middle.sample.title,
                    start=middle.start,
                    seconds=middle.seconds,
                    active=middle.active,
                    category=middle.sample.category,
                    project=middle.sample.project,
                )
            )
            before.interruptions.extend(middle.interruptions)
            before.interruptions.extend(after.interruptions)
            before.end = after.end
            # The excursion's own time belongs to the app that took it, not to
            # the session it interrupted. Only `after` adds active time back.
            before.active += after.active
            for title, seconds in after.titles.items():
                before.titles[title] = before.titles.get(title, 0.0) + seconds
            for name, seconds in after.categories.items():
                before.categories[name] = before.categories.get(name, 0.0) + seconds

            before.interruptions.sort(key=lambda item: item.start)
            del blocks[i : i + 2]
            changed = True
            break
    return blocks


def sessionize(
    samples: Iterable[Sample],
    *,
    interval: float | None = None,
    grace: float = GRACE,
    max_span: float | None = None,
    min_switch: float = MIN_SWITCH,
    key_of: Callable[[Sample], str] = default_key,
) -> list[Session]:
    """The whole pipeline: samples in, sessions out."""
    all_spans = spans(list(samples), interval=interval, grace=grace, max_span=max_span)
    if not all_spans:
        return []

    # Split at gaps first. A session may never straddle one — that would claim
    # continuity across a lunch break we have no evidence for.
    runs: list[list[Span]] = [[]]
    for span in all_spans:
        runs[-1].append(span)
        if span.gap_after:
            runs.append([])

    sessions: list[Session] = []
    for run in runs:
        if not run:
            continue
        for block in _absorb(_blocks(run, key_of), min_switch):
            titles = sorted(block.titles.items(), key=lambda kv: -kv[1])
            sessions.append(
                Session(
                    key=block.key,
                    app=block.sample.app,
                    category=block.busiest(block.categories, block.sample.category),
                    project=block.sample.project,
                    start=block.start,
                    end=block.end,
                    active=round(block.active, 3),
                    titles=[title for title, _ in titles],
                    interruptions=block.interruptions,
                )
            )
    return sessions


def totals(sessions: Sequence[Session], by: str = "app") -> dict[str, float]:
    """Active seconds grouped by ``app``, ``category`` or ``project``."""
    out: dict[str, float] = defaultdict(float)
    for session in sessions:
        value = getattr(session, by)
        out[value if value is not None else "—"] += session.active
        # Interruptions were folded into a session so the focus numbers read
        # correctly, but their time is not the session's. Give it back to
        # whoever took it, or the day will not add up to the day.
        for cut in session.interruptions:
            key = getattr(cut, by)
            out[key if key is not None else "—"] += cut.active
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))
