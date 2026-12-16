"""Phone alerts say what is wrong, by how much, for how long, and why if known."""
import datetime
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import alert_text
from server.alerts import MAX_BODY, initial_state, next_due, observe
from server.app import (_alert_observations, _humidity_window, _period_seconds,
                        _temp_window, analyze_enclosure)

GECKO = {
    "id": "sp", "name": "Leopard Gecko",
    "warm_temp_min": 80.0, "warm_temp_max": 90.0,
    "cool_temp_min": 70.0, "cool_temp_max": 77.0,
    "humidity_min": 30.0, "humidity_max": 40.0,
}
CONTEXT = {"temp_unit": "F", "period": "day", "period_seconds": None,
           "room_temp": 68.0, "thermostats": []}
_next = iter(range(16, 256))


def c(f):
    return (f - 32) * 5 / 9


def enclosure(warm=84.0, cool=74.0, humidity=35.0, *, name="Spot", history=None,
              warm_age=0, battery=90):
    """history: [(minutes_ago, warm_f)] recorded into the window first."""
    n = next(_next)
    w, k = f"AA:00:00:00:01:{n:02X}", f"AA:00:00:00:02:{n:02X}"
    now = time.time()
    for ago, value in history or []:
        _temp_window.record(w, c(value), now - ago * 60)
    enc = {"id": "e", "name": name, "species_id": "sp",
           "sensors": [{"mac": k, "position": "Cool Side"}, {"mac": w, "position": "Warm Side"}]}
    readings = {
        w: {"temp_c": c(warm), "humidity": 30, "updated_at": now - warm_age, "battery": battery, "rssi": -60},
        k: {"temp_c": c(cool), "humidity": humidity, "updated_at": now, "battery": 90, "rssi": -60},
    }
    return analyze_enclosure(enc, readings, {}, "F", now - 600, now, {"sp": GECKO}, 10, True)


def heater(**kw):
    return [{"reachable": True, "outputs": [
        {"name": "spot", "temp": 75.0, "setpoint": 82.0, "output_pct": 50, "error": None, **kw}]}]


def test_says_what_how_much_and_how_long():
    e = enclosure(warm=76.5, history=[(m, 76.5 if m <= 34 else 84) for m in range(59, 0, -1)])
    title, body = alert_text.alert(e, CONTEXT)
    assert title == "Spot: warm side too cold", title
    assert body.startswith("Spot (Leopard Gecko)\n"), body
    assert ("Warm side is 76.5°F, 3.5°F below the day target of 80–90°F. "
            "Out of range for 34 min.") in body, body
    assert "The room is 68°F." in body


def test_run_reaching_the_oldest_sample_is_at_least():
    e = enclosure(warm=76, history=[(m, 76) for m in range(59, 0, -1)])
    assert "for at least 59 min" in alert_text.alert(e, CONTEXT)[1]


def test_nothing_recorded_yet_makes_no_claim_about_duration():
    assert "Out of range for" not in alert_text.alert(enclosure(warm=76), CONTEXT)[1]


def test_reading_already_back_in_range_is_not_called_out_of_range():
    e = enclosure(warm=81, history=[(m, 76 if m > 5 else 81) for m in range(59, 0, -1)])
    body = alert_text.alert(e, CONTEXT)[1]
    assert "81°F, back inside the day target" in body and "too low for about 5" in body, body


def test_every_problem_is_listed():
    title, body = alert_text.alert(enclosure(warm=95, cool=79, humidity=55), CONTEXT)
    assert title == "Spot: warm side too warm, cool side too warm, humidity too high", title
    assert "15% above the day target of 30–40%" in body, body


