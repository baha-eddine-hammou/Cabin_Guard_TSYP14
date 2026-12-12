"""The unresponsive-driver stop path and the cause-specific responses (synthetic scenarios)."""
from types import SimpleNamespace

import pytest

from cabinguard import config
from cabinguard.can_messages import MRMCommand, MRMCommandTx
from cabinguard.emergency_link import EMS_GUIDANCE, ems_guidance
from cabinguard.pipeline import run_scenario
from cabinguard.safety_controller import MRMState, UnresponsiveDriverMonitor, VehicleSafetyController
from cabinguard.simulator import EVENT_ONSET_S, MultimodalSensorSimulator, ScenarioType
from cabinguard.vehicle_gateway import VehicleGateway

KEY = bytes(range(16))


def _f(torque=0.0, seat_ok=True, brake=False):
    return SimpleNamespace(steering_torque_nm=torque, seat_ok=seat_ok, brake_pedal=brake)


def _cycles(m, n, **kw):
    out = False
    for _ in range(n):
        out = m.update(_f(**{k: v for k, v in kw.items() if k != "level"}), kw.get("level", 1), 27.0)
    return out


def test_unresponsive_monitor_fires_only_with_a_sensor_lost_and_no_steering_input():
    n = int(round(config.UNRESPONSIVE_S / config.FUSION_DT))
    assert _cycles(UnresponsiveDriverMonitor(), n, level=1)                 # camera lost, wheel still: fires at 10 s
    assert not _cycles(UnresponsiveDriverMonitor(), n - 1, level=1)         # not before
    assert not _cycles(UnresponsiveDriverMonitor(), 3 * n, level=0)         # all sensors: detection decides alone
    assert _cycles(UnresponsiveDriverMonitor(), n, level=2)                 # IMU lost: fires too
    assert not _cycles(UnresponsiveDriverMonitor(), 3 * n, level=3)         # one sensor left: no MRM may start
    assert not _cycles(UnresponsiveDriverMonitor(), 3 * n, level=1, seat_ok=False)   # no steering channel: cannot judge
    m = UnresponsiveDriverMonitor()
    assert not any(m.update(_f(), 1, 0.0) for _ in range(3 * n))            # stopped vehicle: not active
    m = UnresponsiveDriverMonitor()
    for k in range(3 * n):                                                  # small corrections reset the timer
        assert not m.update(_f(torque=0.2 * (k % 2)), 1, 27.0)
    m = UnresponsiveDriverMonitor()
    for _ in range(3 * n):
        assert not m.update(_f(brake=True), 1, 27.0)                        # the brake is input too


def test_detection_names_the_cause_of_an_unresponsive_stop():
    c = VehicleSafetyController()
    c.step(True, "Unknown", 0.0, False)
    assert c.state == MRMState.PHASE_1_PRE_ALERT and c.confirmed_etiology == "Unknown"
    c.step(True, "Syncope", 0.0, False)
    assert c.confirmed_etiology == "Syncope"
    c.step(True, "Seizure", 0.0, False)                                     # a named cause is never replaced
    assert c.confirmed_etiology == "Syncope"


def _without_camera(sim):
    for s in sim:
        s.camera_t, s.face_detected, s.ear, s.pitch_deg, s.new_beats = None, False, None, None, []
        yield s


def _first(res, state):
    return next((r.t for r in res.records if r.mrm_state == state), None)


def test_syncope_with_the_camera_lost_now_stops_the_car():
    """Detection alone cannot confirm it (the seat is the only sensor that sees it); the driver check can."""
    r = run_scenario(_without_camera(MultimodalSensorSimulator(ScenarioType.CARDIAC_SYNCOPE, 70, seed=2)))
    t1 = _first(r, "PHASE_1_PRE_ALERT")
    assert t1 is not None and t1 - EVENT_ONSET_S < 25.0
    assert _first(r, "PHASE_3_ACTIVE_MRM") == pytest.approx(t1 + config.PHASE_3_START_S, abs=0.11)
    assert r.ecu.controller.confirmed_etiology == "Unknown"
    assert [m.etiology for m in r.vehicle.received_mec] == ["Unspecified"]
    assert any("unresponsive path" in line for line in r.ecu.watchdog.security_log)


def test_normal_driving_with_the_camera_lost_raises_no_alert():
    r = run_scenario(_without_camera(MultimodalSensorSimulator(ScenarioType.NORMAL_DRIVING, 240, seed=3)))
    assert {x.mrm_state for x in r.records} == {"NORMAL"}


