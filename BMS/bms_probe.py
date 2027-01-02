#!/usr/bin/env python3
"""Bench tool: read the Eco-Worthy battery once and print everything.

Use it to check the wiring and address, with the sender stopped. It only
reads; it never sends the battery a control command.

    python -m BMS.bms_probe                # one reading
    python -m BMS.bms_probe --raw          # also print the raw reply
    python -m BMS.bms_probe --scan         # which address / baud answers?

--port defaults to the team's adapter (DEFAULT_BMS_PORT in
telemetry_sender.py); pass it for a different adapter or a COM port.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from BMS.bms_normalizer import normalize_bms_frame  # noqa: E402
from BMS.bms_reader import BMSError, EcoWorthyReader  # noqa: E402
from telemetry_sender import DEFAULT_BMS_PORT  # noqa: E402

SCAN_BAUDS = (9600, 19200, 115200)
SCAN_ADDRESSES = range(0, 17)


def scan(reader):
    found = False
    for baud in SCAN_BAUDS:
        reader.serial.baudrate = baud
        print(f"Scanning at {baud} baud, addresses 0-16...")
        for address in SCAN_ADDRESSES:
            reader.address = address
            try:
                reader.read_status(timeout=0.6)
                print(f"  FOUND a battery: --address {address} --baud {baud}")
                found = True
            except BMSError as exc:
                if "no reply" not in str(exc):
                    print(f"  address {address}: {exc}")
    if not found:
        print("\nNo battery answered. Check that it is on, that the cable is "
              "in the RS485-1 port, and the A/B wiring.")
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description="Eco-Worthy battery RS485 probe (read only)")
    parser.add_argument("--port", default=DEFAULT_BMS_PORT,
                        help="USB-RS485 adapter serial device (default: the "
                             "team's adapter, same as telemetry_sender.py)")
    parser.add_argument("--baud", type=int, default=9600)
    parser.add_argument("--address", type=int, default=1,
                        help="Battery address (its address switches)")
    parser.add_argument("--scan", action="store_true",
                        help="Try every address and common baud rates, then stop")
    parser.add_argument("--raw", action="store_true", help="Also print the raw reply")
    args = parser.parse_args(argv)

    reader = EcoWorthyReader(args.port, baud=args.baud, address=args.address)
    try:
        if args.scan:
            return 0 if scan(reader) else 1
        try:
            frame = reader.read_status(timeout=1.5)
        except BMSError as exc:
            print(f"No reading: {exc}\nTry --scan.")
            return 1
        if args.raw:
            print(f"raw: {frame.hex(' ')}\n")
        reading = normalize_bms_frame({"frame": frame}, device_id=0)
        for key, value in reading["fields"].items():
            print(f"  {key:<20} {value}")
        return 0
    finally:
        reader.close()


if __name__ == "__main__":
    sys.exit(main())
