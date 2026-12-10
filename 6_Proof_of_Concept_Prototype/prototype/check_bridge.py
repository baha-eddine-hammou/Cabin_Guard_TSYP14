"""Ask the CAN bridge (firmware can_bridge) what its own CAN controller sees.

    python check_bridge.py COM9

check_can_bus.py tells whether frames cross the bus; this tells why they do not,
from the bridge's side: whether its controller starts, at which bit rate, and
whether the frames it sends are acknowledged by the other node. Leave the cabin
node (ESP32 #1, firmware cabin_node) powered and on the bus: its controller
starts at boot and acknowledges frames without the PC.
"""
from __future__ import annotations

import argparse
import sys
import time

N = 10


def _cmd(port, text: str, wait: float = 0.15) -> bytes:
    port.write(text.encode() + b"\r")
    port.flush()
    time.sleep(wait)
    return port.read(port.in_waiting or 1)


def _fields(reply: bytes) -> dict[str, str]:
    line = reply.decode(errors="replace").strip().lstrip("\a")
    return dict(f.split("=", 1) for f in line.split()[1:] if "=" in f) if line.startswith("E") else {}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("port", help="the bridge's port, e.g. COM9")
    ap.add_argument("--baud", type=int, default=921600)
    args = ap.parse_args()

    import serial
    port = serial.Serial(args.port, args.baud, timeout=0.2)
    try:
        time.sleep(2.5)                        # the ESP32 may reset when the port opens
        port.reset_input_buffer()
        v = _cmd(port, "V")
        print(f"version: {v!r}")
        if b"V0101" not in v:
            raise SystemExit("no slcan answer: wrong port, or the board does not run can_bridge")
        _cmd(port, "C")
        s6 = _cmd(port, "S6")
        o = _cmd(port, "O", 0.3)
        print(f"S6 (500 kbit/s): {s6!r}   O (open): {o!r}")
        before = _cmd(port, "E")
        print(f"before: {before.decode(errors='replace').strip()}")
        if not before.startswith(b"E"):
            raise SystemExit("the bridge does not know the E command: upload the new can_bridge (git pull first)")
        if b"\a" in o or _fields(before).get("state") != "running":
            raise SystemExit("FAIL: the bridge's CAN controller did not start")
        rx = _fields(before).get("rx")
        if rx is None:
            raise SystemExit("this bridge firmware does not report its RX pin: upload the new can_bridge (git pull first)")
        if int(rx.split("/")[0]) < 45:
            raise SystemExit(f"FAIL: the bridge's RX pin (S of P26) reads LOW on an idle bus ({rx} reads high).\n"
                             "  Its controller waits for the bus to go quiet, so it never sends and never acknowledges.\n"
                             "  The RXD voltage divider does not bring the MCP2551's RXD (pin 4) to S of P26:\n"
                             "  check the wire from the divider's middle to S of P26, and the first 12 kOhm from pin 4.")

        replies = b"".join(_cmd(port, "t7A18%02XB71D6E55AA0FF0" % k, 0.05) for k in range(N))
        time.sleep(0.5)
        heard = port.read(port.in_waiting or 1)
        after = _cmd(port, "E")
        print(f"sent {N} frames, queued {replies.count(b'z')}, refused {replies.count(bytes([7]))}")
        print(f"after:  {after.decode(errors='replace').strip()}")
        frames = [ln for ln in heard.split(b"\r") if ln[:1] in (b"t", b"T")]
        if frames:
            print(f"frames heard from the bus: {len(frames)}, e.g. {frames[0]!r}")

        f = _fields(after)
        kbps, tec, rec = f.get("kbps"), int(f.get("tec", 0)), int(f.get("rec", 0))
        buserr, txq = int(f.get("buserr", 0)), int(f.get("txq", 0))
        if kbps != "500":
            print(f"FAIL: the bridge runs {kbps} kbit/s: it is the single-wire build, upload hardware/can_bridge")
        elif txq:
            print(f"FAIL: {txq} frames still wait in the bridge: it never found the bus idle "
                  "(its RX pin, S of P26, keeps going low)")
        elif tec >= 96:
            print("FAIL: the bridge sends but nobody acknowledges: the cabin node does not receive its frames\n"
                  "  (ESP32 #1 not running cabin_node, or its RX divider not reaching S of P26)")
        elif buserr or rec:
            print(f"FAIL: the bridge sees bus errors (buserr {buserr}, REC {rec}): bit-level corruption, "
                  "check the RX divider on the bridge board (node A)")
        else:
            print("OK: the cabin node acknowledges every frame the bridge sends")
    finally:
        try:
            _cmd(port, "C")
        finally:
            port.close()


if __name__ == "__main__":
    main()
