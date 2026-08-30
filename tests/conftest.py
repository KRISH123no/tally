"""Building sample streams by hand, because the algorithm is the product."""

import pytest

from tally.model import Sample

INTERVAL = 30.0


def stream(*runs, start=1_000_000.0, interval=INTERVAL, idle=1.0):
    """``stream(("Code", 10), ("WhatsApp", 2))`` — ten samples then two.

    Each run is ``(app, count)`` or ``(app, count, {overrides})``. Timestamps
    march forward by ``interval``, which is what a healthy collector produces.
    """
    samples = []
    ts = start
    for run in runs:
        app, count = run[0], run[1]
        extra = run[2] if len(run) > 2 else {}
        for _ in range(count):
            samples.append(
                Sample(
                    ts=ts,
                    app=app,
                    bundle=extra.get("bundle"),
                    title=extra.get("title"),
                    idle=extra.get("idle", idle),
                    category=extra.get("category", "other"),
                    project=extra.get("project"),
                )
            )
            ts += interval
    return samples


@pytest.fixture
def store():
    from tally.store import Store

    with Store(":memory:") as db:
        yield db
