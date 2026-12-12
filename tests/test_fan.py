"""Ceiling-fan support: encoder correctness, transmitter queue handling, the
web bridge's treatment of the state file, and the keeper-gated API.

No radio is touched: the transmitter is exercised with a fake advertiser.
Run with:  PYTHONPATH="$PWD:$PWD/scanner" python -m unittest tests.test_fan
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from fan import fanlamp  # noqa: E402

# Public test vectors from ha-ble-adv (MIT), tests/codecs/test_fanlamp.py.
# Signed FanLamp Pro v2-layout commands for device type 0x0400.
VECTOR_PAIR = bytes.fromhex("F00820823638FD5F913D7A8B1B7D770F9180FFFFA5C6532BD52A")  # "fanlamp_pro_v3/s2"
VECTOR_LIGHT_ON = bytes.fromhex("F00820808A3F2F22B9F2DB03FCF868C1280C1DC36EDA19488861")  # "fanlamp_pro_v3"


class FakeAdvertiser:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def _call(self, name, *args):
        self.calls.append((name, *args))
        if name == self.fail_on:
            raise OSError("radio unavailable")

    def prepare(self): self._call("prepare")
    def set_data(self, data): self._call("set_data", bytes(data))
    def start(self): self._call("start")
    def stop(self): self._call("stop")


class EncoderTests(unittest.TestCase):
    def test_aes_fips197_vectors(self):
        self.assertEqual(fanlamp.aes128_encrypt_block(
            bytes(range(16)), bytes.fromhex("00112233445566778899aabbccddeeff")).hex(),
            "69c4e0d86a7b0430d8cdb78070b4c55a")
        self.assertEqual(fanlamp.aes128_encrypt_block(
            bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c"),
            bytes.fromhex("3243f6a8885a308d313198a2e0370734")).hex(),
            "3925841d02dc09fbdc118597196a0b32")

    def test_published_vectors_decode_and_rebuild_exactly(self):
        for vector, cmd in ((VECTOR_PAIR, fanlamp.CMD_PAIR), (VECTOR_LIGHT_ON, fanlamp.CMD_LIGHT_ON)):
            self.assertEqual(vector[:2], fanlamp.HEADER)
            decoded = fanlamp.decode_command(vector[2:])
            self.assertIsNotNone(decoded)
            self.assertEqual(decoded["device_type"], fanlamp.DEVICE_TYPE_FAN)
            self.assertEqual(decoded["cmd"], cmd)
            rebuilt = fanlamp.build_command(
                decoded["cmd"], remote_id=decoded["remote_id"], index=decoded["index"],
                tx_count=decoded["tx_count"], seed=decoded["seed"], arg0=decoded["arg0"],
                arg1=decoded["arg1"], arg2=decoded["arg2"], param=decoded["param"],
                prefix=decoded["prefix"])
            self.assertEqual(rebuilt, vector[2:])

    def test_round_trip_and_tamper_detection(self):
        enc = fanlamp.build_command(fanlamp.CMD_FAN, remote_id=0x12345678, index=1, tx_count=200,
                                    seed=0xBEEF, arg0=fanlamp.FAN_6SPEED, arg1=4)
        d = fanlamp.decode_command(enc)
        self.assertEqual((d["cmd"], d["arg0"], d["arg1"], d["remote_id"], d["tx_count"]),
                         (fanlamp.CMD_FAN, 0x20, 4, 0x12345678, 200))
        for i in range(len(enc)):
            bad = bytearray(enc)
            bad[i] ^= 0x01
            self.assertIsNone(fanlamp.decode_command(bytes(bad)), f"flipped byte {i} was accepted")

    def test_packet_is_a_full_legacy_advert(self):
        enc = fanlamp.build_command(fanlamp.CMD_LIGHT_OFF, remote_id=1, index=1, tx_count=1, seed=1)
        pkt = fanlamp.advertising_packet(enc)
        self.assertEqual(len(pkt), 31)
        self.assertEqual(pkt[:5], bytes([0x02, 0x01, 0x1A, 0x1B, 0x03]))
        self.assertEqual(pkt[5:7], fanlamp.HEADER)

    def test_rejects_out_of_range_fields(self):
        with self.assertRaises(ValueError):
            fanlamp.build_command(0x10, remote_id=-1, index=1, tx_count=0, seed=0)
        with self.assertRaises(ValueError):
            fanlamp.build_command(0x10, remote_id=1, index=1, tx_count=256, seed=0)


class TransmitterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        from fan import fand
        self.fand = fand
        self._saved = (fand.DATA_DIR, fand.REMOTE_PATH, fand.STATE_PATH, fand.QUEUE_DIR)
        fand.DATA_DIR, fand.REMOTE_PATH = data, data / "fan-remote.json"
        fand.STATE_PATH, fand.QUEUE_DIR = data / "fan-state.json", data / "fan-queue"
        fand.QUEUE_DIR.mkdir()

    def tearDown(self):
        fand = self.fand
        fand.DATA_DIR, fand.REMOTE_PATH, fand.STATE_PATH, fand.QUEUE_DIR = self._saved
        self.tmp.cleanup()

    def test_remote_is_created_private_and_reloaded(self):
        remote = self.fand.load_remote()
        mode = self.fand.REMOTE_PATH.stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)
        self.assertEqual(self.fand.load_remote(), remote)

    def test_parse_request_validation(self):
        p = self.fand.parse_request
        self.assertEqual(p(b'{"action":"light_on"}'), {"action": "light_on"})
        self.assertEqual(p(b'{"action":"speed","speed":6}'), {"action": "speed", "speed": 6})
        for bad in (b"", b"[]", b"{", b'{"action":"selfdestruct"}', b'{"action":"speed"}',
                    b'{"action":"speed","speed":7}', b'{"action":"speed","speed":true}',
                    b'{"action":"speed","speed":"3"}', b'{"action":"light_on","x":"' + b"a" * 600 + b'"}'):
            self.assertIsNone(p(bad), bad[:40])

    def test_take_requests_consumes_queue_in_order(self):
        q = self.fand.QUEUE_DIR
        (q / "002.json").write_text('{"action":"light_off"}')
        (q / "001.json").write_text('{"action":"light_on"}')
        (q / "003.json").write_text("garbage")
        (q / ".004.json.tmp").write_text('{"action":"pair"}')
        reqs = self.fand.take_requests()
        self.assertEqual([r["action"] for r in reqs], ["light_on", "light_off"])
        self.assertEqual(sorted(os.listdir(q)), [".004.json.tmp"], "half-written files are left alone")

    def test_coalesce_keeps_newest_per_kind(self):
        reqs = [{"action": "speed", "speed": 2}, {"action": "light_on"},
                {"action": "speed", "speed": 5}, {"action": "fan_off"}, {"action": "reverse"}]
        self.assertEqual(self.fand.coalesce(reqs),
                         [{"action": "light_on"}, {"action": "fan_off"}, {"action": "reverse"}])

    def test_broadcast_sequence_and_counter_persisted_first(self):
        remote = self.fand.load_remote()
        start = remote["tx_count"]
        adv = FakeAdvertiser()
        seen_counter = []
        orig_prepare = adv.prepare

        def prepare():
            seen_counter.append(json.loads(self.fand.REMOTE_PATH.read_text())["tx_count"])
            orig_prepare()
        adv.prepare = prepare
        self.fand.broadcast(adv, remote, fanlamp.CMD_FAN, fanlamp.FAN_6SPEED, 3, sleep=lambda _s: None)
        names = [c[0] for c in adv.calls]
        self.assertEqual(names, ["prepare", "set_data", "start", "set_data", "set_data", "set_data", "stop"])
        self.assertEqual(seen_counter, [(start + 1) & 0xFF], "counter must hit disk before going on air")
        payloads = [c[1] for c in adv.calls if c[0] == "set_data"]
        decoded = fanlamp.decode_command(payloads[0][7:])
        self.assertEqual((decoded["cmd"], decoded["arg1"], decoded["remote_id"]),
                         (fanlamp.CMD_FAN, 3, remote["remote_id"]))
        self.assertNotEqual(payloads[0], payloads[1], "both prefix variants are sent")

    def test_handle_updates_state_and_reports_failures(self):
        remote = self.fand.load_remote()
        state = self.fand.default_state()
        self.fand.handle(FakeAdvertiser(), remote, state, {"action": "speed", "speed": 4}, sleep=lambda _s: None)
        saved = json.loads(self.fand.STATE_PATH.read_text())
        self.assertEqual((saved["speed"], saved["last_error"]), (4, None))
        self.assertEqual(self.fand.STATE_PATH.stat().st_mode & 0o777, 0o644)

        failing = FakeAdvertiser(fail_on="start")
        self.fand.handle(failing, remote, state, {"action": "light_on"}, sleep=lambda _s: None)
        saved = json.loads(self.fand.STATE_PATH.read_text())
        self.assertIsNone(saved["light"], "a failed send must not claim the light changed")
        self.assertIn("radio unavailable", saved["last_error"])
        self.assertEqual(failing.calls[-1][0], "stop", "advertising is always switched off again")

    def test_pairing_window_ends_early_when_other_requests_arrive(self):
        remote = self.fand.load_remote()
        state = self.fand.default_state()
        clock = [1000.0]
        adv = FakeAdvertiser()
        polls = []

        def pending():
            polls.append(1)
            return len(polls) > 2

        def sleep(s):
            clock[0] += s
        self.fand.handle(adv, remote, state, {"action": "pair"}, sleep=sleep, now=lambda: clock[0],
                         pending=pending)
        self.assertEqual(sum(1 for c in adv.calls if c[0] == "prepare"), 2)
        self.assertEqual(state["pairing_until"], 0)
        self.assertEqual(state["last_action"], "pair")


class WebBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        from server.fan import FanBridge
        self.bridge = FanBridge(self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def write_state(self, state):
        (self.data / "fan-state.json").write_text(json.dumps(state))

    def test_unconfigured_until_the_service_has_written_state(self):
        self.assertEqual(self.bridge.public_status(), {"configured": False})
        from server.fan import FanUnavailable
        with self.assertRaises(FanUnavailable):
            self.bridge.enqueue("light_on")

    def test_hostile_state_is_reduced_to_typed_fields(self):
        self.write_state({"heartbeat": 1000, "light": "yes", "speed": 99, "direction": "<script>",
                          "last_error": "x" * 1000, "last_action": ["a"], "pairing_until": True,
                          "extra": "ignored"})
        s = self.bridge.public_status(now=1010)
        self.assertTrue(s["online"])
        self.assertEqual((s["light"], s["speed"], s["direction"], s["last_action"], s["pairing"]),
                         (None, None, None, None, False))
        self.assertEqual(len(s["last_error"]), 200)
        self.assertNotIn("extra", s)
        self.assertFalse(self.bridge.public_status(now=1000 + 61)["online"])
        (self.data / "fan-state.json").write_text("{" + " " * 5000 + "}")
        self.assertEqual(self.bridge.public_status(), {"configured": False})

    def test_enqueue_validates_and_bounds_the_queue(self):
        from server.fan import FanQueueFull, MAX_PENDING
        self.write_state({"heartbeat": 1})
        for bad in (("speed", None), ("speed", 0), ("speed", 7), ("speed", True), ("explode", None)):
            with self.assertRaises(ValueError):
                self.bridge.enqueue(*bad)
        self.bridge.enqueue("speed", 3)
        files = [n for n in os.listdir(self.data / "fan-queue")]
        self.assertEqual(len(files), 1)
        self.assertEqual(json.loads((self.data / "fan-queue" / files[0]).read_text()),
                         {"action": "speed", "speed": 3})
        self.assertEqual((self.data / "fan-queue").stat().st_mode & 0o777, 0o700)
        for _ in range(MAX_PENDING - 1):
            self.bridge.enqueue("light_on")
        with self.assertRaises(FanQueueFull):
            self.bridge.enqueue("light_on")

    def test_queue_files_parse_on_the_transmitter_side(self):
        from fan import fand
        self.write_state({"heartbeat": 1})
        self.bridge.enqueue("speed", 2)
        self.bridge.enqueue("reverse")
        saved = fand.QUEUE_DIR
        fand.QUEUE_DIR = self.data / "fan-queue"
        try:
            self.assertEqual(fand.take_requests(), [{"action": "speed", "speed": 2}, {"action": "reverse"}])
        finally:
            fand.QUEUE_DIR = saved


class ApiTests(unittest.TestCase):
    """Runs against the real app in a scratch data dir."""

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
        cls.app_module = app_module
        from server.fan import FanBridge
        cls._saved_bridge = app_module.ceiling_fan
        app_module.ceiling_fan = FanBridge(data)
        cls.data = data
        cls.client = TestClient(app_module.app)

    @classmethod
    def tearDownClass(cls):
        cls.app_module.ceiling_fan = cls._saved_bridge
        cls.tmp.cleanup()

    def test_api_flow(self):
        c = self.client
        self.assertEqual(c.get("/api/fan").json(), {"configured": False})
        self.assertEqual(c.get("/api/dashboard").json()["fan"], {"configured": False})
        self.assertEqual(c.post("/api/fan", json={"action": "light_on"}).status_code, 503)
        (self.data / "fan-state.json").write_text(json.dumps({"heartbeat": 1, "speed": 2}))
        self.assertEqual(c.post("/api/fan", json={"action": "nope"}).status_code, 422)
        self.assertEqual(c.post("/api/fan", json={"action": "speed", "speed": 9}).status_code, 422)
        self.assertEqual(c.post("/api/fan", json={"action": "speed"}).status_code, 400)
        r = c.post("/api/fan", json={"action": "speed", "speed": 5})
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual(r.json()["pending"], 1)
        self.assertEqual(c.get("/api/dashboard").json()["fan"]["speed"], 2)

    def test_writes_need_the_keeper_key_when_one_is_set(self):
        from server import keeper
        c = self.client
        (self.data / "fan-state.json").write_text(json.dumps({"heartbeat": 1}))
        key = keeper.generate_key()
        rev = c.get("/api/config/revision").json()["revision"]
        r = c.post("/api/keeper/key", json={"key": key}, headers={"X-Bask-Revision": str(rev)})
        self.assertEqual(r.status_code, 200, r.text)
        try:
            from fastapi.testclient import TestClient
            stranger = TestClient(self.app_module.app)
            self.assertEqual(stranger.get("/api/fan").status_code, 200, "status stays readable")
            self.assertEqual(stranger.post("/api/fan", json={"action": "fan_off"}).status_code, 401)
        finally:
            rev = c.get("/api/config/revision").json()["revision"]
            c.request("DELETE", "/api/keeper/key", json={"key": key, "current": key},
                      headers={"X-Bask-Revision": str(rev)})


if __name__ == "__main__":
    unittest.main()