def test_gateway_cuts_the_throttle_for_a_seizure_only():
    for etiology, cut in (("Seizure", True), ("Syncope", False)):
        tx, gw = MRMCommandTx(KEY), VehicleGateway(KEY)
        gw.receive(0.0, 0x120, tx.frame(MRMCommand(phase=0)))
        gw.receive(0.1, 0x120, tx.frame(MRMCommand(phase=1, active=True, etiology=etiology)))
        assert gw.state.throttle_cut is cut
        gw.receive(0.2, 0x120, tx.frame(MRMCommand(phase=0)), driver_override=True)    # driver cancels
        assert gw.state.throttle_cut is False


def test_seizure_vehicle_coasts_before_braking_while_a_syncope_holds_speed():
    """Alert to full braking: a seizure coasts from the alert (throttle cut), a syncope holds speed
    until the gentle Phase 2 braking."""
    speeds = {}
    for kind in (ScenarioType.EPILEPTIC_SEIZURE, ScenarioType.CARDIAC_SYNCOPE):
        r = run_scenario(MultimodalSensorSimulator(kind, 60, seed=1))
        t1, t3 = _first(r, "PHASE_1_PRE_ALERT"), _first(r, "PHASE_3_ACTIVE_MRM")
        v = lambda t: next(x.speed_kmh for x in r.records if x.t >= t)
        speeds[kind] = v(t1) - v(t3)
    braking = -config.PHASE_2_DECEL_MSS * (config.PHASE_3_START_S - config.PHASE_2_BRAKE_S) * 3.6
    coasting = -config.THROTTLE_CUT_COAST_MSS * config.PHASE_2_BRAKE_S * 3.6
    assert speeds[ScenarioType.CARDIAC_SYNCOPE] == pytest.approx(braking, abs=0.8)          # 3.6 km/h
    assert speeds[ScenarioType.EPILEPTIC_SEIZURE] == pytest.approx(braking + coasting, abs=0.8)   # + 5.8 km/h


def test_phase_2_warns_with_hazards_before_it_brakes():
    r = run_scenario(MultimodalSensorSimulator(ScenarioType.CARDIAC_SYNCOPE, 70, seed=1))
    t1 = _first(r, "PHASE_1_PRE_ALERT")
    rel = [(round(x.t - t1, 1), x.mrm_state, x.speed_kmh) for x in r.records if x.t >= t1]
    first = lambda s: next(t for t, st, _ in rel if st == s)
    assert first("PHASE_2_ESCALATION") == pytest.approx(config.PHASE_1_DURATION_S, abs=0.11)
    assert first("PHASE_3_ACTIVE_MRM") == pytest.approx(config.PHASE_3_START_S, abs=0.11)
    v = dict((t, sp) for t, _, sp in rel)
    # the phase timer counts the alert's own cycle, so each step lands one 0.1 s cycle early
    assert v[round(config.PHASE_2_BRAKE_S - 0.2, 1)] == pytest.approx(v[0.0], abs=0.1)   # hazards only until 4 s
    assert v[round(config.PHASE_3_START_S, 1)] < v[0.0] - 3.0                       # then -1 m/s2 in the lane
    t4 = first("PHASE_4_STANDSTILL")
    assert t4 < config.PHASE_3_START_S + 10.0 and rel[-1][2] == 0.0                # stopped about 14 s after the alert


def test_dispatcher_guidance_follows_the_cause():
    assert "defibrillator" in ems_guidance("Syncope")
    assert "airway" in ems_guidance("Seizure")
    assert ems_guidance("Unspecified") == ems_guidance("anything else") == EMS_GUIDANCE["Unspecified"]


def test_slow_steering_counts_as_input_and_a_constant_offset_does_not():
    n = int(round(config.UNRESPONSIVE_S / config.FUSION_DT))
    m = UnresponsiveDriverMonitor()
    assert not any(m.update(_f(torque=0.02 * k), 1, 27.0) for k in range(3 * n))       # slow turn: 0.2 Nm/s
    m = UnresponsiveDriverMonitor()
    assert any(m.update(_f(torque=2.1), 1, 27.0) for _ in range(n))                     # frozen at 2.1 Nm: idle


def test_blinded_camera_with_an_awake_driver_does_not_stop_the_car():
    from cabinguard.demo.engine import DemoEngine
    e, t = DemoEngine(), 100.0
    for _ in range(50):
        t += 0.1
        e.step(t)
    e.submit("fault", "blind")
    states = set()
    for _ in range(400):
        t += 0.1
        states.add(e.step(t)["mrm"]["state"])
    assert states == {"NORMAL"}