def test_heater_hints():
    cold = enclosure(warm=76)

    def body(**kw):
        return alert_text.alert(cold, {**CONTEXT, "thermostats": heater(**kw)})[1]
    assert "Check that the bulb is working" in body(output_pct=100)
    assert "doesn't point to a failed bulb" in body(output_pct=0, temp=82.0)
    assert "Check the thermostat." in body(output_pct=0)
    assert "reports a fault" in body(error="Probe error")
    nearly = alert_text.alert(enclosure(warm=79.5), {**CONTEXT, "thermostats": heater(output_pct=100)})[1]
    assert "nothing left to give" in nearly and "bulb is working" not in nearly
    # Too warm: say what the heater is doing, never advise changing its setting.
    warm = alert_text.alert(enclosure(cool=78), {**CONTEXT, "thermostats": heater(output_pct=40)})[1]
    assert "still at 40% power because its probe (75°F) is below its 82°F setting. Check the room" in warm, warm
    # Two outputs with the same name: cannot tell which one, so claim nothing.
    both = {**CONTEXT, "thermostats": heater(output_pct=100) * 2}
    assert "heater" not in alert_text.alert(cold, both)[1]


def test_day_change_is_offered_only_in_the_direction_it_explains():
    context = {**CONTEXT, "period_seconds": 600}
    assert "still be warming up" in alert_text.alert(enclosure(warm=76), context)[1]
    assert "warming up" not in alert_text.alert(enclosure(warm=95), context)[1]
    # A heater at full power contradicts "cooling down", so it is not claimed.
    night = {**context, "period": "night"}
    hot = enclosure(warm=95)
    assert "cooling down" in alert_text.alert(hot, {**night, "thermostats": heater(output_pct=0)})[1]
    body = alert_text.alert(hot, {**night, "thermostats": heater(output_pct=100)})[1]
    assert "cooling down" not in body and "still at 100% power" in body
    # A bulb at full power minutes after lights-on is warming up, not failing.
    body = alert_text.alert(enclosure(warm=76), {**context, "thermostats": heater(output_pct=100)})[1]
    assert "warming up" in body and "Check that the bulb" not in body
    settings = {"day_start_hour": 8, "day_end_hour": 20}

    def at(h, m):
        return _period_seconds(settings, datetime.datetime(2026, 5, 5, h, m).timestamp())
    assert at(8, 10) == 900 and at(20, 2) == 300 and at(12, 0) is None


def test_only_routine_settling_is_held_back():
    night = {**CONTEXT, "period": "night", "period_seconds": 300}
    hot, cold = enclosure(warm=95), enclosure(warm=76)
    off, on = heater(output_pct=0), heater(output_pct=100)
    assert alert_text.settling(hot, {**night, "thermostats": off}) == ["warm:high"]
    assert alert_text.settling(hot, {**night, "thermostats": on}) == []
    assert alert_text.settling(cold, night) == []
    assert alert_text.settling(cold, {**CONTEXT, "period_seconds": 300, "thermostats": on}) == ["warm:low"]
    assert alert_text.settling(cold, {**CONTEXT, "period_seconds": 300, "thermostats": off}) == []
    assert alert_text.settling(hot, CONTEXT) == []


def test_lost_signal_names_the_sensor():
    title, body = alert_text.alert(enclosure(warm_age=900, battery=8), CONTEXT)
    assert title == "Spot: no sensor signal"
    assert "Warm Side sensor: no signal for 15 min. Last reading 84°F" in body, body
    assert "low battery" in body and "Cool Side sensor" not in body


def test_recovery_lists_current_readings():
    title, body = alert_text.recovery(enclosure(), CONTEXT)
    assert title == "Spot: back in range"
    assert "Warm side 84°F (target 80–90°F)" in body and "Humidity 35% (target 30–40%)" in body


def test_titles_are_safe_as_headers():
    assert alert_text.header_value("Spot: a\r\nX-Evil: 1") == "Spot: a X-Evil: 1"
    assert alert_text.header_value("Zoë: cold").isascii()


def test_long_bodies_survive_the_outbox():
    rows = _alert_observations([enclosure()], CONTEXT)
    state = observe(initial_state(), rows, enabled=True, now=0)
    e = enclosure(warm=95, cool=79, humidity=55)
    body = "x" * 900
    bad = [{**_alert_observations([e], CONTEXT)[0], "alert_body": body}]
    for now in (10, 200):
        state = observe(state, bad, enabled=True, now=now)
    assert next_due(state, now=200)["body"] == body and MAX_BODY < 4096


if __name__ == "__main__":
    tests = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for test in tests:
        test()
    print(f"alert text: {len(tests)} checks passed")
