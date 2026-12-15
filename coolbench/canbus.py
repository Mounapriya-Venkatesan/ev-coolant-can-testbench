"""CAN layer: DBC encoding, the bus between plant and ECU, fault injection, logging.

By default both nodes sit on a python-can 'virtual' bus in one process, so tests run
anywhere. On Linux the same code can use SocketCAN (for example a vcan0 interface)
by passing interface='socketcan', channel='vcan0'.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import can
import cantools

DBC_PATH = Path(__file__).resolve().parent.parent / "dbc" / "thermal.dbc"
SENS_1, SENS_2, CMD, STATUS = 0x310, 0x311, 0x320, 0x321
COUNTER = {SENS_1: "Sens1Counter", SENS_2: "Sens2Counter", CMD: "CmdCounter", STATUS: "StatusCounter"}


def load_db(path: str | Path = DBC_PATH):
    return cantools.database.load_file(str(path))


def frame_bits(dlc: int, extended: bool = False) -> int:
    """Worst-case bits on the wire for a classic CAN data frame, including bit stuffing."""
    if extended:
        base = 67 + 8 * dlc
        stuffable = 54 + 8 * dlc
    else:
        base = 47 + 8 * dlc
        stuffable = 34 + 8 * dlc
    return base + (stuffable - 1) // 4


@dataclass
class BusFaults:
    """Faults injected on the wire between the plant and the ECU (times in s)."""
    drop_ids: dict = field(default_factory=dict)  # {frame_id: (start_s, end_s or None)}
    freeze_counter: dict = field(default_factory=dict)  # {frame_id: start_s}

    def dropped(self, fid: int, t: float) -> bool:
        win = self.drop_ids.get(fid)
        return win is not None and t >= win[0] and (win[1] is None or t < win[1])

    def frozen(self, fid: int, t: float) -> bool:
        start = self.freeze_counter.get(fid)
        return start is not None and t >= start


class Link:
    """Two nodes (plant and ECU) on one CAN channel, with optional logging."""

    def __init__(self, db=None, interface: str = "virtual", channel: str = "coolbench",
                 faults: BusFaults | None = None, log_path: str | Path | None = None,
                 bitrate: int = 500_000):
        self.db = db or load_db()
        kw = {"preserve_timestamps": True} if interface == "virtual" else {}
        self.plant_bus = can.Bus(interface=interface, channel=channel, **kw)
        self.ecu_bus = can.Bus(interface=interface, channel=channel, **kw)
        self.faults = faults or BusFaults()
        self.bitrate = bitrate
        self.bits_sent = 0
        self.frames_sent = 0
        self.counters = {fid: 0 for fid in COUNTER}
        self.writer = can.ASCWriter(str(log_path)) if log_path else None

    def close(self) -> None:
        if self.writer:
            self.writer.stop()
        self.plant_bus.shutdown()
        self.ecu_bus.shutdown()

    def _send(self, bus, fid: int, signals: dict, t: float) -> None:
        if self.faults.dropped(fid, t):
            return
        name = COUNTER[fid]
        if not self.faults.frozen(fid, t):
            self.counters[fid] = (self.counters[fid] + 1) % 16
        signals = dict(signals, **{name: self.counters[fid]})
        msg_def = self.db.get_message_by_frame_id(fid)
        data = msg_def.encode(signals, strict=False)
        msg = can.Message(arbitration_id=fid, data=data, is_extended_id=False, timestamp=t)
        bus.send(msg)
        self.bits_sent += frame_bits(len(data))
        self.frames_sent += 1
        if self.writer:
            self.writer.on_message_received(msg)

    def plant_send(self, fid: int, signals: dict, t: float) -> None:
        self._send(self.plant_bus, fid, signals, t)

    def ecu_send(self, fid: int, signals: dict, t: float) -> None:
        self._send(self.ecu_bus, fid, signals, t)

    def _drain(self, bus) -> list[tuple[int, dict]]:
        out = []
        while (msg := bus.recv(timeout=0)) is not None:
            try:
                sig = self.db.decode_message(msg.arbitration_id, msg.data, decode_choices=False)
            except KeyError:
                continue
            out.append((msg.arbitration_id, sig))
        return out

    def ecu_receive(self):
        return self._drain(self.ecu_bus)

    def plant_receive(self):
        return self._drain(self.plant_bus)

    def bus_load(self, duration_s: float) -> float:
        return self.bits_sent / (self.bitrate * duration_s) if duration_s > 0 else 0.0
