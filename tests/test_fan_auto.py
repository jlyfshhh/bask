"""Automatic fan speed: the pure rules, and the web loop that applies them.

Run with:  PYTHONPATH="$PWD:$PWD/scanner" python -m unittest tests.test_fan_auto
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from server import fan_auto  # noqa: E402

# Most rule tests pin min_speed to 0 so the off band is visible; the default
# (always circulate) has its own test below.
RULES = {**fan_auto.DEFAULTS, "enabled": True, "min_speed": 0}
ONLINE = {"configured": True, "online": True, "pairing": False, "pending": 0}


def fan(speed, direction="forward"):
    return {**ONLINE, "speed": speed, "direction": direction}


def target(room, hot=0, cold=0, night=False, speed=0, direction="forward", **rules):
    return fan_auto.target({**RULES, **rules}, room, hot, cold, night, speed, direction)


class RuleTests(unittest.TestCase):
    def test_room_temperature_sets_the_speed(self):
        self.assertIsNone(target(None))
        self.assertEqual(target(74.0)[:2], (0, "forward"))
        self.assertEqual(target(74.9)[:2], (0, "forward"))
        self.assertEqual(target(75.0)[:2], (1, "forward"))
        self.assertEqual(target(77.4)[:2], (3, "forward"))
        self.assertEqual(target(80.0)[:2], (6, "forward"))
        self.assertEqual(target(95.0)[:2], (6, "forward"))
        self.assertEqual(target(78.0, step_f=2.0)[:2], (2, "forward"))

    def test_cold_room_runs_reverse_slowly(self):
        self.assertEqual(target(73.9)[:2], (1, "reverse"))
        self.assertEqual(target(74.0)[:2], (0, "forward"))
        # Already in reverse: stays there until the room is clearly above 74.
        self.assertEqual(target(74.3, speed=1, direction="reverse")[:2], (1, "reverse"))
        self.assertEqual(target(74.6, speed=1, direction="reverse")[:2], (0, "forward"))
        # The older 70°F setting leaves an off band from 70 to 75.
        self.assertEqual(target(72.0, reverse_below_f=70)[:2], (0, "forward"))
        self.assertEqual(target(69.0, reverse_below_f=70)[:2], (1, "reverse"))

    def test_default_always_circulates(self):
        rules = {**fan_auto.DEFAULTS, "enabled": True}
        self.assertEqual(rules["min_speed"], 1)
        t = lambda room, **kw: fan_auto.target({**rules, **{k: v for k, v in kw.items() if k not in ("speed", "direction", "cold", "night")}},
                                               room, 0, kw.get("cold", 0), kw.get("night", False),
                                               kw.get("speed", 0), kw.get("direction", "forward"))
        self.assertEqual(t(60.0)[:2], (1, "reverse"))
        self.assertEqual(t(73.9)[:2], (1, "reverse"))
        self.assertEqual(t(74.5)[:2], (1, "reverse"), "the old off band now circulates")
        self.assertEqual(t(75.0)[:2], (1, "forward"))
        self.assertEqual(t(78.0)[:2], (4, "forward"))
        self.assertEqual(t(79.0, cold=1)[:2], (2, "forward"))
        self.assertEqual(t(79.0, night=True)[:2], (3, "forward"))
        self.assertEqual(t(79.0, cold_cap_speed=0, cold=1)[:2], (1, "forward"), "caps never go below the minimum")
        d = fan_auto.decide(rules, 74.5, 0, 0, False, fan(0), {}, 1000)
        self.assertEqual(d["commands"], [("reverse", None), ("speed", 1)])
        self.assertIn("circulation", d["reason"])

    def test_slowing_down_needs_the_hysteresis_margin(self):
        self.assertEqual(target(76.8, speed=3)[0], 3, "77.3 still reaches step 3")
        self.assertEqual(target(76.4, speed=3)[0], 2)
        self.assertEqual(target(74.6, speed=1)[0], 1)
        self.assertEqual(target(74.4, speed=1)[0], 0)
        self.assertEqual(target(74.4, speed=1, reverse_below_f=70)[0], 0)
        self.assertEqual(target(78.2, speed=1)[0], 4, "speeding up is immediate")

    def test_enclosure_rules_and_night_cap(self):
        self.assertEqual(target(77.0, hot=2)[0], 3)
        self.assertEqual(target(77.0, hot=3)[0], 4)
        self.assertEqual(target(80.0, hot=5)[0], 6, "never above 6")
        self.assertEqual(target(74.0, hot=9)[0], 0, "bump only while running forward")
        self.assertEqual(target(77.0, hot=3, hot_enclosures_bump=0)[0], 3, "0 turns the bump off")
        self.assertEqual(target(79.0, cold=1)[0], 2)
        self.assertEqual(target(79.0, hot=3, cold=1)[0], 2, "a cold enclosure wins")
        self.assertEqual(target(79.0, night=True)[0], 3)
        self.assertEqual(target(79.0, night=True, cold=1)[0], 2)
        self.assertIn("too cool", target(79.0, cold=1)[2])

    def test_decide_queues_only_what_changes(self):
        d = fan_auto.decide(RULES, 77.0, 0, 0, False, fan(3), {}, 1000)
        self.assertFalse(d["act"])
        d = fan_auto.decide(RULES, 77.0, 0, 0, False, fan(1), {}, 1000)
        self.assertEqual(d["commands"], [("speed", 3)])
        d = fan_auto.decide(RULES, 77.0, 0, 0, False, fan(1, "reverse"), {}, 1000)
        self.assertEqual(d["commands"], [("forward", None), ("speed", 3)])
        d = fan_auto.decide(RULES, 74.2, 0, 0, False, fan(2), {}, 1000)
        self.assertEqual(d["commands"], [("fan_off", None)])
        d = fan_auto.decide(RULES, 74.5, 0, 0, False, fan(None, None), {}, 1000)
        self.assertEqual(d["commands"], [("fan_off", None)], "unknown state is resolved")
        d = fan_auto.decide(RULES, 68.0, 0, 0, False, fan(0), {}, 1000)
        self.assertEqual(d["commands"], [("reverse", None), ("speed", 1)])

    def test_decide_holds_off(self):
        now = 10_000
        self.assertFalse(fan_auto.decide({**RULES, "enabled": False}, 80, 0, 0, False, fan(0), {}, now)["act"])
        self.assertFalse(fan_auto.decide(RULES, 80, 0, 0, False, {**fan(0), "online": False}, {}, now)["act"])
        self.assertFalse(fan_auto.decide(RULES, 80, 0, 0, False, {**fan(0), "pending": 1}, {}, now)["act"])
        self.assertFalse(fan_auto.decide(RULES, 80, 0, 0, False, {**fan(0), "pairing": True}, {}, now)["act"])
        self.assertFalse(fan_auto.decide(RULES, None, 0, 0, False, fan(0), {}, now)["act"])
        paused = fan_auto.decide(RULES, 80, 0, 0, False, fan(0), {"manual_until": now + 61}, now)
        self.assertFalse(paused["act"])
        self.assertIn("2 min", paused["reason"])
        recent = fan_auto.decide(RULES, 80, 0, 0, False, fan(0), {"last_change": now - 60}, now)
        self.assertFalse(recent["act"])
        self.assertIn("4 min", recent["reason"])
        self.assertTrue(fan_auto.decide(RULES, 80, 0, 0, False, fan(0), {"last_change": now - 300}, now)["act"])

    def test_normalise_and_validate(self):
        self.assertEqual(fan_auto.normalise(None), fan_auto.DEFAULTS)
        hostile = {"enabled": "yes", "step_f": -1, "night_cap_speed": 9, "hysteresis_f": float("nan"),
                   "cold_cap_speed": 1.5, "off_at_or_below_f": 76}
        out = fan_auto.normalise(hostile)
        self.assertFalse(out["enabled"])
        self.assertEqual(out["step_f"], 1.0)
        self.assertEqual(out["night_cap_speed"], 3)
        self.assertEqual(out["cold_cap_speed"], 2)
        self.assertEqual(out["off_at_or_below_f"], 76.0)
        for bad in ({"enabled": 1}, {"step_f": 0}, {"bogus": 1}, {"night_cap_speed": 2.5},
                    {"step_f": "1"}, {"reverse_below_f": 80}):
            with self.assertRaises(ValueError, msg=bad):
                fan_auto.validate(bad)
        self.assertEqual(fan_auto.validate({"night_cap_speed": 4}), {"night_cap_speed": 4})
        with self.assertRaises(ValueError):
            fan_auto.validate({"off_at_or_below_f": 72})  # would put reverse above off
        self.assertAlmostEqual(fan_auto.to_f(25, "C"), 77.0)
        self.assertIsNone(fan_auto.to_f(True, "F"))


class LoopTests(unittest.TestCase):
    """The web side, against the real app in a scratch data dir."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data = Path(cls.tmp.name)
        (data / "config.json").write_text((ROOT / "config.example.json").read_text(encoding="utf-8"))
        os.environ["BASK_DATA_DIR"] = str(data)
        from scanner import db
        db.init_db()
        from fastapi.testclient import TestClient
        from server import app as app_module
        from server.fan import FanBridge
        cls.app_module = app_module
        cls.saved = (app_module.ceiling_fan, app_module.fan_auto_state, app_module._fan_auto_inputs)
        app_module.ceiling_fan = FanBridge(data)
        app_module.fan_auto_state = fan_auto.AutoState(data)
        cls.inputs = [77.0, 0, 0, False]
        app_module._fan_auto_inputs = lambda cfg: tuple(cls.inputs)
        cls.data = data
        cls.client = TestClient(app_module.app)

    @classmethod
    def tearDownClass(cls):
        (cls.app_module.ceiling_fan, cls.app_module.fan_auto_state,
         cls.app_module._fan_auto_inputs) = cls.saved
        cls.tmp.cleanup()

    def queued(self):
        q = self.data / "fan-queue"
        names = sorted(n for n in os.listdir(q) if n.endswith(".json")) if q.exists() else []
        out = [json.loads((q / n).read_text()) for n in names]
        for n in names:
            (q / n).unlink()
        return out

    def put(self, body):
        rev = self.client.get("/api/config/revision").json()["revision"]
        return self.client.put("/api/fan/auto", json=body, headers={"X-Bask-Revision": str(rev)})

    def test_only_cool_sides_count(self):
        app_module = self.app_module
        real_inputs = self.saved[2]
        cfg = app_module.load_config()
        cfg["settings"]["temp_unit"] = "F"
        cfg["species"] = [{"id": "sp", "name": "Test", "warm_temp_min": 88, "warm_temp_max": 95,
                           "cool_temp_min": 75, "cool_temp_max": 80}]

        def enc(warm_t, warm_ok, cool_t, cool_ok, stale=False):
            return {"species_id": "sp", "warm_temp_ok": warm_ok, "cool_temp_ok": cool_ok,
                    "warm": {"temp": warm_t, "stale": False},
                    "cool": {"temp": cool_t, "stale": stale}}
        enclosures = [
            enc(80, False, 77, True),    # cold basking spot only: ignored
            enc(99, False, 77, True),    # hot basking spot only: ignored
            enc(90, True, 72, False),    # cool side too cool
            enc(90, True, 83, False),    # cool side too warm
            enc(90, True, 60, False, stale=True),  # stale: ignored
        ]
        saved = (app_module._build_dashboard, app_module.cielo)

        class Cielo:
            def public_status(self):
                return {"configured": True, "temperature": 79, "temp_unit": "F"}
        try:
            app_module._build_dashboard = lambda c: {"enclosures": enclosures}
            app_module.cielo = Cielo()
            room, hot, cold, _ = real_inputs(cfg)
        finally:
            app_module._build_dashboard, app_module.cielo = saved
        self.assertEqual((room, hot, cold), (79.0, 1, 1))

    def test_flow(self):
        import time
        c, app_module = self.client, self.app_module
        state = self.data / "fan-state.json"
        state.write_text(json.dumps({"heartbeat": int(time.time()) + 10**6, "speed": 0, "direction": "forward"}))

        status = c.get("/api/fan/auto").json()
        self.assertFalse(status["enabled"])
        self.assertEqual(status["rules"]["off_at_or_below_f"], 74.0)
        self.assertFalse(app_module._fan_auto_tick()["act"], "off by default")
        self.assertEqual(self.queued(), [])

        self.assertEqual(self.put({"step_f": 0}).status_code, 422)
        self.assertEqual(self.put({"reverse_below_f": 90}).status_code, 422)
        self.assertEqual(c.put("/api/fan/auto", json={"enabled": True}).status_code, 428)
        r = self.put({"enabled": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["active"])

        result = app_module._fan_auto_tick()
        self.assertTrue(result["act"], result)
        self.assertEqual(self.queued(), [{"action": "speed", "speed": 3}])
        dash = c.get("/api/dashboard").json()["fan"]["auto"]
        self.assertTrue(dash["active"])
        self.assertIn("77.0", dash["reason"])

        # The fan obeyed; room heats up, but the 5-minute spacing holds it.
        state.write_text(json.dumps({"heartbeat": int(time.time()) + 10**6, "speed": 3, "direction": "forward"}))
        self.inputs[0] = 79.0
        self.assertFalse(app_module._fan_auto_tick()["act"])
        self.assertEqual(self.queued(), [])
        self.assertTrue(app_module._fan_auto_tick(now=time.time() + 301)["act"])
        self.assertEqual(self.queued(), [{"action": "speed", "speed": 5}])

        # A manual speed change pauses automation.
        r = c.post("/api/fan", json={"action": "speed", "speed": 1})
        self.assertEqual(r.status_code, 202, r.text)
        self.assertFalse(r.json()["auto"]["active"])
        self.assertIsNotNone(r.json()["auto"]["paused_until"])
        self.queued()
        self.assertFalse(app_module._fan_auto_tick(now=time.time() + 600)["act"])
        self.assertEqual(self.queued(), [])
        room = c.get("/api/room-dashboard").json()["bask"]["fan"]
        self.assertFalse(room["auto"])
        # The light never pauses or moves anything.
        c.post("/api/fan", json={"action": "light_on"})
        self.queued()

        r = c.post("/api/fan/auto/resume")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["active"])
        self.assertTrue(app_module._fan_auto_tick()["act"])
        self.assertEqual(self.queued(), [{"action": "speed", "speed": 5}])
        self.assertTrue(c.get("/api/room-dashboard").json()["bask"]["fan"]["auto"])

        # The climate log records the fan next to the temperatures.
        samples, events = app_module._collect_climate(app_module.load_config())
        self.assertIn({"source": "fan", "series": "ceiling-fan", "metric": "speed", "value": 3,
                       "label": "Ceiling fan"}, samples)
        keyed = {e["key"]: e["value"] for e in events if e["source"] == "fan"}
        self.assertEqual(keyed["control"], "auto")
        self.assertTrue(keyed["auto_action"].startswith("speed 5 forward: room 79.0"), keyed)

        # Export carries the rules; turning it off stops the loop.
        self.assertTrue(c.get("/api/config/export").json()["fan_auto"]["enabled"])
        self.assertEqual(self.put({"enabled": False}).status_code, 200)
        self.assertFalse(app_module._fan_auto_tick(now=time.time() + 9999)["act"])
        self.assertEqual(self.queued(), [])


if __name__ == "__main__":
    unittest.main()
