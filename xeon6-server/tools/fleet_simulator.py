#!/usr/bin/env python3
"""
Fleet Insight – real-time OBD-II fleet simulator
================================================

Simulates a mixed fleet (sedans, taxis, petrol vans, diesel box trucks and city
buses) and streams OBD-II data to the Fleet Insight server every 2 seconds
(configurable), in exactly the format the Android app uses
(POST /api/v1/ingest).

The data is meant to look like what a real ELM327 reads from the OBD-II port:

* Physics, not random numbers. Each vehicle follows a drive cycle (urban
  stop-and-go, highway, bus stops, depot idle, parking), with gear selection,
  road load, engine load, speed-density MAF, MAP/boost, throttle, ignition
  timing, coolant/oil warm-up with a thermostat, intake heat soak, alternator
  voltage and fuel consumption.
* Closed-loop fuelling. Short-term trims oscillate with the upstream O2 sensor,
  long-term trims learn slowly, and the engine runs open-loop on cold start and
  under fuel cut.
* SAE J1979 resolution. Every value is encoded to the PID's raw bytes and
  decoded back, so it has the same quantisation as a real ECU (coolant in 1 °C
  steps, trims in 0.78 % steps, RPM in 0.25 rpm steps, ...).
* Per-engine PID support. Inline-4 petrols have no bank-2 trims; diesels
  report boost and DPF pressure but no fuel trims or timing advance.
* OBD-style monitors set the trouble codes: a code is pending first, then
  confirmed (stored) with the MIL on, then permanent, with a freeze frame
  captured when it sets. Codes come from the measured behaviour
  (trim > +22 %, misfire rate, coolant > 115 °C, low system voltage, ...),
  not from a timer.
* App-like transport: DTCs, MIL and freeze frame are sent every
  --dtc-interval seconds (like the app's DTC rounds). The engine is off while
  parked, so no data is sent then. Readings are buffered and retried if the
  server is unreachable (store-and-forward), with UUIDs so the server drops
  duplicates.

Faults that develop over --ramp-min minutes:
  petrol : vacuum_leak (P0171/P0174), misfire (P0300/P030x), overheating (P0217),
           thermostat_stuck_open (P0128), charging (P0562, U0100), catalyst (P0420),
           o2_sensor (P0133 + rich trims P0172)
  diesel : overheating, charging, dpf_soot (P2463), injector_misfire (P030x)
"Van 0417" always gets the talk's walkthrough fault (vacuum leak) unless you pass --no-walkthrough.

Usage
-----
    pip install requests
    python fleet_simulator.py --url http://localhost:8080                 # 20 vehicles, every 2 s
    python fleet_simulator.py --vehicles 50 --interval 1 --ramp-min 10
    python fleet_simulator.py --dry-run --vehicles 3 --duration-min 1     # print payloads, no server
    python fleet_simulator.py --csv fleet.csv --elm-log elm327.log        # also write a dataset

Author: built for "From DTC Codes to Actionable Insights for Enterprise Vehicle Health
Management with oneAPI" – Anish Kumar, oneAPI DevSummit 2026 (UXL Foundation), 1 Dec 2026.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

try:
    import requests
except ImportError:  # dry-run works without it
    requests = None

G = 9.81
R_AIR = 287.05

# ---------------------------------------------------------------------------------
# SAE J1979 Mode 01 PIDs: canonical key -> (pid, encode(value) -> bytes, decode(bytes) -> value)
# Values go through encode/decode so they carry real ECU resolution.
# ---------------------------------------------------------------------------------
def _u8(x): return max(0, min(255, int(round(x))))
def _u16(x): v = max(0, min(65535, int(round(x)))); return [v >> 8, v & 0xFF]


PIDS = {
    "engine_load_pct":     (0x04, lambda v: [_u8(v * 255 / 100)],         lambda b: b[0] * 100 / 255),
    "coolant_c":           (0x05, lambda v: [_u8(v + 40)],                lambda b: b[0] - 40),
    "stft_b1_pct":         (0x06, lambda v: [_u8(v * 128 / 100 + 128)],   lambda b: (b[0] - 128) * 100 / 128),
    "ltft_b1_pct":         (0x07, lambda v: [_u8(v * 128 / 100 + 128)],   lambda b: (b[0] - 128) * 100 / 128),
    "stft_b2_pct":         (0x08, lambda v: [_u8(v * 128 / 100 + 128)],   lambda b: (b[0] - 128) * 100 / 128),
    "ltft_b2_pct":         (0x09, lambda v: [_u8(v * 128 / 100 + 128)],   lambda b: (b[0] - 128) * 100 / 128),
    "map_kpa":             (0x0B, lambda v: [_u8(v)],                     lambda b: b[0]),
    "rpm":                 (0x0C, lambda v: _u16(v * 4),                  lambda b: (b[0] * 256 + b[1]) / 4),
    "speed_kmh":           (0x0D, lambda v: [_u8(v)],                     lambda b: b[0]),
    "timing_adv_deg":      (0x0E, lambda v: [_u8((v + 64) * 2)],          lambda b: b[0] / 2 - 64),
    "intake_air_c":        (0x0F, lambda v: [_u8(v + 40)],                lambda b: b[0] - 40),
    "maf_gps":             (0x10, lambda v: _u16(v * 100),                lambda b: (b[0] * 256 + b[1]) / 100),
    "throttle_pct":        (0x11, lambda v: [_u8(v * 255 / 100)],         lambda b: b[0] * 100 / 255),
    "o2_b1s1_v":           (0x14, lambda v: [_u8(v / 0.005), 0xFF],       lambda b: b[0] * 0.005),
    "o2_b1s2_v":           (0x15, lambda v: [_u8(v / 0.005), 0xFF],       lambda b: b[0] * 0.005),
    "runtime_s":           (0x1F, lambda v: _u16(v),                      lambda b: b[0] * 256 + b[1]),
    "dist_mil_km":         (0x21, lambda v: _u16(v),                      lambda b: b[0] * 256 + b[1]),
    "fuel_level_pct":      (0x2F, lambda v: [_u8(v * 255 / 100)],         lambda b: b[0] * 100 / 255),
    "dist_since_clear_km": (0x31, lambda v: _u16(v),                      lambda b: b[0] * 256 + b[1]),
    "baro_kpa":            (0x33, lambda v: [_u8(v)],                     lambda b: b[0]),
    "cat_temp_b1s1_c":     (0x3C, lambda v: _u16((v + 40) * 10),          lambda b: (b[0] * 256 + b[1]) / 10 - 40),
    "module_voltage_v":    (0x42, lambda v: _u16(v * 1000),               lambda b: (b[0] * 256 + b[1]) / 1000),
    "ambient_c":           (0x46, lambda v: [_u8(v + 40)],                lambda b: b[0] - 40),
    "oil_temp_c":          (0x5C, lambda v: [_u8(v + 40)],                lambda b: b[0] - 40),
    "boost_kpa":           (0x70, lambda v: [0x01] + _u16(v * 32),        lambda b: (b[1] * 256 + b[2]) / 32),
    "dpf_diff_kpa":        (0x7A, lambda v: [0x01] + _u16(v * 100),       lambda b: (b[1] * 256 + b[2]) / 100),
}


def encode_dtc(code: str) -> str:
    """'P0171' -> '0171' (two bytes as hex), per SAE J2012 / J1979."""
    first = "PCBU".index(code[0]) << 6 | int(code[1]) << 4 | int(code[2], 16)
    return f"{first:02X}{code[3:5]}"


# ---------------------------------------------------------------------------------
# Vehicle platforms
# ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class Platform:
    vtype: str
    label: str
    make_model: str
    fuel: str               # petrol | diesel
    displacement_l: float
    banks: int
    idle_rpm: float
    gears: tuple
    final_drive: float
    tire_r_m: float
    mass_kg: float
    cda_m2: float
    crr: float
    power_kw: float
    tank_l: float
    max_accel: float        # m/s²
    vmax_kmh: float
    protocol: str
    turbo: bool = False


PLATFORMS = {
    "car": Platform("car", "Sedan", "Generic 1.5L I4 sedan", "petrol", 1.5, 1, 750, (3.6, 2.1, 1.4, 1.0, 0.82, 0.68),
                    4.1, 0.31, 1300, 0.65, 0.011, 82, 45, 2.0, 120, "ISO 15765-4 (CAN 11/500)"),
    "cab": Platform("cab", "Taxi", "Generic 1.6L I4 taxi", "petrol", 1.6, 1, 760, (3.5, 2.0, 1.35, 1.0, 0.8),
                    4.2, 0.31, 1350, 0.68, 0.011, 88, 50, 1.9, 110, "ISO 15765-4 (CAN 11/500)"),
    "van": Platform("van", "Delivery van", "Generic 3.5L V6 delivery van", "petrol", 3.5, 2, 650,
                    (4.2, 2.6, 1.6, 1.2, 1.0, 0.8), 3.5, 0.35, 2600, 1.15, 0.012, 200, 80, 1.5, 110,
                    "ISO 15765-4 (CAN 11/500)"),
    "truck": Platform("truck", "Box truck", "Generic 6.7L I6 turbo-diesel box truck", "diesel", 6.7, 1, 700,
                      (5.0, 3.0, 2.0, 1.4, 1.0, 0.75), 4.1, 0.42, 7500, 4.6, 0.008, 220, 150, 0.8, 95,
                      "ISO 15765-4 (CAN 29/500)", turbo=True),
    "bus": Platform("bus", "City bus", "Generic 6.7L I6 turbo-diesel city bus", "diesel", 6.7, 1, 650,
                    (3.5, 1.9, 1.4, 1.0, 0.75), 5.6, 0.48, 12000, 6.2, 0.008, 190, 200, 0.9, 70,
                    "ISO 15765-4 (CAN 29/500)", turbo=True),
}
# Medium-duty trucks and buses here use 12 V electrics, like most OBD-II/EOBD medium-duty vehicles.

PETROL_FAULTS = ["vacuum_leak", "misfire", "overheating", "thermostat_stuck_open", "charging", "catalyst", "o2_sensor"]
DIESEL_FAULTS = ["overheating", "charging", "dpf_soot", "injector_misfire"]


def supported_pids(p: Platform, rng: random.Random) -> set[str]:
    base = {"engine_load_pct", "coolant_c", "map_kpa", "rpm", "speed_kmh", "intake_air_c", "maf_gps",
            "throttle_pct", "runtime_s", "dist_mil_km", "fuel_level_pct", "dist_since_clear_km", "baro_kpa",
            "module_voltage_v", "ambient_c"}
    if p.fuel == "petrol":
        base |= {"stft_b1_pct", "ltft_b1_pct", "timing_adv_deg", "o2_b1s1_v", "o2_b1s2_v", "cat_temp_b1s1_c"}
        if p.banks == 2:
            base |= {"stft_b2_pct", "ltft_b2_pct"}
        if rng.random() < 0.5:
            base.add("oil_temp_c")          # PID 5C is optional; about half of petrol ECUs report it
    else:
        base |= {"oil_temp_c", "boost_kpa", "dpf_diff_kpa"}
    return base


def make_vin(rng: random.Random, year: int, serial: int) -> str:
    """Structurally valid 17-character VIN with a correct check digit (WMI 'ZZZ' = test vehicle)."""
    chars = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"
    year_code = "ABCDEFGHJKLMNPRSTVWXY123456789"[(year - 2010) % 30]
    vin = list("ZZZ" + "".join(rng.choice(chars) for _ in range(5)) + "0" + year_code
               + rng.choice(chars) + f"{serial:06d}")
    trans = {**{str(d): d for d in range(10)}, **dict(zip("ABCDEFGH", range(1, 9))),
             **dict(zip("JKLMN", range(1, 6))), "P": 7, "R": 9, **dict(zip("STUVWXYZ", range(2, 10)))}
    weights = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]
    check = sum(trans[c] * w for c, w in zip(vin, weights)) % 11
    vin[8] = "X" if check == 10 else str(check)
    return "".join(vin)


# ---------------------------------------------------------------------------------
# Drive cycle
# ---------------------------------------------------------------------------------
class DriveCycle:
    """Produces a target speed (km/h) and engine state over time for one vehicle type."""

    def __init__(self, p: Platform, rng: random.Random, parking: bool):
        self.p, self.rng, self.parking = p, rng, parking
        self.queue: deque = deque()
        self.segment = None   # (kind, target_kmh, remaining_s)

    def _plan(self):
        r, p = self.rng, self.p
        if p.vtype == "bus":
            for _ in range(r.randint(4, 8)):                        # stop-to-stop with dwell
                self.queue.append(("drive", r.uniform(35, 55), r.uniform(25, 60)))
                self.queue.append(("stop", 0, r.uniform(15, 35)))
            self.queue.append(("depot_idle", 0, r.uniform(60, 150)))
        elif p.vtype == "cab":
            for _ in range(r.randint(3, 6)):
                self.queue.append(("drive", r.uniform(25, 60), r.uniform(20, 70)))
                self.queue.append(("stop", 0, r.uniform(5, 40)))
            if r.random() < 0.4:
                self.queue.append(("drive", r.uniform(70, 95), r.uniform(90, 240)))
            self.queue.append(("rank_idle", 0, r.uniform(60, 240)))   # waiting for a fare
        else:
            for _ in range(r.randint(3, 6)):
                self.queue.append(("drive", r.uniform(25, 55), r.uniform(20, 60)))
                self.queue.append(("stop", 0, r.uniform(5, 45)))
            if r.random() < 0.6:
                self.queue.append(("drive", r.uniform(min(80, p.vmax_kmh - 15), p.vmax_kmh - 5), r.uniform(120, 360)))
            if p.vtype in ("van", "truck"):
                self.queue.append(("delivery_idle", 0, r.uniform(30, 120)))
        if self.parking and r.random() < 0.35:
            self.queue.append(("parked", 0, r.uniform(90, 360)))     # engine off: no OBD data

    def step(self, dt: float) -> tuple[str, float]:
        if self.segment is None or self.segment[2] <= 0:
            if not self.queue:
                self._plan()
            self.segment = list(self.queue.popleft())
        self.segment[2] -= dt
        return self.segment[0], self.segment[1]


# ---------------------------------------------------------------------------------
# Vehicle model
# ---------------------------------------------------------------------------------
@dataclass
class Monitor:
    """OBD monitor state for one code: pending first, then confirmed + MIL, then permanent."""
    code: str
    accum: float = 0.0
    pending: bool = False
    stored: bool = False
    permanent: bool = False
    good: float = 0.0


class SimVehicle:
    def __init__(self, idx: int, platform: Platform, fault: str | None, ramp_s: float, seed: int,
                 parking: bool, ambient: float, cold_start: bool, name: str | None = None):
        self.rng = random.Random(seed)
        r = self.rng
        self.p = platform
        self.name = name or f"{platform.label} {idx:04d}"
        self.year = r.choice([2019, 2020, 2021, 2022, 2023, 2024])
        self.vin = make_vin(r, self.year, 100000 + idx)
        self.fault = fault
        self.fault_start = time.time() + r.uniform(0, ramp_s * 0.25)
        self.ramp_s = ramp_s
        self.pids = supported_pids(platform, r)
        self.cycle = DriveCycle(platform, r, parking)
        self.ambient = ambient + r.uniform(-2, 2)
        self.baro = 100.0 + r.uniform(-3, 1.5)          # a few hundred metres of altitude variation
        # engine state
        self.running = True
        self.engine_on_t = 0.0
        self.coolant = self.ambient if cold_start else 88 + r.uniform(-2, 2)
        self.oil = self.coolant
        self.iat = self.ambient + 3
        self.speed = 0.0                                 # m/s
        self.gear = 1
        self.rpm = platform.idle_rpm
        self.load = 0.2
        self.maf = 3.0
        self.map = 35.0
        self.throttle = 14.0
        self.timing = 12.0
        self.volts = 14.2
        self.fuel_l = platform.tank_l * r.uniform(0.35, 0.95)
        self.dist_clear = r.uniform(300, 8000)
        self.dist_mil = 0.0
        # Long-term fuel trim cells per bank: [idle, part load], as ECUs keep separate adaptation cells
        self.ltft = [[r.uniform(-3, 4), r.uniform(-3, 4)], [r.uniform(-3, 4), r.uniform(-3, 4)]]
        self.cell = 0
        # each engine has its own small fuelling offset (injector/MAF tolerance) that the trims settle on
        self.fuel_bias = [r.gauss(1.0, 2.5), r.gauss(1.0, 2.5)]
        self.stft = [0.0, 0.0]
        self.o2_phase = r.random()
        self.o2_up = 0.45
        self.o2_down = 0.65
        self.cat_temp = self.ambient
        self.soot = r.uniform(10, 35)                    # DPF soot load %
        self.misfire_rate = 0.0
        self.batt_drain = 0.0
        self.monitors: dict[str, Monitor] = {}
        self.freeze_frame: dict | None = None
        self.ff_sent = False
        self.repaired_at: float | None = None
        # transport
        self.outbox: deque = deque(maxlen=20000)
        self.lock = threading.Lock()
        self.in_flight = False
        self.last_dtc_read = 0.0
        self.sent = 0
        self.state = "start"

    # ---- fault severity 0..1 ------------------------------------------------------
    def severity(self, now: float) -> float:
        if not self.fault or self.repaired_at:
            return 0.0
        return max(0.0, min(1.0, (now - self.fault_start) / self.ramp_s))

    # ---- physics -------------------------------------------------------------------
    def step(self, dt: float, now: float) -> None:
        p, r = self.p, self.rng
        kind, target_kmh = self.cycle.step(dt)
        self.state = kind
        if kind == "parked":
            if self.running:
                self._key_off()
            self._cool_down(dt)
            return
        if not self.running:
            self._key_on()
        sev = self.severity(now)
        self.engine_on_t += dt

        # --- longitudinal dynamics
        v_target = target_kmh / 3.6
        dv = v_target - self.speed
        accel = max(-2.5, min(p.max_accel * r.uniform(0.7, 1.0), dv / max(dt, 0.5)))
        self.speed = max(0.0, self.speed + accel * dt + r.gauss(0, 0.05) * (self.speed > 1))
        v = self.speed
        grade = 0.02 * math.sin(now / 90 + hash(self.vin) % 7)      # gentle hills
        f_road = 0.5 * 1.2 * p.cda_m2 * v * v + p.mass_kg * G * (p.crr + grade) * (v > 0.3)
        f_total = p.mass_kg * accel + f_road
        p_req_kw = max(0.0, f_total * v / 1000 / 0.9)                 # 90 % drivetrain efficiency

        # --- gear and RPM
        wheel_rps = v / (2 * math.pi * p.tire_r_m)
        up = 2400 if p.fuel == "petrol" else 1700
        down = 1300 if p.fuel == "petrol" else 1050
        if v < 2.0:
            self.gear = 1
            rpm_target = p.idle_rpm
        else:
            rpm = wheel_rps * 60 * p.gears[self.gear - 1] * p.final_drive
            if rpm > up and self.gear < len(p.gears):
                self.gear += 1
            elif rpm < down and self.gear > 1:
                self.gear -= 1
            rpm_target = max(p.idle_rpm + 150, wheel_rps * 60 * p.gears[self.gear - 1] * p.final_drive)
        warm = min(1.0, max(0.0, (self.coolant - 20) / 60))
        if v < 2.0:
            rpm_target += (1 - warm) * 350                              # fast idle when cold
        self.misfire_rate = 0.0
        if self.fault in ("misfire", "injector_misfire"):
            self.misfire_rate = 0.12 * sev * (1.4 if v < 2 else 0.6)
        jitter = 6 + 900 * self.misfire_rate if v < 2 else 25
        self.rpm = max(0.0, 0.6 * self.rpm + 0.4 * rpm_target + r.gauss(0, jitter))

        # --- load, throttle, MAP, MAF
        p_avail = p.power_kw * min(1.0, max(0.25, self.rpm / (5500 if p.fuel == "petrol" else 2600)))
        frac = min(1.0, p_req_kw / p_avail) if p_avail > 0 else 0
        decel_cut = accel < -0.6 and v > 5
        idle_base = 0.22 if p.fuel == "petrol" else 0.12
        load = 0.04 if decel_cut else idle_base + (1 - idle_base) * frac
        self.load = min(1.0, max(0.0, load + r.gauss(0, 0.015)))
        if p.fuel == "petrol":
            self.throttle = 13.7 + 72 * frac + r.gauss(0, 0.4) if not decel_cut else 13.7
            self.map = (22 if decel_cut else 30 + (self.baro - 32) * frac ** 0.85) + r.gauss(0, 0.6)
            ve = 0.78 + 0.1 * frac
        else:
            self.throttle = 0 if decel_cut else min(100, 4 + 96 * frac)   # accelerator pedal position
            boost = 0 if decel_cut else 130 * frac * min(1.0, self.rpm / 1500)
            if self.fault == "dpf_soot":
                boost *= 1 - 0.25 * sev                                     # restricted exhaust
            self.map = self.baro + boost + r.gauss(0, 0.8)
            ve = 0.9 * (1 - 0.4 * (1 - frac))          # EGR replaces fresh air at light load
        t_intake_k = self.iat + 273.15
        rho = self.map * 1000 / (R_AIR * t_intake_k)
        self.maf = max(0.3, self.rpm / 120 * p.displacement_l / 1000 * ve * rho * 1000 * (1 + r.gauss(0, 0.01)))

        # --- fuelling: closed loop with O2 sensor, adaptive long-term trims (petrol)
        if p.fuel == "petrol":
            # unmetered air through a cracked hose; bigger engines have bigger hoses
            leak_gps = 0.55 * p.displacement_l ** 0.75 * sev if self.fault == "vacuum_leak" else 0.0
            needed = [self.fuel_bias[0] + leak_gps / self.maf * 100, self.fuel_bias[1] + leak_gps / self.maf * 100 * 0.95]
            if self.fault == "o2_sensor":
                needed = [n - 27 * sev for n in needed]                       # biased sensor -> rich
            if self.misfire_rate:
                needed = [n + 25 * self.misfire_rate for n in needed]         # unburnt O2 reads lean
            open_loop = self.engine_on_t < 60 or self.coolant < 35 or decel_cut or frac > 0.85
            self.o2_phase += dt * (0.9 if self.fault != "o2_sensor" else 0.9 - 0.6 * sev)
            wave = math.sin(2 * math.pi * self.o2_phase)
            self.cell = 0 if v < 2 else 1
            c = self.cell
            for b in range(2):
                if open_loop:
                    self.stft[b] = 0.0
                    continue
                error = needed[b] - self.ltft[b][c]
                self.stft[b] = max(-25, min(25, error + 2.5 * wave + r.gauss(0, 0.8)))
                learn = 0.02 if c == 0 else 0.012
                self.ltft[b][c] = max(-25, min(25, self.ltft[b][c] + learn * dt * self.stft[b]))
            amp = 0.38 * (1 - 0.7 * sev) if self.fault == "o2_sensor" else 0.38
            self.o2_up = 0.1 if decel_cut else 0.47 + amp * wave + r.gauss(0, 0.02)
            cat_eff = 1 - 0.85 * sev if self.fault == "catalyst" else 0.97
            self.o2_down = 0.62 + (1 - cat_eff) * (self.o2_up - 0.47) + r.gauss(0, 0.01)
            self.timing = (0 if decel_cut else 8 + 22 * min(1, self.rpm / 3200) * (1 - 0.6 * frac)) + r.gauss(0, 1.2)
        # catalyst temperature follows exhaust energy
        self.cat_temp += (300 + 420 * self.load + 0.05 * self.rpm - self.cat_temp) * 0.02 * dt
        if self.misfire_rate:
            self.cat_temp += 60 * self.misfire_rate * dt * 0.1

        # --- thermal model: coolant with thermostat, oil, intake heat soak
        disp_k = math.sqrt(p.displacement_l / 1.5)
        heat = (0.020 if p.fuel == "petrol" else 0.008) * self.maf
        opening = min(1.0, max(0.0, (self.coolant - 88) / 7))
        if self.fault == "thermostat_stuck_open":
            opening = max(opening, 0.45 * sev)
        rad = 0.0045 * disp_k * opening * (1 + v / 8) * (1.0 if v > 2 else 0.8)   # fan at standstill
        if self.fault == "overheating":
            rad *= 1 - 0.93 * sev                                                   # low coolant / failed fan
        loss = 0.0009 * disp_k
        self.coolant += (heat - (self.coolant - self.ambient) * (rad + loss)) * dt / disp_k
        self.coolant = min(self.coolant, 128.0)
        self.oil += (self.coolant + 4 + 12 * self.load - self.oil) * 0.008 * dt
        soak = 14 if v < 2 else 3
        self.iat += (self.ambient + soak - self.iat) * 0.02 * dt

        # --- electrical
        setpoint = 14.35 - (0.25 if v < 2 else 0)
        if self.fault == "charging":
            setpoint -= 1.9 * sev
            if sev > 0.7:
                self.batt_drain = min(1.6, self.batt_drain + 0.0012 * dt)          # battery running down
        self.volts = setpoint - self.batt_drain + r.gauss(0, 0.04)

        # --- fuel, distance, DPF
        afr = 14.7 if p.fuel == "petrol" else max(18, 60 - 42 * self.load)
        fuel_gps = self.maf / afr * (1 + (self.stft[0] + self.ltft[0][self.cell]) / 100 if p.fuel == "petrol" else 1)
        fuel_gps = 0 if decel_cut else fuel_gps
        self.fuel_l = max(0.0, self.fuel_l - fuel_gps * dt / (745 if p.fuel == "petrol" else 832))
        km = v * dt / 1000
        self.dist_clear += km
        if self.mil_on:
            self.dist_mil += km
        if p.fuel == "diesel":
            rate = 0.002 + (0.14 * sev if self.fault == "dpf_soot" else 0)
            regen = self.cat_temp > 520 and self.fault != "dpf_soot"
            self.soot = max(5.0, min(100.0, self.soot + (rate * self.load - (0.05 if regen else 0)) * dt))

        self._run_monitors(dt, now, sev)

    def _key_off(self):
        self.running = False
        self.speed, self.rpm, self.load, self.maf = 0.0, 0.0, 0.0, 0.0
        self.engine_on_t = 0.0
        if self.fuel_l < 0.12 * self.p.tank_l:
            self.fuel_l = self.p.tank_l * self.rng.uniform(0.85, 0.98)              # refuelled while parked

    def _key_on(self):
        self.running = True
        self.stft = [0.0, 0.0]
        self.batt_drain = max(0.0, self.batt_drain - 0.3)

    def _cool_down(self, dt):
        self.coolant += (self.ambient - self.coolant) * 0.0015 * dt
        self.oil += (self.ambient - self.oil) * 0.0012 * dt
        self.cat_temp += (self.ambient - self.cat_temp) * 0.01 * dt
        self.iat += (self.ambient + 8 - self.iat) * 0.01 * dt

    # ---- OBD monitors -> DTCs ------------------------------------------------------
    def _monitor(self, code: str, failing: bool, dt: float, pend_s: float, confirm_s: float,
                 emission: bool = True, immediate: bool = False) -> None:
        m = self.monitors.setdefault(code, Monitor(code))
        if failing:
            m.accum += dt
            m.good = 0.0
            if m.accum >= pend_s and not m.pending:
                m.pending = True
            if (immediate and m.accum >= pend_s) or m.accum >= pend_s + confirm_s:
                if not m.stored:
                    m.stored = True
                    if self.freeze_frame is None:
                        self.freeze_frame = {"dtc": code, "pids": self._freeze_values()}
                if emission:
                    m.permanent = True
        else:
            m.accum = max(0.0, m.accum - dt * 0.1)
            m.good += dt
            if m.pending and not m.stored and m.good > 120:
                m.pending = False                       # passed the next monitor run
            if m.stored and self.repaired_at and m.good > 180:
                m.permanent = False                     # permanent code clears after a passing drive cycle

    def _run_monitors(self, dt: float, now: float, sev: float) -> None:
        p = self.p
        if p.fuel == "petrol":
            closed = self.engine_on_t > 60 and self.coolant > 60
            for b, code_lean, code_rich in ((0, "P0171", "P0172"), (1, "P0174", "P0175")):
                if b == 1 and p.banks == 1:
                    continue
                total = self.stft[b] + self.ltft[b][self.cell]
                self._monitor(code_lean, closed and total > 22, dt, 45, 90)
                self._monitor(code_rich, closed and total < -22, dt, 45, 90)
            self._monitor("P0133", self.fault == "o2_sensor" and sev > 0.55 and closed, dt, 60, 90)
            down_switching = self.fault == "catalyst" and sev > 0.5
            self._monitor("P0420", down_switching and closed and self.speed > 8, dt, 60, 120)
            self._monitor("P0128", self.engine_on_t > 900 and self.coolant < 72, dt, 30, 60)
        misfiring = self.misfire_rate > 0.025
        self._monitor("P0300", misfiring and self.misfire_rate > 0.05, dt, 20, 40)
        self._monitor("P0302" if p.fuel == "petrol" else "P0304", misfiring, dt, 20, 40)
        self._monitor("P0217", self.coolant > 115, dt, 8, 0, immediate=True)
        self._monitor("P0562", self.running and self.volts < 12.5, dt, 30, 60, emission=False)
        self._monitor("U0100", self.running and self.volts < 11.6, dt, 5, 0, emission=False, immediate=True)
        if p.fuel == "diesel":
            self._monitor("P2463", self.soot > 85, dt, 30, 90)

    @property
    def mil_on(self) -> bool:
        return any(m.stored for m in self.monitors.values())

    def dtc_lists(self) -> dict:
        ms = sorted(self.monitors.values(), key=lambda m: m.code)
        return {"stored": [m.code for m in ms if m.stored],
                "pending": [m.code for m in ms if m.pending and not m.stored],
                "permanent": [m.code for m in ms if m.permanent]}

    def repair(self, now: float) -> None:
        """Technician fixes the fault and clears codes (Mode 04). Permanent codes stay until monitors pass."""
        self.repaired_at = now
        for m in self.monitors.values():
            m.stored = m.pending = False
            m.accum = 0.0
        self.ltft = [[self.rng.uniform(-2, 2) for _ in range(2)] for _ in range(2)]
        self.batt_drain = 0.0
        self.freeze_frame, self.ff_sent = None, False
        self.dist_clear, self.dist_mil = 0.0, 0.0

    # ---- OBD read-out (what the ELM327 would return) ---------------------------------
    def _raw_values(self) -> dict:
        return {
            "engine_load_pct": self.load * 100, "coolant_c": self.coolant,
            "stft_b1_pct": self.stft[0], "ltft_b1_pct": self.ltft[0][self.cell],
            "stft_b2_pct": self.stft[1], "ltft_b2_pct": self.ltft[1][self.cell],
            "map_kpa": self.map if self.p.fuel == "petrol" else min(255, self.map),
            "rpm": self.rpm, "speed_kmh": self.speed * 3.6, "timing_adv_deg": self.timing,
            "intake_air_c": self.iat, "maf_gps": self.maf, "throttle_pct": self.throttle,
            "o2_b1s1_v": max(0, self.o2_up), "o2_b1s2_v": max(0, self.o2_down),
            "runtime_s": self.engine_on_t, "dist_mil_km": self.dist_mil, "fuel_level_pct": 100 * self.fuel_l / self.p.tank_l,
            "dist_since_clear_km": self.dist_clear, "baro_kpa": self.baro, "cat_temp_b1s1_c": self.cat_temp,
            "module_voltage_v": self.volts, "ambient_c": self.ambient, "oil_temp_c": self.oil,
            "boost_kpa": self.map, "dpf_diff_kpa": 0.4 + 0.12 * self.soot * self.load + 0.02 * self.soot,
        }

    def read_pids(self, elm_log=None) -> dict:
        """Encode every supported PID to its J1979 bytes and decode back (real ECU resolution)."""
        out = {}
        raw = self._raw_values()
        for key in sorted(self.pids, key=lambda k: PIDS[k][0]):
            pid, enc, dec = PIDS[key]
            b = enc(raw[key])
            val = dec(b)
            out[key] = round(val, 3)
            if elm_log is not None:
                elm_log.append(f">01{pid:02X}\n41{pid:02X}{''.join(f'{x:02X}' for x in b)}")
        return out

    def _freeze_values(self) -> dict:
        v = self.read_pids()
        return {k: v[k] for k in ("rpm", "speed_kmh", "coolant_c", "engine_load_pct", "stft_b1_pct",
                                  "ltft_b1_pct", "maf_gps", "map_kpa", "intake_air_c") if k in v}

    def make_record(self, now: float, read_dtcs: bool, elm_log=None) -> dict:
        rec = {"id": str(uuid.uuid4()), "ts": int(now * 1000), "pids": self.read_pids(elm_log)}
        if read_dtcs:
            d = self.dtc_lists()
            rec["mil_on"] = self.mil_on
            rec["dtc_count"] = len(d["stored"])
            rec["dtcs"] = d
            if elm_log is not None:
                a = (0x80 if self.mil_on else 0) | len(d["stored"])
                elm_log.append(f">0101\n4101{a:02X}07E500")
                for mode, key in (("03", "stored"), ("07", "pending"), ("0A", "permanent")):
                    codes = d[key]
                    resp = f"{int(mode, 16) + 0x40:02X}{len(codes):02X}" + "".join(encode_dtc(c) for c in codes)
                    elm_log.append(f">{mode}\n{resp}")
            if self.freeze_frame and d["stored"]:
                rec["freeze_frame"] = self.freeze_frame
        return rec

    def vehicle_info(self) -> dict:
        return {"vin": self.vin, "name": self.name, "vehicle_type": self.p.vtype,
                "make": "Simulated", "model": self.p.make_model, "year": self.year,
                "fuel": self.p.fuel, "protocol": self.p.protocol}


# ---------------------------------------------------------------------------------
# Fleet
# ---------------------------------------------------------------------------------
def build_fleet(args) -> list[SimVehicle]:
    rng = random.Random(args.seed)
    mix = [t.strip() for t in args.mix.split(",") if t.strip()]
    fleet: list[SimVehicle] = []
    common = dict(parking=args.parking, ambient=args.ambient, cold_start=args.cold_start)
    if args.walkthrough:
        fleet.append(SimVehicle(417, PLATFORMS["van"], "vacuum_leak", args.ramp_min * 60, args.seed, name="Van 0417", **common))
    i = 0
    while len(fleet) < args.vehicles:
        i += 1
        p = PLATFORMS[mix[i % len(mix)]]
        fault = None
        if rng.random() < args.fault_rate:
            fault = rng.choice(PETROL_FAULTS if p.fuel == "petrol" else DIESEL_FAULTS)
        fleet.append(SimVehicle(100 + i, p, fault, args.ramp_min * 60 * rng.uniform(0.6, 1.5), args.seed + i, **common))
    return fleet


class Uploader:
    """Store-and-forward HTTP uploader, like the Android app's sync client."""

    def __init__(self, url: str, api_key: str, workers: int):
        self.url = url.rstrip("/") + "/api/v1/ingest"
        self.headers = {"X-API-Key": api_key} if api_key else {}
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.local = threading.local()
        self.lock = threading.Lock()
        self.stats = {"ok": 0, "fail": 0, "records": 0, "lat_ms": deque(maxlen=200), "last_error": ""}

    def _session(self):
        s = getattr(self.local, "s", None)
        if s is None:
            s = self.local.s = requests.Session()
        return s

    def submit(self, v: SimVehicle) -> None:
        if v.in_flight or not v.outbox:
            return
        v.in_flight = True
        self.pool.submit(self._send, v)

    def _send(self, v: SimVehicle) -> None:
        with v.lock:
            batch = [v.outbox[i] for i in range(min(500, len(v.outbox)))]
        payload = {"device_id": f"simulator-{v.vin[-6:]}", "app_version": "fleet-simulator-2.0",
                   "vehicle": v.vehicle_info(), "records": batch}
        t0 = time.perf_counter()
        try:
            r = self._session().post(self.url, json=payload, headers=self.headers, timeout=15)
            ok = r.ok
            err = "" if ok else f"HTTP {r.status_code}: {r.text[:120]}"
        except requests.RequestException as exc:
            ok, err = False, f"{type(exc).__name__}: {exc}"[:160]
        with self.lock:
            if ok:
                with v.lock:
                    for _ in batch:
                        v.outbox.popleft()      # confirmed: drop from the buffer
                v.sent += len(batch)
                self.stats["ok"] += 1
                self.stats["records"] += len(batch)
                self.stats["lat_ms"].append((time.perf_counter() - t0) * 1000)
                self.stats["last_error"] = ""   # recovered
            else:
                self.stats["fail"] += 1
                self.stats["last_error"] = err
        v.in_flight = False


