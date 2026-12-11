"""experiments/bench_report.py on sessions recorded by the dashboard engine (synthetic inputs)."""
import importlib.util
import json
from pathlib import Path

from cabinguard.demo.engine import DemoEngine

spec = importlib.util.spec_from_file_location("bench_report", Path(__file__).resolve().parents[1] / "experiments" / "bench_report.py")
bench_report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench_report)


def _record(path: Path):
    e = DemoEngine(record_path=path)
    t = 100.0

    def run(seconds):
        nonlocal t
        for _ in range(int(round(seconds / 0.1))):
            t += 0.1
            e.step(t)

    run(60.0)                         # normal driving
    e.submit("attack", "forge")
    run(5.0)
    e.submit("attack", "replay")
    run(5.0)
    e.submit("event", "seizure")
    run(70.0)                         # through the stop
    e.submit("reset")
    run(30.0)                         # a second run after a reset
    e.submit("event", "syncope")
    run(60.0)
    e.submit("reset")
    run(5.0)
    e.submit("fault", "ecu_hang")     # a third run with the ECU failed silent
    run(5.0)
    e.close()
    with path.open("a", encoding="utf-8") as f:
        f.write('{"k": 1, "t": 0.')   # the dashboard stopped mid-write


def _add_unmatched_genuine_frame(path: Path):
    """A genuine frame that arrived late and was not matched to the dashboard's own sends."""
    lines = path.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        if line.startswith('{"k"') and '"can": [{' in line:
            d = json.loads(line)
            d["can"].append(dict(d["can"][0], sender="BUS (other node)", verdict="OK"))
            lines[i] = json.dumps(d)
            break
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_bench_report_counts_events_attacks_false_alerts_and_timing(tmp_path):
    session = tmp_path / "session.jsonl"
    _record(session)
    _add_unmatched_genuine_frame(session)
    r = bench_report.report([session])
    syn = r["by_class"]["SYNTHETIC"]
    assert syn["false_alerts"] == 0 and syn["false_stops"] == 0 and syn["normal_hours"] > 0.02
    ev = {e["kind"]: e for e in r["events"]}
    assert set(ev) == {"seizure", "syncope"} and all(e["class"] == "SYNTHETIC" for e in ev.values())
    assert ev["seizure"]["detected"] and ev["seizure"]["confirmed_as"] == "Seizure"
    assert 0 < ev["seizure"]["alert_s"] < ev["seizure"]["takeover_s"] < ev["seizure"]["standstill_s"]
    assert not ev["seizure"]["alerted_before_onset"]
    assert syn["events"]["seizure"]["detected"] == 1 and syn["events"]["syncope"]["n"] == 1
    assert r["attacks"]["frames"] >= 20 and r["attacks"]["rejected"] == r["attacks"]["frames"]
    assert r["attacks"]["accepted"] == []                               # the late genuine frame is no attack
    kinds = r["attacks"]["by_kind"]
    assert set(kinds) == {"forge", "replay"} and all("OK" not in c for c in kinds.values())
    assert set(kinds["replay"]) == {"MAC_FAIL"}       # rebuilt to a newer counter, so its MAC fails
    assert r["ecall"][0]["queued"] is False
    assert r["unmatched_frames"]["by_verdict"] == {"OK": 1}
    assert r["ecall"] and r["ecall"][0]["psap"] == "simulated"
    assert r["cycle_ms"]["n"] > 1500 and r["cycle_ms"]["median"] < 100
    assert r["by_class"]["LIVE"]["normal_hours"] == 0                  # nothing live: no bench numbers claimed
    out = tmp_path / "report.json"
    bench_report.Path(out).write_text(json.dumps(r))
    assert json.loads(out.read_text())["sessions"][0]["runs"] == 3
    assert r["ecu_failed_runs"] == 1


def _cycle(k, state, idle_s, camera_ok):
    live = {"class": "LIVE"}
    return {"k": k, "t": k * 0.1, "mrm": {"state": state, "etiology": "Unknown"},
            "provenance": {"channels": {c: live for c in ("pulse", "face", "imu", "seat", "wheel")},
                           "injected": [], "bus": "REAL CAN", "comms": "REAL IP"},
            "ecu": {"compute_ms": 5.0, "overruns": 0}, "event": {"kind": None, "onset_in_s": None},
            "can": [], "telematics": {"state": "Idle", "bearer_log": [], "attempts": 0},
            "unresponsive": {"idle_s": idle_s, "needed_s": 10.0},
            "health": {"camera": camera_ok, "imu": True, "seat": True}}


def test_bench_report_names_the_cause_of_a_false_alert():
    run = [_cycle(1, "NORMAL", 9.9, False), _cycle(2, "PHASE_1_PRE_ALERT", 10.0, False)]
    a = bench_report.analyse_run(run)
    assert a["alerts"]["LIVE"] == 1
    (fa,) = a["false_alert_detail"]
    assert fa["cause"].startswith("unresponsive driver") and fa["sensors_lost"] == ["camera"]
    run = [_cycle(1, "NORMAL", 0.0, True), _cycle(2, "PHASE_1_PRE_ALERT", 0.0, True)]
    assert bench_report.analyse_run(run)["false_alert_detail"][0]["cause"] == "detection"


def test_bench_report_flags_an_emergency_message_that_waited_out_an_outage():
    run = []
    for k, (state, tm) in enumerate([("NORMAL", "Idle"), ("PHASE_3_ACTIVE_MRM", "Sending"),
                                     ("PHASE_3_ACTIVE_MRM", "Queued"), ("PHASE_4_STANDSTILL", "Acknowledged")], 1):
        c = _cycle(k, state, 0.0, True)
        c["telematics"] = {"state": tm, "attempts": 4, "psap": "remote",
                           "bearer_log": [[0, "IP network", False]] * 4 + [[0, "sms", False]]
                           + ([[0, "IP network", True]] if tm == "Acknowledged" else [])}
        run.append(c)
    (e,) = bench_report.analyse_run(run)["ecall"]
    assert e["queued"] and e["failed_attempts"] == 5 and e["bearer"] == "IP network"
