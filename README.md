# tally

[![CI](https://github.com/KRISH123no/tally/actions/workflows/ci.yml/badge.svg)](https://github.com/KRISH123no/tally/actions/workflows/ci.yml)

![a day's report: hours by category, by app and by project, a timeline of the day, and focus statistics](assets/demo.svg)

**Where your time actually goes.** A passive tracker for macOS that samples what is in front of you,
works out which stretches were real sittings, and tells you how fragmented your day was. Everything
stays in one SQLite file on your machine. Nothing is uploaded, and there is nothing to upload it to.

```bash
pip install -e ".[mac,dev]"     # not optional: launchd starts the agent from /
tally demo             # see a report without waiting a week for data
tally doctor           # what this Mac will and will not tell us
tally install          # start collecting at login
tally today            # and then, later
```

`tally demo` is real output from the picture above: a generated day, run through the same reporting
code your own samples go through.

## What it records

Every thirty seconds: the frontmost app, its window title, and how long since you last touched the
keyboard. That is all — **82 KB a day** measured over a month of ten-hour days, so about 30 MB a
year. `tally prune --days 365` drops anything older.

| | | |
|---|---|---|
| **Which app is in front** | the window server, asked directly | no permission |
| **Seconds since you last typed** | `CGEventSource` | no permission |
| **The window's title** | Accessibility, falling back to AppleScript | Accessibility |

The first two always work, so tally does something useful the minute it is installed. Titles are the
upgrade — they turn *"Terminal, 4h10m"* into *"gameboy, 3h10m"* — and it degrades to app-only rather
than refusing to start. `tally doctor` says which of the three you have.

## The part worth reading

A sampler produces a point every thirty seconds. On its own that is twenty thousand rows and no
meaning. Three problems stand between those rows and a sentence about your day.

**A sample is a point, not a duration.** It says what was in front *then*. The time it stands for is
the distance to the next sample and no further — if the laptop slept for four hours, the sample
before the nap must not be credited with four hours of Safari. Anything wider than a couple of
intervals is a hole, and nothing is invented across it.

**Being at the machine is not using it.** The idle clock says how long since your last keystroke,
which lets the arithmetic run backwards: a sample reporting 90 seconds of idle *proves* you stopped
90 seconds before it was taken, so the tail of the previous span was not active. A two-and-a-half
minute grace keeps reading, watching and thinking from being scored as absence. This is why the
report carries two numbers — **active**, and **at the machine** — and why the gap between them is
the honest part.

**A three-second glance at WhatsApp is not the end of a session.** It is an interruption. Ending the
session there would report twelve fragments where there was one long stretch broken twelve times,
which is a different claim about your day, and the wrong one. So excursions shorter than 90 seconds
are folded back into the session they broke into — repeatedly, because absorbing one can bring two
blocks together that were not adjacent before.

That last one is where the accounting gets easy to break, so there is a test for it. The excursion's
seconds belong to the app that took them and never to the session it interrupted, and the day still
has to add up to the day.

## Two smaller decisions

**The sampling rate is read off the data, not assumed.** The last sample of a run has nothing after
it to measure against, so it is credited with one interval — and if the collector was running every
two seconds while the constant said thirty, that sample arrives twenty-eight seconds overweight. The
interval is the median gap between consecutive samples, which ignores lunch breaks because the middle
value never lands on one.

**A session's category is the one it spent longest in.** Taking it from the first sample means a
browser that drifts into YouTube stays labelled *browse* for the whole afternoon.

## Titles leak, so they are redacted on the way in

Window titles carry document names, customer names, the subject line of an email, and sometimes a
token pasted into a shell. Redaction runs *before* anything reaches the database — emails, API keys
and long numbers are replaced by placeholders, and a rule cannot match on a secret that was meant to
be hidden.

```bash
tally rules init      # copy the rules to ~/.tally/rules.toml and edit them
tally relabel         # apply your edits to everything already recorded
tally forget '%bank%' # delete anything matching, permanently
tally collect --no-titles
```

## What the tests check

```bash
pytest -q      # 123 tests, under a second
ruff check .
```

Only the sampler needs a Mac. Everything else — the whole algorithm, the rules, the reports — is
pure functions over lists of samples, which is why the interesting parts are tested by building days
by hand and why CI runs on Linux as well as macOS.

Days built by hand include: a laptop that slept for four hours, a sample stream where nobody touched
the keyboard for twenty minutes, three separate glances at a phone app inside one sitting, two
projects open in the same editor, and a collector running fifteen times faster than the default.

Bugs the suite caught while this was being written:

- **Interruption time vanished from the totals.** Folding a glance at WhatsApp into a coding session
  made the focus numbers read correctly and quietly deleted those seconds from the day. They belong
  to WhatsApp; now they go there.
- **And then landed in the wrong bucket.** Once given back, they were credited as *other* rather than
  *comms*, because the interruption did not carry its own category.
- **A session took its category from its first sample**, so ten minutes of documentation followed by
  three hours of YouTube was three hours of *browse*.

## Commands

| | |
|---|---|
| `tally today` · `yesterday` · `today 2026-08-30` | one day in full |
| `tally week` | seven days, with the projects underneath |
| `tally sessions` | the day's sittings, longest first |
| `tally install` · `uninstall` · `status` | the launchd agent |
| `tally collect -v` | run the collector in this terminal and watch it |
| `tally rules` · `relabel` · `forget` · `prune` | classification, deletion, retention |
| `tally export --format json` | your raw samples, to do anything else with |

## Layout

| File | Lines | Role |
|---|---:|---|
| `cli.py` | 352 | the commands |
| `report.py` | 308 | aggregation, bars, the timeline strip |
| `sessionize.py` | 306 | spans, idle correction, gaps, interruptions |
| `rules.py` | 222 | classification and redaction |
| `store.py` | 197 | SQLite, local day boundaries, relabelling |
| `daemon.py` | 219 | the collector loop and the launchd agent |
| `sampler.py` | 227 | the only file that knows this is a Mac |
| `demo.py` `model.py` | 168 | a generated day, and the three types |

2,008 lines of implementation, 1,107 of tests.

## Not implemented

- **macOS only.** The sampler is 154 lines against three Apple frameworks; the other 1,700 are
  portable. A Linux backend is an afternoon on X11 and a harder question on Wayland.
- **No browser tabs.** A browser reports one title — the active tab — so time in a background tab is
  invisible, and switching tabs inside one window is not a switch.
- **No manual corrections.** You cannot tell it that half an hour in Chrome was research rather than
  distraction. The rules can only judge by app and title.
- **Idle is system-wide.** Watching a two-hour film registers as two hours at the machine and almost
  no active time. That is arguably correct, and it will still look wrong the first time you see it.
  A *locked* screen is different — that is scored as away outright, whatever the idle clock says.
- **No goals, streaks or nagging.** It reports. It does not have opinions about your day.

## Licence

MIT.
