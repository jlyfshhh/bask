"""Web-side bridge to the ceiling-fan transmitter (fan/fand.py).

The web process has no Bluetooth. It only writes small request files into
/data/fan-queue/ and reads /data/fan-state.json, which the transmitter
container keeps current. Nothing here can see the fan's remote identity.
"""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

MAX_PENDING = 16
MAX_STATE_BYTES = 4096
ONLINE_WITHIN_SECONDS = 60
MAX_SPEED = 6
ACTIONS = ("light_on", "light_off", "fan_off", "speed", "forward", "reverse", "pair")


class FanQueueFull(Exception):
    pass


class FanUnavailable(Exception):
    pass


class FanBridge:
    def __init__(self, data_dir: Path):
        self.state_path = Path(data_dir) / "fan-state.json"
        self.queue_dir = Path(data_dir) / "fan-queue"

    def _pending(self) -> int:
        try:
            return sum(1 for n in os.listdir(self.queue_dir) if n.endswith(".json") and not n.startswith("."))
        except FileNotFoundError:
            return 0

    def _raw_state(self) -> dict | None:
        try:
            with open(self.state_path, "rb") as fh:
                data = fh.read(MAX_STATE_BYTES + 1)
        except OSError:
            return None
        if len(data) > MAX_STATE_BYTES:
            return None
        try:
            raw = json.loads(data)
        except ValueError:
            return None
        return raw if isinstance(raw, dict) else None

    def public_status(self, now: float | None = None) -> dict:
        """Only well-typed fields leave this function; the file is root-written
        but is still treated as untrusted input to the page."""
        now = time.time() if now is None else now
        raw = self._raw_state()
        if raw is None:
            return {"configured": False}

        def num(key, lo, hi):
            v = raw.get(key)
            return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None

        heartbeat = num("heartbeat", 0, 2**40) or 0
        light = raw.get("light")
        direction = raw.get("direction")
        error = raw.get("last_error")
        last_action = raw.get("last_action")
        pairing_until = num("pairing_until", 0, 2**40) or 0
        return {
            "configured": True,
            "online": now - heartbeat <= ONLINE_WITHIN_SECONDS,
            "light": light if isinstance(light, bool) else None,
            "speed": num("speed", 0, MAX_SPEED),
            "direction": direction if direction in ("forward", "reverse") else None,
            "pairing": pairing_until > now,
            "pairing_seconds_left": max(0, int(pairing_until - now)),
            "last_action": last_action[:40] if isinstance(last_action, str) else None,
            "last_sent_at": num("last_sent_at", 0, 2**40),
            "last_error": error[:200] if isinstance(error, str) else None,
            "pending": self._pending(),
        }

    def enqueue(self, action: str, speed: int | None = None) -> None:
        if action not in ACTIONS:
            raise ValueError("unknown fan action")
        request: dict = {"action": action}
        if action == "speed":
            if not isinstance(speed, int) or isinstance(speed, bool) or not 1 <= speed <= MAX_SPEED:
                raise ValueError("speed must be 1–6")
            request["speed"] = speed
        if self._raw_state() is None:
            raise FanUnavailable("The ceiling-fan service is not running")
        self.queue_dir.mkdir(mode=0o700, exist_ok=True)
        if self._pending() >= MAX_PENDING:
            raise FanQueueFull("Too many fan commands are waiting; try again in a moment")
        name = f"{time.time_ns():020d}-{secrets.token_hex(4)}.json"
        tmp = self.queue_dir / f".{name}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, json.dumps(request).encode())
        finally:
            os.close(fd)
        os.replace(tmp, self.queue_dir / name)
