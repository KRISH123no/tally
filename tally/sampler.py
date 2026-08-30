"""Reading the front of the screen, once.

The only file that knows tally runs on a Mac. Everything else works on lists
of :class:`~tally.model.Sample`, which is what makes the algorithm testable
without a laptop to look at.

Three questions, three answers of decreasing availability:

===================  ==============================  ====================
What                 How                             Permission
===================  ==============================  ====================
Which app is front   ``NSWorkspace``                 none
How long you idled   ``CGEventSource``               none
The window's title   Accessibility, then AppleScript Accessibility
===================  ==============================  ====================

The first two always work, so tally does something useful the moment it is
installed. Titles are the upgrade, and the collector degrades to app-only
rather than refusing to start — a tracker that demands a permission dialog
before it will record anything is a tracker you turn off.
"""

from __future__ import annotations

import subprocess
import time

from .model import Sample

#: What the app is called when the screen is locked. Recorded rather than
#: dropped: knowing the machine sat locked from 14:00 to 15:20 is information,
#: and a hole in the samples is not.
LOCKED = "(locked)"

_OSASCRIPT_TITLE = (
    'tell application "System Events" to tell '
    "(first application process whose frontmost is true) to "
    "get name of front window"
)


class Backend:
    """Whatever this Mac is willing to tell us, resolved once at startup."""

    def __init__(self, *, titles: bool = True) -> None:
        self.want_titles = titles
        self.title_source = "off"
        self._workspace = None
        self._quartz = None
        self._ax = None

        try:
            import AppKit
            import Quartz
        except ImportError as error:  # pragma: no cover - only off a Mac
            raise RuntimeError(
                "tally needs pyobjc on macOS: pip install 'tally[mac]'"
            ) from error

        self._workspace = AppKit.NSWorkspace.sharedWorkspace()
        self._quartz = Quartz

        if not titles:
            return

        try:
            import ApplicationServices as ax

            if ax.AXIsProcessTrusted():
                self._ax = ax
                self.title_source = "accessibility"
                return
        except ImportError:
            pass

        # No direct trust. AppleScript may still work, because it runs inside
        # System Events, which the user may have allowed instead.
        if self._osascript_title() is not None:
            self.title_source = "applescript"

    # ---------------------------------------------------------------- pieces

    def frontmost(self) -> tuple[str, str | None]:
        app = self._workspace.frontmostApplication()
        if app is None:
            return "(none)", None
        return app.localizedName() or "(unknown)", app.bundleIdentifier()

    def idle_seconds(self) -> float:
        q = self._quartz
        return float(
            q.CGEventSourceSecondsSinceLastEventType(
                q.kCGEventSourceStateHIDSystemState, q.kCGAnyInputEventType
            )
        )

    def is_locked(self) -> bool:
        session = self._quartz.CGSessionCopyCurrentDictionary()
        if not session:
            return False
        return bool(session.get("CGSSessionScreenIsLocked", False))

    def _ax_title(self) -> str | None:
        ax = self._ax
        app = self._workspace.frontmostApplication()
        if app is None:
            return None
        element = ax.AXUIElementCreateApplication(app.processIdentifier())
        error, window = ax.AXUIElementCopyAttributeValue(
            element, ax.kAXFocusedWindowAttribute, None
        )
        if error != 0 or window is None:
            return None
        error, title = ax.AXUIElementCopyAttributeValue(window, ax.kAXTitleAttribute, None)
        return str(title) if error == 0 and title else None

    def _osascript_title(self) -> str | None:
        try:
            done = subprocess.run(
                ["osascript", "-e", _OSASCRIPT_TITLE],
                capture_output=True,
                text=True,
                timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        title = done.stdout.strip()
        return title or None

    def title(self) -> str | None:
        if self.title_source == "accessibility":
            return self._ax_title()
        if self.title_source == "applescript":
            return self._osascript_title()
        return None

    # ------------------------------------------------------------------ one

    def sample(self, *, now: float | None = None) -> Sample:
        ts = time.time() if now is None else now
        idle = self.idle_seconds()

        if self.is_locked():
            return Sample(ts=ts, app=LOCKED, bundle=None, title=None, idle=idle)

        app, bundle = self.frontmost()
        title = None
        try:
            title = self.title()
        except Exception:
            # A title is a nicety. An app that refuses to describe its window,
            # or dies mid-question, must not take the collector down with it.
            title = None
        return Sample(ts=ts, app=app, bundle=bundle, title=title, idle=idle)
