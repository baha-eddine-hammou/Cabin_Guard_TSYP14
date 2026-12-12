"""The ESP32 firmware's protocol code, compiled for Linux and run against the host programs.

hardware/sim/node_sim.cpp runs lib/cg_link and lib/slcan_core (the same headers the ESP32
firmware includes) as virtual nodes: a pseudo-terminal stands for each USB serial port and
UDP datagrams stand for the CAN bus. Only the hardware layer (sensors, TWAI) is simulated.
"""
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

PROTO = Path(__file__).resolve().parents[1]
HW = PROTO.parents[1] / "2_System_Architecture" / "hardware"

pytestmark = pytest.mark.skipif(shutil.which("g++") is None or not sys.platform.startswith("linux"),
                                reason="needs g++ and Linux pseudo-terminals")


def _compile(src: str, out: Path, *extra: str) -> Path:
    cmd = ["g++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
           "-I", str(HW / "lib" / "cg_link"), "-I", str(HW / "lib" / "slcan_core"), *extra, "-o", str(out), "-x", "c++", "-", "-lm"]
    subprocess.run(cmd, input=src.encode(), check=True)
    return out


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_firmware_frames_match_the_host_parser_byte_for_byte(tmp_path):
    from cabinguard.hardware import STATUS_FRAME, crc16_ccitt, encode_can_frame, encode_node_frame
    import struct

    exe = _compile(r'''
        #include <stdio.h>
        #include "cg_link.h"
        static void dump(const uint8_t *f, size_t n) { for (size_t i = 0; i < n; i++) printf("%02X", f[i]); printf("\n"); }
        int main() {
          uint8_t f[32];
          cglink::SensorSample s = {7, 1234, {8192, -4096, 0}, 2048, 100, 3, 2458, 1};
          dump(f, cglink::encode_sensor(s, f));
          cglink::CanFrame c = {0x120, 8, {0x31, 0xA0, 0x42, 0x0B, 0x7F, 0x12, 0x34, 0x56}};
          dump(f, cglink::encode_can(c, f));
          cglink::CanStatus st = {1, 3, 0, 40, 2, 7};
          dump(f, cglink::encode_status(st, f));
          cglink::TouchReport tr = {{14, 61}, {37, 40}};
          dump(f, cglink::encode_touch(tr, f));
          cglink::Settings want = {{37, 40}};
          dump(f, cglink::encode_settings(want, f));
          cglink::HostParser p; cglink::CanFrame out = {}; cglink::Settings set = {}; int got = 0;
          uint8_t noisy[64] = {0xA5, 0xA5, 0x00};
          size_t n = 3 + cglink::encode_can(c, noisy + 3);
          n += cglink::encode_settings(want, noisy + n);
          for (size_t i = 0; i < n; i++) got += p.feed(noisy[i], out, set);
          printf("%d %03X %u %02X %u %u\n", got, out.id, out.dlc, out.data[7], set.touch_threshold[0], set.touch_threshold[1]);
        }''', tmp_path / "frames")
    from cabinguard.hardware import NodeParser, encode_settings_frame
    lines = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout.split()
    body = STATUS_FRAME.pack(b"\xA5\x5E", 1, 3, 0, 40, 2, 7, 0)[:-2]
    assert bytes.fromhex(lines[0]) == encode_node_frame(7, 1234, (8192, -4096, 0), 2048, 100, 3, 2458, flags=1)
    assert bytes.fromhex(lines[1]) == encode_can_frame(0x120, bytes.fromhex("31A0420B7F123456"))
    assert bytes.fromhex(lines[2]) == body + struct.pack("<H", crc16_ccitt(body))
    p = NodeParser()
    p.feed(bytes.fromhex(lines[3]), 0.0)
    assert p.touch_report["raw"] == (14, 61) and p.touch_report["threshold"] == (37, 40)
    assert bytes.fromhex(lines[4]) == encode_settings_frame(37, 40)
    # the node parses a CAN frame (1) and a settings frame (2) from the host, after stray 0xA5 bytes
    assert lines[5:] == ["3", "120", "8", "56", "37", "40"]


