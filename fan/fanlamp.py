"""FanLamp Pro (v2) BLE advertising encoder for Bluetooth ceiling fans.

Cheap BLE ceiling fans sold with "FanLamp Pro"-family phone apps (for example
"Smart Fan Light Master") have no connection at all: the phone broadcasts a
short scrambled advertisement and every fan paired to that remote ID obeys it.
The fan never transmits, so there is no state to read back.

On iOS the app cannot set manufacturer data, so the 26-byte command is packed
into a "complete list of 16-bit service UUIDs" AD structure (type 0x03): the
header F0 08 followed by the 24-byte encoded command, read two bytes at a time.

Protocol layout and constants are taken from the MIT-licensed ha-ble-adv
project (github.com/NicoIIT/ha-ble-adv, codecs/fanlamp.py, FanLampEncoderV2,
device type 0x0400; ha-ble-adv calls the signed variant "fanlamp_pro_v3"), and
were verified byte-for-byte against commands recorded from the phone app and
against ha-ble-adv's published test vectors (tests/test_fanlamp.py).

Pure Python on purpose: the only crypto needed is one AES-128 block per
command (a 16-bit signature), which does not justify a native dependency.
"""
from __future__ import annotations

from binascii import crc_hqx

HEADER = bytes([0xF0, 0x08])
AD_TYPE_UUID16_COMPLETE = 0x03
DEVICE_TYPE_FAN = 0x0400
# The app alternates between these two three-byte prefixes for every command.
PREFIXES = (bytes([0x20, 0x82, 0x00]), bytes([0x21, 0x82, 0x00]))

# Command bytes (FanLamp v2).
CMD_PAIR = 0x28
CMD_UNPAIR = 0x45
CMD_LIGHT_ON = 0x10
CMD_LIGHT_OFF = 0x11
CMD_FAN = 0x31        # arg0 = 0x20 (6-speed fan), arg1 = speed 0..6 (0 = off)
CMD_FAN_DIR = 0x15    # arg0 = 0 forward, 1 reverse
FAN_6SPEED = 0x20
MAX_SPEED = 6

_XBOXES = bytes([
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
])
_SIGN_KEY_TAIL = bytes([0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16])


# --- AES-128, encrypt one block (FIPS-197) ---------------------------------

def _build_sbox() -> bytes:
    sbox = [0] * 256
    p = q = 1
    while True:
        # p *= 3 in GF(2^8); q /= 3
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ ((q << 1 | q >> 7) & 0xFF) ^ ((q << 2 | q >> 6) & 0xFF) ^ ((q << 3 | q >> 5) & 0xFF) ^ ((q << 4 | q >> 4) & 0xFF)
        sbox[p] = x ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    return bytes(sbox)


_SBOX = _build_sbox()


def _xtime(a: int) -> int:
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def aes128_encrypt_block(key: bytes, block: bytes) -> bytes:
    if len(key) != 16 or len(block) != 16:
        raise ValueError("AES-128 needs a 16-byte key and block")
    # Key expansion
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    s = [block[i] ^ w[i // 4][i % 4] for i in range(16)]
    for rnd in range(1, 11):
        s = [_SBOX[b] for b in s]
        # ShiftRows (state is column-major: s[c*4 + r])
        s = [s[((c + r) % 4) * 4 + r] for c in range(4) for r in range(4)]
        if rnd != 10:
            out = []
            for c in range(4):
                a = s[c * 4:c * 4 + 4]
                x = a[0] ^ a[1] ^ a[2] ^ a[3]
                out += [a[r] ^ x ^ _xtime(a[r] ^ a[(r + 1) % 4]) for r in range(4)]
            s = out
        s = [s[i] ^ w[rnd * 4 + i // 4][i % 4] for i in range(16)]
    return bytes(s)


# --- FanLamp v2 -------------------------------------------------------------

def _whiten(buf: bytes, seed: int, salt: int) -> bytes:
    return bytes((_XBOXES[((seed + i + 9) & 0x1F) + salt]) ^ seed ^ v for i, v in enumerate(buf))


def _sign(buf16: bytes, tx_count: int, seed: int) -> int:
    key = bytes([seed & 0xFF, (seed >> 8) & 0xFF, tx_count & 0xFF]) + _SIGN_KEY_TAIL
    sign = int.from_bytes(aes128_encrypt_block(key, buf16)[0:2], "little")
    return sign or 0xFFFF


def build_command(cmd: int, *, remote_id: int, index: int, tx_count: int, seed: int,
                  arg0: int = 0, arg1: int = 0, arg2: int = 0, param: int = 0,
                  prefix: bytes = PREFIXES[0]) -> bytes:
    """Return the 24-byte encoded command (what follows the F0 08 header)."""
    for name, v, hi in (("cmd", cmd, 0xFF), ("index", index, 0xFF), ("tx_count", tx_count, 0xFF),
                        ("seed", seed, 0xFFFF), ("arg0", arg0, 0xFF), ("arg1", arg1, 0xFF),
                        ("arg2", arg2, 0xFF), ("param", param, 0xFF), ("remote_id", remote_id, 0xFFFFFFFF)):
        if not isinstance(v, int) or not 0 <= v <= hi:
            raise ValueError(f"{name} out of range: {v!r}")
    if len(prefix) != 3:
        raise ValueError("prefix must be 3 bytes")
    base = bytes([*prefix, tx_count, *DEVICE_TYPE_FAN.to_bytes(2, "little"),
                  *remote_id.to_bytes(4, "little"), index, cmd, 0, param, arg0, arg1, arg2])
    sign = _sign(base[1:17], base[3], seed)
    decoded = base + sign.to_bytes(2, "little") + b"\x00" + seed.to_bytes(2, "little")
    # Encrypt: keep the first two bytes and the seed, whiten the middle, add CRC.
    obuf = decoded[:2] + _whiten(decoded[2:-2], seed & 0xFF, (decoded[1] & 0x3) << 5) + decoded[-2:]
    return obuf + crc_hqx(obuf, seed ^ 0xFFFF).to_bytes(2, "little")


def decode_command(enc: bytes) -> dict | None:
    """Decode a 24-byte encoded command; None if the CRC or signature fails."""
    if len(enc) != 24:
        return None
    seed = int.from_bytes(enc[-4:-2], "little")
    if crc_hqx(enc[:-2], seed ^ 0xFFFF) != int.from_bytes(enc[-2:], "little"):
        return None
    d = enc[0:2] + _whiten(enc[2:-4], seed & 0xFF, (enc[1] & 0x3) << 5) + enc[-4:-2]
    sign = int.from_bytes(d[17:19], "little")
    if sign and sign != _sign(d[1:17], d[3], seed):
        return None
    return {
        "prefix": bytes(d[:3]), "tx_count": d[3], "device_type": int.from_bytes(d[4:6], "little"),
        "remote_id": int.from_bytes(d[6:10], "little"), "index": d[10], "cmd": d[11],
        "param": d[13], "arg0": d[14], "arg1": d[15], "arg2": d[16], "seed": seed,
    }


def advertising_data(encoded: bytes) -> bytes:
    """The AD structure carrying a command: length, type 0x03, F0 08 + command."""
    payload = HEADER + encoded
    return bytes([len(payload) + 1, AD_TYPE_UUID16_COMPLETE]) + payload


def advertising_packet(encoded: bytes) -> bytes:
    """Complete 31-byte legacy advertising payload, flags first, as the app sends it."""
    return bytes([0x02, 0x01, 0x1A]) + advertising_data(encoded)
