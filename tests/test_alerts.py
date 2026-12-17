"""Durable, debounced, bounded phone-alert delivery."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from server.alerts import (  # noqa: E402
    MAX_ENCLOSURES,
    RETRY_MAX_SECONDS,
    AlertStateStore,
    delivery_failed,
    delivery_status,
    delivery_succeeded,
    initial_state,
    next_due,
    observe,
)


def item(enclosure_id: str, status: str, marker: str = "") -> dict:
    return {
        "id": enclosure_id,
        "status": status,
        "alert_title": "Bask alert",
        "alert_body": f"{enclosure_id} needs attention {marker}",
        "alert_tags": "warning",
        "alert_priority": "high",
        "recovery_title": "Bask",
        "recovery_body": f"{enclosure_id} recovered",
        "recovery_tags": "white_check_mark",
        "recovery_priority": "",
    }


def test_debounce_flapping_and_retry() -> None:
    state = observe(initial_state(), [item("one", "ok")], enabled=True, now=0)
    assert next_due(state, now=10_000) is None

    state = observe(state, [item("one", "warning")], enabled=True, now=10)
    state = observe(state, [item("one", "warning")], enabled=True, now=129)
    assert next_due(state, now=129) is None
    state = observe(state, [item("one", "warning")], enabled=True, now=130)
    event = next_due(state, now=130)
    assert event and event["kind"] == "alert"

    state = delivery_failed(state, event["id"], now=130)
    assert next_due(state, now=189) is None
    assert next_due(state, now=190)["id"] == event["id"]
    status = delivery_status(state, enabled=True)
    assert status["pending"] == 1 and status["retrying"] is True
    assert "http" not in status["last_error"].lower()

    clock = 190
    previous_delay = 60
    for _ in range(12):
        due = next_due(state, now=clock)
        assert due is not None
        state = delivery_failed(state, due["id"], now=clock)
        delay = next_due(state, now=10 ** 9)["next_attempt_at"] - clock
        assert previous_delay <= delay <= RETRY_MAX_SECONDS
        previous_delay = delay
        clock += delay
    assert previous_delay == RETRY_MAX_SECONDS

    # A brief bad→good→bad flap never reaches the durable outbox.
    flap = observe(initial_state(), [item("one", "ok")], enabled=True, now=0)
    flap = observe(flap, [item("one", "danger")], enabled=True, now=10)
    flap = observe(flap, [item("one", "ok")], enabled=True, now=50)
    flap = observe(flap, [item("one", "stale")], enabled=True, now=100)
    flap = observe(flap, [item("one", "stale")], enabled=True, now=219)
    assert next_due(flap, now=10_000) is None
    flap = observe(flap, [item("one", "stale")], enabled=True, now=220)
    assert next_due(flap, now=220) is not None


def test_failed_warning_is_cancelled_when_enclosure_recovers() -> None:
    state = observe(initial_state(), [item("one", "ok")], enabled=True, now=0)
    state = observe(state, [item("one", "warning")], enabled=True, now=10)
    state = observe(state, [item("one", "warning")], enabled=True, now=130)
    warning = next_due(state, now=130)
    assert warning and warning["kind"] == "alert"

    state = delivery_failed(state, warning["id"], now=130)
    assert next_due(state, now=190)["id"] == warning["id"]

    # Recovery happens before the failed warning's retry. The warning is now
    # false, so it must leave the outbox immediately rather than send during
    # the recovery debounce window.
    state = observe(state, [item("one", "ok")], enabled=True, now=150)
    assert next_due(state, now=190) is None
    status = delivery_status(state, enabled=True)
    assert status["pending"] == 0 and status["retrying"] is False

    # The warning was never delivered, so stabilising at the original healthy
    # baseline must not produce a confusing recovery-only notification.
    state = observe(state, [item("one", "ok")], enabled=True, now=270)
    assert next_due(state, now=10_000) is None
    assert state["enclosures"]["one"]["baseline"] == "ok"

    # A later real transition still starts a fresh delivery with clean retry
    # state, proving cancellation does not suppress future alerts.
    state = observe(state, [item("one", "danger")], enabled=True, now=300)
    state = observe(state, [item("one", "danger")], enabled=True, now=420)
    fresh = next_due(state, now=420)
    assert fresh and fresh["kind"] == "alert"
    assert fresh["id"] != warning["id"] and fresh["attempts"] == 0


def test_restart_recovery_disable_and_bounds() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "alert-state.json"
        first = AlertStateStore(path)
        first.observe([item("one", "ok")], enabled=True, now=0)
        first.observe([item("one", "warning", "PRIVATE-MARKER")], enabled=True, now=10)
        first.observe([item("one", "warning", "PRIVATE-MARKER")], enabled=True, now=130)
        pending = first.next_due(now=130)
        assert pending is not None
        first.failed(pending["id"], now=130)

        restarted = AlertStateStore(path)
        assert restarted.next_due(now=189) is None
        retry = restarted.next_due(now=190)
        assert retry and retry["id"] == pending["id"] and retry["attempts"] == 1
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

        restarted.succeeded(retry["id"], now=190)
        restarted.observe([item("one", "ok")], enabled=True, now=200)
        restarted.observe([item("one", "ok")], enabled=True, now=320)
        recovery = restarted.next_due(now=320)
        assert recovery and recovery["kind"] == "recovery"

        restarted.disable()
        assert restarted.status(enabled=False)["pending"] == 0
        restarted.observe([item("one", "danger")], enabled=True, now=500)
        assert restarted.next_due(now=50_000) is None

        path.write_text("not json", encoding="utf-8")
        damaged = AlertStateStore(path, clock=lambda: 555)
        damaged.observe([item("one", "danger")], enabled=True, now=600)
        assert damaged.next_due(now=50_000) is None
        assert damaged.status(enabled=True)["last_error_at"] == 555

        # A local symlink cannot make the outbox writer overwrite another file.
        target = Path(tmp) / "outside.json"
        target.write_text("sentinel", encoding="utf-8")
        path.unlink()
        path.symlink_to(target)
        linked = AlertStateStore(path, clock=lambda: 700)
        linked.observe([item("one", "ok")], enabled=True, now=701)
        assert target.read_text(encoding="utf-8") == "sentinel"
        assert not path.is_symlink()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    many = [item(f"enc-{index}", "ok") for index in range(MAX_ENCLOSURES + 100)]
    bounded = observe(initial_state(), many, enabled=True, now=0)
    assert len(bounded["enclosures"]) == MAX_ENCLOSURES


def test_keeper_only_status_and_sanitized_failure() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp)
        (data / "config.json").write_text(
            (ROOT / "config.example.json").read_text(encoding="utf-8"), encoding="utf-8")
        os.environ["BASK_DATA_DIR"] = str(data)

        sys.path.insert(0, str(ROOT / "scanner"))
        import db
        db.init_db()
        from fastapi.testclient import TestClient
        import server.app as app_module
        from server.app import alert_delivery, app

        keeper = TestClient(app)

        def change(method: str, path: str, body: dict):
            revision = keeper.get("/api/config/revision").json()["revision"]
            return keeper.request(
                method, path, json=body, headers={"X-Bask-Revision": str(revision)})

        assert change("POST", "/api/keeper/key", {"key": "alert-audit-key"}).status_code == 200
        assert change("POST", "/api/ntfy", {"enabled": True}).status_code == 200

        marker = "PRIVATE-ALERT-BODY-MARKER"
        alert_delivery.observe([item("one", "ok")], enabled=True, now=0)
        alert_delivery.observe([item("one", "warning", marker)], enabled=True, now=10)
        alert_delivery.observe([item("one", "warning", marker)], enabled=True, now=130)

        anonymous = TestClient(app)
        assert anonymous.get("/api/ntfy/delivery").status_code == 401
        response = keeper.get("/api/ntfy/delivery")
        assert response.status_code == 200
        payload = response.json()
        assert payload["pending"] == 1
        encoded = json.dumps(payload).lower()
        for forbidden in ("topic", "server", "url", marker.lower()):
            assert forbidden not in encoded

        original_publish = app_module._ntfy_publish
        try:
            app_module._ntfy_publish = lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("https://example.invalid/private-topic-marker"))
            failed_test = keeper.post("/api/ntfy/test")
        finally:
            app_module._ntfy_publish = original_publish
        assert failed_test.status_code == 502
        assert "private-topic-marker" not in failed_test.text
        assert "example.invalid" not in failed_test.text

        portable = keeper.get("/api/config/export")
        assert portable.status_code == 200
        assert marker not in portable.text
        assert "alert-state" not in portable.text


def main() -> None:
    test_second_problem_in_an_alerting_enclosure()
    test_settling_delays_a_second_problem_but_never_drops_it()
    test_second_problem_retries_persists_and_upgrades_quietly()
    test_cooldown_quiet_hours_and_urgent()
    test_cooldown_survives_a_restart()
    test_debounce_flapping_and_retry()
    test_failed_warning_is_cancelled_when_enclosure_recovers()
    test_restart_recovery_disable_and_bounds()
    test_keeper_only_status_and_sanitized_failure()
    print("Durable phone-alert tests passed.")


def test_second_problem_in_an_alerting_enclosure() -> None:
    def seen(state, now, *keys):
        row = {**item("one", "warning" if keys else "ok"), "name": "Spot",
               "problems": {k: f"{k} phrase" for k in keys}}
        state = observe(state, [row], enabled=True, now=now)
        event = next_due(state, now=now)
        if event:
            state = delivery_succeeded(state, event["id"], now=now)
        return state, event and event["title"]

    state, sent = seen(initial_state(), 0)
    log = []
    plan = {0: ["dry"], 600: ["dry", "cold"], 1200: ["dry"], 1500: ["dry", "cold"],
            2400: ["dry"], 4800: ["dry", "cold"], 6000: []}
    keys = []
    for now in range(60, 6600, 60):
        keys = plan.get(now, plan[0] if now == 60 else keys)
        state, sent = seen(state, now, *keys)
        if sent:
            log.append((now, sent))
    # A 5-minute gap is not news, and neither is a return inside the cooldown.
    assert log == [(180, "Bask alert"), (720, "Spot: now also cold phrase"),
                   (6120, "Bask")], log
    assert state["enclosures"]["one"]["problems"] == {}


def test_settling_delays_a_second_problem_but_never_drops_it() -> None:
    def row(settling):
        return [{**item("one", "warning"), "name": "Spot", "settling": settling,
                 "problems": {"dry": "dry", "hot": "hot"} if settling is not None else {"dry": "dry"}}]
    state = observe(initial_state(), row(None), enabled=True, now=0)
    for now in (60, 600, 5000):
        state = observe(state, row(["hot"]), enabled=True, now=now)
        assert next_due(state, now=now) is None
    state = observe(state, row([]), enabled=True, now=5460)
    assert next_due(state, now=5460)["title"] == "Spot: now also hot"


def test_second_problem_retries_persists_and_upgrades_quietly() -> None:
    def row(*keys):
        return [{**item("one", "warning"), "name": "Spot", "problems": {k: k for k in keys}}]
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "alert-state.json"
        # A file written before problems were tracked, already in alert.
        path.write_text(json.dumps({"version": 1, "active": True, "sequence": 4, "enclosures": {
            "one": {"baseline": "bad", "last_seen": "bad", "last_seen_since": 0, "pending": None}}}))
        store = AlertStateStore(path, clock=lambda: 0)
        for now in (1000, 2000):
            store.observe(row("dry", "hot"), enabled=True, now=now)
            assert store.next_due(now=now) is None
        for now in (3000, 3120):
            store.observe(row("dry", "hot", "cold"), enabled=True, now=now)
        event = store.next_due(now=3120)
        assert event["title"] == "Spot: now also cold"
        store.failed(event["id"], now=3120)
        store = AlertStateStore(path, clock=lambda: 3180)
        store.observe(row("dry", "hot", "cold"), enabled=True, now=3180)
        assert store.next_due(now=3180)["id"] == event["id"]
        store.succeeded(event["id"], now=3180)
        before = path.stat().st_mtime_ns
        store.observe(row("dry", "hot", "cold"), enabled=True, now=3240)
        assert store.next_due(now=3240) is None
        assert path.stat().st_mtime_ns == before, "a steady problem must not rewrite the file"


def test_cooldown_quiet_hours_and_urgent() -> None:
    def seen(state, now, keys, *, quiet=False, urgent=()):
        row = {**item("one", "warning" if keys else "ok"), "name": "Spot",
               "problems": {k: k for k in keys}, "urgent": list(urgent)}
        state = observe(state, [row], enabled=True, now=now, quiet=quiet)
        event = next_due(state, now=now)
        if event:
            state = delivery_succeeded(state, event["id"], now=now)
        return state, event and event["kind"]

    state, _ = seen(initial_state(), 0, [])
    sent = []
    for now in range(60, 600, 60):
        state, kind = seen(state, now, ["warm:low"])
        sent += [kind] if kind else []
    for now in range(600, 1200, 60):
        state, kind = seen(state, now, [])
        sent += [kind] if kind else []
    assert sent == ["alert", "recovery"], sent

    # Back within six hours: held, and no recovery follows the unsent alert.
    for now in range(1200, 3000, 60):
        state, kind = seen(state, now, ["warm:low"])
        assert kind is None
    for now in range(3000, 3600, 60):
        state, kind = seen(state, now, [])
        assert kind is None

    # Still true when the cooldown ends: it goes out then.
    start = 6 * 3600 + 60
    kinds = []
    for now in range(start - 600, start + 300, 60):
        state, kind = seen(state, now, ["warm:low"])
        kinds += [(now, kind)] if kind else []
    assert [k for _, k in kinds] == ["alert"] and kinds[0][0] >= start - 60, kinds

    # Quiet hours hold a new, non-urgent problem in another enclosure...
    quiet, _ = seen(initial_state(), 0, [])
    for now in range(60, 1200, 60):
        quiet, kind = seen(quiet, now, ["humidity:low"], quiet=True)
        assert kind is None
    # ...until they end, if it is still true.
    quiet, kind = seen(quiet, 1260, ["humidity:low"])
    assert kind == "alert"

    # Urgent problems ignore both quiet hours and cooldowns.
    urgent, _ = seen(initial_state(), 0, [])
    for now in range(60, 300, 60):
        urgent, _ = seen(urgent, now, ["warm:low"])
    urgent, _ = seen(urgent, 300, [])
    for now in range(360, 600, 60):
        urgent, _ = seen(urgent, now, [])
    got = []
    for now in range(600, 900, 60):
        urgent, kind = seen(urgent, now, ["warm:low"], quiet=True, urgent=["warm:low"])
        got += [kind] if kind else []
    assert got == ["alert"], got
    # Once urgent has been sent, flapping around the limit stays quiet.
    for now in range(900, 1200, 60):
        urgent, kind = seen(urgent, now, [], quiet=True)
    for now in range(1200, 1500, 60):
        urgent, kind = seen(urgent, now, ["warm:low"], quiet=True, urgent=["warm:low"])
        assert kind is None, (now, kind)


def test_cooldown_survives_a_restart() -> None:
    row = [{**item("one", "warning"), "name": "Spot", "problems": {"signal:AA": "no signal"}}]
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "alert-state.json"
        store = AlertStateStore(path, clock=lambda: 0)
        store.observe([{**row[0], "status": "ok", "problems": {}}], enabled=True, now=0)
        for now in (60, 120, 180):
            store.observe(row, enabled=True, now=now)
        event = store.next_due(now=180)
        store.succeeded(event["id"], now=180)
        until = store.snapshot()["enclosures"]["one"]["cooldown"]["signal:AA"]
        assert until == 180 + 12 * 3600
        store = AlertStateStore(path, clock=lambda: 200)
        assert store.snapshot()["enclosures"]["one"]["cooldown"]["signal:AA"] == until


if __name__ == "__main__":
    main()
