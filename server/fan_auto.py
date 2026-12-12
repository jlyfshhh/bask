"""Automatic ceiling-fan speed from the room and enclosure temperatures.

`decide()` is pure: it takes the readings, the fan's current state and the
keeper's rules, and returns what the fan should be doing and why. The web
process runs it once a minute (see `_fan_auto_loop` in app.py) and queues a
command only when the answer differs from what the fan is already doing.

All thresholds are stored in Fahrenheit. Readings in Celsius are converted
before they get here.

The rules, in order:
  1. No room temperature, no decision: the fan is left as it is.
  2. Below `reverse_below_f` the fan runs in reverse at speed 1 to push warm
     ceiling air down without a draft.
  3. From there up to one step above `off_at_or_below_f` the fan is off, or,
     when `min_speed` is above 0, runs in reverse at that speed so the room
     always has some air movement. With the defaults (min_speed 1, both
     thresholds 74°F) the fan is never off: reverse at speed 1 below 75°F.
  4. Above that, forward at one speed per `step_f` degrees, capped at 6.
  5. While running, `hot_enclosures_bump` or more enclosures over their cool-side
     maximum add one speed (0 turns this rule off).
  6. Any enclosure under its cool-side minimum caps the speed at `cold_cap_speed`.
     Warm sides are ignored: their own heaters and thermostats control them.
  7. At night the speed is capped at `night_cap_speed`.
A manual change pauses automation for `manual_pause_minutes`, and the fan is
never changed more often than every `min_change_minutes`. The light is never
touched.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

MAX_SPEED = 6

DEFAULTS = {
    "enabled": False,
    "off_at_or_below_f": 74.0,
    "step_f": 1.0,
    "reverse_below_f": 74.0,
    "hot_enclosures_bump": 3,
    "cold_cap_speed": 2,
    "night_cap_speed": 3,
    "manual_pause_minutes": 120,
    "min_change_minutes": 5,
    "hysteresis_f": 0.5,
    "min_speed": 1,
}

# (low, high, integer?) for every numeric rule.
_LIMITS = {
    "off_at_or_below_f": (40.0, 110.0, False),
    "step_f": (0.5, 10.0, False),
    "reverse_below_f": (32.0, 110.0, False),
    "hot_enclosures_bump": (0, 100, True),
    "cold_cap_speed": (0, MAX_SPEED, True),
    "night_cap_speed": (0, MAX_SPEED, True),
    "manual_pause_minutes": (0, 24 * 60, True),
    "min_change_minutes": (0, 120, True),
    "hysteresis_f": (0.0, 5.0, False),
    "min_speed": (0, MAX_SPEED, True),
}


def normalise(raw) -> dict:
    """Defaults filled in, wrong types and out-of-range values dropped.

    Used on every load so a hand-edited or imported config can never feed the
    loop a string or a negative step.
    """
    out = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return out
    if isinstance(raw.get("enabled"), bool):
        out["enabled"] = raw["enabled"]
    for key, (lo, hi, integer) in _LIMITS.items():
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if not math.isfinite(value) or not lo <= value <= hi:
            continue
        if integer and value != int(value):
            continue
        out[key] = int(value) if integer else float(value)
    return out


def validate(values: dict) -> dict:
    """Strict check for a keeper's edit: refuse rather than silently drop."""
    for key, value in values.items():
        if key == "enabled":
            if not isinstance(value, bool):
                raise ValueError("enabled must be true or false")
            continue
        if key not in _LIMITS:
            raise ValueError(f"unknown setting {key}")
        lo, hi, integer = _LIMITS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{key} must be a number")
        if integer and value != int(value):
            raise ValueError(f"{key} must be a whole number")
        if not lo <= value <= hi:
            raise ValueError(f"{key} must be between {lo:g} and {hi:g}")
    merged = {**DEFAULTS, **values}
    if merged["reverse_below_f"] > merged["off_at_or_below_f"]:
        raise ValueError("the reverse temperature must not be above the off temperature")
    return values


def to_f(value, unit) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value * 9 / 5 + 32 if str(unit).upper() == "C" else float(value)


def _level(room_f: float, rules: dict) -> int:
    if room_f <= rules["off_at_or_below_f"]:
        return 0
    return min(MAX_SPEED, int(math.floor((room_f - rules["off_at_or_below_f"]) / rules["step_f"])))


