"""Only problems a keeper should act on reach the phone."""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.alert_policy import actionable, is_quiet  # noqa: E402

DAY = {"temp_unit": "F", "period": "day", "period_seconds": None,
       "room_temp": 72.0, "thermostats": []}


def issue(metric, value, low, high, out_now=True):
    direction = "low" if low is not None and value < low else "high"
    return {"metric": metric, "value": value, "low": low, "high": high,
            "direction": direction, "out_now": out_now, "out_seconds": 1800,
            "at_least": False, "window_out_seconds": 1800, "window_seconds": 3600}


def row(issues, sensors=None, status=None):
    sensors = sensors or [{"mac": "AA", "position": "Warm Side", "stale": False, "age_seconds": 30},
                          {"mac": "BB", "position": "Cool Side", "stale": False, "age_seconds": 30}]
    if status is None:
        status = "ok" if not issues else "warning" if len(issues) == 1 else "danger"
    return {"id": "e", "name": "Spot", "status": status, "issues": issues, "sensors": sensors}


def check(label, cond):
    assert cond, label
    print("  ok:", label)


def main():
    out, urgent = actionable(row([issue("warm", 91.9, 84, 92), issue("cool", 80.1, 72, 80)]), DAY)
    out2, _ = actionable(row([issue("warm", 92.1, 84, 92)]), DAY)
    check("readings a hair outside the range do not alert",
          out["status"] == "ok" and out2["status"] == "ok" and not out["issues"])

    out, urgent = actionable(row([issue("warm", 82.5, 84, 92), issue("humidity", 57, 60, None)]), DAY)
    check("1 °F out alerts, 3% humidity does not",
          out["status"] == "warning" and [i["metric"] for i in out["issues"]] == ["warm"] and not urgent)

    out, _ = actionable(row([issue("humidity", 54, 60, None)]), DAY)
    check("5% humidity out alerts", out["status"] == "warning")

    out, _ = actionable(row([issue("warm", 80, 84, 92, out_now=False)]), DAY)
    check("a side already back in range does not alert", out["status"] == "ok")

    morning = {**DAY, "period_seconds": 300}
    out, _ = actionable(row([issue("warm", 73.2, 84, 92), issue("cool", 70.7, 72, 80)]), morning)
    check("a lamp still warming up after lights-on does not alert", out["status"] == "ok")
    evening = {**DAY, "period": "night", "period_seconds": 300}
    out, _ = actionable(row([issue("warm", 84, 55, 65)]), evening)
    check("an enclosure still cooling after lights-off does not alert", out["status"] == "ok")
    out, urgent = actionable(row([issue("warm", 64, 70, 78)]), evening)
    check("too cold right after lights-off still alerts, and urgently",
          out["status"] == "warning" and urgent == {"warm:low"})
    idle = {**morning, "thermostats": [{"reachable": True, "outputs": [
        {"name": "Spot", "output_pct": 0, "temp": 70, "setpoint": 88}]}]}
    out, _ = actionable(row([issue("warm", 73.2, 84, 92)]), idle)
    check("a heater that stays off after lights-on is not excused", out["status"] == "warning")

    later = {**DAY, "period_seconds": 2 * 3600}
    warming = {**issue("warm", 80, 84, 92), "change_30m": 1.2}
    stalled = {**issue("warm", 80, 84, 92), "change_30m": 0.1}
    check("two hours after lights-on, a side still warming does not alert",
          actionable(row([warming]), later)[0]["status"] == "ok")
    check("...but one that has stalled does",
          actionable(row([stalled]), later)[0]["status"] == "warning")
    check("...and so does one still warming five hours in",
          actionable(row([warming]), {**DAY, "period_seconds": 5 * 3600})[0]["status"] == "warning")
    cooling = {**issue("warm", 76, 55, 65), "change_30m": -1.0}
    check("an hour and a half after lights-off, a side still cooling does not alert",
          actionable(row([cooling]), {**later, "period": "night"})[0]["status"] == "ok")

    out, urgent = actionable(row([issue("warm", 67.5, 70, 78)]), {**DAY, "period": "night"})
    check("2 °F under the minimum is urgent", urgent == {"warm:low"})
    out, urgent = actionable(row([issue("warm", 68.5, 70, 78)]), {**DAY, "period": "night"})
    check("1.5 °F under the minimum is not urgent", out["status"] == "warning" and not urgent)
    out, urgent = actionable(row([issue("warm", 81.5, 84, 92)]), DAY)
    check("2 °F under a daytime minimum is not urgent", out["status"] == "warning" and not urgent)
    out, urgent = actionable(row([issue("warm", 97.5, 84, 92)]), DAY)
    check("5 °F over the maximum is urgent", urgent == {"warm:high"})

    brief = [{"mac": "AA", "position": "Cool Side", "stale": True, "age_seconds": 12 * 60,
              "temp": 67.3}]
    out, _ = actionable(row([], sensors=brief, status="stale"), DAY)
    check("a sensor silent for 12 min is neutral: no alert, no 'back in range'",
          out["status"] == "no_data")
    lost = [{**brief[0], "age_seconds": 45 * 60}]
    out, _ = actionable(row([], sensors=lost, status="stale"), DAY)
    check("a sensor silent for 45 min alerts", out["status"] == "stale")
    out, _ = actionable(row([issue("warm", 80, 84, 92)], sensors=[
        brief[0], {"mac": "BB", "position": "Warm Side", "stale": False, "age_seconds": 30}],
        status="stale"), DAY)
    check("a real problem on the other side still alerts during a short dropout",
          out["status"] == "warning" and not any(s["stale"] for s in out["sensors"]))

    def at(h):
        return datetime.datetime(2026, 12, 17, h, 30)
    check("quiet hours are 10 pm to 7 am",
          [is_quiet(at(h)) for h in (21, 22, 2, 6, 7, 12)] == [False, True, True, True, False, False])
    print("Alert policy tests passed.")


if __name__ == "__main__":
    main()
