"""Durable, bounded state machine for Bask's optional phone alerts.

This module deliberately knows nothing about ntfy, HTTP, FastAPI, or Bask's
configuration file. Transition functions are pure; ``AlertStateStore`` is the
small persistence and concurrency boundary around them.

Delivery is at-least-once. A pending event is written before it is published
and removed only after the publisher confirms success. A process failure in
that narrow interval can duplicate an alert, but cannot lose it.
"""
from __future__ import annotations

import copy
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable


STATE_VERSION = 1
MAX_ENCLOSURES = 500
MAX_TEXT = 500
# Bodies explain every problem in an enclosure. ntfy itself accepts 4096 bytes.
MAX_BODY = 1500
DEBOUNCE_SECONDS = 120
# A problem already announced must be gone this long before its return is news,
# so a reading hovering at its limit cannot ping over and over.
PROBLEM_CLEAR_SECONDS = 1800
# Once a problem has been announced, the same problem in the same enclosure is
# not announced again for this long, even if it cleared and came back. A sensor
# that keeps dropping out gets a longer pause: one ping says all there is to say.
COOLDOWN_SECONDS = 6 * 3600
SIGNAL_COOLDOWN_SECONDS = 12 * 3600
MAX_PROBLEMS = 32
RETRY_BASE_SECONDS = 60
RETRY_MAX_SECONDS = 3600
MAX_STATE_BYTES = 2_000_000

BAD_STATES = frozenset({"warning", "danger", "stale"})


def initial_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "active": False,
        "sequence": 0,
        "enclosures": {},
        "last_success_at": None,
        "last_error_at": None,
        "last_error": None,
    }


def _group(status: Any) -> str:
    if status in BAD_STATES:
        return "bad"
    if status == "ok":
        return "ok"
    # no_data and no_ranges are display/setup states, not alarm conditions.
    return "neutral"


def _text(value: Any, fallback: str = "", limit: int = MAX_TEXT) -> str:
    return value[:limit] if isinstance(value, str) else fallback


def _problems(value: Any) -> dict[str, str]:
    """{stable key: short phrase} for everything wrong in an enclosure now."""
    if not isinstance(value, dict):
        return {}
    valid = [(k, v) for k, v in value.items()
             if isinstance(k, str) and 0 < len(k) <= 128 and isinstance(v, str)]
    return {k: _text(v) for k, v in valid[:MAX_PROBLEMS]}


