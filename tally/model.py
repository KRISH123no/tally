"""The three things tally deals in: samples, blocks and sessions.

A *sample* is one instant — what was in front, and how long since you last
touched the machine. A *block* is a run of samples that belong to the same
thing. A *session* is a block plus the short excursions that interrupted it
without really ending it.

Everything downstream of the sampler works on these and nothing else, which is
why the algorithm can be tested without a Mac.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

#: The app name recorded while the screen is locked. Recorded rather than
#: dropped — knowing the machine sat locked from 14:00 to 15:20 is information,
#: and a hole in the samples is not. Lives here, not in the sampler, because
#: the arithmetic needs to know about it and the arithmetic never touches a Mac.
LOCKED = "(locked)"


@dataclass(frozen=True, slots=True)
class Sample:
    """One observation of the front of the screen."""

    ts: float
    app: str
    bundle: str | None = None
    title: str | None = None
    #: Seconds since the last keypress or mouse movement, system-wide.
    idle: float = 0.0

    #: Filled in by the rules, not by the sampler.
    category: str = "other"
    project: str | None = None

    def labelled(self, category: str, project: str | None) -> Sample:
        return replace(self, category=category, project=project)


@dataclass(slots=True)
class Interruption:
    """A short excursion into something else, in the middle of a session."""

    app: str
    title: str | None
    start: float
    seconds: float
    #: The part of it you were actually present for. Kept separately so that
    #: totals still add up: the excursion's time belongs to the app that took
    #: it, never to the session it broke into.
    active: float = 0.0
    #: Carried so that a glance at WhatsApp is still counted as comms. Reading
    #: it back off the session would credit it to whatever it interrupted.
    category: str = "other"
    project: str | None = None


@dataclass(slots=True)
class Session:
    """A stretch of working on one thing.

    ``seconds`` is wall clock from start to end. ``active`` is the part of it
    you were actually present for — the difference is reading, thinking, and
    staring. Both are useful and they are not the same number.
    """

    key: str
    app: str
    category: str
    project: str | None
    start: float
    end: float
    active: float
    titles: list[str] = field(default_factory=list)
    interruptions: list[Interruption] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return self.end - self.start

    @property
    def title(self) -> str | None:
        """The title it spent the most time under."""
        return self.titles[0] if self.titles else None
