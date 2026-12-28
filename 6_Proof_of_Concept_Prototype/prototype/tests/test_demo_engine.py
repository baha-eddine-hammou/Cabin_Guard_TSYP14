"""Jury demo engine: scripted events end on the shoulder, attacks get the right verdicts, reset is clean."""
import json

import numpy as np
import pytest

from cabinguard.demo.engine import DemoEngine, to_json
from cabinguard.demo.runner import PHASE_CUES, SCRIPT, DemoRunner
from cabinguard.motion_features import clonic_waveform


def run(engine, t, seconds):
    rec = None
    for _ in range(int(round(seconds / 0.1))):
        rec = engine.step(t)
        to_json(rec)                                     # every cycle must reach the dashboard as strict JSON
        t += 0.1
    return rec, t


@pytest.mark.parametrize("event", ["seizure", "syncope"])
def test_event_ends_stopped_on_shoulder(event):
    e = DemoEngine()
    rec, t = run(e, 100.0, 2.0)
    assert rec["mrm"]["state"] == "NORMAL"
    e.submit("event", event)
    rec, t = run(e, t, 45.0)
    assert rec["mrm"]["state"] == "PHASE_4_STANDSTILL"
    v = rec["vehicle"]
    assert v["speed_kmh"] == 0.0 and v["epb"] and v["shoulder"] and v["lateral_m"] < -6.5
    assert rec["telematics"]["state"] == "Acknowledged"
    assert rec["telematics"]["sealed_len"] == 137
    assert rec["telematics"]["denm"] == {"cause": 93, "sub_cause": 0}
    assert rec["telematics"]["mec"]["etiology"] == {"seizure": "Seizure", "syncope": "Syncope"}[event]
    assert all(tag["class"] == "SYNTHETIC" for tag in rec["provenance"]["channels"].values())


@pytest.mark.parametrize("attack,verdict", [("forge", "MAC_FAIL"), ("replay", "MAC_FAIL"), ("tamper", "MAC_FAIL"),
                                            ("implausible", "IMPLAUSIBLE")])
def test_attack_rejected_and_car_unaffected(attack, verdict):
    e = DemoEngine()
    _, t = run(e, 100.0, 5.0)                            # replay needs frames captured 3 s earlier
    e.submit("attack", attack)
    seen = []
    for _ in range(25):
        rec = e.step(t)
        t += 0.1
        seen += [r["verdict"] for r in rec["can"] if r["sender"] != "ECU" and r["id"] == "0x120"]
        assert rec["vehicle"]["phase"] == 0 and rec["vehicle"]["decel"] == 0.0
    assert seen and set(seen) == {verdict}
    assert f"attack:{attack}" not in rec["provenance"]["injected"]       # it ended after ATTACK_S


def until_phase(engine, t, phase):
    rec = None
    while rec is None or rec["vehicle"]["phase"] < phase:
        rec, t = run(engine, t, 0.1)
    return rec, t


@pytest.mark.parametrize("phase", [2, 3])
@pytest.mark.parametrize("attack", ["forge", "implausible"])
def test_attack_during_manoeuvre_never_takes_over(attack, phase):
    """A rejected frame must not change the manoeuvre, and genuine ECU frames must keep passing."""
    e = DemoEngine()
    _, t = run(e, 100.0, 1.0)
    e.submit("event", "syncope")
    rec, t = until_phase(e, t, phase)
    e.submit("attack", attack)
    attacker, genuine = set(), set()
    for _ in range(20):
        rec, t = run(e, t, 0.1)
        for row in rec["can"]:
            if row["id"] == "0x120":
                (genuine if row["sender"] == "ECU" else attacker).add(row["verdict"])
        assert rec["vehicle"]["decel"] >= -3.2 - 1e-6           # never the attacker's -4 or -6 m/s^2
    assert attacker == {"MAC_FAIL" if attack == "forge" else "IMPLAUSIBLE"}
    assert genuine == {"OK"}
    assert not rec["vehicle"]["ecu_fault"] and not rec["vehicle"]["fail_operational"]


def test_forged_frame_is_never_read_as_replay():
    e = DemoEngine()
    _, t = run(e, 100.0, 0.5)
    for _ in range(3):                                   # the attacker claims the next freshness value each time
        e.submit("attack", "forge")
        rec, t = run(e, t, 2.5)
    assert rec["counters"]["replay"] == 0 and rec["counters"]["mac"] > 0