def _observation(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    enclosure_id = value.get("id")
    if not isinstance(enclosure_id, str) or not enclosure_id or len(enclosure_id) > 128:
        return None
    return {
        "id": enclosure_id,
        "group": _group(value.get("status")),
        "name": _text(value.get("name"), "Enclosure"),
        "problems": _problems(value.get("problems")),
        # Explained by a day/night change for now: a second problem waits.
        "settling": {k for k in value.get("settling") or () if isinstance(k, str)},
        # Problems serious enough to override quiet hours and cooldowns.
        "urgent": {k for k in value.get("urgent") or () if isinstance(k, str)},
        "alert": {
            "title": _text(value.get("alert_title"), "Bask alert"),
            "body": _text(value.get("alert_body"), "Enclosure needs attention", MAX_BODY),
            "tags": _text(value.get("alert_tags"), "warning"),
            "priority": _text(value.get("alert_priority"), "high"),
        },
        "recovery": {
            "title": _text(value.get("recovery_title"), "Bask"),
            "body": _text(value.get("recovery_body"), "Enclosure is back to normal", MAX_BODY),
            "tags": _text(value.get("recovery_tags"), "white_check_mark"),
            "priority": _text(value.get("recovery_priority"), ""),
        },
    }


def _track_problems(entry: dict[str, Any], current: dict[str, str], now: float) -> None:
    """Keep one record per problem: when it began, whether it was announced, and
    since when it has been gone. Steady problems leave the record untouched."""
    known = entry.get("problems")
    if not isinstance(known, dict):
        # State from a Bask that did not track problems. Whatever is wrong now
        # was covered by the alert already sent, so do not announce it again.
        sent = entry.get("baseline") == "bad"
        entry["problems"] = {k: {"since": now, "sent": sent, "gone": None} for k in current}
        return
    for key in current:
        record = known.setdefault(key, {"since": now, "sent": False, "gone": None})
        record["gone"] = None
    for key in [k for k in known if k not in current]:
        record = known[key]
        if record["gone"] is None:
            record["gone"] = now
        if not record["sent"] or now - record["gone"] >= PROBLEM_CLEAR_SECONDS:
            del known[key]


def _new_entry(group: str, now: float, problems: Iterable[str] = ()) -> dict[str, Any]:
    return {
        "problems": {k: {"since": now, "sent": True, "gone": None} for k in problems}
        if group == "bad" else {},
        "baseline": group,
        "last_seen": group,
        "last_seen_since": now,
        "pending": None,
        "cooldown": {},
        "escalated": {},
    }


def _cooldown_seconds(key: str) -> int:
    return SIGNAL_COOLDOWN_SECONDS if key.startswith("signal:") else COOLDOWN_SECONDS


def _cooling(table: Any, key: str, now: float) -> bool:
    until = table.get(key) if isinstance(table, dict) else None
    return isinstance(until, (int, float)) and not isinstance(until, bool) and now < until


def _may_announce(entry: dict[str, Any], key: str, item: dict[str, Any],
                  *, quiet: bool, now: float) -> bool:
    """Urgent problems ignore quiet hours, and a problem that turns urgent is
    news even inside its cooldown. Each still goes out once per cooldown."""
    if key in item["urgent"]:
        return not _cooling(entry.get("escalated"), key, now)
    return not quiet and not _cooling(entry.get("cooldown"), key, now)


def _new_pending(
    state: dict[str, Any], enclosure_id: str, target: str,
    message: dict[str, str], now: float,
) -> dict[str, Any]:
    state["sequence"] = int(state.get("sequence", 0)) + 1
    return {
        "id": f"{state['sequence']}:{enclosure_id}",
        "enclosure_id": enclosure_id,
        "target": target,
        "kind": "alert" if target == "bad" else "recovery",
        "title": message["title"],
        "body": message["body"],
        "tags": message["tags"],
        "priority": message["priority"],
        "created_at": now,
        "attempts": 0,
        "next_attempt_at": now,
    }


def observe(
    state: dict[str, Any], observations: Iterable[dict[str, Any]], *,
    enabled: bool, now: float, debounce_seconds: int = DEBOUNCE_SECONDS,
    quiet: bool = False,
) -> dict[str, Any]:
    """Return state after observing one complete dashboard snapshot.

    ``quiet`` holds every non-urgent alert back; one still true when quiet
    hours end is sent then. Recoveries are never held: they go out silently.
    """
    out = copy.deepcopy(state)
    if not enabled:
        # Turning alerts off cancels every pending send. A later opt-in seeds a
        # fresh baseline, preserving the historical no-burst behaviour.
        out["active"] = False
        out["enclosures"] = {}
        return out

    current: dict[str, dict[str, Any]] = {}
    for raw in observations:
        item = _observation(raw)
        if item is not None and item["id"] not in current:
            current[item["id"]] = item
        if len(current) >= MAX_ENCLOSURES:
            break

    if not out.get("active"):
        out["active"] = True
        out["enclosures"] = {
            enclosure_id: _new_entry(item["group"], now, item["problems"])
            for enclosure_id, item in current.items()
        }
        return out

    entries = out.setdefault("enclosures", {})
    for enclosure_id in list(entries):
        if enclosure_id not in current:
            del entries[enclosure_id]

    debounce = max(0, int(debounce_seconds))
    for enclosure_id, item in current.items():
        group = item["group"]
        entry = entries.get(enclosure_id)
        if not isinstance(entry, dict):
            entries[enclosure_id] = _new_entry(group, now, item["problems"])
            continue

        pending = entry.get("pending") if isinstance(entry.get("pending"), dict) else None
        if pending is not None and pending.get("target") != group:
            # The outbox describes a state that is no longer true. Cancel it
            # immediately instead of allowing a failed delivery to retry
            # during the debounce window for the new state. Checking this on
            # every observation also repairs a stale retry loaded from a state
            # file written by an older Bask version.
            #
            # Baseline only advances after a successful delivery, so an unsent
            # warning that recovers produces no misleading recovery-only ping.
            entry["pending"] = None

        if group == "bad":
            _track_problems(entry, item["problems"], now)

        if entry.get("last_seen") != group:
            entry["last_seen"] = group
            entry["last_seen_since"] = now
            continue

        since = entry.get("last_seen_since")
        if not isinstance(since, (int, float)) or isinstance(since, bool) or since > now:
            entry["last_seen_since"] = now
            continue
        if now - since < debounce:
            continue

        baseline = entry.get("baseline")
        pending = entry.get("pending") if isinstance(entry.get("pending"), dict) else None

        if group == "neutral":
            entry["baseline"] = "neutral"
            entry["pending"] = None
            entry["problems"] = {}
            continue
        message = item["alert"] if group == "bad" else item["recovery"]
        if group == baseline:
            # Already alerted. Only a problem not yet announced is news.
            added = [phrase for key, phrase in item["problems"].items()
                     if not entry["problems"][key]["sent"] and key not in item["settling"]
                     and now - entry["problems"][key]["since"] >= debounce
                     and _may_announce(entry, key, item, quiet=quiet, now=now)
                     ] if group == "bad" else []
            if not added:
                entry["pending"] = None
                continue
            message = {**message, "title": _text(f"{item['name']}: now also {', '.join(added)}")}
        if baseline == "neutral" and group == "ok":
            entry["baseline"] = "ok"
            entry["pending"] = None
            continue
        if group == "bad" and baseline != "bad" and not any(
                _may_announce(entry, key, item, quiet=quiet, now=now)
                for key in item["problems"] or ("",)):
            # Nothing here may be announced yet. Stay where we are, so it goes
            # out once the cooldown or quiet hours end if it is still true, and
            # a recovery never follows an alert that was not sent.
            entry["pending"] = None
            continue

        if pending and pending.get("target") == group:
            # Preserve retry identity and timing while refreshing the text.
            for key in ("title", "body", "tags", "priority"):
                pending[key] = message[key]
            entry["pending"] = pending
        else:
            entry["pending"] = _new_pending(out, enclosure_id, group, message, now)
        # The body lists every current problem, so delivery announces them all.
        entry["pending"]["problems"] = list(item["problems"]) if group == "bad" else []
        entry["pending"]["urgent"] = sorted(item["urgent"]) if group == "bad" else []

    return out


def next_due(state: dict[str, Any], *, now: float) -> dict[str, Any] | None:
    due = []
    for entry in state.get("enclosures", {}).values():
        if not isinstance(entry, dict) or not isinstance(entry.get("pending"), dict):
            continue
        pending = entry["pending"]
        at = pending.get("next_attempt_at")
        if isinstance(at, (int, float)) and not isinstance(at, bool) and at <= now:
            due.append(pending)
    if not due:
        return None
    return copy.deepcopy(min(due, key=lambda item: (
        item.get("next_attempt_at", 0), item.get("created_at", 0), item.get("id", ""))))


def delivery_succeeded(state: dict[str, Any], event_id: str, *, now: float) -> dict[str, Any]:
    out = copy.deepcopy(state)
    for entry in out.get("enclosures", {}).values():
        pending = entry.get("pending") if isinstance(entry, dict) else None
        if isinstance(pending, dict) and pending.get("id") == event_id:
            entry["baseline"] = pending.get("target", entry.get("baseline"))
            if entry["baseline"] == "bad":
                cooldown = entry.setdefault("cooldown", {})
                escalated = entry.setdefault("escalated", {})
                urgent = set(pending.get("urgent") or [])
                for key in pending.get("problems") or []:
                    cooldown[key] = now + _cooldown_seconds(key)
                    if key in urgent:
                        escalated[key] = cooldown[key]
                    if key in (entry.get("problems") or {}):
                        entry["problems"][key]["sent"] = True
            else:
                entry["problems"] = {}
            entry["pending"] = None
            out["last_success_at"] = now
            return out
    return out


def delivery_failed(state: dict[str, Any], event_id: str, *, now: float) -> dict[str, Any]:
    out = copy.deepcopy(state)
    for entry in out.get("enclosures", {}).values():
        pending = entry.get("pending") if isinstance(entry, dict) else None
        if not isinstance(pending, dict) or pending.get("id") != event_id:
            continue
        attempts = max(0, int(pending.get("attempts", 0))) + 1
        exponent = min(attempts - 1, 16)
        delay = min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * (2 ** exponent))
        pending["attempts"] = attempts
        pending["next_attempt_at"] = now + delay
        entry["pending"] = pending
        out["last_error_at"] = now
        # urllib errors can contain the private topic URL; never persist them.
        out["last_error"] = "Notification service unavailable; Bask will retry automatically."
        return out
    return out


