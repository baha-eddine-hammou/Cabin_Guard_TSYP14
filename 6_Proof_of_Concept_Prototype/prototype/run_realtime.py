"""Real-time CabinGuard ECU loop (Phase 2 entry point).

    # all-software, wall-clock paced, gateway in the same process
    python run_realtime.py --source sim --scenario seizure

    # bench: ESP32 node + webcam, ECU frames on a real CAN interface; run
    # run_gateway.py on the actuator side of the same bus
    python run_realtime.py --source hardware --serial /dev/ttyUSB0 --camera 0 \
        --can socketcan:can0 --key-file secrets/secoc.key

    # two ESP32 + MCP2551: the cabin node reads the sensors and carries the
    # host's CAN frames on the same USB link (2_System_Architecture/hardware/
    # cabin_node); the gateway's ESP32 runs hardware/can_bridge (slcan)
    python run_realtime.py --source hardware --serial COM5 --camera 0 \
        --can node --key-file secrets/secoc.key
    python run_gateway.py --can slcan:COM8@921600 --key-file secrets/secoc.key

    # inject an attack on the bus from 15 s to 17 s (forge, replay, tamper, implausible)
    python run_realtime.py --source hardware --serial COM5 --can node --attack forge --attack-at 15

The loop runs every 100 ms, measures each cycle's compute time against that
deadline and reports latency percentiles at exit. The ECU goes fail-silent
after three consecutive overruns, exactly as in the simulated fault tests.
"""
from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import numpy as np

from cabinguard import config
from cabinguard.attacks import ATTACKS, AttackInjector
from cabinguard.can_messages import MRM_CMD_ID
from cabinguard.pipeline import Bus, CabinGuardECU, VehicleSide
from cabinguard.hardware import clock
from cabinguard.simulator import MultimodalSensorSimulator, ScenarioType

DEMO_KEY = bytes(range(16))
SCENARIOS = {"normal": ScenarioType.NORMAL_DRIVING, "syncope": ScenarioType.CARDIAC_SYNCOPE,
             "seizure": ScenarioType.EPILEPTIC_SEIZURE, "blinding": ScenarioType.OPTICAL_BLINDING_ATTACK,
             "imu-fault": ScenarioType.IMU_HARDWARE_FAULT}


def load_key(path: str | None) -> bytes:
    if path:
        raw = Path(path).read_bytes()
        # PowerShell's ">" writes UTF-16 with a byte-order mark; Notepad may add a UTF-8 one
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
        try:
            key = bytes.fromhex(text.strip())
        except ValueError:
            key = b""
        if len(key) != 16:
            raise SystemExit("key file must hold 32 hex characters (AES-128)")
        return key
    print("WARNING: using the public demo SecOC key; provision a real key with --key-file")
    return DEMO_KEY


def load_bench_calibration(path: str | None):
    """The sensor mapping written by calibrate_bench.py, or None (uncalibrated) with a hint."""
    from cabinguard.calibration import DEFAULT_PATH, BenchCalibration
    p = Path(path) if path else DEFAULT_PATH
    if p.exists():
        print(f"bench calibration: {p}")
        return BenchCalibration.load(p)
    if path:
        raise SystemExit(f"no calibration file at {p}")
    print("bench calibration: none (run calibrate_bench.py --serial <port> once the sensors are mounted)")
    return None


