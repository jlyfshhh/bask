"""Bask ceiling-fan transmitter (BASK_ROLE=fan).

The web service never touches Bluetooth. To operate the fan it drops a small
JSON request into /data/fan-queue/; this process picks requests up, turns each
into a FanLamp Pro advertisement (fan/fanlamp.py) and broadcasts it for about
two seconds over raw HCI (fan/hci.py). It then records what it last told the
fan in /data/fan-state.json, which the web reads for the dashboard.

The fan never transmits, so that state is what Bask *sent*, not what the fan
reports. Someone using the wall switch or the old phone app makes it stale.

Files (all under BASK_DATA_DIR):
  fan-remote.json  this install's remote identity (id, seed, rolling counter).
                   Anyone holding it can operate the fan, so it is root-only
                   0600 and never served by the web.
  fan-queue/       requests written by the web; consumed and deleted here.
  fan-state.json   last-sent state + heartbeat, world-readable 0644 so the
                   non-root web can read it.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fan import fanlamp  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("fan")

DATA_DIR = Path(os.environ.get("BASK_DATA_DIR", "/data"))
REMOTE_PATH = DATA_DIR / "fan-remote.json"
STATE_PATH = DATA_DIR / "fan-state.json"
QUEUE_DIR = DATA_DIR / "fan-queue"

POLL_SECONDS = 0.25
HEARTBEAT_SECONDS = 15
PAIR_WINDOW_SECONDS = 60
BURST_SECONDS = 0.6           # per advertisement variant; 4 variants per command
MAX_REQUEST_BYTES = 512
MAX_BATCH = 32

ACTIONS = {"light_on", "light_off", "fan_off", "speed", "forward", "reverse", "pair"}


# ── persistence ─────────────────────────────────────────────────────────────

def _atomic_write(path: Path, data: dict, mode: int) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.fchmod(fd, mode)  # the entrypoint's umask 077 would otherwise win
        os.write(fd, json.dumps(data, sort_keys=True).encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def load_remote() -> dict:
    """Load this install's remote identity, creating one on first start."""
    try:
        raw = json.loads(REMOTE_PATH.read_text())
        remote = {k: int(raw[k]) for k in ("remote_id", "index", "seed", "tx_count")}
        if not (0 <= remote["remote_id"] <= 0xFFFFFFFF and 0 <= remote["index"] <= 0xFF
                and 0 <= remote["seed"] <= 0xFFFF and 0 <= remote["tx_count"] <= 0xFF):
            raise ValueError("remote values out of range")
        return remote
    except FileNotFoundError:
        remote = {"remote_id": secrets.randbits(32), "index": 1,
                  "seed": secrets.randbits(16), "tx_count": 0}
        _atomic_write(REMOTE_PATH, remote, 0o600)
        log.info("created a new fan remote identity; pair it from the dashboard's Ceiling fan card")
        return remote


def save_remote(remote: dict) -> None:
    _atomic_write(REMOTE_PATH, remote, 0o600)


def default_state() -> dict:
    return {"version": 1, "light": None, "speed": None, "direction": None,
            "pairing_until": 0, "last_action": None, "last_sent_at": None,
            "last_error": None, "heartbeat": 0}


def load_state() -> dict:
    state = default_state()
    try:
        raw = json.loads(STATE_PATH.read_text())
        if isinstance(raw, dict):
            for key in state:
                if key in raw:
                    state[key] = raw[key]
    except (OSError, ValueError):
        pass
    return state


def save_state(state: dict) -> None:
    state["heartbeat"] = int(time.time())
    _atomic_write(STATE_PATH, state, 0o644)


# ── queue ───────────────────────────────────────────────────────────────────

def parse_request(raw: bytes) -> dict | None:
    """Validate one queued request; None for anything malformed."""
    if len(raw) > MAX_REQUEST_BYTES:
        return None
    try:
        req = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(req, dict) or req.get("action") not in ACTIONS:
        return None
    if req["action"] == "speed":
        speed = req.get("speed")
        if not isinstance(speed, int) or isinstance(speed, bool) or not 1 <= speed <= fanlamp.MAX_SPEED:
            return None
        return {"action": "speed", "speed": speed}
    return {"action": req["action"]}


def take_requests() -> list[dict]:
    """Read and delete queued requests, oldest first."""
    try:
        names = sorted(n for n in os.listdir(QUEUE_DIR) if n.endswith(".json") and not n.startswith("."))
    except FileNotFoundError:
        return []
    out = []
    for i, name in enumerate(names):
        path = QUEUE_DIR / name
        try:
            if i < MAX_BATCH:
                with open(path, "rb") as fh:
                    req = parse_request(fh.read(MAX_REQUEST_BYTES + 1))
                if req is None:
                    log.warning("ignoring malformed fan request %s", name)
                else:
                    out.append(req)
        except OSError as exc:
            log.warning("could not read fan request %s: %s", name, exc)
        finally:
            try:
                path.unlink()
            except OSError:
                pass
    return out