def delivery_status(state: dict[str, Any], *, enabled: bool) -> dict[str, Any]:
    pending = [
        entry["pending"] for entry in state.get("enclosures", {}).values()
        if isinstance(entry, dict) and isinstance(entry.get("pending"), dict)
    ]
    retries = [max(0, int(item.get("attempts", 0))) for item in pending]
    retry_times = [
        item.get("next_attempt_at") for item in pending
        if isinstance(item.get("next_attempt_at"), (int, float))
        and not isinstance(item.get("next_attempt_at"), bool)
    ]
    return {
        "enabled": bool(enabled),
        "pending": len(pending),
        "retrying": any(value > 0 for value in retries),
        "next_retry_at": min(retry_times) if retry_times else None,
        "last_success_at": state.get("last_success_at"),
        "last_error_at": state.get("last_error_at"),
        "last_error": _text(state.get("last_error")) or None,
    }


def _loaded_problems(value: Any) -> dict[str, Any] | None:
    """Validated problem records, or None when the file predates them."""
    if not isinstance(value, dict):
        return None

    def stamp(v: Any) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
    return {
        key: {"since": rec["since"], "sent": rec.get("sent") is True,
              "gone": rec["gone"] if stamp(rec.get("gone")) else None}
        for key, rec in list(value.items())[:MAX_PROBLEMS * 2]
        if 0 < len(key) <= 128 and isinstance(rec, dict) and stamp(rec.get("since"))
    }


