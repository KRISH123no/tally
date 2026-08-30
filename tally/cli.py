"""``tally today``, ``week``, ``sessions``, and the plumbing behind them."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from . import __version__
from .report import (
    DIM,
    RESET,
    colour_enabled,
    day_report,
    sessions_report,
    week_report,
)
from .rules import DEFAULT_RULES, Rules
from .sessionize import sessionize
from .store import Store, default_path

RULES_PATH = Path.home() / ".tally" / "rules.toml"


def _parse_day(text: str | None) -> date:
    if text in (None, "today"):
        return date.today()
    if text == "yesterday":
        return date.today() - timedelta(days=1)
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise SystemExit(
            f"not a date: {text!r} (use YYYY-MM-DD, today or yesterday)"
        ) from None


def _open(args) -> tuple[Store, Rules]:
    return Store(args.db), Rules.load(Path(args.rules) if args.rules else RULES_PATH)


def _sessions_for(store: Store, day: date):
    samples = store.day(day)
    return samples, sessionize(samples)


# --------------------------------------------------------------- commands


def cmd_today(args) -> int:
    store, _ = _open(args)
    day = _parse_day(args.day)
    samples, sessions = _sessions_for(store, day)
    print(day_report(samples, sessions, day))
    return 0


def cmd_week(args) -> int:
    store, _ = _open(args)
    last = _parse_day(args.day)
    first = last - timedelta(days=args.days - 1)
    per_day = []
    for day, samples in store.days(first, last):
        per_day.append((day, samples, sessionize(samples)))
    print(week_report(per_day))
    return 0


def cmd_sessions(args) -> int:
    store, _ = _open(args)
    day = _parse_day(args.day)
    _, sessions = _sessions_for(store, day)
    print(sessions_report(sessions, limit=args.limit))
    return 0


def cmd_demo(args) -> int:
    """Report on a generated day, so the output can be seen before you have one."""
    from .demo import build_day

    day = _parse_day(args.day)
    samples = build_day(day)
    print(day_report(samples, sessionize(samples), day))
    print(f"\n  {DIM}a generated day — `tally today` reports on your own{RESET}")
    return 0


def cmd_collect(args) -> int:
    from .daemon import collect

    store, rules = _open(args)
    if args.verbose:
        print(
            f"collecting every {args.interval:g}s into {store.path}\n"
            "ctrl-c to stop\n",
            flush=True,
        )
    written = collect(
        store,
        rules,
        interval=args.interval,
        titles=not args.no_titles,
        limit=args.limit,
        verbose=args.verbose,
    )
    print(f"\nwrote {written} samples")
    return 0


def cmd_install(args) -> int:
    from .daemon import install, is_running

    try:
        path = install(interval=args.interval)
    except RuntimeError as error:
        print(error)
        return 1
    print(f"installed {path}")
    print("running" if is_running() else "installed but not running — check ~/.tally/collector.log")
    return 0


def cmd_uninstall(args) -> int:
    from .daemon import uninstall

    print("removed" if uninstall() else "nothing installed")
    return 0


def cmd_status(args) -> int:
    from .daemon import is_running, plist_path

    store, _ = _open(args)
    span = store.span()
    running = is_running()

    print(f"collector   {'running' if running else 'not running'}")
    print(f"agent       {plist_path() if plist_path().exists() else 'not installed'}")
    print(f"database    {store.path}")
    size = store.path.stat().st_size if store.path.exists() else 0
    print(f"samples     {store.count():,} ({size / 1e6:.1f} MB)")
    if span:
        first = datetime.fromtimestamp(span[0]).strftime("%Y-%m-%d %H:%M")
        last = datetime.fromtimestamp(span[1]).strftime("%Y-%m-%d %H:%M")
        print(f"covering    {first}  to  {last}")
        days = max((span[1] - span[0]) / 86400, 1 / 24)
        print(f"growth      {size / 1e6 / days:.1f} MB a day at this rate")
    return 0


def cmd_doctor(args) -> int:
    """What this Mac will and will not tell us, and what to do about it."""
    colour = colour_enabled()
    tick, cross = ("✓", "✗")

    try:
        from .sampler import Backend

        backend = Backend()
    except RuntimeError as error:
        print(f"{cross} {error}")
        return 1

    app, bundle = backend.frontmost()
    print(f"{tick} frontmost app     {app} ({bundle})            no permission needed")
    print(f"{tick} idle clock        {backend.idle_seconds():.0f}s since last input      no permission needed")

    if backend.title_source == "off":
        print(f"{cross} window titles     unavailable")
        print()
        print("  Titles are what turn 'Terminal, 4h' into 'gameboy, 4h'. To enable:")
        print("  System Settings → Privacy & Security → Accessibility → add your terminal")
        print(f"  {DIM if colour else ''}tally still records apps and idle time without it.{RESET if colour else ''}")
        return 0

    print(f"{tick} window titles     via {backend.title_source}       {backend.title() or '(untitled)'}")
    print()
    print(f"  {DIM if colour else ''}everything tally needs is available.{RESET if colour else ''}")
    return 0


def cmd_rules(args) -> int:
    if args.action == "path":
        print(RULES_PATH)
        return 0
    if args.action == "init":
        RULES_PATH.parent.mkdir(parents=True, exist_ok=True)
        if RULES_PATH.exists() and not args.force:
            print(f"{RULES_PATH} exists — pass --force to overwrite")
            return 1
        RULES_PATH.write_text(DEFAULT_RULES, encoding="utf-8")
        print(f"wrote {RULES_PATH}")
        return 0
    # check
    try:
        rules = Rules.load(RULES_PATH)
    except ValueError as error:
        print(f"✗ {error}")
        return 1
    where = RULES_PATH if RULES_PATH.exists() else "built-in defaults"
    print(f"✓ {len(rules.rules)} rules, {len(rules.redactions)} redactions — {where}")
    return 0


def cmd_relabel(args) -> int:
    store, rules = _open(args)
    changed = store.relabel(rules)
    print(f"relabelled {changed:,} of {store.count():,} samples")
    return 0


def cmd_forget(args) -> int:
    store, _ = _open(args)
    removed = store.forget(args.pattern)
    print(f"deleted {removed:,} samples matching {args.pattern!r}")
    return 0


def cmd_prune(args) -> int:
    store, _ = _open(args)
    cutoff = datetime.now().timestamp() - args.days * 86400
    removed = store.prune(cutoff)
    print(f"deleted {removed:,} samples older than {args.days} days")
    return 0


def cmd_export(args) -> int:
    store, _ = _open(args)
    last = _parse_day(args.day)
    first = last - timedelta(days=args.days - 1)
    from .store import day_bounds

    samples = store.between(day_bounds(first)[0], day_bounds(last)[1])

    if args.format == "json":
        json.dump(
            [
                {
                    "ts": s.ts,
                    "app": s.app,
                    "bundle": s.bundle,
                    "title": s.title,
                    "idle": s.idle,
                    "category": s.category,
                    "project": s.project,
                }
                for s in samples
            ],
            sys.stdout,
            indent=2,
        )
        print()
    else:
        writer = csv.writer(sys.stdout)
        writer.writerow(["ts", "app", "bundle", "title", "idle", "category", "project"])
        for s in samples:
            writer.writerow([s.ts, s.app, s.bundle, s.title, s.idle, s.category, s.project])
    return 0


# ------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tally", description="where your time actually goes"
    )
    parser.add_argument("--version", action="version", version=f"tally {__version__}")
    parser.add_argument("--db", default=str(default_path()), help="database path")
    parser.add_argument("--rules", help="rules file (default ~/.tally/rules.toml)")
    sub = parser.add_subparsers(dest="command")

    def day_arg(p, default="today"):
        p.add_argument("day", nargs="?", default=default, help="YYYY-MM-DD, today, yesterday")

    today = sub.add_parser("today", help="one day, in detail")
    day_arg(today)
    today.set_defaults(func=cmd_today)

    yesterday = sub.add_parser("yesterday", help="shorthand for `today yesterday`")
    yesterday.set_defaults(func=cmd_today, day="yesterday")

    week = sub.add_parser("week", help="the last seven days")
    day_arg(week)
    week.add_argument("--days", type=int, default=7)
    week.set_defaults(func=cmd_week)

    sessions = sub.add_parser("sessions", help="the day's sessions, longest first")
    day_arg(sessions)
    sessions.add_argument("--limit", type=int, default=25)
    sessions.set_defaults(func=cmd_sessions)

    demo = sub.add_parser("demo", help="report on a generated day, no data needed")
    day_arg(demo)
    demo.set_defaults(func=cmd_demo)

    collect = sub.add_parser("collect", help="run the collector in this terminal")
    collect.add_argument("--interval", type=float, default=30.0)
    collect.add_argument("--no-titles", action="store_true", help="record app names only")
    collect.add_argument("--limit", type=int, help="stop after N samples")
    collect.add_argument("-v", "--verbose", action="store_true")
    collect.set_defaults(func=cmd_collect)

    install = sub.add_parser("install", help="start the collector at login")
    install.add_argument("--interval", type=float, default=30.0)
    install.set_defaults(func=cmd_install)

    sub.add_parser("uninstall", help="stop and remove it").set_defaults(func=cmd_uninstall)
    sub.add_parser("status", help="is it running, and how much has it seen").set_defaults(
        func=cmd_status
    )
    sub.add_parser("doctor", help="what this Mac will tell us").set_defaults(func=cmd_doctor)

    rules = sub.add_parser("rules", help="init, check or locate the rules file")
    rules.add_argument("action", choices=["init", "check", "path"], nargs="?", default="check")
    rules.add_argument("--force", action="store_true")
    rules.set_defaults(func=cmd_rules)

    sub.add_parser("relabel", help="re-run the rules over everything recorded").set_defaults(
        func=cmd_relabel
    )

    forget = sub.add_parser("forget", help="delete samples matching a LIKE pattern")
    forget.add_argument("pattern")
    forget.set_defaults(func=cmd_forget)

    prune = sub.add_parser("prune", help="delete samples older than N days")
    prune.add_argument("--days", type=int, default=365)
    prune.set_defaults(func=cmd_prune)

    export = sub.add_parser("export", help="dump raw samples as CSV or JSON")
    day_arg(export)
    export.add_argument("--days", type=int, default=1)
    export.add_argument("--format", choices=["csv", "json"], default="csv")
    export.set_defaults(func=cmd_export)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