def test_event_onset_on_time_and_stream_outlasts_the_demo():
    e = DemoEngine()
    rec, t = run(e, 100.0, 1.0)
    e.submit("event", "syncope")
    rec, t = run(e, t, 0.1)                              # the press cycle
    assert rec["event"]["truth"] == "Normal" and rec["event"]["onset_in_s"] == 1.0
    rec, t = run(e, t, 0.9)
    assert rec["event"]["truth"] == "Normal"
    rec, t = run(e, t, 0.1)
    assert rec["event"]["truth"] == "Syncope" and rec["event"]["onset_in_s"] == 0.0
    sim = e.event_stream.sim
    assert (sim.total_steps - sim.step_idx) * 0.1 > 600  # the driver never "recovers" during questions


def test_replay_before_three_seconds_is_not_injected():
    e = DemoEngine()
    _, t = run(e, 100.0, 1.0)
    e.submit("attack", "replay")
    rec, t = run(e, t, 0.1)
    assert rec["provenance"]["injected"] == []
    assert any("replay needs 3 s" in line for line in rec["log"])


def test_genuine_frames_verify_and_rows_use_session_time():
    e = DemoEngine()
    rec, _ = run(e, 5000.0, 3.0)
    ids = {r["id"]: r["verdict"] for r in rec["can"]}
    assert ids == {"0x121": "OK", "0x120": "OK", "0x122": "IGNORED"}    # 0x122 is a real frame the gateway ignores
    assert all(0.0 <= r["t"] < 3.0 for r in rec["can"])
    row = next(r for r in rec["can"] if r["id"] == "0x122")
    assert row["sender"] == "Telematics" and row["signals"].startswith("DENM cause=0 sub=0")


def test_faults_toggle_and_reset_is_clean():
    e = DemoEngine()
    _, t = run(e, 100.0, 1.0)
    e.submit("fault", "blind")
    e.submit("attack", "forge")
    rec, t = run(e, t, 1.0)
    assert rec["provenance"]["injected"] == ["blind", "attack:forge"]
    ch = rec["provenance"]["channels"]
    assert ch["face"]["class"] == ch["pulse"]["class"] == ch["wheel"]["class"] == "INJECTED"
    assert ch["imu"]["class"] == ch["seat"]["class"] == "SYNTHETIC"
    assert rec["inputs"]["snr_db"] == -5.0
    assert rec["counters"]["mac"] > 0
    e.submit("fault", "blind")                           # second press switches it off
    rec, t = run(e, t, 0.1)
    assert "blind" not in rec["provenance"]["injected"]
    e.submit("event", "seizure")
    run(e, t, 20.0)
    e.submit("reset")
    rec, t = run(e, t + 20.0, 0.1)
    assert rec["k"] == 1 and rec["event"]["kind"] is None
    assert rec["mrm"]["state"] == "NORMAL" and rec["vehicle"]["speed_kmh"] == 100.0
    assert rec["counters"]["mac"] == 0 and rec["telematics"]["state"] == "Idle"
    rec, _ = run(e, t, 1.0)                              # the rebuilt gateway accepts the rebuilt ECU's frames
    assert {r["verdict"] for r in rec["can"] if r["id"] in ("0x120", "0x121")} == {"OK"}


def test_ecu_hang_warns_in_normal_driving_and_gateway_finishes_an_mrm():
    e = DemoEngine()
    _, t = run(e, 100.0, 1.0)
    e.submit("fault", "ecu_hang")
    rec, t = run(e, t, 3.0)
    assert rec["mrm"]["state"] == "ECU_FAILED" and rec["decision"] is None
    assert rec["ecu"]["compute_ms"] is None and rec["inputs"]["hr_bpm"] is None   # a failed ECU publishes nothing
    v = rec["vehicle"]
    assert v["ecu_fault"] and not v["hazards"] and v["decel"] == 0.0 and not v["fail_operational"]
    e.submit("fault", "ecu_hang")                        # releasing the button does not revive a latched ECU
    rec, t = run(e, t, 0.5)
    assert rec["mrm"]["state"] == "ECU_FAILED" and "ecu_hang" in rec["provenance"]["injected"]

    e.submit("reset")
    rec, t = run(e, t, 1.0)
    e.submit("event", "seizure")
    while rec["vehicle"]["phase"] < 2:
        rec, t = run(e, t, 0.1)
    e.submit("fault", "ecu_hang")
    rec, t = run(e, t, 40.0)
    v = rec["vehicle"]
    assert v["fail_operational"] and v["hazards"] and v["epb"] and v["speed_kmh"] == 0.0


def test_corroboration_is_reported_for_the_class_on_screen():
    e = DemoEngine()
    _, t = run(e, 100.0, 1.0)
    e.submit("event", "seizure")
    rec, t = run(e, t, 8.0)
    d = rec["decision"]
    assert d["shown_class"] in ("Seizure", "Syncope")
    for c, sensors in d["corroborating_by_class"].items():
        strong = {b for b, llr in d["branch_llr"].items() if llr[c] >= 1.0}
        assert set(sensors) == {{"cardiac": "camera", "vision": "camera", "motion": "imu", "posture": "seat"}[b]
                                for b in strong}


