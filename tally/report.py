"""Turning sessions into something worth reading in a terminal.

Two numbers appear everywhere and they are not the same. **At the machine** is
wall clock from the first sample of the day to the last, minus the gaps.
**Active** is the part of it you were present for. The distance between them
is the honest part of the report — it is lunch, it is a lecture you left the
laptop open through, and it is the reason screen-time figures always feel too
high.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from datetime import date, datetime
from statistics import median

from .model import LOCKED, Sample, Session
from .sessionize import MAX_SPAN, infer_interval, totals

BLOCKS = " ▏▎▍▌▋▊▉█"

#: A letter and a colour per category. The letter carries the meaning so the
#: strip still reads when piped to a file; the colour makes it quick.
CATEGORIES = {
    "code": ("c", "\033[38;5;35m"),
    "write": ("w", "\033[38;5;39m"),
    "comms": ("m", "\033[38;5;214m"),
    "browse": ("b", "\033[38;5;104m"),
    "media": ("v", "\033[38;5;169m"),
    "study": ("s", "\033[38;5;227m"),
    "admin": ("a", "\033[38;5;245m"),
    "away": ("_", "\033[38;5;238m"),
    "other": ("·", "\033[38;5;240m"),
}
RESET = "\033[0m"
DIM = "\033[2m"


def colour_enabled(stream=None) -> bool:
    stream = stream or sys.stdout
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TALLY_COLOR") == "always":
        return True
    return hasattr(stream, "isatty") and stream.isatty()


def hms(seconds: float) -> str:
    """Durations the way a person says them out loud."""
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, _ = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes}m"


def bar(fraction: float, width: int = 30) -> str:
    """A bar with eighth-of-a-character resolution.

    Rounding to whole blocks makes every small number look like the same
    small number; the partial block keeps 3% and 7% visibly different.
    """
    fraction = max(0.0, min(1.0, fraction))
    eighths = round(fraction * width * 8)
    full, rest = divmod(eighths, 8)
    return ("█" * full + (BLOCKS[rest] if rest else "")).ljust(width)


def category_of(sessions: Sequence[Session], by: str) -> dict[str, str]:
    """Which category each app or project mostly belongs to.

    So that a bar for WhatsApp is the same orange as the comms bar above it.
    Mostly, not always: a browser is three categories depending on the tab, and
    the one it spent longest in is the honest answer.
    """
    weights: dict[str, dict[str, float]] = {}
    for session in sessions:
        name = getattr(session, by)
        if name is None:
            continue
        bucket = weights.setdefault(name, {})
        bucket[session.category] = bucket.get(session.category, 0.0) + session.active
    return {
        name: max(bucket.items(), key=lambda kv: kv[1])[0]
        for name, bucket in weights.items()
        if bucket
    }


def _rows(
    mapping: dict[str, float],
    *,
    width: int,
    limit: int,
    colour: bool,
    tints: dict[str, str] | None = None,
) -> list[str]:
    if not mapping:
        return []
    biggest = max(mapping.values()) or 1.0
    total = sum(mapping.values()) or 1.0
    lines = []
    for name, seconds in list(mapping.items())[:limit]:
        bucket = (tints or {}).get(name, name)
        tint = CATEGORIES.get(bucket, ("", ""))[1] if colour else ""
        end = RESET if tint else ""
        share = f"{seconds / total * 100:4.0f}%"
        lines.append(
            f"  {name[:14]:<14} {tint}{bar(seconds / biggest, width)}{end} "
            f"{hms(seconds):>7} {share}"
        )
    return lines


def timeline(samples: Sequence[Sample], day: date, *, width: int = 96, colour: bool = False) -> list[str]:
    """One character per slice of the day, showing what held each slice."""
    from .store import day_bounds

    start, end = day_bounds(day)
    slot = (end - start) / width
    buckets: list[dict[str, float]] = [{} for _ in range(width)]
    interval = infer_interval(samples)
    ceiling = max(MAX_SPAN, interval * 2.5)

    for index, sample in enumerate(samples):
        following = samples[index + 1] if index + 1 < len(samples) else None
        span = interval
        if following is not None:
            raw = following.ts - sample.ts
            span = raw if 0 < raw <= ceiling else interval
        column = int((sample.ts - start) / slot)
        if 0 <= column < width:
            weights = buckets[column]
            weights[sample.category] = weights.get(sample.category, 0.0) + span

    strip = []
    for weights in buckets:
        if not weights:
            strip.append(f"{DIM}·{RESET}" if colour else " ")
            continue
        top = max(weights.items(), key=lambda kv: kv[1])[0]
        letter, tint = CATEGORIES.get(top, ("?", ""))
        strip.append(f"{tint}{letter}{RESET}" if colour else letter)

    axis = [" "] * width
    for hour in range(0, 24, 3):
        column = int(hour / 24 * width)
        label = f"{hour:02d}"
        axis[column : column + len(label)] = list(label)

    return ["  " + "".join(axis), "  " + "".join(strip)]


def focus_lines(sessions: Sequence[Session], active: float) -> list[str]:
    """The numbers that separate four focused hours from four scattered ones."""
    if not sessions:
        return ["  no sessions"]

    lengths = [s.active for s in sessions if s.active > 0]
    cuts = [cut for s in sessions for cut in s.interruptions]
    longest = max(sessions, key=lambda s: s.active)
    hours = active / 3600 or 1.0
    switches = (len(sessions) - 1 + len(cuts)) / hours

    where = longest.project or longest.app
    lines = [
        f"  {len(sessions)} session{'s' if len(sessions) != 1 else ''} · median {hms(median(lengths)) if lengths else '0s'}"
        f" · longest {hms(longest.active)} on {where}",
        f"  {switches:.0f} switches an hour"
        + (
            f" · {len(cuts)} interruptions costing {hms(sum(c.seconds for c in cuts))}"
            if cuts
            else " · no interruptions"
        ),
    ]
    return lines


def wall_and_active(samples: Sequence[Sample], sessions: Sequence[Session]) -> tuple[float, float]:
    """Seconds at the machine, and seconds actually present."""
    interval = infer_interval(samples)
    ceiling = max(MAX_SPAN, interval * 2.5)
    at_machine = 0.0
    for index, sample in enumerate(samples):
        if sample.app == LOCKED:
            continue  # a laptop locked overnight is not eight hours at the desk
        if index + 1 >= len(samples):
            at_machine += interval
            continue
        raw = samples[index + 1].ts - sample.ts
        at_machine += raw if 0 < raw <= ceiling else interval
    active = sum(s.active for s in sessions) + sum(
        c.active for s in sessions for c in s.interruptions
    )
    return at_machine, active


def day_report(
    samples: Sequence[Sample],
    sessions: Sequence[Session],
    day: date,
    *,
    colour: bool | None = None,
    width: int = 30,
) -> str:
    colour = colour_enabled() if colour is None else colour
    heading = day.strftime("%A %-d %B")

    if not samples:
        return f"{heading}\n\n  nothing recorded. is the collector running? `tally status`"

    at_machine, active = wall_and_active(samples, sessions)
    out = [
        f"{heading}{' ' * max(1, 52 - len(heading))}"
        f"active {hms(active)} of {hms(at_machine)} at the machine",
        "",
    ]
    out += _rows(totals(sessions, "category"), width=width, limit=8, colour=colour)
    out.append("")
    out += _rows(
        totals(sessions, "app"),
        width=width,
        limit=8,
        colour=colour,
        tints=category_of(sessions, "app"),
    )

    projects = {k: v for k, v in totals(sessions, "project").items() if k != "—"}
    if projects:
        out.append("")
        out += _rows(
            projects,
            width=width,
            limit=6,
            colour=colour,
            tints=category_of(sessions, "project"),
        )

    out.append("")
    out += timeline(samples, day, colour=colour)
    out.append("")
    out += focus_lines(sessions, active)
    return "\n".join(out)


def week_report(
    per_day: Sequence[tuple[date, Sequence[Sample], Sequence[Session]]],
    *,
    colour: bool | None = None,
) -> str:
    colour = colour_enabled() if colour is None else colour
    rows = [(day, *wall_and_active(samples, sessions)) for day, samples, sessions in per_day]
    peak = max((active for _, _, active in rows), default=0.0) or 1.0

    out = [f"{'':11}{'':32}{'active':>8}{'at machine':>12}", ""]
    for day, at_machine, active in rows:
        tint = "\033[38;5;35m" if colour else ""
        end = RESET if tint else ""
        out.append(
            f"  {day.strftime('%a %d'):<9}{tint}{bar(active / peak, 30)}{end}"
            f"{hms(active):>8}{hms(at_machine):>12}"
        )

    grand_active = sum(active for _, _, active in rows)
    grand_wall = sum(wall for _, wall, _ in rows)
    days = sum(1 for _, _, active in rows if active > 0)
    out += [
        "",
        f"  {'total':<9}{'':30}{hms(grand_active):>8}{hms(grand_wall):>12}",
        f"  {DIM if colour else ''}{hms(grand_active / max(days, 1))} a day"
        f" across {days} day{'s' if days != 1 else ''}{RESET if colour else ''}",
    ]

    combined: dict[str, float] = {}
    for _, _, sessions in per_day:
        for name, seconds in totals(sessions, "project").items():
            if name != "—":
                combined[name] = combined.get(name, 0.0) + seconds
    if combined:
        ranked = dict(sorted(combined.items(), key=lambda kv: -kv[1]))
        tints: dict[str, str] = {}
        for _, _, sessions in per_day:
            tints.update(category_of(sessions, "project"))
        out.append("")
        out += _rows(ranked, width=30, limit=8, colour=colour, tints=tints)
    return "\n".join(out)


def sessions_report(sessions: Sequence[Session], *, limit: int = 25) -> str:
    if not sessions:
        return "  no sessions"
    out = []
    for session in sorted(sessions, key=lambda s: -s.active)[:limit]:
        started = datetime.fromtimestamp(session.start).strftime("%H:%M")
        name = session.project or session.app
        cuts = (
            f"  {DIM}({len(session.interruptions)} interruptions){RESET}"
            if session.interruptions
            else ""
        )
        title = f"  {DIM}{session.title[:44]}{RESET}" if session.title else ""
        out.append(f"  {started}  {hms(session.active):>7}  {name[:22]:<22}{title}{cuts}")
    return "\n".join(out)
