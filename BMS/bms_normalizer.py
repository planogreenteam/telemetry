#!/usr/bin/env python3
"""Decode an Eco-Worthy (JBD UP16S BMS) pack-status reply into named fields.

Byte positions count from the start of the reply, as in the protocol notes
(see BMS/bms_reader.py). Values are big-endian u16 unless noted.

     8  pack voltage, 0.01 V         40  MOSFET state (bit 0 discharge,
    12  current, u32, 0.01 A,            bit 1 charge)
        offset by 300000             44  charge cycles
    16  SOC, 0.01 %                  74  number of cells
    18  remaining capacity, 0.01 Ah  76  cells 1..16, mV
    20  full capacity, 0.01 Ah      108  number of temperature sensors
    24  MOSFET temperature *        110  cell temperatures 1..4 *
    26  ambient temperature *
    28  0 idle, 1 charging, 2 discharging
    30  state of health, %             * degrees C = (value - 500) / 10
    32  protection bits, group A
    34  protection bits, group B
    36  alarm bits, group A
    38  alarm bits, group B

A protection means the BMS has acted (usually by cutting charge or
discharge); an alarm is only a warning.

On the radio the four bit groups use the BMS layout's three flag fields:
protection_flags = protection B, error_code = protection A, and
warning_flags = alarm B. Alarm A (EEPROM / clock fault) doesn't affect
driving, so it is only logged on the car.
"""

import struct
import time


MAX_CELLS = 16
MAX_TEMPS = 4
CURRENT_ZERO = 300000

# The rest of the pipeline (and the BMV) treats NEGATIVE current as
# discharge: the drive timer starts on it. Set this to -1 if the "current
# sign looks wrong" warning below appears.
CURRENT_SIGN = 1

STATE_NAMES = {0: "idle", 1: "charging", 2: "discharging"}
STATE_CHARGING = 1
STATE_DISCHARGING = 2

# Flag names, bit 0 first.
PROTECTION_A_NAMES = (
    "temp_difference", "soc_too_low", "short_circuit", "cell_offline",
    "temp_drop", "charge_mosfet_fault", "discharge_mosfet_fault",
    "current_limiting_fault", "aerosol_fault", "full_charge",
    "afe_comms_fault",
)
PROTECTION_B_NAMES = (
    "cell_over_voltage", "cell_under_voltage", "pack_over_voltage",
    "pack_under_voltage", "charge_over_current_1", "charge_over_current_2",
    "discharge_over_current_1", "discharge_over_current_2",
    "charge_high_temp", "charge_low_temp", "discharge_high_temp",
    "discharge_low_temp", "mosfet_high_temp", "ambient_high_temp",
    "ambient_low_temp", "cell_voltage_difference",
)
ALARM_A_NAMES = ("eeprom_fault", "clock_fault")
ALARM_B_NAMES = (
    "cell_high_voltage", "cell_low_voltage", "pack_high_voltage",
    "pack_low_voltage", "charge_over_current", "discharge_over_current",
    "charge_high_temp", "charge_low_temp", "discharge_high_temp",
    "discharge_low_temp", "mosfet_high_temp", "ambient_high_temp",
    "ambient_low_temp", "cell_voltage_difference", "temp_difference",
    "soc_low",
)

# Cells reading below this are treated as "not fitted" and left out of
# min/max/sum.
MIN_VALID_CELL_MV = 1000

_SANITY_WARN_INTERVAL = 60.0
_last_sanity_warning = None


def flag_names(value, names):
    """Names of the set bits, e.g. 0b10 -> ["soc_too_low"]."""
    return [names[bit] if bit < len(names) else f"unknown_bit_{bit}"
            for bit in range(16) if value & (1 << bit)]


def _sanity_warn(message):
    global _last_sanity_warning
    now = time.monotonic()
    if _last_sanity_warning is None or now - _last_sanity_warning >= _SANITY_WARN_INTERVAL:
        print(f"[bms] WARNING: {message} (check with BMS/bms_probe.py)", flush=True)
        _last_sanity_warning = now


