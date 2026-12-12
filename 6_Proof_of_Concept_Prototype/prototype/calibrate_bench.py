"""Guided calibration of the bench sensors on the ESP32 cabin node.

    python calibrate_bench.py --serial COM5            # five poses, about a minute
    python calibrate_bench.py --serial COM5 --check    # live view of what the detector will see

The script asks for five poses (seat empty, sitting upright, slumped forward,
squeezing the rim, turning the steering knob), records each for a few seconds,
and then:

* stores the touch-pad thresholds on the ESP32 (they survive a reset);
* writes the seat, grip and steering mapping to data/bench_calibration.json,
  which run_jury_demo.py and run_realtime.py load automatically;
* prints a warning, and keeps the default, for any sensor too weak to tell the
  poses apart, with the wire or placement to check.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

from cabinguard.calibration import DEFAULT_PATH, POSES, BenchCalibration, compute_calibration, pose_summary
from cabinguard.hardware import SerialSensorNode, clock


def record(node: SerialSensorNode, seconds: float) -> dict:
    t0 = clock()
    time.sleep(seconds)
    with node._lock:
        samples = [s for s in node.history if s.host_t >= t0]
        touches = [r["raw"] for r in node.touch_history if r["host_t"] >= t0]
    if not samples:
        raise SystemExit("no sensor frames from the node: check the --serial port and that cabin_node is flashed")
    return {"seat": [s.seat_adc for s in samples], "rim": [s.grip_force for s in samples],
            "steer": [s.steer_adc for s in samples], "acc_g": [s.acc_g for s in samples if not s.imu_error],
            "imu_errors": sum(s.imu_error for s in samples), "touch_raw": touches}


def calibrate(node: SerialSensorNode, seconds: float, out, ask: bool) -> int:
    print("CabinGuard bench calibration: five poses. Read each instruction, get into the pose, then press Enter.\n")
    poses = {}
    for i, (name, text, factor) in enumerate(POSES, 1):
        print(f"Step {i}/{len(POSES)}  {text}")
        if ask:
            input("        Press Enter when you are in position... ")
        dur = seconds * factor
        print(f"        Recording {dur:.0f} s, " + ("turn the knob now..." if name == "steer" else "hold still..."), flush=True)
        poses[name] = record(node, dur)
        if not poses[name]["touch_raw"]:
            print("        (no touch reports: is the node running the cabin_node firmware?)")
        print("        done.\n")
    print("Readings per pose (raw ADC, touch counts):")
    for line in pose_summary(poses):
        print("   " + line)

    cal = compute_calibration(poses)
    thr_l, thr_r = cal.touch_threshold
    node.send_settings(thr_l, thr_r)
    deadline = clock() + 2.0
    stored = False
    while clock() < deadline and not stored:
        r = node.touch_report
        stored = r is not None and tuple(r["threshold"]) == (thr_l, thr_r)
        time.sleep(0.05)
    path = cal.save(out)

    print("\nCalibration")
    print(f"   seatback: upright {cal.seat_upright_adc:.0f} -> 0.85, slumped {cal.seat_slump_adc:.0f} -> 0.15")
    print(f"   rim: CLENCHED above {cal.clench_adc:.0f}")
    print(f"   steering: centre {cal.steer_center_adc:.0f}, +-10 Nm at +-{cal.steer_half_range_adc:.0f}")
    print(f"   touch pads: touched below {thr_l} (left) and {thr_r} (right): "
          + ("stored on the ESP32" if stored else "NOT confirmed by the node (old firmware?)"))
    print(f"   saved to {path}")
    if cal.warnings:
        print("\nWarnings (defaults kept for these):")
        for w in cal.warnings:
            print("   - " + w)
    else:
        print("\nAll sensors separated their poses clearly.")
    print("\nNext: python calibrate_bench.py --serial <port> --check   (live view)")
    return 0 if stored else 1


def check(node: SerialSensorNode, seconds: float) -> int:
    from cabinguard.simulator import SensorSnapshot
    print("Live view of what the detector will see (Ctrl+C to stop):")
    print("   seat 0.85 = upright, 0.15 = slumped; grip ACTIVE/DISENGAGED/CLENCHED; torque 0 at rest")
    t_end = clock() + seconds if seconds > 0 else float("inf")
    try:
        while clock() < t_end:
            snap = SensorSnapshot(t=clock())
            node.fill(snap)
            r = node.touch_report
            acc = np.asarray(list(node.acc)[-50:], float)
            g = float(np.mean(np.linalg.norm(acc, axis=1))) if len(acc) else float("nan")
            shake = float(np.std(np.linalg.norm(acc, axis=1))) if len(acc) else float("nan")
            touch = "" if r is None else f"touch L {r['raw'][0]:3d}/{r['threshold'][0]} R {r['raw'][1]:3d}/{r['threshold'][1]}  "
            if snap.fsr_pressure is not None:
                print(f"   seat {snap.fsr_pressure:4.2f}  grip {snap.grip:10s}  torque {snap.steering_torque_nm:+5.1f} Nm  "
                      f"{touch}IMU {g:4.2f} g, shaking {shake:5.3f} g", flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--serial", required=True, help="cabin node port, e.g. COM5 or /dev/ttyUSB0")
    ap.add_argument("--check", action="store_true", help="live view with the saved calibration")
    ap.add_argument("--seconds", type=float, default=3.0, help="recording per pose")
    ap.add_argument("--duration", type=float, default=0.0, help="--check only: stop after this many seconds (0 = Ctrl+C)")
    ap.add_argument("--out", default=str(DEFAULT_PATH), help="calibration file")
    ap.add_argument("--yes", action="store_true", help="do not wait for Enter between poses")
    args = ap.parse_args()
    cal = BenchCalibration.load(args.out) if args.check and Path(args.out).exists() else None
    if args.check and cal is None:
        print(f"no calibration at {args.out}: showing the uncalibrated mapping")
    node = SerialSensorNode(args.serial, calibration=cal)
    try:
        deadline = clock() + 5.0
        while node.last is None and clock() < deadline:
            time.sleep(0.05)
        if node.last is None:
            raise SystemExit("no sensor frames from the node: check the --serial port and that cabin_node is flashed")
        time.sleep(0.3)
        rc = check(node, args.duration) if args.check else calibrate(node, args.seconds, args.out, ask=not args.yes)
    finally:
        node.close()
    sys.exit(rc)


if __name__ == "__main__":
    main()