def _normalise_loaded(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or raw.get("version") != STATE_VERSION:
        raise ValueError("unsupported alert state")
    out = initial_state()
    out["active"] = raw.get("active") is True
    sequence = raw.get("sequence")
    if isinstance(sequence, int) and not isinstance(sequence, bool) and sequence >= 0:
        out["sequence"] = min(sequence, 2 ** 63 - 1)
    for key in ("last_success_at", "last_error_at"):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            out[key] = value
    out["last_error"] = _text(raw.get("last_error")) or None

    entries = raw.get("enclosures")
    if not isinstance(entries, dict):
        return out
    for enclosure_id, source in entries.items():
        if len(out["enclosures"]) >= MAX_ENCLOSURES:
            break
        if not isinstance(enclosure_id, str) or not enclosure_id or len(enclosure_id) > 128:
            continue
        if not isinstance(source, dict):
            continue
        baseline = source.get("baseline")
        last_seen = source.get("last_seen")
        since = source.get("last_seen_since")
        if baseline not in {"ok", "bad", "neutral"} or last_seen not in {"ok", "bad", "neutral"}:
            continue
        if not isinstance(since, (int, float)) or isinstance(since, bool) or since < 0:
            continue
        entry = _new_entry(baseline, since)
        entry["last_seen"] = last_seen
        entry["problems"] = _loaded_problems(source.get("problems"))
        for table in ("cooldown", "escalated"):
            loaded = source.get(table)
            if isinstance(loaded, dict):
                entry[table] = {
                    k: v for k, v in list(loaded.items())[:MAX_PROBLEMS * 2]
                    if isinstance(k, str) and 0 < len(k) <= 128
                    and isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0}
        pending = source.get("pending")
        if isinstance(pending, dict):
            event_id = pending.get("id")
            target = pending.get("target")
            attempts = pending.get("attempts")
            created = pending.get("created_at")
            next_at = pending.get("next_attempt_at")
            if (
                isinstance(event_id, str) and len(event_id) <= 256
                and target in {"ok", "bad"}
                and isinstance(attempts, int) and not isinstance(attempts, bool)
                and 0 <= attempts <= 1_000_000
                and isinstance(created, (int, float)) and not isinstance(created, bool)
                and created >= 0
                and isinstance(next_at, (int, float)) and not isinstance(next_at, bool)
                and next_at >= 0
            ):
                entry["pending"] = {
                    "id": event_id,
                    "enclosure_id": enclosure_id,
                    "target": target,
                    "kind": "alert" if target == "bad" else "recovery",
                    "title": _text(pending.get("title"), "Bask"),
                    "body": _text(pending.get("body"), "Enclosure status changed", MAX_BODY),
                    "tags": _text(pending.get("tags")),
                    "priority": _text(pending.get("priority")),
                    "created_at": created,
                    "attempts": attempts,
                    "next_attempt_at": next_at,
                    "problems": list(_problems(dict.fromkeys(
                        (k for k in pending.get("problems") or [] if isinstance(k, str)), ""))),
                    "urgent": list(_problems(dict.fromkeys(
                        (k for k in pending.get("urgent") or [] if isinstance(k, str)), ""))),
                }
        out["enclosures"][enclosure_id] = entry
    return out


class AlertStateStore:
    """Thread-safe, owner-only durable storage for the alert state machine."""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time):
        self.path = path
        self._clock = clock
        self._lock = threading.RLock()
        self._state = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            if not self.path.exists():
                return initial_state()
            if self.path.is_symlink():
                raise ValueError("alert state must not be a symlink")
            if self.path.stat().st_size > MAX_STATE_BYTES:
                raise ValueError("alert state is too large")
            os.chmod(self.path, 0o600)
            return _normalise_loaded(json.loads(self.path.read_text(encoding="utf-8")))
        except Exception:
            # Fail closed to a fresh baseline, never infer a new alert.
            state = initial_state()
            state["last_error"] = "Alert delivery state could not be read and was safely reset."
            state["last_error_at"] = self._clock()
            return state

    def _save_unlocked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(
            f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
        fd = None
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = None
                json.dump(self._state, handle, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
            directory_fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if fd is not None:
                os.close(fd)
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass

    def _replace(self, updated: dict[str, Any]) -> None:
        if updated != self._state:
            self._state = updated
            self._save_unlocked()

    def observe(
        self, observations: Iterable[dict[str, Any]], *, enabled: bool,
        now: float, debounce_seconds: int = DEBOUNCE_SECONDS, quiet: bool = False,
    ) -> None:
        with self._lock:
            self._replace(observe(
                self._state, observations, enabled=enabled, now=now,
                debounce_seconds=debounce_seconds, quiet=quiet,
            ))

    def next_due(self, *, now: float) -> dict[str, Any] | None:
        with self._lock:
            return next_due(self._state, now=now)

    def succeeded(self, event_id: str, *, now: float) -> None:
        with self._lock:
            self._replace(delivery_succeeded(self._state, event_id, now=now))

    def failed(self, event_id: str, *, now: float) -> None:
        with self._lock:
            self._replace(delivery_failed(self._state, event_id, now=now))

    def disable(self) -> None:
        with self._lock:
            self._replace(observe(self._state, (), enabled=False, now=0))

    def status(self, *, enabled: bool) -> dict[str, Any]:
        with self._lock:
            return delivery_status(self._state, enabled=enabled)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)