def test_script_plays_in_order_and_cues_follow_phases():
    e = DemoEngine()
    r = DemoRunner(e)
    r.submit("script", "syncope")
    t0 = r._script_t0
    r._play_script(t0 + SCRIPT[-1][0] - 0.01)
    assert r._script_next == len(SCRIPT) - 1 and e.state.event is None
    r._play_script(t0 + SCRIPT[-1][0])
    e.step(t0)
    assert e.state.event == "syncope"
    assert r.cue == SCRIPT[-1][3]
    assert set(PHASE_CUES) == {"PHASE_1_PRE_ALERT", "PHASE_2_ESCALATION", "PHASE_3_ACTIVE_MRM", "PHASE_4_STANDSTILL"}
    r.submit("reset")
    assert r._script_t0 is None and r.cue == "Ready"


def test_server_page_socket_and_command_filter():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from cabinguard.demo.server import create_app

    e = DemoEngine()
    runner = DemoRunner(e)
    runner.latest = e.step(100.0)
    client = TestClient(create_app(runner))
    page = client.get("/")
    assert page.status_code == 200 and "app.js" in page.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/video.mjpg").status_code == 404              # no camera attached
    with client.websocket_connect("/ws") as ws:
        assert json.loads(ws.receive_text())["k"] == 1
        ws.send_text(json.dumps({"cmd": "fault", "arg": "blind"}))
        ws.send_text(json.dumps({"cmd": "shutdown"}))                 # not in ALLOWED: dropped
        ws.send_text(json.dumps({"cmd": "event", "arg": ["seizure"]}))  # non-string argument: dropped
        ws.send_text(json.dumps(["event", "seizure"]))                  # not an object: dropped
        ws.send_text(json.dumps({"cmd": "event", "arg": "seizure"}))
    cmds = []
    while not e.commands.empty():
        cmds.append(e.commands.get_nowait())
    assert [(c.name, c.arg) for c in cmds] == [("fault", "blind"), ("event", "seizure")]


def test_demo_seizure_ends_and_simulator_default_is_unchanged():
    """The demo seizure stops convulsing; without ``seizure_s`` the paper's scenario is bit-identical."""
    from cabinguard.simulator import EVENT_ONSET_S, MultimodalSensorSimulator, ScenarioType
    sz = ScenarioType.EPILEPTIC_SEIZURE
    a = list(MultimodalSensorSimulator(sz, 40, 3))
    b = list(MultimodalSensorSimulator(sz, 40, 3, seizure_s=None))
    assert all(x.pitch_deg == y.pitch_deg and (x.imu_window_g == y.imu_window_g).all() for x, y in zip(a, b))
    c = list(MultimodalSensorSimulator(sz, 90, 3, seizure_s=30))
    late = [s for s in c if s.t > EVENT_ONSET_S + 36]          # 30 s seizure, 3 s settling, 2 s IMU window
    assert late and all(s.grip == "DISENGAGED" and s.steering_torque_nm < 1.0 for s in late)
    assert max(float(abs(s.imu_window_g - s.imu_window_g.mean(0)).max()) for s in late) < 0.15   # road vibration only
    assert all(s.truth == "Seizure" for s in late)


def test_wire_tap_bus_labels_arrivals_by_sender_and_feeds_the_gateway_in_arrival_order():
    from cabinguard.demo.engine import WireTapBus

    class Wire:                                    # what one node sends, the other receives
        def __init__(self):
            self.q = []

        def send(self, arb, data):
            self.q.append((arb, bytes(data)))

        def drain(self):
            out, self.q = self.q, []
            return out

    wire = Wire()
    wire.send(0x7FF, b"old")                       # on the wire before the session: dropped
    bus = WireTapBus(tx=wire, rx=wire)
    bus.send(0x121, b"\x01" * 8)
    bus.send(0x120, b"\x02" * 8, "ATTACKER")
    wire.send(0x120, b"\x03" * 8)                  # a frame no one here sent
    rows = bus.settle(timeout=0.01)
    assert [s for _, _, s in rows] == ["ECU", "ATTACKER", "BUS (other node)"]
    assert bus.drain() == [(0x121, b"\x01" * 8), (0x120, b"\x02" * 8), (0x120, b"\x03" * 8)]
    assert bus.drain() == []


