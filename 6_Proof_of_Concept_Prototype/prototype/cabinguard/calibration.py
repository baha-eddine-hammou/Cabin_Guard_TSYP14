"""Bench calibration: maps the raw ESP32 readings onto the values the detector expects.

The detector and its simulator use these conventions (``simulator.py``):

* seatback pressure 0.85 for a driver sitting upright against the seatback,
  0.15 when the trunk has fallen away from it (the slump index is 1 - pressure);
* grip CLENCHED above a rim force that a convulsing hand exceeds, ACTIVE when a
  hand touches a pad, DISENGAGED otherwise;
* steering torque 0 Nm with the wheel at rest, +-10 Nm at the end of travel for
  the bench potentiometer.

Every seat, wheel and sensor reads differently, so ``calibrate_bench.py`` records
a few poses and ``compute_calibration`` derives the mapping, with a warning for
each reading too weak to separate the poses. The headrest IMU needs no mapping
(its features are orientation-free); the recording only checks that it reads 1 g.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from .paths import DATA

DEFAULT_PATH = DATA / "bench_calibration.json"
SEAT_UPRIGHT, SEAT_SLUMPED = 0.85, 0.15     # detector convention for the seatback pressure
STEER_FULL_SCALE_NM = 10.0                  # bench potentiometer: full travel = +-10 Nm
CLENCH_FRACTION = 0.6                       # clench threshold, from normal grip towards a full squeeze

# Poses, in the order the script asks for them: (name, instruction, seconds factor)
POSES = [
    ("empty", "Leave the seat EMPTY, take your hands OFF the wheel, leave the steering knob CENTRED.", 1.0),
    ("upright", "Sit UPRIGHT against the seatback, both hands resting on the touch pads, normal light grip.", 1.0),
    ("slump", "Lean FORWARD away from the seatback, as if fainting, hands in your lap.", 1.0),
    ("clench", "Sit upright and SQUEEZE the rim as hard as you can.", 1.0),
    ("steer", "Turn the steering knob slowly ALL the way left, then ALL the way right.", 1.7),
]


@dataclass
class BenchCalibration:
    seat_slump_adc: float = 0.18 * 4095        # defaults close to the uncalibrated mapping (raw ADC / 4095)
    seat_upright_adc: float = 0.88 * 4095
    clench_adc: float = 3000.0
    steer_center_adc: float = 2048.0
    steer_half_range_adc: float = 2048.0
    touch_threshold: tuple = (30, 30)
    created: str = ""
    warnings: list = field(default_factory=list)

    def fsr_pressure(self, seat_adc: float) -> float:
        span = self.seat_upright_adc - self.seat_slump_adc
        if abs(span) < 1:
            return SEAT_UPRIGHT
        x = SEAT_SLUMPED + (SEAT_UPRIGHT - SEAT_SLUMPED) * (seat_adc - self.seat_slump_adc) / span
        return float(np.clip(x, 0.0, 1.0))

    def steer_nm(self, steer_adc: float) -> float:
        return float((steer_adc - self.steer_center_adc) / max(self.steer_half_range_adc, 1.0) * STEER_FULL_SCALE_NM)

    def grip(self, touch: int, rim_adc: float) -> str:
        if rim_adc >= self.clench_adc:
            return "CLENCHED"
        return "ACTIVE" if touch else "DISENGAGED"

    def save(self, path: Path = DEFAULT_PATH) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        d = asdict(self)
        d["touch_threshold"] = list(self.touch_threshold)
        path.write_text(json.dumps(d, indent=2))
        return path

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> "BenchCalibration":
        d = json.loads(Path(path).read_text())
        d["touch_threshold"] = tuple(d.get("touch_threshold", (30, 30)))
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def compute_calibration(poses: dict) -> BenchCalibration:
    """``poses[name]`` holds the recording of one pose:
    ``seat``, ``rim``, ``steer`` (raw 12-bit ADC lists), ``acc_g`` (n x 3), ``imu_errors`` (count),
    ``touch_raw`` (list of (left, right) touchRead values)."""
    cal = BenchCalibration(created=time.strftime("%Y-%m-%d %H:%M:%S"))
    warn = cal.warnings
    med = lambda pose, key: float(np.median(poses[pose][key]))

    # seatback: upright against the seatback vs leaning away from it
    up, sl = med("upright", "seat"), med("slump", "seat")
    if up - sl >= 200:
        cal.seat_upright_adc, cal.seat_slump_adc = up, sl
    else:
        warn.append(f"seat sensor: upright {up:.0f} vs slumped {sl:.0f} ADC differ by less than 200; move the FSR "
                    "to where your back presses on the seatback (defaults kept)")

    # rim force: normal grip vs full squeeze
    normal, squeeze = med("upright", "rim"), med("clench", "rim")
    if squeeze - normal >= 300:
        cal.clench_adc = normal + CLENCH_FRACTION * (squeeze - normal)
    else:
        warn.append(f"rim sensor: normal grip {normal:.0f} vs squeeze {squeeze:.0f} ADC differ by less than 300; "
                    "put the FSR under the palm where you squeeze (default threshold kept)")

    # steering proxy: centre at rest, travel from the turn
    centre = med("empty", "steer")
    lo, hi = float(np.min(poses["steer"]["steer"])), float(np.max(poses["steer"]["steer"]))
    half = min(hi - centre, centre - lo)
    if half >= 300:
        cal.steer_center_adc, cal.steer_half_range_adc = centre, half
    else:
        warn.append(f"steering knob: travel {lo:.0f}..{hi:.0f} around {centre:.0f} is too small; turn it fully both "
                    "ways during the steer pose (defaults kept)")

    # touch pads: lower reading = touched; threshold halfway between hands off and hands on
    off = np.median(np.asarray(poses["empty"]["touch_raw"] + poses["slump"]["touch_raw"], float), axis=0)
    on = np.median(np.asarray(poses["upright"]["touch_raw"], float), axis=0)
    thr = []
    for i, side in enumerate(("left", "right")):
        if off[i] - on[i] >= 6:
            thr.append(int(round((off[i] + on[i]) / 2)))
        else:
            thr.append(int(BenchCalibration.touch_threshold[i]))
            warn.append(f"{side} touch pad: untouched {off[i]:.0f} vs touched {on[i]:.0f} too close; check the pad's "
                        "wire (GPIO4 left, GPIO15 right) and press the whole palm on it (default threshold kept)")
    cal.touch_threshold = tuple(thr)

    # headrest IMU: only checked
    acc = np.asarray(poses["empty"]["acc_g"], float)
    if poses["empty"]["imu_errors"] or len(acc) == 0:
        warn.append("headrest IMU: read errors; check SDA=GPIO21, SCL=GPIO22, 3V3 and GND on the MPU6050")
    else:
        g = float(np.mean(np.linalg.norm(acc, axis=1)))
        if not 0.85 <= g <= 1.15:
            warn.append(f"headrest IMU reads {g:.2f} g at rest instead of 1 g; check the sensor and its wiring")
    return cal


def pose_summary(poses: dict) -> list[str]:
    """One line per pose with the medians, for the operator."""
    lines = []
    for name, p in poses.items():
        t = np.median(np.asarray(p["touch_raw"], float), axis=0) if p["touch_raw"] else (np.nan, np.nan)
        acc = np.asarray(p["acc_g"], float)
        g = float(np.mean(np.linalg.norm(acc, axis=1))) if len(acc) else float("nan")
        lines.append(f"{name:8s} seat {np.median(p['seat']):6.0f}  rim {np.median(p['rim']):6.0f}  "
                     f"steer {np.min(p['steer']):4.0f}..{np.max(p['steer']):4.0f}  touch L {t[0]:4.0f} R {t[1]:4.0f}  "
                     f"IMU {g:4.2f} g")
    return lines