def normalize_bms_frame(raw_frame, device_id):
    """raw_frame["frame"] is a complete reply from EcoWorthyReader."""
    frame = raw_frame["frame"]

    def u16(position):
        return struct.unpack_from(">H", frame, position)[0]

    def temp_c(position):
        return (u16(position) - 500) / 10

    pack_voltage_v = u16(8) / 100
    current_a = CURRENT_SIGN * (struct.unpack_from(">I", frame, 12)[0] - CURRENT_ZERO) / 100
    state = u16(28)
    mosfets = u16(40)
    protection_a, protection_b = u16(32), u16(34)
    alarm_a, alarm_b = u16(36), u16(38)

    fields = {
        "battery_voltage_v": pack_voltage_v,
        "battery_current_a": current_a,
        "soc_pct":           u16(16) / 100,
        "soh_pct":           u16(30),
        "remaining_ah":      u16(18) / 100,
        "full_capacity_ah":  u16(20) / 100,
        "cycle_count":       u16(44),
        "state":             STATE_NAMES.get(state, f"unknown({state})"),
        "discharge_on":      mosfets & 1,
        "charge_on":         (mosfets >> 1) & 1,
        "mosfet_temp_c":     temp_c(24),
        "ambient_temp_c":    temp_c(26),
        "protection_flags":  protection_b,
        "error_code":        protection_a,
        "warning_flags":     alarm_b,
        "alarm_a_flags":     alarm_a,
        "protections":       "|".join(flag_names(protection_a, PROTECTION_A_NAMES)
                                      + flag_names(protection_b, PROTECTION_B_NAMES)),
        "alarms":            "|".join(flag_names(alarm_a, ALARM_A_NAMES)
                                      + flag_names(alarm_b, ALARM_B_NAMES)),
    }

    cell_count = min(u16(74), MAX_CELLS)
    cells_mv = [u16(76 + 2 * i) for i in range(cell_count)]
    fields["cell_count"] = cell_count
    for i, mv in enumerate(cells_mv, start=1):
        fields[f"cell_{i:02d}_mv"] = mv

    temps_c = [temp_c(110 + 2 * i) for i in range(min(u16(108), MAX_TEMPS))]
    for i, temp in enumerate(temps_c, start=1):
        fields[f"temp_{i}_c"] = temp
    if temps_c:
        fields["temp_max_c"] = max(temps_c)
        fields["temp_avg_c"] = round(sum(temps_c) / len(temps_c), 1)

    fitted = [(i, mv) for i, mv in enumerate(cells_mv, start=1)
              if mv >= MIN_VALID_CELL_MV]
    if fitted:
        max_idx, max_mv = max(fitted, key=lambda c: c[1])
        min_idx, min_mv = min(fitted, key=lambda c: c[1])
        cell_sum_v = sum(mv for _, mv in fitted) / 1000
        fields.update({
            "cell_v_max_mv":   max_mv,
            "cell_v_min_mv":   min_mv,
            "cell_v_delta_mv": max_mv - min_mv,
            "cell_max_idx":    max_idx,
            "cell_min_idx":    min_idx,
            "cell_sum_v":      round(cell_sum_v, 3),
        })
        if abs(cell_sum_v - pack_voltage_v) > 1.0:
            _sanity_warn(f"cell sum {cell_sum_v:.2f} V != pack voltage "
                         f"{pack_voltage_v:.2f} V")
    else:
        _sanity_warn("no cell voltages found")

    if fields["soc_pct"] > 100:
        _sanity_warn(f"SOC reads {fields['soc_pct']} %")
    if (state == STATE_DISCHARGING and current_a > 1) or (state == STATE_CHARGING and current_a < -1):
        _sanity_warn(f"current sign looks wrong: {current_a:+.2f} A while the "
                     f"battery says it is {STATE_NAMES[state]}; flip CURRENT_SIGN "
                     f"in BMS/bms_normalizer.py")

    return {
        "device_type": "bms",
        "device_id":   device_id,
        "timestamp":   int(raw_frame.get("rx_timestamp") or time.time()),
        "fields":      fields,
    }
