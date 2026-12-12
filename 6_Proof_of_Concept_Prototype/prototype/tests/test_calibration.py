"""Bench calibration: from recorded poses to the values the detector expects."""
import numpy as np
import pytest

from cabinguard.calibration import SEAT_SLUMPED, SEAT_UPRIGHT, BenchCalibration, compute_calibration


def _pose(seat, rim, steer, touch, n=50, g=(0.0, 0.05, 0.99), imu_errors=0):
    rng = np.random.default_rng(seat)
    steer = steer if isinstance(steer, list) else [steer] * n
    return {"seat": list(seat + rng.normal(0, 15, n)), "rim": list(rim + rng.normal(0, 15, n)), "steer": steer,
            "acc_g": [g] * n, "imu_errors": imu_errors, "touch_raw": [touch] * 10}


def good_poses():
    return {"empty": _pose(300, 150, 2010, (62, 58)), "upright": _pose(2600, 1200, 2012, (12, 15)),
            "slump": _pose(700, 200, 2015, (61, 59)), "clench": _pose(2550, 3600, 2011, (10, 13)),
            "steer": _pose(2600, 1200, list(np.linspace(200, 3900, 50)), (12, 15))}


def test_well_separated_poses_map_onto_the_detector_conventions():
    cal = compute_calibration(good_poses())
    assert cal.warnings == []
    assert cal.fsr_pressure(cal.seat_upright_adc) == pytest.approx(SEAT_UPRIGHT)
    assert cal.fsr_pressure(cal.seat_slump_adc) == pytest.approx(SEAT_SLUMPED)
    assert cal.fsr_pressure(0) == 0.0 and cal.fsr_pressure(4095) == 1.0           # clipped
    assert 1200 + 0.5 * 2400 < cal.clench_adc < 3600                               # between grip and squeeze
    assert cal.grip(3, 1250) == "ACTIVE" and cal.grip(0, 1250) == "DISENGAGED" and cal.grip(3, 3500) == "CLENCHED"
    assert cal.steer_nm(2010) == pytest.approx(0.0, abs=0.2) and cal.steer_nm(3900) > 9.0
    assert cal.touch_threshold == (37, 37)                                          # halfway, per pad


def test_weak_readings_keep_defaults_and_say_which_wire_to_check():
    p = good_poses()
    p["slump"] = _pose(2550, 200, 2015, (61, 59))           # seat FSR not under the back
    p["clench"] = _pose(2550, 1300, 2011, (10, 13))         # rim FSR not under the palm
    p["upright"]["touch_raw"] = [(60, 15)] * 10             # left pad not connected
    p["empty"]["acc_g"] = [(0.0, 0.0, 0.0)] * 50            # IMU reads nothing
    cal = compute_calibration(p)
    text = " ".join(cal.warnings)
    assert "seat sensor" in text and "rim sensor" in text and "left touch pad" in text and "headrest IMU" in text
    assert "right touch pad" not in text
    d = BenchCalibration()
    assert cal.seat_upright_adc == d.seat_upright_adc and cal.clench_adc == d.clench_adc
    assert cal.touch_threshold == (30, 37)


def test_calibration_file_round_trip(tmp_path):
    cal = compute_calibration(good_poses())
    back = BenchCalibration.load(cal.save(tmp_path / "cal.json"))
    assert back == cal


def test_sensor_node_applies_the_calibration():
    pytest.importorskip("serial")
    import time
    from cabinguard.hardware import SerialSensorNode, encode_node_frame
    from cabinguard.simulator import SensorSnapshot

    cal = compute_calibration(good_poses())
    node = SerialSensorNode("loop://", calibration=cal)
    node.ser.write(encode_node_frame(1, 10, (0, 0, 8192), int(cal.seat_slump_adc), 3700, 3, 2010))
    deadline = time.time() + 2
    while node.last is None and time.time() < deadline:
        time.sleep(0.01)
    snap = SensorSnapshot(t=0.0)
    node.fill(snap)
    node.close()
    assert snap.fsr_pressure == pytest.approx(SEAT_SLUMPED, abs=0.01)
    assert snap.grip == "CLENCHED" and abs(snap.steering_torque_nm) < 0.2
