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
          cglink::HostParser p; cglink::CanFrame out = {}; size_t n = cglink::encode_can(c, f); int got = 0;
          uint8_t noisy[40] = {0xA5, 0xA5, 0x00};
          memcpy(noisy + 3, f, n);
          for (size_t i = 0; i < n + 3; i++) got += p.feed(noisy[i], out);
          printf("%d %03X %u %02X\n", got, out.id, out.dlc, out.data[7]);
        }''', tmp_path / "frames")
    lines = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout.split()
    body = STATUS_FRAME.pack(b"\xA5\x5E", 1, 3, 0, 40, 2, 7, 0)[:-2]
    assert bytes.fromhex(lines[0]) == encode_node_frame(7, 1234, (8192, -4096, 0), 2048, 100, 3, 2458, flags=1)
    assert bytes.fromhex(lines[1]) == encode_can_frame(0x120, bytes.fromhex("31A0420B7F123456"))
    assert bytes.fromhex(lines[2]) == body + struct.pack("<H", crc16_ccitt(body))
    assert lines[3:] == ["1", "120", "8", "56"]       # the node parser resyncs past stray 0xA5 bytes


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
