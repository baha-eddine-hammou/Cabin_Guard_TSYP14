"""Sensor-node protocol and CAN transport used by the Phase 2 bench."""
import pytest

from cabinguard.hardware import ACC_LSB_PER_G, NodeParser, encode_node_frame, grip_state


def test_node_frame_roundtrip_and_units():
    raw = encode_node_frame(7, 1234, (8192, -4096, 0), 2048, 100, 0b11, 2048 + 410)
    (s,) = NodeParser().feed(raw, host_t=1.0)
    assert s.seq == 7 and s.node_ms == 1234
    assert s.acc_g == pytest.approx((1.0, -0.5, 0.0))
    assert s.fsr == pytest.approx(0.5, abs=1e-3) and s.steer_nm == pytest.approx(2.0, abs=0.01)
    assert len(raw) == 24 and ACC_LSB_PER_G == 8192


def test_parser_resyncs_counts_crc_errors_and_gaps():
    p = NodeParser()
    good = [encode_node_frame(i, i * 10, (0, 0, 8192), 0, 0, 1, 2048) for i in range(5)]
    corrupt = bytearray(good[1])
    corrupt[10] ^= 0xFF
    stream = b"\x00\x13garbage" + good[0] + bytes(corrupt) + good[3] + good[4]
    out = []
    for i in range(0, len(stream), 7):               # arbitrary chunking, as a UART delivers it
        out += p.feed(stream[i:i + 7], 0.0)
    assert [s.seq for s in out] == [0, 3, 4]
    assert p.crc_errors >= 1 and p.lost == 2


def test_grip_state():
    assert grip_state(0, 0) == "DISENGAGED"
    assert grip_state(1, 100) == "ACTIVE"
    assert grip_state(3, 3500) == "CLENCHED"


def test_pipeline_over_python_can_virtual_bus():
    pytest.importorskip("can")
    from cabinguard.hardware import CanBus
    from cabinguard.pipeline import CabinGuardECU, VehicleSide
    from cabinguard.simulator import MultimodalSensorSimulator, ScenarioType
    key = bytes(range(16))
    ecu_bus, veh_bus = CanBus("virtual", "test-cg"), CanBus("virtual", "test-cg")
    try:
        ecu, veh = CabinGuardECU(key), VehicleSide(key)
        for snap in MultimodalSensorSimulator(ScenarioType.EPILEPTIC_SEIZURE, 60, 2):
            ecu.step(snap, veh.speed_ms, ecu_bus)
            veh.step(snap.t, veh_bus, ecu)
        assert veh.speed_ms == 0 and veh.gateway.rx.secoc.rejected["mac"] == 0
        assert [m.etiology for m in veh.received_mec] == ["Seizure"]
    finally:
        ecu_bus.close()
        veh_bus.close()


def test_snapshot_from_parsed_samples_matches_simulator_contract():
    from cabinguard.simulator import SensorSnapshot
    s = SensorSnapshot(t=0.0)
    assert {"camera_t", "imu_t", "seat_t", "new_beats", "imu_window_g"} <= set(vars(s))


def test_slcan_transport_used_by_the_esp32_can_bridge():  # hardware/can_bridge
    """A 0x120 frame survives the slcan text protocol the ESP32 + MCP2551 bridge speaks."""
    pytest.importorskip("can")
    pytest.importorskip("serial")
    from cabinguard.hardware import CanBus

    # loop:// echoes every byte written: the bitrate and open commands come back first and
    # must be dropped by the flush, then our own frame comes back as a received one.
    bus = CanBus("slcan", "loop://", sleep_after_open=0)
    assert bus.drain() == []
    payload = bytes.fromhex("31A0420B7F123456")
    bus.send(0x120, payload)
    assert bus.drain() == [(0x120, payload)]
    bus.close()


def test_slcan_survives_a_garbled_byte_from_the_bridge():
    """A stray 0xff on the bridge's port drops one line, not every later frame."""
    pytest.importorskip("can")
    pytest.importorskip("serial")
    from cabinguard.hardware import CanBus

    bus = CanBus("slcan", "loop://", sleep_after_open=0)
    assert bus.drain() == []
    bus.bus.serialPortOrig.write(b"\xff\xfet12\r")   # a corrupted frame line
    payload = bytes.fromhex("0102030405060708")
    bus.send(0x121, payload)
    assert bus.drain() == [(0x121, payload)] and bus.garbled == 1
    bus.send(0x121, payload)
    assert bus.drain() == [(0x121, payload)] and bus.garbled == 1
    bus.close()


def test_slcan_reads_past_the_bridges_transmit_acknowledgement():
    """The bridge answers each sent frame with "z\\r"; a frame behind it arrives in the same cycle."""
    pytest.importorskip("can")
    pytest.importorskip("serial")
    from cabinguard.hardware import CanBus

    bus = CanBus("slcan", "loop://", sleep_after_open=0)
    bus.drain()
    bus.bus.serialPortOrig.write(b"z\r")
    payload = bytes.fromhex("0102030405060708")
    bus.send(0x120, payload)
    assert bus.drain() == [(0x120, payload)] and bus.garbled == 0
    bus.close()


def test_parser_separates_sensor_can_and_status_frames_of_a_cabin_node():
    import struct
    from cabinguard.hardware import STATUS_FRAME, crc16_ccitt, encode_can_frame

    body = STATUS_FRAME.pack(b"\xA5\x5E", 1, 0, 0, 40, 2, 7, 0)[:-2]
    status = body + struct.pack("<H", crc16_ccitt(body))
    stream = (encode_node_frame(1, 10, (0, 0, 8192), 100, 200, 3, 2048) + b"\xA5\x77junk"
              + encode_can_frame(0x120, bytes(range(8))) + status
              + encode_node_frame(2, 20, (0, 0, 8192), 100, 200, 3, 2048) + encode_can_frame(0x121, b"\x01\x02"))
    p = NodeParser()
    out = []
    for i in range(0, len(stream), 5):               # arbitrary chunking, as a UART delivers it
        out += p.feed(stream[i:i + 5], 0.0)
    assert [s.seq for s in out] == [1, 2] and p.lost == 0
    assert p.can_frames == [(0x120, bytes(range(8))), (0x121, b"\x01\x02")]
    assert p.can_status["state"] == "running" and p.can_status["tx_ok"] == 40 and p.can_status["rx"] == 7


def test_node_can_bus_round_trip_over_the_cabin_node_link():
    """--can node: frames written to the node's USB link come back as frames read from the bus."""
    pytest.importorskip("serial")
    import time
    from cabinguard.hardware import NodeCanBus, SerialSensorNode

    node = SerialSensorNode("loop://")               # echoes what the host writes, like a bus peer would
    bus = NodeCanBus(node)
    bus.send(0x120, bytes.fromhex("31A0420B7F123456"))
    deadline = time.time() + 2.0
    got = []
    while not got and time.time() < deadline:
        got = bus.drain()
        time.sleep(0.01)
    node.close()
    assert got == [(0x120, bytes.fromhex("31A0420B7F123456"))]
