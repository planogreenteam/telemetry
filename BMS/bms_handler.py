#!/usr/bin/env python3
"""Pretty-printer for decoded BMS packets (receiver console)."""

from datetime import datetime, timezone

from BMS.bms_normalizer import (
    ALARM_B_NAMES, PROTECTION_A_NAMES, PROTECTION_B_NAMES, flag_names,
)


def format_bms_packet(decoded):
    fields = dict(decoded["fields"])
    # SOC is left off the console line (remaining_ah shows the same thing
    # for the 100 Ah pack); it is still written to CSV and InfluxDB.
    fields.pop("soc_pct", None)

    # Show the flags by name, and only when something is set. Which bit group
    # rides in which field is explained in BMS/bms_normalizer.py.
    protections = (flag_names(fields.pop("error_code", 0), PROTECTION_A_NAMES)
                   + flag_names(fields.pop("protection_flags", 0), PROTECTION_B_NAMES))
    alarms = flag_names(fields.pop("warning_flags", 0), ALARM_B_NAMES)
    flags = ""
    if protections:
        flags += f" PROTECTION={'|'.join(protections)}"
    if alarms:
        flags += f" ALARM={'|'.join(alarms)}"

    timestamp = datetime.fromtimestamp(decoded["timestamp"], tz=timezone.utc).isoformat()
    return (
        f"[rx:bms] event={decoded['event_type'].name} "
        f"device={decoded['device_id']} "
        f"seq={decoded['seq']} "
        f"timestamp={timestamp} "
        f"fields={fields}{flags}"
    )
