"""Check the two-ESP32 CAN bus before the demo: test frames both ways, then a verdict.

    python check_can_bus.py --serial COM5 --gateway-can slcan:COM8@921600
    python check_can_bus.py --serial COM5 --gateway-can slcan:COM8@921600 --single-wire

--serial is the cabin node (firmware cabin_node), --gateway-can the bridge
(firmware can_bridge). With --single-wire both run the bench_single_wire builds.
The test frames use identifiers 0x7A0 and 0x7A1, which no CabinGuard node sends.
"""
from __future__ import annotations

import argparse
import sys
import time

N = 20
CABIN_ID, BRIDGE_ID = 0x7A0, 0x7A1


def _collect(drain, arb_id: int, seconds: float) -> set[int]:
    got: set[int] = set()
    end = time.monotonic() + seconds
    while time.monotonic() < end and len(got) < N:
        for i, data in drain():
            if i == arb_id and len(data) == 8:
                got.add(data[0])
        time.sleep(0.01)
    return got


def check(node, bridge) -> dict:
    """Send N frames each way; count what arrived and read the cabin node's error counters."""
    bridge.drain()
    node.take_can()
    for k in range(N):
        node.send_can(CABIN_ID, bytes([k, 0xCA, 0xB1, 0x00, 0x55, 0xAA, 0x0F, 0xF0]))
        time.sleep(0.02)
    to_bridge = _collect(bridge.drain, CABIN_ID, 2.0)
    for k in range(N):
        bridge.send(BRIDGE_ID, bytes([k, 0xB7, 0x1D, 0x6E, 0x55, 0xAA, 0x0F, 0xF0]))
        time.sleep(0.02)
    to_cabin = _collect(node.take_can, BRIDGE_ID, 2.0)
    time.sleep(1.2)                       # the cabin node reports its bus state once a second
    return {"cabin_to_bridge": len(to_bridge), "bridge_to_cabin": len(to_cabin), "status": node.can_status}


def verdict(r: dict, single_wire: bool) -> tuple[bool, list[str]]:
    a, b, st = r["cabin_to_bridge"], r["bridge_to_cabin"], r["status"] or {}
    lines = [f"cabin node -> bridge: {a}/{N} frames", f"bridge -> cabin node: {b}/{N} frames"]
    if st:
        lines.append(f"cabin node CAN controller: {st['state']}, TEC {st['tec']}, REC {st['rec']}, "
                     f"sent {st['tx_ok']}, failed {st['tx_fail']}")
    ok = a >= N - 1 and b >= N - 1
    if ok:
        lines.append("PASS: the bus works both ways; start the dashboard.")
        return ok, lines
    lines.append("FAIL. Most likely causes, in order:")
    if a == 0 and b == 0:
        if single_wire:
            lines += ["  1. the wire does not join GPIO25 of both boards (on the extender, use the S row of 25)",
                      "  2. no GND wire between the two boards",
                      "  3. a board still runs the transceiver firmware: upload the bench_single_wire builds",
                      "  4. the MCP2551 is still wired to GPIO25 or GPIO26: unplug it"]
        else:
            if st and st.get("tec", 0) >= 96 and st.get("rec", 0) < 8:
                lines.append("  (the cabin node sends but gets no acknowledgement and hears nothing: "
                             "the bridge's transceiver is not on the bus, or the bridge is not running can_bridge)")
            lines += ["  1. CANH/CANL swapped or not joined between the two MCP2551 "
                      "(both boards unplugged: about 60 Ohm between CANH and CANL)",
                      "  2. the bridge board runs another build (can_selftest, single-wire): upload can_bridge",
                      "  3. an MCP2551 without 5 V: its VDD goes to the extender's 5V pin, not a V pin "
                      "(keep the jumper on 3V3 for the sensors)",
                      "  4. RXD not reaching GPIO26 through its resistor divider"]
    elif a == 0 or b == 0:
        lines.append("  frames cross one way only: the board that cannot send does not see its own bits "
                     + ("(check that it runs the single-wire build)" if single_wire else "(check its RXD divider)"))
    else:
        lines.append("  some frames lost: shorten the wires" + (" or add a 4.7 kOhm pull-up from the wire to 3V3"
                                                               if single_wire else " and check both 120 Ohm ends"))
    return ok, lines


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--serial", required=True, help="the cabin node's port, e.g. COM5")
    ap.add_argument("--gateway-can", required=True, help="the bridge, e.g. slcan:COM8@921600")
    ap.add_argument("--single-wire", action="store_true", help="the boards share one wire, no transceivers (125 kbit/s)")
    args = ap.parse_args()

    from cabinguard.hardware import CanBus, SerialSensorNode

    node = SerialSensorNode(args.serial)
    bridge = None
    try:
        end = time.monotonic() + 5.0
        while node.last is None and time.monotonic() < end:
            time.sleep(0.1)
        if node.last is None:
            raise SystemExit(f"no frames from the cabin node on {args.serial}: wrong port, or not the cabin_node firmware")
        iface, _, chan = args.gateway_can.partition(":")
        bridge = CanBus(iface, chan, bitrate=125000 if args.single_wire else 500000)
        opened = bridge.controller_status()
        ok, lines = verdict(check(node, bridge), args.single_wire)
        after = bridge.controller_status()
        if opened is not None:
            lines.insert(3, f"bridge CAN controller after opening: {opened}")
            lines.insert(4, f"bridge CAN controller after the test: {after}")
            if not ok and "state=running" not in opened:
                lines.insert(5, "  (the bridge's controller was not running after python-can opened it)")
        print("\n".join(lines))
    finally:
        if bridge is not None:
            bridge.close()
        node.close()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