def coalesce(requests: list[dict]) -> list[dict]:
    """Keep only the newest request of each kind; a burst of taps on the speed
    buttons becomes one broadcast instead of a queue of stale ones."""
    kind = {"light_on": "light", "light_off": "light", "fan_off": "fan", "speed": "fan",
            "forward": "dir", "reverse": "dir", "pair": "pair"}
    latest: dict[str, tuple[int, dict]] = {}
    for i, req in enumerate(requests):
        latest[kind[req["action"]]] = (i, req)
    return [req for _, req in sorted(latest.values(), key=lambda item: item[0])]


# ── transmit ────────────────────────────────────────────────────────────────

def command_for(req: dict) -> tuple[int, int, int]:
    action = req["action"]
    if action == "light_on":
        return fanlamp.CMD_LIGHT_ON, 0, 0
    if action == "light_off":
        return fanlamp.CMD_LIGHT_OFF, 0, 0
    if action == "fan_off":
        return fanlamp.CMD_FAN, fanlamp.FAN_6SPEED, 0
    if action == "speed":
        return fanlamp.CMD_FAN, fanlamp.FAN_6SPEED, req["speed"]
    if action == "forward":
        return fanlamp.CMD_FAN_DIR, 0, 0
    if action == "reverse":
        return fanlamp.CMD_FAN_DIR, 1, 0
    if action == "pair":
        return fanlamp.CMD_PAIR, 0, 0
    raise ValueError(action)


def broadcast(adv, remote: dict, cmd: int, arg0: int, arg1: int, sleep=time.sleep) -> None:
    """Send one command the way the phone app does: both prefix variants, twice.
    The rolling counter is persisted before anything goes on air, so a crash can
    never make the next command reuse a counter the fan has already seen."""
    remote["tx_count"] = (remote["tx_count"] + 1) & 0xFF
    save_remote(remote)
    packets = []
    for prefix in fanlamp.PREFIXES:
        enc = fanlamp.build_command(cmd, remote_id=remote["remote_id"], index=remote["index"],
                                    tx_count=remote["tx_count"], seed=remote["seed"],
                                    arg0=arg0, arg1=arg1, prefix=prefix)
        packets.append(fanlamp.advertising_packet(enc))
    adv.prepare()
    try:
        started = False
        for _ in range(2):
            for pkt in packets:
                adv.set_data(pkt)
                if not started:
                    adv.start()
                    started = True
                sleep(BURST_SECONDS)
    finally:
        adv.stop()


def apply(state: dict, req: dict) -> None:
    action = req["action"]
    if action in ("light_on", "light_off"):
        state["light"] = action == "light_on"
    elif action == "fan_off":
        state["speed"] = 0
    elif action == "speed":
        state["speed"] = req["speed"]
    elif action in ("forward", "reverse"):
        state["direction"] = action
    state["last_action"] = action if action != "speed" else f"speed {req['speed']}"
    state["last_sent_at"] = int(time.time())
    state["last_error"] = None


def handle(adv, remote: dict, state: dict, req: dict, sleep=time.sleep, now=time.time,
           pending=lambda: False) -> None:
    try:
        if req["action"] == "pair":
            # The fan accepts a new remote only for a few seconds after it is
            # powered on, so keep offering to pair for a window long enough to
            # walk to the wall switch. Stops early if other requests arrive.
            state["pairing_until"] = int(now()) + PAIR_WINDOW_SECONDS
            save_state(state)
            while now() < state["pairing_until"] and not pending():
                broadcast(adv, remote, *command_for(req), sleep=sleep)
                sleep(1.0)
            state["pairing_until"] = 0
            apply(state, req)
        else:
            broadcast(adv, remote, *command_for(req), sleep=sleep)
            apply(state, req)
    except Exception as exc:  # noqa: BLE001 - reported to the dashboard
        state["pairing_until"] = 0
        state["last_error"] = f"Could not send {req['action'].replace('_', ' ')}: {exc}"[:200]
        log.warning("%s", state["last_error"])
    save_state(state)


def _queue_has_requests() -> bool:
    try:
        return any(n.endswith(".json") and not n.startswith(".") for n in os.listdir(QUEUE_DIR))
    except FileNotFoundError:
        return False


def main() -> None:
    from fan.hci import Advertiser

    remote = load_remote()
    state = load_state()
    state["pairing_until"] = 0
    save_state(state)
    log.info("Bask fan transmitter ready")
    last_beat = time.monotonic()
    with Advertiser() as adv:
        while True:
            for req in coalesce(take_requests()):
                handle(adv, remote, state, req, pending=_queue_has_requests)
                last_beat = time.monotonic()
            if time.monotonic() - last_beat >= HEARTBEAT_SECONDS:
                save_state(state)
                last_beat = time.monotonic()
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
