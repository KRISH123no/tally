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

from .model import LOCKED, Sample

__all__ = ["LOCKED", "Backend", "clean_name", "pick_frontmost"]

#: Direction marks and other invisible formatting characters that some apps
#: carry in their names. WhatsApp reports itself with a left-to-right mark in
#: front, which turns a grouping key into one that never matches the same app.
_INVISIBLE = dict.fromkeys(
    [0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x200B, 0xFEFF], None
)


def clean_name(name: str | None) -> str:
    return (name or "").translate(_INVISIBLE).strip() or "(unknown)"


def pick_frontmost(windows) -> tuple[str, int] | None:
    """The owner of the frontmost ordinary window, from a window-server listing.

    The listing comes back front to back. Layer 0 is where ordinary
    application windows live; the menu bar, the Dock, Control Centre and
    notification banners all sit on higher layers and are never what you are
    looking at. Taking the first layer-0 entry is therefore the frontmost app.

    Kept as a plain function over the listing so it can be tested without a
    window server to ask.
    """
    for window in windows or []:
        if window.get("kCGWindowLayer") != 0:
            continue
        name = clean_name(window.get("kCGWindowOwnerName"))
        if name == "(unknown)":
            continue
        return name, int(window.get("kCGWindowOwnerPID") or 0)
    return None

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
        """Which app is in front, asked of the window server rather than cached.

        ``NSWorkspace.frontmostApplication`` is maintained by notifications
        delivered through a run loop. A collector has no run loop, so it never
        receives them: it latches onto whatever was in front when it started
        and reports that forever. Nineteen days of this database say "Google
        Chrome" for exactly that reason.

        The window server is asked directly instead — no cache, no run loop,
        no permission needed for the owner's name.
        """
        found = pick_frontmost(self._window_list())
        if found is not None:
            name, pid = found
            return name, self._bundle_for(pid)

        # Nothing on screen with an ordinary window: a full-screen space in
        # transition, or every app hidden. Fall back, but service the run loop
        # first so the answer is at least current.
        self._pump()
        app = self._workspace.frontmostApplication()
        if app is None:
            return "(none)", None
        return clean_name(app.localizedName()), app.bundleIdentifier()

    def _window_list(self):
        q = self._quartz
        return q.CGWindowListCopyWindowInfo(
            q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements,
            q.kCGNullWindowID,
        )

    def _bundle_for(self, pid: int) -> str | None:
        if not pid:
            return None
        import AppKit

        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        return app.bundleIdentifier() if app is not None else None

    def _pump(self) -> None:
        """Let pending workspace notifications be delivered."""
        try:
            from CoreFoundation import CFRunLoopRunInMode, kCFRunLoopDefaultMode

            CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.02, False)
        except Exception:
            pass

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