def test_edge_host_to_gateway_through_two_simulated_esp32_nodes_with_an_attacker(tmp_path):
    pytest.importorskip("serial")
    pytest.importorskip("can")
    exe = tmp_path / "node_sim"
    _compile((HW / "sim" / "node_sim.cpp").read_text(), exe)
    a, b, c = _free_port(), _free_port(), _free_port()
    cabin, bridge = tmp_path / "cabin", tmp_path / "bridge"
    sims = [subprocess.Popen([str(exe), "--mode", m, "--port", str(p), "--peers", peers, "--duration", "40", *link],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            for m, p, peers, link in [("cabin", a, f"{b},{c}", ["--link", str(cabin)]),
                                      ("bridge", b, f"{a},{c}", ["--link", str(bridge)]),
                                      ("attacker", c, f"{a},{b}", ["--period-ms", "700"])]]
    gateway = realtime = None
    try:
        for p in sims:
            assert "ready" in p.stdout.readline()
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        gateway = subprocess.Popen([sys.executable, "run_gateway.py", "--can", f"slcan:{bridge}@921600"],
                                   cwd=PROTO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(3.0)                               # python-can waits 2 s after opening an slcan port
        realtime = subprocess.run([sys.executable, "run_realtime.py", "--source", "hardware", "--serial", str(cabin),
                                   "--can", "node", "--duration", "6"],
                                  cwd=PROTO, env=env, capture_output=True, text=True, timeout=60)
        gateway.send_signal(signal.SIGINT)
        gw_out = gateway.communicate(timeout=15)[0]
    finally:
        for p in [gateway, *sims]:
            if p is not None and p.poll() is None:
                p.kill()

    rt = realtime.stdout
    assert realtime.returncode == 0, realtime.stderr
    can_lines = [l for l in rt.splitlines() if "CAN running" in l]
    assert can_lines, rt                              # the cabin node reported its bus state
    tx_ok = int(can_lines[-1].split("tx_ok=")[1].split()[0])
    assert tx_ok >= 40                                # ~10 frames/s of 0x120 + 0x121 went onto the bus

    status = [l for l in gw_out.splitlines() if l.startswith("t=")]
    # While the edge host was sending, the gateway had a live, authenticated command stream ...
    assert any("ecu_fault=False" in l for l in status[3:]), gw_out
    # ... and it rejected the attacker's forged 0x120 frames (no SecOC key).
    assert gw_out.count("rejected: authentication or freshness") >= 3, gw_out
    assert "phase=0" in status[-1] and "decel=+0.00" in status[-1]   # no forged frame reached the actuators


def test_jury_dashboard_on_a_real_bus_with_attacks_crossing_the_wire(tmp_path):
    """run_jury_demo.py --serial <cabin> --can node --gateway-can slcan:<bridge>, on two simulated ESP32."""
    pytest.importorskip("serial")
    pytest.importorskip("can")
    from cabinguard.demo.engine import DemoEngine
    from cabinguard.hardware import CanBus, NodeCanBus, SerialSensorNode

    exe = tmp_path / "node_sim"
    _compile((HW / "sim" / "node_sim.cpp").read_text(), exe)
    a, b = _free_port(), _free_port()
    cabin, bridge = tmp_path / "cabin", tmp_path / "bridge"
    sims = [subprocess.Popen([str(exe), "--mode", m, "--port", str(p), "--peers", str(q), "--duration", "60",
                              "--link", str(link)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            for m, p, q, link in [("cabin", a, b, cabin), ("bridge", b, a, bridge)]]
    node = can_rx = None
    try:
        for p in sims:
            assert "ready" in p.stdout.readline()
        node = SerialSensorNode(str(cabin))
        can_rx = CanBus("slcan", f"{bridge}@921600", sleep_after_open=0)
        engine = DemoEngine(node=node, can_tx=NodeCanBus(node), can_rx=can_rx)
        deadline = time.time() + 5
        while node.last is None and time.time() < deadline:
            time.sleep(0.05)
        recs = []

        def run(cycles):
            for _ in range(cycles):
                t = time.perf_counter()
                recs.append(engine.step(t))
                time.sleep(max(0.0, 0.1 - (time.perf_counter() - t)))

        run(40)                                    # 4 s of normal driving: >3 s of frames to replay
        engine.submit("attack", "forge")
        run(25)
        engine.submit("attack", "replay")
        run(25)
    finally:
        for dev in (can_rx, node):
            if dev is not None:
                dev.close()
        for p in sims:
            p.kill()

    rows = [r for rec in recs for r in rec["can"]]
    assert recs[-1]["provenance"]["bus"].startswith("REAL CAN")
    assert recs[-1]["bus_status"]["node"]["state"] == "running"
    assert recs[-1]["provenance"]["channels"]["imu"]["class"] == "LIVE"     # sensors came from the cabin node
    genuine = [r for r in rows if r["id"] == "0x120" and r["sender"] == "ECU"]
    assert len(genuine) >= 60 and all(r["verdict"] == "OK" for r in genuine[5:])
    # forged and replayed frames both fail the MAC: a replay is checked against a newer counter
    forged = [r["verdict"] for r in rows if r["sender"] == "ATTACKER"]
    assert len(forged) >= 35 and set(forged) == {"MAC_FAIL"}, forged
    assert all(rec["vehicle"]["phase"] == 0 and rec["vehicle"]["decel"] == 0 for rec in recs)
    assert sum(rec["vehicle"]["ecu_fault"] for rec in recs[10:]) == 0          # the wire kept the gateway alive


def test_calibration_script_and_touch_thresholds_stored_on_the_simulated_cabin_node(tmp_path):
    pytest.importorskip("serial")
    from cabinguard.hardware import SerialSensorNode

    exe = tmp_path / "node_sim"
    _compile((HW / "sim" / "node_sim.cpp").read_text(), exe)
    cabin = tmp_path / "cabin"
    sim = subprocess.Popen([str(exe), "--mode", "cabin", "--port", str(_free_port()), "--peers", str(_free_port()),
                            "--duration", "40", "--link", str(cabin)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        assert "ready" in sim.stdout.readline()
        out = tmp_path / "cal.json"
        run = subprocess.run([sys.executable, "calibrate_bench.py", "--serial", str(cabin), "--yes", "--seconds", "0.4",
                              "--out", str(out)], cwd=PROTO, capture_output=True, text=True, timeout=60)
        # The simulated driver never changes pose, so every sensor must be flagged and keep its default,
        # and the script must still finish, store the thresholds on the node and write the file.
        assert run.returncode == 0, run.stdout + run.stderr
        assert out.exists() and "stored on the ESP32" in run.stdout
        for sensor in ("seat sensor", "rim sensor", "steering knob", "left touch pad", "right touch pad"):
            assert sensor in run.stdout
        assert "headrest IMU" not in run.stdout                      # the simulated IMU reads 1 g
        check = subprocess.run([sys.executable, "calibrate_bench.py", "--serial", str(cabin), "--check", "--duration", "1.2",
                                "--out", str(out)], cwd=PROTO, capture_output=True, text=True, timeout=60)
        assert check.returncode == 0 and "grip ACTIVE" in check.stdout, check.stdout + check.stderr

        # Thresholds sent by the host change what the node reports as touched (raw left 14, right 17).
        node = SerialSensorNode(str(cabin))
        try:
            node.send_settings(10, 20)
            deadline = time.time() + 3
            while time.time() < deadline and (node.touch_report is None or node.touch_report["threshold"] != (10, 20)):
                time.sleep(0.05)
            time.sleep(0.1)
            assert node.touch_report["threshold"] == (10, 20)
            assert node.last.touch == 0b10                           # left 14 >= 10: untouched; right 17 < 20: touched
        finally:
            node.close()
    finally:
        sim.kill()


def _two_nodes(tmp_path, joined: bool):
    exe = tmp_path / "node_sim"
    _compile((HW / "sim" / "node_sim.cpp").read_text(), exe)
    a, b = _free_port(), _free_port()
    peer_a, peer_b = (b, a) if joined else (_free_port(), _free_port())     # not joined: each talks to nobody
    cabin, bridge = tmp_path / "cabin", tmp_path / "bridge"
    sims = [subprocess.Popen([str(exe), "--mode", m, "--port", str(p), "--peers", str(q), "--duration", "40",
                              "--link", str(link)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            for m, p, q, link in [("cabin", a, peer_a, cabin), ("bridge", b, peer_b, bridge)]]
    for p in sims:
        assert "ready" in p.stdout.readline()
    return sims, cabin, bridge


@pytest.mark.parametrize("joined", [True, False])
def test_bus_check_passes_on_a_working_bus_and_names_the_wiring_on_a_dead_one(tmp_path, joined):
    pytest.importorskip("serial")
    pytest.importorskip("can")
    from check_can_bus import N, check, verdict
    from cabinguard.demo.engine import DemoEngine
    from cabinguard.hardware import CanBus, NodeCanBus, SerialSensorNode

    sims, cabin, bridge = _two_nodes(tmp_path, joined)
    node = can_rx = None
    try:
        node = SerialSensorNode(str(cabin))
        can_rx = CanBus("slcan", f"{bridge}@921600", bitrate=125000, sleep_after_open=0)
        deadline = time.time() + 5
        while node.last is None and time.time() < deadline:
            time.sleep(0.05)
        r = check(node, can_rx)
        ok, lines = verdict(r, single_wire=True)
        if joined:      # the dashboard as run before the sensors are wired: CAN real, sensor channels SIM
            engine = DemoEngine(node=node, can_tx=NodeCanBus(node), can_rx=can_rx, live_sensors=False,
                                bus_label="REAL CAN 125 kbit/s between two nodes, one shared wire (no transceivers)")
            recs = [engine.step(100.0 + 0.1 * k) for k in range(15)]
    finally:
        for dev in (can_rx, node):
            if dev is not None:
                dev.close()
        for p in sims:
            p.kill()
    if joined:
        assert ok and r["cabin_to_bridge"] == r["bridge_to_cabin"] == N and lines[-1].startswith("PASS")
        ch = recs[-1]["provenance"]["channels"]
        assert ch["imu"]["class"] == ch["seat"]["class"] == ch["wheel"]["class"] == "SYNTHETIC"
        assert "one shared wire" in recs[-1]["provenance"]["bus"]
        assert any(row["sender"] == "ECU" and row["verdict"] == "OK" for rec in recs for row in rec["can"])
    else:
        assert not ok and r["cabin_to_bridge"] == r["bridge_to_cabin"] == 0
        assert any("GPIO25" in line for line in lines) and any("GND" in line for line in lines)
