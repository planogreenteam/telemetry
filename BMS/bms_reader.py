#!/usr/bin/env python3
"""Eco-Worthy 48 V server rack battery reader (JBD UP16S BMS) over RS485.

The battery's RJ45 RS485-1 port goes to a USB-RS485 adapter, 9600 8N1.
Every read_frame() sends one "read pack status" request and returns the
whole reply; BMS/bms_normalizer.py turns it into named fields.

READ ONLY: the same protocol can switch the battery's MOSFETs off or reset
it (function 0x79). Nothing here ever sends that function.

Protocol (community reverse-engineered, not official):
https://gist.github.com/ailusr/ede8b24e5cd8ff81fb804667de214b56

    request:  address 0x78 | start | end | 0x0000 | CRC
    reply:    address 0x78 | start | end | data length | data | CRC

It looks like Modbus RTU and uses the same CRC, but the framing differs, so
a standard Modbus library won't read it.

If nothing ever answers, in order of likelihood:
  - the cable is in the wrong port (it must be RS485-1),
  - the battery is off or asleep,
  - wrong --bms-address (must match the battery's address switches),
  - A/B wires swapped between the RJ45 and the adapter (no damage),
  - wrong serial port. Run `python -m BMS.bms_probe --scan` to check.
"""

import struct
import time

import serial


FUNC_READ = 0x78
STATUS_START = 0x1000
STATUS_END = 0x10A0

HEADER_SIZE = 8      # address, function, start, end, data length
CRC_SIZE = 2
# The last value used (temperature sensor 4) ends at byte 118 of the reply.
MIN_DATA_SIZE = 110

# A full reply is ~172 bytes, about 0.2 s at 9600 baud.
REPLY_TIMEOUT = 1.0

# How often (seconds) to print a diagnostic summary, same cadence as the
# BMV reader so both show up together in the log.
DIAGNOSTIC_INTERVAL = 5.0


class BMSError(Exception):
    """A request got no usable reply (timeout, or nothing with a valid CRC)."""


def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


def with_crc(body: bytes) -> bytes:
    # The CRC goes low byte first; everything else is big-endian.
    return body + struct.pack("<H", crc16_modbus(body))


def build_status_request(address: int) -> bytes:
    return with_crc(struct.pack(">BBHHH", address, FUNC_READ,
                                STATUS_START, STATUS_END, 0))


def find_status_frame(buffer: bytes, address: int):
    """Return the first complete, CRC-valid status reply in buffer, or None.

    Searching, rather than assuming the reply starts at byte 0, skips line
    noise and adapters that echo the request back."""
    prefix = struct.pack(">BBH", address, FUNC_READ, STATUS_START)
    start = buffer.find(prefix)
    while start >= 0:
        header = buffer[start:start + HEADER_SIZE]
        if len(header) == HEADER_SIZE:
            data_size = struct.unpack(">H", header[6:8])[0]
            end = start + HEADER_SIZE + data_size + CRC_SIZE
            if data_size >= MIN_DATA_SIZE and end <= len(buffer):
                frame = buffer[start:end]
                if with_crc(frame[:-CRC_SIZE]) == frame:
                    return frame
        start = buffer.find(prefix, start + 1)
    return None


class EcoWorthyReader:
    def __init__(self, port, baud=9600, address=1, poll_interval=1.0):
        self.address = address
        self.poll_interval = poll_interval
        self.serial = serial.Serial(port=port, baudrate=baud, bytesize=8,
                                    parity="N", stopbits=1, timeout=0.05)
        self._next_poll = time.monotonic()
        # Diagnostic-only counters.
        self._ok = 0
        self._failed = 0
        self._last_error = None
        self._last_report = time.monotonic()
        self._first_ok_logged = False

    def read_status(self, timeout=REPLY_TIMEOUT):
        """One request/reply. Returns the complete reply frame."""
        # Drop any stale bytes (a late reply to a previous request, line
        # noise) so they can't be mistaken for this reply.
        self.serial.reset_input_buffer()
        self.serial.write(build_status_request(self.address))
        self.serial.flush()

        received = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = self.serial.read(self.serial.in_waiting or 1)
            if not chunk:
                continue
            received.extend(chunk)
            frame = find_status_frame(bytes(received), self.address)
            if frame is not None:
                return frame

        if received:
            raise BMSError(f"{len(received)} bytes but no valid reply from "
                           f"address {self.address}: {bytes(received[:24]).hex(' ')}")
        raise BMSError(f"no reply from address {self.address} (timeout)")

    def read_frame(self):
        """Poll the battery once per poll_interval. Returns
        {"frame": bytes, "rx_timestamp": float} or None if this poll failed
        (the caller just tries again next time)."""
        delay = self._next_poll - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._next_poll = max(self._next_poll + self.poll_interval,
                              time.monotonic())

        raw_frame = None
        try:
            raw_frame = {"frame": self.read_status(), "rx_timestamp": time.time()}
            self._ok += 1
            if not self._first_ok_logged:
                print(f"[bms-reader] First reply from battery address "
                      f"{self.address}: {len(raw_frame['frame'])} bytes", flush=True)
                self._first_ok_logged = True
        except BMSError as exc:
            self._failed += 1
            self._last_error = str(exc)

        now = time.monotonic()
        if now - self._last_report >= DIAGNOSTIC_INTERVAL:
            detail = f", last error: {self._last_error}" if self._failed else ""
            print(f"[bms-reader] alive: {self._ok} ok, {self._failed} failed "
                  f"polls in last {now - self._last_report:.0f}s{detail}",
                  flush=True)
            self._ok = 0
            self._failed = 0
            self._last_report = now
        return raw_frame

    def close(self):
        if self.serial.is_open:
            self.serial.close()