class KnobNode:
    """Stands in for the ESP32 sensor node: upright seat, normal grip, a steering knob set by the test."""

    def __init__(self):
        self.torque_nm = 0.0

    def fill(self, snap):
        snap.imu_t = snap.seat_t = snap.t
        snap.imu_window_g = np.tile([0.0, 0.0, 1.0], (50, 1))
        snap.fsr_pressure, snap.grip, snap.steering_torque_nm = 0.85, "ACTIVE", self.torque_nm


def test_seat_and_wheel_are_separate_channels():
    e = DemoEngine(node=KnobNode())
    e.submit("mode", "seat:sim")
    rec, _ = run(e, 100.0, 0.5)
    ch = rec["provenance"]["channels"]
    assert ch["seat"]["class"] == "SYNTHETIC" and ch["wheel"]["class"] == "LIVE"


def test_live_mimic_survives_reset_and_keeps_live_channels_live():
    e = DemoEngine(node=KnobNode())
    e.submit("staged", "on")
    rec, t = run(e, 100.0, 0.5)
    e.submit("reset")                                  # Esc between takes must not drop Live mimic
    rec, t = run(e, t, 0.5)
    e.submit("event", "seizure")
    rec, t = run(e, t, 0.5)
    assert rec["event"]["staged"]
    ch = rec["provenance"]["channels"]
    assert ch["seat"]["class"] == "LIVE" and ch["wheel"]["class"] == "LIVE"


def test_live_steering_knob_steers_the_car_within_the_road():
    node = KnobNode()
    e = DemoEngine(node=node)
    rec, t = run(e, 100.0, 2.0)
    assert rec["vehicle"]["lateral_m"] == 0.0          # knob at centre: the car holds its lane
    node.torque_nm = -5.0                              # to the right
    rec, t = run(e, t, 2.0)
    assert rec["vehicle"]["lateral_m"] < -1.0
    rec, t = run(e, t, 20.0)
    assert rec["vehicle"]["lateral_m"] >= -7.8         # stops at the shoulder's outer edge
    node.torque_nm = 5.0                               # back to the left
    rec, t = run(e, t, 20.0)
    assert 0.0 < rec["vehicle"]["lateral_m"] <= 0.8    # stops at the left road edge


class NoFaceCamera:
    """A webcam running with nobody in the picture: the camera channel counts as lost."""

    def fill(self, snap):
        snap.camera_t, snap.face_detected, snap.optical_snr_db = snap.t, False, -30.0
        snap.ear = snap.pitch_deg = None
        snap.new_beats = []


class ShakeNode(KnobNode):
    """KnobNode whose headrest can shake (clonic jerks) and whose rim grip the test sets."""

    def __init__(self):
        super().__init__()
        self.shake, self.rng = False, np.random.default_rng(3)

    def fill(self, snap):
        super().fill(snap)
        w = np.tile([0.0, 0.0, 1.0], (200, 1)) + self.rng.normal(0, 0.003, (200, 3))
        if self.shake:
            w += clonic_waveform(2.0, 100.0, 0.6, 0.12, 0.0, self.rng)
            snap.grip = "CLENCHED"
        snap.imu_window_g = w


def test_unresponsive_ecall_is_followed_by_the_confirmed_cause():
    node = ShakeNode()
    e = DemoEngine(camera=NoFaceCamera(), node=node)
    rec, t = run(e, 100.0, 16.0)                      # out of the picture, knob untouched: unresponsive path
    assert rec["mrm"]["state"] != "NORMAL" and rec["mrm"]["etiology"] == "Unknown"
    assert [m.etiology for m in e.vehicle.received_mec] == ["Unspecified"]
    node.shake = True                                 # the seizure shows on the headrest and the rim
    rec, t = run(e, t, 15.0)
    assert rec["mrm"]["etiology"] == "Seizure"
    assert [m.etiology for m in e.vehicle.received_mec] == ["Unspecified", "Seizure"]


class LateCamera:
    """A webcam whose frames arrive too late (a slow or overloaded PC): face found, but stale."""

    frames = 0

    def fill(self, snap):
        self.frames += 1
        snap.camera_t, snap.face_detected, snap.optical_snr_db = snap.t - 0.6, True, 10.0
        snap.ear, snap.pitch_deg, snap.new_beats = 0.3, 0.0, []


def test_lost_camera_chip_says_why():
    rec, _ = run(DemoEngine(camera=NoFaceCamera()), 100.0, 1.0)
    assert not rec["health"]["camera"] and rec["health"]["camera_why"].startswith("no face found")
    rec, _ = run(DemoEngine(camera=LateCamera()), 100.0, 1.0)
    assert not rec["health"]["camera"] and rec["health"]["camera_why"].startswith("last frame 600 ms old")
    rec, _ = run(DemoEngine(), 100.0, 1.0)               # no live camera: nothing to explain
    assert rec["health"]["camera_why"] is None
