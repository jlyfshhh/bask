"""Turn one analysed enclosure into a phone alert a person can act on.

Everything here is pure: the caller supplies the dashboard row, the room and
thermostat status, and when the current day/night targets began. Nothing in this
module decides *whether* to alert, only how the alert reads.

Likely causes are deliberately hedged and limited to what Bask can see. An
instrument that is missing, stale or ambiguous adds nothing to the message.
"""
from __future__ import annotations

import base64
from typing import Any

# How long after a day/night change the change itself is the likeliest reason
# for a temperature being off: lamps take a while to heat up and to cool down.
SETTLING_SECONDS = 90 * 60
HEATER_BUSY_PCT = 90
HEATER_IDLE_PCT = 10
# A full-power heater this close to its target is short of capacity, not broken.
SMALL_SHORTFALL = {"F": 2.0, "C": 1.1}
# Below this, a difference is only display rounding.
SMALLEST_DIFFERENCE = 0.1

_SIDE = {"warm": "Warm side", "cool": "Cool side", "humidity": "Humidity"}


def duration(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    if minutes < 1:
        return "less than a minute"
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {minutes} min" if minutes and hours < 10 else f"{hours} h"
    return f"{hours // 24} days"


def _number(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")


def _unit(metric: str, unit: str) -> str:
    return "%" if metric == "humidity" else f"°{unit}"


def _target(low, high, suffix: str) -> str:
    if low is not None and high is not None:
        return f"{_number(low)}–{_number(high)}{suffix}"
    if low is not None:
        return f"at least {_number(low)}{suffix}"
    return f"at most {_number(high)}{suffix}"


def _name(e: dict) -> str:
    species = e.get("species_name")
    return f"{e['name']} ({species})" if species else str(e["name"])


def _plain(text: str) -> str:
    """One line, with no control characters: titles travel as an HTTP header."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def header_value(text: str) -> str:
    """Encode a title for ntfy's Title header, which must be ASCII on the wire."""
    text = _plain(text)
    if text.isascii():
        return text
    return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def _problem(issue: dict) -> str:
    low = issue["direction"] == "low"
    if issue["metric"] == "humidity":
        return "humidity too low" if low else "humidity too high"
    return f"{issue['metric']} side too {'cold' if low else 'warm'}"


def _issue_lines(issue: dict, unit: str, period: str) -> str:
    suffix = _unit(issue["metric"], unit)
    value, low, high = issue["value"], issue["low"], issue["high"]
    below = issue["direction"] == "low"
    side = _SIDE[issue["metric"]]
    target = f"the {period} target of {_target(low, high, suffix)}"
    if issue["out_now"]:
        difference = round(abs((low if below else high) - value), 1)
        amount = ("just" if difference < SMALLEST_DIFFERENCE
                  else f"{_number(difference)}{suffix}")
        line = f"{side} is {_number(value)}{suffix}, {amount} {'below' if below else 'above'} {target}."
        if issue["out_seconds"] is not None:
            at_least = "at least " if issue["at_least"] else ""
            line += f" Out of range for {at_least}{duration(issue['out_seconds'])}."
        return line
    # The window judges time spent out of range, so the newest reading can be
    # back inside the target when the alert goes out. Say so plainly.
    return (f"{side} is {_number(value)}{suffix}, back inside {target}, but it was too "
            f"{'low' if below else 'high'} for about {duration(issue['window_out_seconds'])} "
            f"of the last {duration(issue['window_seconds'])}.")


def _heater(e: dict, thermostats: list[dict]) -> dict | None:
    """The one live thermostat output named after this enclosure, if any."""
    wanted = str(e["name"]).strip().casefold()
    found = [o for t in thermostats if t.get("reachable")
             for o in t.get("outputs", [])
             if str(o.get("name") or "").strip().casefold() == wanted]
    return found[0] if len(found) == 1 else None


def _heater_hint(heater: dict, temps: list[dict], unit: str) -> str:
    too_cold = temps[0]["direction"] == "low"
    if heater.get("error"):
        return f"The thermostat reports a fault on this heater ({_plain(str(heater['error']))[:80]}). Check it."
    pct = heater.get("output_pct")
    if pct is None:
        return ""
    probe, setpoint = heater.get("temp"), heater.get("setpoint")
    satisfied = probe is not None and setpoint is not None and probe >= setpoint - 1
    if too_cold:
        if pct >= HEATER_BUSY_PCT:
            if max(i["low"] - i["value"] for i in temps) < SMALL_SHORTFALL[unit]:
                return (f"The heater is already at {pct}% power, so it has nothing left to give. "
                        "If this keeps happening, check the bulb and how far it sits from the enclosure.")
            return (f"The heater is at {pct}% power and still not reaching the target. "
                    "Check that the bulb is working and how far it sits from the enclosure.")
        if pct <= HEATER_IDLE_PCT and satisfied:
            return (f"The thermostat has the heater at {pct}% because its probe ({_number(probe)}°{unit}) "
                    f"has reached its {_number(setpoint)}°{unit} setting, so this doesn't point to a failed bulb.")
        if pct <= HEATER_IDLE_PCT:
            return (f"The heater is at {pct}% power even though its probe is below its setting. "
                    "Check the thermostat.")
        return f"The heater is at {pct}% power."
    if pct <= HEATER_IDLE_PCT:
        return f"The heater is already down to {pct}% power, so the extra warmth is likely from the room."
    # Where a probe sits and what its setting means vary by setup (a cool-side
    # probe is often only a failsafe), so report it without advising a change.
    hint = f"The heater is still at {pct}% power"
    if probe is not None and setpoint is not None and probe < setpoint:
        hint += f" because its probe ({_number(probe)}°{unit}) is below its {_number(setpoint)}°{unit} setting"
    if all(i["metric"] == "cool" for i in temps):
        return hint + ". Check the room temperature and cooling."
    return hint + "."


def _causes(e: dict, issues: list[dict], context: dict) -> list[str]:
    unit, period = context["temp_unit"], context["period"]
    out = []
    temps = [i for i in issues if i["metric"] != "humidity"]
    changed = context.get("period_seconds")
    settling = changed is not None and changed < SETTLING_SECONDS
    directions = {i["direction"] for i in temps}
    if temps:
        # One heater and one direction, or the heater explains nothing.
        too_cold = directions == {"low"}
        heater = _heater(e, context.get("thermostats") or []) if len(directions) == 1 else None
        pct = None if heater is None or heater.get("error") else heater.get("output_pct")
        if (settling and period == "day" and too_cold
                and (pct is None or pct > HEATER_IDLE_PCT)):
            power = f" The heater is at {pct}% power." if pct is not None else ""
            out.append(f"Day targets started about {duration(changed)} ago, so it may still be warming up.{power}")
            heater = None if pct is not None else heater
        elif (settling and period == "night" and directions == {"high"}
                and (pct is None or pct <= HEATER_IDLE_PCT)):
            power = " The heater is off." if pct == 0 else ""
            out.append(f"Night targets started about {duration(changed)} ago, "
                       f"so it is likely still cooling down from the day.{power}")
            heater = None if pct is not None else heater
        hint = _heater_hint(heater, temps, unit) if heater else ""
        if hint:
            out.append(hint)
        if context.get("room_temp") is not None:
            out.append(f"The room is {_number(context['room_temp'])}°{unit}.")
    for issue in issues:
        if issue["metric"] != "humidity":
            continue
        if settling:
            out.append(f"{period.capitalize()} humidity targets started about {duration(changed)} ago.")
        out.append("Try misting, and check the water and any fogger or humidifier." if issue["direction"] == "low"
                   else "Hold off on misting and check the ventilation.")
    return out


def _signal_lines(e: dict, context: dict) -> list[str]:
    unit, lines, batteries = context["temp_unit"], [], []
    missing = [s for s in e.get("sensors", []) if s.get("stale")]
    for s in missing:
        where = s.get("position") or s.get("name") or "Sensor"
        if s.get("age_seconds") is None:
            lines.append(f"{where} sensor: Bask has no reading from it.")
            continue
        line = f"{where} sensor: no signal for {duration(s['age_seconds'])}."
        if s.get("temp") is not None:
            line += f" Last reading {_number(s['temp'])}°{unit}"
            if s.get("humidity") is not None:
                line += f", {_number(s['humidity'])}% humidity"
            line += "."
        if s.get("battery") is not None:
            line += f" Its battery last read {s['battery']}%."
            batteries.append(s["battery"])
        lines.append(line)
    lines.append("This side isn't being monitored until it reports again." if len(missing) == 1
                 else "These sensors aren't being monitored until they report again.")
    lines.append("Likely a low battery. Replace it." if batteries and min(batteries) <= 20
                 else "Check the battery, and that the sensor is still in place and within Bluetooth range.")
    return lines


def alert(e: dict, context: dict) -> tuple[str, str]:
    """(title, body) for an enclosure that needs attention."""
    issues = e.get("issues") or []
    parts, lines = [], [_name(e)]
    if e["status"] == "stale":
        parts.append("no sensor signal")
        lines += _signal_lines(e, context)
    parts += [_problem(i) for i in issues]
    lines += [_issue_lines(i, context["temp_unit"], context["period"]) for i in issues]
    causes = _causes(e, issues, context)
    if causes:
        lines.append(" ".join(causes))
    return _plain(f"{e['name']}: " + (", ".join(parts) or "out of range")), "\n".join(lines)


def problems(e: dict) -> dict[str, str]:
    """{stable key: phrase} for each thing wrong, so a new one can be announced."""
    out = {f"{i['metric']}:{i['direction']}": _problem(i) for i in e.get("issues") or []}
    for s in e.get("sensors", []):
        if s.get("stale"):
            out[f"signal:{s.get('mac')}"] = f"no signal from {(s.get('position') or 'a').lower()} sensor"
    return out


def settling(e: dict, context: dict) -> list[str]:
    """Problem keys that a recent day/night change explains by itself.

    Used only to delay a "now also" ping until the settling time is over. A
    heater that contradicts the explanation (running at night, idle by day)
    means the problem is not routine and is never held back.
    """
    changed = context.get("period_seconds")
    if changed is None or changed >= SETTLING_SECONDS:
        return []
    heater = _heater(e, context.get("thermostats") or []) or {}
    pct, day = heater.get("output_pct"), context["period"] == "day"
    routine = not heater.get("error") and (
        pct is None or (pct > HEATER_IDLE_PCT if day else pct <= HEATER_IDLE_PCT))
    return [f"{i['metric']}:{i['direction']}" for i in e.get("issues") or []
            if i["metric"] == "humidity"
            or (routine and i["direction"] == ("low" if day else "high"))]


def recovery(e: dict, context: dict) -> tuple[str, str]:
    """(title, body) for an enclosure that is back inside its targets."""
    unit, lines = context["temp_unit"], []
    for metric, (low, high) in (e.get("targets") or {}).items():
        sensor = e.get("cool" if metric == "humidity" else metric)
        value = (sensor or {}).get("humidity" if metric == "humidity" else "temp")
        if value is None or (low is None and high is None):
            continue
        suffix = _unit(metric, unit)
        lines.append(f"{_SIDE[metric]} {_number(value)}{suffix} (target {_target(low, high, suffix)})")
    return _plain(f"{e['name']}: back in range"), "\n".join([_name(e), *lines])
