"""The collector loop, and teaching launchd to keep it alive.

Two details that a naive loop gets wrong.

**Sleep drifts.** ``time.sleep(30)`` in a loop is thirty seconds *plus* however
long the sample took, every time, so the samples walk slowly out of step and
the day's arithmetic quietly stops being clean. The loop sleeps until the next
multiple of the interval instead.

**Committing every sample flogs the disk.** Once every thirty seconds forever
is a lot of tiny writes on a laptop that would rather be asleep. Samples are
held in memory and flushed in batches, and flushed unconditionally on the way
out, so a stop never loses what was in hand.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from .rules import Rules
from .sampler import Backend
from .store import Store

LABEL = "com.tally.collector"
#: Samples held before a write. Ten at the default interval is five minutes,
#: which bounds what a hard power-off can cost you.
BATCH = 10
FLUSH_AFTER = 300.0


def collect(
    store: Store,
    rules: Rules,
    *,
    interval: float = 30.0,
    titles: bool = True,
    limit: int | None = None,
    backend: Backend | None = None,
    verbose: bool = False,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Sample until told to stop. Returns how many samples were written.

    ``now`` and ``sleep`` are injected so the pacing can be tested against a
    clock that does not tick on its own. Asserting on real sleeps means
    asserting on the scheduler's mood, which is how you get a test that passes
    on a laptop and fails on a busy build machine.
    """
    backend = backend or Backend(titles=titles)
    pending: list = []
    written = 0
    last_flush = now()
    running = True

    def stop(_signum, _frame):
        nonlocal running
        running = False

    previous = [signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM)]

    try:
        while running:
            sample = rules.apply(backend.sample(now=now()))
            pending.append(sample)
            if verbose:
                print(
                    f"{time.strftime('%H:%M:%S')}  {sample.app[:20]:<20} "
                    f"{sample.category:<7} idle {sample.idle:5.0f}s  {sample.title or ''}"[:110],
                    flush=True,
                )

            moment = now()
            # The very first sample is written straight away. Otherwise a fresh
            # install reports an empty database for five minutes and there is
            # no way to tell a working collector from a crashed one.
            if written == 0 or len(pending) >= BATCH or moment - last_flush >= FLUSH_AFTER:
                written += store.extend(pending)
                pending.clear()
                last_flush = moment

            if limit is not None and written + len(pending) >= limit:
                break

            # Wake on the interval boundary, not the interval after whatever
            # the last sample happened to cost.
            target = (int(now() / interval) + 1) * interval
            while running:
                remaining = target - now()
                if remaining <= 0:
                    break
                sleep(min(remaining, 0.5))
    finally:
        written += store.extend(pending)
        for sig, handler in zip((signal.SIGINT, signal.SIGTERM), previous, strict=True):
            signal.signal(sig, handler)

    return written


# ------------------------------------------------------------------ launchd


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def package_root() -> Path:
    """The directory that has to be importable for ``python -m tally`` to work.

    launchd starts an agent from ``/``, not from wherever you typed the install
    command, so a source checkout that was never actually installed is on no
    import path at all. Pinning it here means a cloned repo works without a
    ``pip install`` — and if the repo is later moved, the check below says so
    instead of the agent crash-looping into a log nobody reads.
    """
    return Path(__file__).resolve().parent.parent


def check_agent_can_start(python: str) -> None:
    """Run what launchd will run, from where launchd will run it."""
    try:
        done = subprocess.run(
            [python, "-c", "import tally"],
            capture_output=True,
            text=True,
            cwd="/",
            env={**os.environ, "PYTHONPATH": str(package_root())},
            timeout=30,
        )
    except OSError as error:
        raise RuntimeError(f"cannot run {python}: {error}") from error
    if done.returncode != 0:
        raise RuntimeError(
            f"{python} cannot import tally when started outside the repository.\n"
            f"  install it into that interpreter first:  {python} -m pip install -e ."
        )


def build_plist(*, python: str | None = None, interval: float = 30.0) -> str:
    python = python or sys.executable
    log = Path.home() / ".tally" / "collector.log"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>{LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{python}</string>
        <string>-m</string>
        <string>tally</string>
        <string>collect</string>
        <string>--interval</string>
        <string>{interval:g}</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PYTHONPATH</key><string>{package_root()}</string>
    </dict>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>ProcessType</key><string>Background</string>
    <key>LowPriorityIO</key><true/>
    <key>StandardErrorPath</key><string>{log}</string>
    <key>StandardOutPath</key><string>{log}</string>
</dict>
</plist>
"""


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["launchctl", *args], capture_output=True, text=True)
    except OSError:
        # No launchd here, so there is no agent and never was. Reporting on an
        # exported database from another machine is a reasonable thing to do,
        # and it must not die on `status`.
        return subprocess.CompletedProcess(args, 127, "", "launchctl not found")


def install(*, interval: float = 30.0, python: str | None = None) -> Path:
    if sys.platform != "darwin":
        raise RuntimeError("the collector runs at login through launchd, which is macOS only")
    check_agent_can_start(python or sys.executable)
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    (Path.home() / ".tally").mkdir(parents=True, exist_ok=True)
    path.write_text(build_plist(python=python, interval=interval), encoding="utf-8")

    target = f"gui/{os.getuid()}"
    _launchctl("bootout", f"{target}/{LABEL}")  # ignore failure: may not be loaded
    done = _launchctl("bootstrap", target, str(path))
    if done.returncode != 0:
        # Older launchctl, or a system that dislikes bootstrap.
        _launchctl("load", "-w", str(path))
    return path


def uninstall() -> bool:
    path = plist_path()
    _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    _launchctl("unload", str(path))
    if path.exists():
        path.unlink()
        return True
    return False


def is_running() -> bool:
    done = _launchctl("list")
    return any(LABEL in line for line in done.stdout.splitlines())