def make_bus(spec: str, node=None):
    if spec == "node":
        if node is None:
            raise SystemExit("--can node needs the cabin node's port in --serial")
        from cabinguard.hardware import NodeCanBus
        return NodeCanBus(node), None
    if spec == "internal":
        b = Bus()
        return b, b
    from cabinguard.hardware import CanBus
    iface, _, chan = spec.partition(":")
    ecu = CanBus(iface, chan or "cabinguard")
    veh = CanBus(iface, chan or "cabinguard") if iface == "virtual" else None
    return ecu, veh


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", choices=["sim", "hardware"], default="sim")
    ap.add_argument("--scenario", choices=sorted(SCENARIOS), default="normal")
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--serial", help="ESP32 sensor node port, e.g. /dev/ttyUSB0 or COM5")
    ap.add_argument("--camera", type=int, default=None, help="OpenCV camera index")
    ap.add_argument("--can", default="internal",
                    help="internal | virtual | node (CAN through the cabin node on --serial) | slcan:COM7@921600 | "
                         "socketcan:can0 | pcan:PCAN_USBBUS1 ...")
    ap.add_argument("--key-file", default=os.environ.get("CABINGUARD_KEY_FILE"))
    ap.add_argument("--calibration", default=None, help="sensor calibration file (default data/bench_calibration.json)")
    ap.add_argument("--fast", action="store_true", help="do not pace to wall clock (simulation only)")
    ap.add_argument("--attack", choices=ATTACKS, default=None,
                    help="inject this attack on the ECU's bus (forge, replay, tamper, implausible)")
    ap.add_argument("--attack-at", type=float, default=15.0, help="attack start, seconds after the loop starts")
    ap.add_argument("--attack-for", type=float, default=2.0, help="attack length in seconds, one frame per cycle")
    args = ap.parse_args()

    key = load_key(args.key_file)
    node = None
    if args.source == "hardware" and args.serial:
        from cabinguard.hardware import SerialSensorNode
        node = SerialSensorNode(args.serial, calibration=load_bench_calibration(args.calibration))
    ecu_bus, veh_bus = make_bus(args.can, node)
    ecu = CabinGuardECU(key)
    vehicle = VehicleSide(key) if veh_bus is not None else None

    if args.source == "sim":
        frames = iter(MultimodalSensorSimulator(SCENARIOS[args.scenario], args.duration, seed=1))
        source = None
    else:
        from cabinguard.hardware import CameraFrontEnd, HardwareSource
        source = HardwareSource(node, CameraFrontEnd(args.camera) if args.camera is not None else None)
        time.sleep(2.5)                                  # fill the 2 s IMU window

    attacks, n_attack = AttackInjector(), 0
    compute_ms, t0, k = [], clock(), 0
    speed = config.HIGHWAY_CRUISE_SPEED_MS
    try:
        while True:
            k += 1
            if source is None:
                snap = next(frames, None)
                if snap is None:
                    break
            else:
                snap = source.snapshot()
                if snap.t - t0 > args.duration:
                    break
            c0 = time.perf_counter()
            d = ecu.step(snap, vehicle.speed_ms if vehicle else speed, ecu_bus)
            if d is not None:
                compute_ms.append((time.perf_counter() - c0) * 1000)
                attacks.capture(ecu.last_mrm_frame)
            rel = snap.t - (t0 if source else 0)
            if args.attack and args.attack_at <= rel < args.attack_at + args.attack_for:
                f = attacks.frame(args.attack, ecu)
                if f is not None:
                    ecu_bus.send(MRM_CMD_ID, f[0])
                    n_attack += 1
                    if n_attack == 1:
                        print(f"[attack] {args.attack}: injecting 0x120 frames from {f[1]} for {args.attack_for:.0f} s")
            if vehicle is not None:
                g = vehicle.step(snap.t, veh_bus, ecu, driver_brake=snap.brake_pedal)
            if k % 10 == 0:
                state = ecu.controller.state.name if not ecu.failed else "ECU_FAILED"
                post = d.raw.posteriors if d else {}
                cs = node.can_status if node is not None and args.can == "node" else None
                print(f"t={snap.t - (t0 if source else 0):6.1f}  {d.mode if d else '-':26s} "
                      f"P(N/Sy/Sz)={post.get('Normal', 0):.2f}/{post.get('Syncope', 0):.2f}/{post.get('Seizure', 0):.2f}"
                      f"  {state:18s}" + (f" v={vehicle.speed_ms * 3.6:5.1f} km/h decel={g.decel_mss:+.1f}" if vehicle else "")
                      + (f"  CAN {cs['state']} tx_ok={cs['tx_ok']} tx_fail={cs['tx_fail']} rx={cs['rx']} tec={cs['tec']}"
                         if cs else ""))
            if not args.fast:
                time.sleep(max(0.0, t0 + k * config.FUSION_DT - clock()))
    except KeyboardInterrupt:
        pass
    for b in {id(ecu_bus): ecu_bus, id(veh_bus): veh_bus}.values():
        if hasattr(b, "close"):
            b.close()
    ms = np.array(compute_ms or [0.0])
    print(f"\ncycles={ms.size}  compute ms: median={np.median(ms):.2f} p99={np.percentile(ms, 99):.2f} "
          f"max={ms.max():.2f}  deadline={config.FUSION_DT * 1000:.0f}  overruns={ecu.overruns}")
    if args.attack:
        print(f"attack frames injected: {n_attack} ({args.attack})")
    if vehicle is not None:
        print(f"MEC at PSAP: {[(m.etiology, m.confidence) for m in vehicle.received_mec]}")


if __name__ == "__main__":
    main()
