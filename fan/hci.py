"""Minimal raw-HCI legacy advertiser (Linux only).

Why raw HCI rather than BlueZ's LEAdvertisingManager1: on the Raspberry Pi 5's
BCM4345C0 controller (no LE extended advertising) the kernel rejects every
advertisement BlueZ registers — "Add Extended Advertising Data: Invalid
Parameters", even a one-UUID `bluetoothctl advertise` — while the legacy HCI
advertising commands work. Advertising is independent of the scanner's passive
scan, so the two coexist on one adapter.

Bluetooth sockets only exist in the host's initial network namespace, so the
process using this module must run with the host network and CAP_NET_RAW.
Nothing here listens: it only issues four LE controller commands.
"""
from __future__ import annotations

import select
import socket
import struct
import time

OGF_LE = 0x08
OCF_SET_ADV_PARAMS = 0x0006
OCF_SET_ADV_DATA = 0x0008
OCF_SET_ADV_ENABLE = 0x000A

EVT_CMD_COMPLETE = 0x0E
EVT_CMD_STATUS = 0x0F
HCI_COMMAND_PKT = 0x01
HCI_EVENT_PKT = 0x04

STATUS_DISALLOWED = 0x0C

# 100 ms: the minimum the Bluetooth 4.x spec allows for non-connectable
# advertising (this controller rejects 20 ms with status 0x12).
ADV_INTERVAL = 0x00A0
ADV_NONCONN_IND = 0x03


class HciError(RuntimeError):
    pass


def _opcode(ocf: int) -> int:
    return (OGF_LE << 10) | ocf


class Advertiser:
    """Owns one raw HCI socket on hci<dev>."""

    def __init__(self, dev: int = 0, timeout: float = 2.0):
        self.timeout = timeout
        self._sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
        try:
            self._sock.bind((dev,))
            # struct hci_ufilter { u32 type_mask; u32 event_mask[2]; le16 opcode; }
            # is 16 bytes with its tail padding, and the kernel rejects a
            # shorter option with EINVAL.
            flt = struct.pack("<IIIH2x", 1 << HCI_EVENT_PKT,
                              (1 << EVT_CMD_COMPLETE) | (1 << EVT_CMD_STATUS), 0, 0)
            self._sock.setsockopt(socket.SOL_HCI, socket.HCI_FILTER, flt)
        except BaseException:
            self._sock.close()
            raise

    def close(self) -> None:
        self._sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def command(self, ocf: int, params: bytes = b"") -> int:
        """Send one LE command and return its status byte."""
        op = _opcode(ocf)
        self._sock.send(struct.pack("<BHB", HCI_COMMAND_PKT, op, len(params)) + params)
        deadline = time.monotonic() + self.timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise HciError(f"no reply to HCI command 0x{op:04x}")
            ready, _, _ = select.select([self._sock], [], [], left)
            if not ready:
                continue
            pkt = self._sock.recv(260)
            if len(pkt) < 3 or pkt[0] != HCI_EVENT_PKT:
                continue
            evt, body = pkt[1], pkt[3:]
            if evt == EVT_CMD_COMPLETE and len(body) >= 4 and struct.unpack_from("<H", body, 1)[0] == op:
                return body[3]
            if evt == EVT_CMD_STATUS and len(body) >= 4 and struct.unpack_from("<H", body, 2)[0] == op:
                return body[0]

    def _ok(self, ocf: int, params: bytes = b"") -> None:
        status = self.command(ocf, params)
        if status != 0:
            raise HciError(f"HCI LE command 0x{ocf:04x} failed with status 0x{status:02x}")

    def set_enabled(self, enabled: bool) -> int:
        return self.command(OCF_SET_ADV_ENABLE, b"\x01" if enabled else b"\x00")

    def prepare(self) -> None:
        """Stop any advertising and set non-connectable 100 ms parameters."""
        self.set_enabled(False)  # status ignored: "already disabled" is fine
        params = struct.pack("<HHBBB6sBB", ADV_INTERVAL, ADV_INTERVAL, ADV_NONCONN_IND,
                             0x00, 0x00, b"\x00" * 6, 0x07, 0x00)
        self._ok(OCF_SET_ADV_PARAMS, params)

    def set_data(self, ad: bytes) -> None:
        if len(ad) > 31:
            raise ValueError("legacy advertising data is at most 31 bytes")
        self._ok(OCF_SET_ADV_DATA, bytes([len(ad)]) + ad.ljust(31, b"\x00"))

    def start(self) -> None:
        self._ok(OCF_SET_ADV_ENABLE, b"\x01")

    def stop(self) -> None:
        self.set_enabled(False)
