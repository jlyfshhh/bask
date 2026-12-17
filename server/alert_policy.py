"""Decide which of an enclosure's problems are worth a phone notification.

The dashboard shows everything that is out of range. A phone alert has a much
higher bar: a keeper who is pinged for every lamp warming up in the morning,
every reading 0.1° past its limit and every Bluetooth hiccup soon stops reading
any of them. One real day on a 19-enclosure room produced ~80 alerts of which
about five needed a person.

Everything here is pure. ``actionable`` returns a copy of the dashboard row with
only the problems that pass, so the alert text describes exactly what the alert
is about. Cooldowns live in the delivery state machine (``alerts.py``), because
they depend on what was actually sent.
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

from server import alert_text

# A reading must be at least this far outside its range before it is news.
DEADBAND = {"F": 1.0, "C": 0.6}
HUMIDITY_DEADBAND = 5.0
# Far enough outside the range to wake someone up, in either direction...
URGENT_MARGIN = {"F": 5.0, "C": 2.8}
# ...or, at night, this far below the minimum: night lows are the coldest an
# animal should get, so falling under one is the dangerous direction.
URGENT_COLD_MARGIN = {"F": 2.0, "C": 1.1}
# A sensor that has been silent for less than this is a Bluetooth hiccup.
SIGNAL_LOST_SECONDS = 30 * 60
# After a day/night change, a side still moving toward its new range at least
# this fast is warming up (or cooling down), not failing. Lamps in a cool room
# can take hours; one that stalls is reported as soon as it does.
RAMP_SECONDS = 4 * 3600
MOVING = {"F": 0.5, "C": 0.3}  # per 30 minutes
# Local hours in which only urgent alerts are delivered. Anything else that is
# still true when they end goes out then.
QUIET_START_HOUR = 22
QUIET_END_HOUR = 7


def is_quiet(moment: _dt.datetime, start: int = QUIET_START_HOUR, end: int = QUIET_END_HOUR) -> bool:
    h = moment.hour
    if start == end:
        return False
    return start <= h < end if start < end else (h >= start or h < end)


def _margin(issue: dict) -> float:
    edge = issue["low"] if issue["direction"] == "low" else issue["high"]
    return abs(edge - issue["value"]) if edge is not None else 0.0


def _key(issue: dict) -> str:
    return f"{issue['metric']}:{issue['direction']}"


def _counts(issue: dict, unit: str) -> bool:
    """Out of range now, and by more than rounding or a sensor's own error."""
    if not issue.get("out_now"):
        # The window can still call a side out of range after it has come back.
        # That is history, not something to act on.
        return False
    limit = HUMIDITY_DEADBAND if issue["metric"] == "humidity" else DEADBAND[unit]
    return _margin(issue) >= limit


def _urgent(issue: dict, context: dict) -> bool:
    unit = context["temp_unit"]
    if issue["metric"] == "humidity" or not issue.get("out_now"):
        return False
    margin = _margin(issue)
    return margin >= URGENT_MARGIN[unit] or (
        context["period"] == "night" and issue["direction"] == "low"
        and margin >= URGENT_COLD_MARGIN[unit])


def _still_ramping(issue: dict, context: dict) -> bool:
    changed = context.get("period_seconds")
    change = issue.get("change_30m")
    if issue["metric"] == "humidity" or changed is None or changed >= RAMP_SECONDS or change is None:
        return False
    toward = issue["direction"] == ("low" if context["period"] == "day" else "high")
    step = MOVING[context["temp_unit"]]
    return toward and (change >= step if issue["direction"] == "low" else change <= -step)


def actionable(e: dict, context: dict) -> tuple[dict, set[str]]:
    """(row trimmed to alert-worthy problems, keys of the urgent ones).

    The trimmed row's ``status`` is what the delivery state machine sees:

    * ``warning``/``danger``/``stale`` when something passes;
    * ``no_data`` (neutral: no alert, no recovery) while a side is unmonitored
      for a short while, so a Bluetooth gap never reads as "back in range";
    * ``ok`` otherwise, including problems that are real but routine.
    """
    unit = context["temp_unit"]
    if e.get("status") not in {"ok", "warning", "danger", "stale"}:
        return e, set()
    held = set(alert_text.settling(e, context))
    issues = [i for i in e.get("issues") or []
              if _counts(i, unit) and _key(i) not in held and not _still_ramping(i, context)]
    urgent = {_key(i) for i in issues if _urgent(i, context)}

    sensors, lost, briefly_lost = [], False, False
    for s in e.get("sensors") or []:
        if s.get("stale"):
            age = s.get("age_seconds")
            if age is None or age >= SIGNAL_LOST_SECONDS:
                lost = True
            else:
                briefly_lost = True
                s = {**s, "stale": False}
        sensors.append(s)

    if lost:
        status = "stale"
    elif issues:
        status = "warning" if len(issues) == 1 else "danger"
    elif briefly_lost:
        status = "no_data"
    else:
        status = "ok"
    return {**e, "status": status, "issues": issues, "sensors": sensors}, urgent
