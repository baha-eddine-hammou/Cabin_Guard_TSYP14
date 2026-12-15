"""CabinGuard-ADI jury demo: the live dashboard on http://127.0.0.1:8765.

    python run_jury_demo.py                       # everything synthetic, no hardware
    python run_jury_demo.py --camera 0            # live webcam face channel
    python run_jury_demo.py --camera 1 --serial COM5   # USB webcam + ESP32 sensor node
    python run_jury_demo.py --record              # also write data/demo_sessions/<time>.jsonl

    # two ESP32 + MCP2551 on a real CAN bus: the cabin node (sensors + ECU frames)
    # and the gateway's node; F/R/T/I attacks then cross the wire too
    python run_jury_demo.py --camera 0 --serial COM5 --can node --gateway-can slcan:COM8@921600

    # the same before the transceivers arrive: one wire between the two ESP32s' GPIO25
    # (firmware from hardware/bench_single_wire/), no sensors wired yet
    python run_jury_demo.py --serial COM5 --can node --gateway-can slcan:COM8@921600 --single-wire --sim-sensors

    # emergency centre on another device (run_psap.py there): the eCall crosses a real network
    python run_jury_demo.py --psap http://192.168.1.20:8770

Keys in the browser: P scripted 2-minute run, S seizure, Y syncope, F/R/T/I CAN
attacks (forge, replay, tamper, compromised ECU), B/U/H/C faults (blind
camera, IMU unplugged, ECU hang, cellular down), Esc reset, L light/dark, A warning sounds on/off.
"""
from __future__ import annotations

import argparse
import os
import socket
import threading
import time
import webbrowser
from pathlib import Path

from cabinguard.paths import DATA
from run_realtime import load_bench_calibration, load_key

ROOT = Path(__file__).resolve().parent
DEVICE_WAIT_S = 6.0          # a Windows camera can take several seconds to deliver its first frame


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def wait_for_devices(camera, node) -> str | None:
    """Wait until every opened device has delivered data; return an error message if one never does."""
    deadline = time.perf_counter() + DEVICE_WAIT_S
    while time.perf_counter() < deadline:
        cam_ok = camera is None or camera.frames > 0
        node_ok = node is None or node.last is not None
        if cam_ok and node_ok:
            time.sleep(2.5 if node is not None else 0.5)      # fill the 2 s IMU window
            return None
        time.sleep(0.1)
    if camera is not None and camera.frames == 0:
        return "no frames from the camera (wrong --camera index, or another app holds it)"
    return "no valid frames from the ESP32 sensor node (wrong --serial port, baud rate or firmware)"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--camera", type=int, default=None, help="OpenCV camera index for the live face channel")
    ap.add_argument("--serial", default=None, help="ESP32 sensor node port, e.g. COM5 or /dev/ttyUSB0")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--key-file", default=os.environ.get("CABINGUARD_KEY_FILE"))
    ap.add_argument("--can", default=None,
                    help="send the ECU's frames and the attacks on a real CAN bus: node (through the cabin node "
                         "on --serial) or a python-can spec such as slcan:COM7@921600")
    ap.add_argument("--gateway-can", default=None,
                    help="where the gateway reads the real bus, e.g. slcan:COM8@921600 (the gateway's ESP32)")
    ap.add_argument("--single-wire", action="store_true",
                    help="the two ESP32s share one wire instead of MCP2551 transceivers (bench_single_wire firmware, "
                         "125 kbit/s)")
    ap.add_argument("--sim-sensors", action="store_true",
                    help="the cabin node on --serial carries CAN frames only: the seat and IMU channels stay SIM "
                         "(no sensors wired yet)")
    ap.add_argument("--psap", default=None,
                    help="emergency centre on the network (run_psap.py), e.g. http://192.168.1.20:8770")
    ap.add_argument("--calibration", default=None, help="sensor calibration file (default data/bench_calibration.json)")
    ap.add_argument("--record", action="store_true", help="write every cycle to data/demo_sessions/")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    import uvicorn

    from cabinguard.demo.engine import DEMO_KEY, DemoEngine
    from cabinguard.demo.runner import DemoRunner
    from cabinguard.demo.server import create_app

    if not port_free(args.port):
        raise SystemExit(f"port {args.port} is in use (another demo still running?); try --port {args.port + 1}")
    key = load_key(args.key_file) if args.key_file else DEMO_KEY
    camera = node = None
    if args.camera is not None:
        from cabinguard.hardware import CameraFrontEnd
        camera = CameraFrontEnd(args.camera)
    if args.serial:
        from cabinguard.hardware import SerialSensorNode
        node = SerialSensorNode(args.serial, calibration=load_bench_calibration(args.calibration))
    if camera is not None or node is not None:
        error = wait_for_devices(camera, node)
        if error:
            for dev in (camera, node):
                if dev is not None:
                    dev.close()
            raise SystemExit(error)
    can_tx = can_rx = None
    bitrate = 125000 if args.single_wire else 500000   # used for the bus label even without a real bus
    if args.can or args.gateway_can:
        if not (args.can and args.gateway_can):
            raise SystemExit("a real bus needs both ends: --can (the ECU's node) and --gateway-can (the gateway's node)")
        from cabinguard.hardware import CanBus, NodeCanBus
        if args.can == "node":
            if node is None:
                raise SystemExit("--can node sends through the cabin node: give its port with --serial")
            can_tx = NodeCanBus(node)
        else:
            iface, _, chan = args.can.partition(":")
            can_tx = CanBus(iface, chan, bitrate=bitrate)
        iface, _, chan = args.gateway_can.partition(":")
        can_rx = CanBus(iface, chan, bitrate=bitrate)
        print(f"real CAN bus: ECU frames out through {args.can}, gateway reads {args.gateway_can}")
    record = None
    if args.record:
        record = DATA / "demo_sessions" / time.strftime("%Y%m%d-%H%M%S.jsonl")
    try:
        engine = DemoEngine(key, camera=camera, node=node, record_path=record, can_tx=can_tx, can_rx=can_rx,
                            psap_url=args.psap, live_sensors=not args.sim_sensors,
                            bus_label=(f"REAL CAN {bitrate // 1000} kbit/s between two nodes"
                                       + (", one shared wire (no transceivers)" if args.single_wire else "")))
    except ConnectionError as e:
        for dev in (can_tx, can_rx, camera, node):
            if dev is not None:
                dev.close()
        raise SystemExit(str(e))
    if args.psap:
        print(f"emergency centre: {args.psap} (real network)")
    runner = DemoRunner(engine).start()
    url = f"http://127.0.0.1:{args.port}/"
    print(f"CabinGuard demo on {url}  (Ctrl+C to stop)")
    timer = None
    if not args.no_browser:
        timer = threading.Timer(1.5, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()
    try:
        # the MJPEG stream ends when the server starts shutting down; the bound is a backstop
        server = None
        app = create_app(runner, stopping=lambda: server is not None and server.should_exit)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning",
                                               timeout_graceful_shutdown=3))
        server.run()
    finally:
        if timer is not None:
            timer.cancel()
        runner.stop()
        for dev in (can_tx, can_rx, camera, node):
            if dev is not None:
                dev.close()


if __name__ == "__main__":
    main()
