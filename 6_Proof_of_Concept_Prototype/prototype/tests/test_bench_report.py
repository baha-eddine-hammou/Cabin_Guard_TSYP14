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


def test_bench_report_counts_events_attacks_false_alerts_and_timing(tmp_path):
    session = tmp_path / "session.jsonl"
    _record(session)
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
    assert r["attacks"]["accepted"] == []
    assert r["ecall"] and r["ecall"][0]["psap"] == "simulated"
    assert r["cycle_ms"]["n"] > 1500 and r["cycle_ms"]["median"] < 100
    assert r["by_class"]["LIVE"]["normal_hours"] == 0                  # nothing live: no bench numbers claimed
    out = tmp_path / "report.json"
    bench_report.Path(out).write_text(json.dumps(r))
    assert json.loads(out.read_text())["sessions"][0]["runs"] == 3
    assert r["ecu_failed_runs"] == 1
