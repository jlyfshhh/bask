"""Judge a reading on how long it has been wrong, not on its last value.

Every humidity source in a keeper's room is cyclic. A fogger runs for two
minutes and the enclosure sits above target for twenty; a misting spikes a
screen cage to 95% and it vents back to 60% within the hour. A snapshot test
against a range asks "what was it the instant I looked", which for a cycling
source is close to a coin toss — and the guides say so outright. ReptiFiles on
ball pythons: "occasional short dips and spikes outside of the given ranges are
not likely to be harmful."

So humidity alerts on the fraction of a recent window spent out of range.

Temperature uses a shorter window than humidity. Humidity cycles on the period
of a fogger or a misting — tens of minutes — while a temperature swing is
usually a lamp ramping or a door opening, over in a few. An hour is enough to
absorb those and short enough that a genuine heating fault is still reported
promptly.

Note this counts *time out of range* rather than averaging. An average lets a
hot excursion cancel against a cold one: half an hour at 95F and half at 75F
averages to a comfortable 85F, while the animal actually spent half an hour at
95F. Counting time cannot hide that.
"""

from collections import deque

# Long enough that a fogger or misting cycle is a small part of it, short
# enough that a genuine failure is reported the same evening.
HUMIDITY_WINDOW_SECONDS = 3 * 3600
TEMPERATURE_WINDOW_SECONDS = 3600
# Alert once the majority of the window is out of range. A reading that is
# wrong half the time is a cycle; wrong nearly all the time is a shortfall.
MAX_OUT_OF_RANGE = 0.5
# Below this many samples the window cannot say anything useful, so the latest
# reading is used instead — a fresh install still alerts on its first night.
MIN_SAMPLES = 20
TREND_SECONDS = 1800


class RangeWindow:
    """Per-sensor ring of recent (timestamp, value) readings."""

    def __init__(self, window_seconds: int = HUMIDITY_WINDOW_SECONDS):
        self._window = window_seconds
        self._by_mac: dict[str, deque] = {}
        # The acceptable band last used to judge each sensor. When it changes,
        # the samples behind it belong to a different policy and must not be
        # weighed against the new one.
        self._policy: dict[str, tuple] = {}

    def record(self, mac: str, value: float | None, now: float) -> None:
        if value is None:
            return
        samples = self._by_mac.setdefault(mac, deque())
        samples.append((now, float(value)))
        cutoff = now - self._window
        while samples and samples[0][0] < cutoff:
            samples.popleft()

    def forget(self, mac: str) -> None:
        self._by_mac.pop(mac, None)
        self._policy.pop(mac, None)

    def samples(self, mac: str, now: float) -> list[float]:
        samples = self._by_mac.get(mac)
        if not samples:
            return []
        cutoff = now - self._window
        return [value for at, value in samples if at >= cutoff]

    def evaluate(self, mac: str, latest: float | None, low, high, now: float):
        """Return (ok, fraction_out_of_range, sample_count).

        Falls back to the latest reading while the window is still filling, so
        this can never be quieter than the snapshot test it replaces on a
        sensor that has only just started reporting.

        When the acceptable band changes — day flips to night, the enclosure's
        species is reassigned, or a range is edited — the window is reset so the
        old policy's samples are not judged against the new one. Otherwise a
        correctly warm daytime reading would be flagged "too hot" the instant the
        cooler night limits applied, from data gathered when they did not. After
        a reset the window refills under the new band, snapshotting the live
        reading in the meantime.
        """
        policy = (low, high)
        previous = self._policy.get(mac)
        if previous is not None and previous != policy:
            self._by_mac.pop(mac, None)
        self._policy[mac] = policy

        values = self.samples(mac, now)
        if len(values) < MIN_SAMPLES:
            if latest is None:
                return True, 0.0, len(values)
            return _in_range(latest, low, high), 0.0, len(values)
        out = sum(1 for value in values if not _in_range(value, low, high))
        fraction = out / len(values)
        return fraction <= MAX_OUT_OF_RANGE, fraction, len(values)

    def describe(self, mac: str, latest: float, low, high, now: float) -> dict:
        """Describe an out-of-range verdict for the person reading the alert.

        ``out_seconds`` is the unbroken run up to now, or None before anything
        has been recorded. ``at_least`` marks a run that reaches the oldest
        sample held, whose true start Bask cannot know. Read-only: it never
        changes what ``evaluate`` will decide.
        """
        cutoff = now - self._window
        samples = [(at, v) for at, v in self._by_mac.get(mac, ()) if at >= cutoff]
        bad = [v for _at, v in samples if not _in_range(v, low, high)]
        out_now = not _in_range(latest, low, high)
        judged = latest if out_now or not bad else bad[-1]
        started = None
        for at, value in reversed(samples):
            if _in_range(value, low, high):
                break
            started = at
        span = now - samples[0][0] if samples else 0
        # How far the reading has moved in about half an hour, so a lamp that is
        # still warming up can be told from one that has stalled.
        earlier = [v for at, v in samples if at <= now - TREND_SECONDS * 5 / 6]
        return {
            "change_30m": latest - earlier[-1] if earlier else None,
            "direction": "low" if low is not None and judged < low else "high",
            "out_now": out_now,
            "out_seconds": now - started if out_now and started is not None else None,
            "at_least": started is not None and started == samples[0][0],
            "window_out_seconds": span * len(bad) / len(samples) if samples else 0,
            "window_seconds": span,
        }


def _in_range(value, low, high) -> bool:
    if low is not None and value < low:
        return False
    if high is not None and value > high:
        return False
    return True