def print_table(fleet: list[SimVehicle]) -> None:
    print(f"\n{'vehicle':<18}{'state':<14}{'km/h':>5}{'rpm':>6}{'load':>6}{'ECT':>5}{'LTFT':>7}{'MAF':>7}"
          f"{'volt':>7}  {'fault':<22}codes")
    for v in fleet:
        d = v.dtc_lists()
        codes = " ".join(d["stored"]) + (" (pend " + " ".join(d["pending"]) + ")" if d["pending"] else "")
        f = f"{v.fault or '-'}{'' if not v.fault else f' {v.severity(time.time()):.0%}'}{' fixed' if v.repaired_at else ''}"
        print(f"{v.name:<18}{v.state if v.running else 'parked':<14}{v.speed * 3.6:>5.0f}{v.rpm:>6.0f}"
              f"{v.load * 100:>5.0f}%{v.coolant:>5.0f}{v.ltft[0][v.cell]:>6.1f}%{v.maf:>7.1f}{v.volts:>7.2f}  {f:<22}{codes}")
    print()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8080", help="server base URL (Xeon 6 or Core Ultra)")
    ap.add_argument("--api-key", default="", help="INGEST_API_KEY if the server requires it")
    ap.add_argument("--vehicles", type=int, default=20, help="fleet size (default 20)")
    ap.add_argument("--interval", type=float, default=2.0, help="seconds between uploads per vehicle (default 2)")
    ap.add_argument("--samples-per-upload", type=int, default=1,
                    help="readings per upload; >1 samples every interval/N seconds (default 1)")
    ap.add_argument("--dtc-interval", type=float, default=30, help="seconds between DTC/MIL/freeze-frame reads (default 30)")
    ap.add_argument("--mix", default="car,van,truck,bus,cab", help="vehicle types to cycle through")
    ap.add_argument("--fault-rate", type=float, default=0.45, help="share of vehicles that develop a fault (default 0.45)")
    ap.add_argument("--ramp-min", type=float, default=15, help="minutes for a fault to develop fully (default 15)")
    ap.add_argument("--repair-after-min", type=float, default=0,
                    help="'repair' a vehicle N minutes after its MIL comes on (0 = never)")
    ap.add_argument("--ambient", type=float, default=28, help="ambient temperature °C (default 28)")
    ap.add_argument("--no-parking", dest="parking", action="store_false", help="never switch engines off")
    ap.add_argument("--warm-start", dest="cold_start", action="store_false", help="start with warm engines")
    ap.add_argument("--no-walkthrough", dest="walkthrough", action="store_false", help="omit 'Van 0417'")
    ap.add_argument("--duration-min", type=float, default=0, help="stop after N minutes (0 = run until Ctrl+C)")
    ap.add_argument("--workers", type=int, default=16, help="parallel HTTP uploads")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--csv", help="also write every reading to this CSV file (a dataset)")
    ap.add_argument("--elm-log", help="also write the equivalent raw ELM327 request/response transcript")
    ap.add_argument("--dry-run", action="store_true", help="don't send; print one payload per tick")
    ap.add_argument("--quiet", action="store_true", help="only print the status table every 30 s")
    args = ap.parse_args()

    if not args.dry_run and requests is None:
        sys.exit("pip install requests   (or use --dry-run)")
    fleet = build_fleet(args)
    uploader = None if args.dry_run else Uploader(args.url, args.api_key, args.workers)

    print(f"Fleet Insight simulator: {len(fleet)} vehicles -> "
          f"{'DRY RUN' if args.dry_run else uploader.url}, every {args.interval:g} s "
          f"({args.samples_per_upload} reading(s) per upload), DTC reads every {args.dtc_interval:g} s")
    for v in fleet:
        print(f"  {v.name:<18} {v.vin}  {v.p.make_model:<40} {len(v.pids):>2} PIDs  fault={v.fault or '-'}")

    csv_file = csv_writer = None
    if args.csv:
        csv_file = open(args.csv, "w", newline="")
        cols = ["ts", "vin", "name", "vehicle_type", "state", *PIDS.keys(), "mil_on", "stored", "pending", "permanent"]
        csv_writer = csv.DictWriter(csv_file, fieldnames=cols)
        csv_writer.writeheader()
    elm_file = open(args.elm_log, "w") if args.elm_log else None

    sample_dt = args.interval / max(1, args.samples_per_upload)
    t_end = time.time() + args.duration_min * 60 if args.duration_min else None
    last_table = 0.0
    next_tick = time.time()
    try:
        while not t_end or time.time() < t_end:
            now = time.time()
            for v in fleet:
                for k in range(args.samples_per_upload):
                    ts = now - (args.samples_per_upload - 1 - k) * sample_dt
                    n_sub = max(1, math.ceil(sample_dt / 0.5))              # integrate in ≤0.5 s steps
                    for _ in range(n_sub):
                        v.step(sample_dt / n_sub, ts)
                    if not v.running:
                        continue                                            # ignition off: dongle silent
                    read_dtcs = ts - v.last_dtc_read >= args.dtc_interval
                    if read_dtcs:
                        v.last_dtc_read = ts
                    elm = [] if elm_file else None
                    rec = v.make_record(ts, read_dtcs, elm)
                    with v.lock:
                        v.outbox.append(rec)
                    if elm_file:
                        elm_file.write(f"# {v.vin} {time.strftime('%H:%M:%S', time.localtime(ts))}\n" + "\n".join(elm) + "\n")
                    if csv_writer:
                        d = rec.get("dtcs") or {}
                        csv_writer.writerow({"ts": rec["ts"], "vin": v.vin, "name": v.name, "vehicle_type": v.p.vtype,
                                             "state": v.state, **rec["pids"], "mil_on": rec.get("mil_on", ""),
                                             "stored": " ".join(d.get("stored", [])),
                                             "pending": " ".join(d.get("pending", [])),
                                             "permanent": " ".join(d.get("permanent", []))})
                if args.repair_after_min and v.mil_on and not v.repaired_at:
                    first = getattr(v, "_mil_since", None) or now
                    v._mil_since = first
                    if now - first > args.repair_after_min * 60:
                        v.repair(now)
                        print(f"[repair] {v.name}: fault fixed, codes cleared (Mode 04)")

            if args.dry_run:
                v = next((x for x in fleet if x.outbox), None)
                if v:
                    print(json.dumps({"vehicle": v.vehicle_info(), "records": list(v.outbox)[-1:]}, indent=None)[:900])
                for x in fleet:
                    x.outbox.clear()
            else:
                for v in fleet:
                    uploader.submit(v)
                if not args.quiet:
                    s = uploader.stats
                    lat = sum(s["lat_ms"]) / len(s["lat_ms"]) if s["lat_ms"] else 0
                    buffered = sum(len(x.outbox) for x in fleet)
                    online = sum(1 for x in fleet if x.running)
                    msg = (f"{time.strftime('%H:%M:%S')} online {online:>3}/{len(fleet)} · uploads ok {s['ok']} "
                           f"fail {s['fail']} · readings sent {s['records']} · buffered {buffered} · avg {lat:.0f} ms")
                    if s["fail"] and s["last_error"]:
                        msg += f" · last error: {s['last_error']}"
                    print(msg)
            if csv_file:
                csv_file.flush()
            if time.time() - last_table > 30:
                print_table(fleet)
                last_table = time.time()
            next_tick += args.interval
            time.sleep(max(0.0, next_tick - time.time()))
    except KeyboardInterrupt:
        print("\nStopping…")
    finally:
        if uploader:
            for v in fleet:                       # final flush
                uploader.submit(v)
            uploader.pool.shutdown(wait=True)
            print(f"Sent {uploader.stats['records']} readings; {sum(len(v.outbox) for v in fleet)} left unsent.")
        if csv_file:
            csv_file.close()
        if elm_file:
            elm_file.close()


if __name__ == "__main__":
    main()