def target(rules: dict, room_f: float | None, hot: int, cold: int, night: bool,
           current_speed: int | None, current_direction: str | None):
    """(speed, direction, reason) the rules ask for, or None with no room reading."""
    if room_f is None:
        return None
    hyst = rules["hysteresis_f"]
    running = bool(current_speed)

    # Stay in reverse until the room is clearly back above the reverse line.
    reverse_line = rules["reverse_below_f"]
    if running and current_direction == "reverse":
        reverse_line += hyst
    if room_f < reverse_line:
        return 1, "reverse", f"room {room_f:.1f}°F is below {rules['reverse_below_f']:g}°F"

    level = _level(room_f, rules)
    if running and current_direction == "forward" and level < current_speed:
        # Slowing down waits for the room to fall a margin past the step, so a
        # reading hovering on a boundary does not toggle the fan every check.
        level = min(current_speed, _level(room_f + hyst, rules))
    floor_speed = rules.get("min_speed", 0)
    if level == 0:
        if floor_speed:
            return floor_speed, "reverse", f"room {room_f:.1f}°F, gentle circulation"
        return 0, "forward", f"room {room_f:.1f}°F, off at or below {rules['off_at_or_below_f']:g}°F"

    reason = f"room {room_f:.1f}°F"
    if rules["hot_enclosures_bump"] and hot >= rules["hot_enclosures_bump"] and level < MAX_SPEED:
        level += 1
        reason += f", {hot} enclosures too warm (+1)"
    if cold and level > max(rules["cold_cap_speed"], floor_speed):
        level = max(rules["cold_cap_speed"], floor_speed)
        reason += f", {cold} enclosure{'s' if cold != 1 else ''} too cool (max {level})"
    if night and level > max(rules["night_cap_speed"], floor_speed):
        level = max(rules["night_cap_speed"], floor_speed)
        reason += f", night (max {level})"
    return level, "forward", reason


def decide(rules: dict, room_f: float | None, hot: int, cold: int, night: bool,
           fan: dict, state: dict, now: float) -> dict:
    """What to do this minute.

    Returns {"act": bool, "speed", "direction", "reason", "commands": [...]}.
    `commands` is the ordered list of (action, speed) to queue.
    """
    if not rules.get("enabled"):
        return {"act": False, "reason": "automatic speed is off", "commands": []}
    if not fan.get("configured") or not fan.get("online"):
        return {"act": False, "reason": "the fan transmitter is offline", "commands": []}
    if fan.get("pairing") or fan.get("pending"):
        return {"act": False, "reason": "waiting for the fan to finish a command", "commands": []}
    paused_until = state.get("manual_until") or 0
    if paused_until > now:
        minutes = int(math.ceil((paused_until - now) / 60))
        return {"act": False, "reason": f"paused for {minutes} min after a manual change", "commands": []}

    current_speed = fan.get("speed")
    current_direction = fan.get("direction")
    wanted = target(rules, room_f, hot, cold, night, current_speed, current_direction)
    if wanted is None:
        return {"act": False, "reason": "no room temperature", "commands": []}
    speed, direction, reason = wanted

    commands = []
    if speed == 0:
        if current_speed != 0:
            commands.append(("fan_off", None))
    else:
        if current_direction != direction:
            commands.append((direction, None))
        if current_speed != speed:
            commands.append(("speed", speed))
    if not commands:
        return {"act": False, "speed": speed, "direction": direction, "reason": reason, "commands": []}

    last = state.get("last_change") or 0
    wait = rules["min_change_minutes"] * 60 - (now - last)
    if last and wait > 0:
        return {"act": False, "speed": speed, "direction": direction,
                "reason": f"{reason}; next change allowed in {int(math.ceil(wait / 60))} min",
                "commands": []}
    return {"act": True, "speed": speed, "direction": direction, "reason": reason,
            "commands": commands}


class AutoState:
    """manual_until / last_change / last_reason, kept in /data across restarts."""

    MAX_BYTES = 2048

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "fan-auto-state.json"

    def load(self) -> dict:
        try:
            with open(self.path, "rb") as fh:
                data = fh.read(self.MAX_BYTES + 1)
            raw = json.loads(data) if len(data) <= self.MAX_BYTES else {}
        except (OSError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        out = {}
        for key in ("manual_until", "last_change", "last_checked"):
            value = raw.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                out[key] = float(value)
        for key in ("last_reason", "last_action"):
            text = raw.get(key)
            if isinstance(text, str):
                out[key] = text[:200]
        return out

    def save(self, state: dict) -> None:
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        with open(tmp, "w") as fh:
            json.dump(state, fh)
        os.chmod(tmp, 0o644)
        os.replace(tmp, self.path)

    def update(self, **values) -> dict:
        state = self.load()
        for key, value in values.items():
            if value is None:
                state.pop(key, None)
            else:
                state[key] = value
        self.save(state)
        return state
