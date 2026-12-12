"""Phase 2 bench numbers from recorded dashboard sessions.

    python run_jury_demo.py ... --record              # every session -> data/demo_sessions/<time>.jsonl
    python experiments/bench_report.py                # all sessions -> results/bench_report.json
    python experiments/bench_report.py data/demo_sessions/20261204-101500.jsonl

Every cycle is classed by where its inputs came from (the dashboard computes it):
LIVE when the face, headrest and seat channels all came from devices, SYNTHETIC
when all four came from the scenario simulator, MIXED otherwise. Numbers are
reported per class and never pooled across classes: only LIVE rows are bench
measurements; SYNTHETIC rows exercise the software.

An event starts when the operator presses S or Y. In live-mimic mode (M) the
key marks the onset of an actor's mimic and the channels stay live; otherwise
the scenario simulator supplies the event's signals (SYNTHETIC).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cabinguard.paths import DATA  # noqa: E402

RESULTS = Path(__file__).resolve().parents[1] / "results"
HORIZON_S = 90.0                  # an event not alerted within this long counts as missed
PHASES = ["NORMAL", "PHASE_1_PRE_ALERT", "PHASE_2_ESCALATION", "PHASE_3_ACTIVE_MRM", "PHASE_4_STANDSTILL"]
ATTACK_SENDERS = ("ATTACKER", "ECU (compromised)")   # the frames the operator's attack keys inject
ECU_FAILED = "ECU_FAILED"          # the dashboard's state while the ECU is failed silent (operator key H)


def cycle_class(rec: dict) -> str:
    ch = rec["provenance"]["channels"]
    if all(ch[c]["class"] == "LIVE" for c in ("face", "imu", "seat")):
        return "LIVE"
    if all(v["class"] == "SYNTHETIC" for v in ch.values()):
        return "SYNTHETIC"
    return "MIXED"


def load(path: Path) -> tuple[dict, list[dict]]:
    header, recs = {}, []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:   # the last line of a session stopped mid-write
            continue
        if "session" in d:
            header = d
        else:
            recs.append(d)
    return header, recs


def split_runs(recs: list[dict]) -> list[list[dict]]:
    """A dashboard reset restarts the cycle counter: each run is analysed on its own."""
    runs, cur = [], []
    for r in recs:
        if cur and r["k"] <= cur[-1]["k"]:
            runs.append(cur)
            cur = []
        cur.append(r)
    return runs + ([cur] if cur else [])


def analyse_run(run: list[dict]) -> dict:
    dt = 0.1
    out = {"normal_s": Counter(), "alerts": Counter(), "stops": Counter(), "events": [], "attack": Counter(),
           "attack_accepted": [], "compute_ms": [], "overruns": 0, "ecall": [], "bus": set(), "comms": set(),
           "ecu_failed": False, "foreign": Counter(), "false_alert_detail": [], "attack_by_kind": defaultdict(Counter)}
    onset_t = kind = ev_class = None
    staged = False
    t_alert = t_takeover = t_stop = None
    t_ecall_req = None
    queued = False                    # the emergency message waited in the queue (every bearer failed) before delivery
    pre_onset_alert = False
    prev_state = "NORMAL"
    for r in run:
        t, state, cls = r["t"], r["mrm"]["state"], cycle_class(r)
        out["bus"].add(r["provenance"]["bus"])
        out["comms"].add(r["provenance"]["comms"])
        if r["ecu"]["compute_ms"] is not None:
            out["compute_ms"].append(r["ecu"]["compute_ms"])
        out["overruns"] = max(out["overruns"], r["ecu"]["overruns"])
        ev = r["event"]
        if ev["kind"] and kind is None:                        # the operator pressed S or Y
            kind, onset_t, staged = ev["kind"], t + (ev["onset_in_s"] or 0.0), ev.get("staged", False)
        if kind and ev_class is None and onset_t is not None and t >= onset_t:
            ev_class = cls                                     # class of the inputs at the onset
        injected = r["provenance"]["injected"]
        if kind is None and not injected and state == "NORMAL" and prev_state == "NORMAL":
            out["normal_s"][cls] += dt
        if prev_state == "NORMAL" and state == "PHASE_1_PRE_ALERT":
            if kind is None or (onset_t is not None and t < onset_t):
                out["alerts"][cls] += 1                        # no event, or before its onset: a false alert
                pre_onset_alert |= kind is not None
                u = r.get("unresponsive") or {}
                out["false_alert_detail"].append({
                    "t": round(t, 1), "class": cls,
                    # the unresponsive-driver path alerts without medical evidence (a sensor lost, no steering)
                    "cause": "unresponsive driver (no steering input, a sensor lost)"
                             if u.get("idle_s", 0) >= u.get("needed_s", float("inf")) else "detection",
                    "sensors_lost": sorted(k for k, ok in (r.get("health") or {}).items() if not ok),
                    "injected": r["provenance"]["injected"]})
            elif t_alert is None:
                t_alert = t
        if state == "PHASE_3_ACTIVE_MRM" and prev_state != state:
            if kind is None or (onset_t is not None and t < onset_t):
                out["stops"][cls] += 1
            elif t_takeover is None:
                t_takeover = t
        if state == "PHASE_4_STANDSTILL" and t_stop is None and kind:
            t_stop = t
        for row in r["can"]:
            if row["sender"] not in ATTACK_SENDERS:
                if row["sender"] not in ("ECU", "Telematics"):
                    # a frame the dashboard did not match to its own sends: kept apart, not an attack
                    out["foreign"][row["verdict"]] += 1
                continue
            out["attack"][row["verdict"]] += 1
            # the key the operator pressed (a replayed frame is rejected by its MAC: only 8 freshness bits travel)
            attack_kind = next((x.split(":", 1)[1] for x in injected if x.startswith("attack:")), "unlabelled")
            out["attack_by_kind"][attack_kind][row["verdict"]] += 1
            if row["verdict"] == "OK":
                out["attack_accepted"].append((t, row["sender"], row["signals"]))
        tm = r["telematics"]
        out["ecu_failed"] |= state == ECU_FAILED
        if state in PHASES and PHASES.index(state) >= 2 and t_ecall_req is None:
            t_ecall_req = t
        queued |= tm["state"] == "Queued"
        if tm["state"] == "Acknowledged" and t_ecall_req is not None and not out["ecall"]:
            bearer = next((b for _, b, ok in reversed(tm["bearer_log"]) if ok), None)
            out["ecall"].append({"delivered_after_s": round(t - t_ecall_req, 1), "bearer": bearer,
                                 "attempts": tm["attempts"], "psap": tm.get("psap", "simulated"),
                                 "failed_attempts": sum(not ok for _, _, ok in tm["bearer_log"]), "queued": queued})
        prev_state = state
    if kind:
        out["events"].append({
            "kind": kind, "class": ev_class or "unknown", "live_mimic": staged,
            "alert_s": None if t_alert is None else round(t_alert - onset_t, 1),
            "takeover_s": None if t_takeover is None else round(t_takeover - onset_t, 1),
            "standstill_s": None if t_stop is None else round(t_stop - onset_t, 1),
            "detected": t_alert is not None and t_alert - onset_t <= HORIZON_S,
            "confirmed_as": run[-1]["mrm"]["etiology"],
            "alerted_before_onset": pre_onset_alert,
        })
    return out


def report(paths: list[Path]) -> dict:
    tot = {"normal_h": defaultdict(float), "false_alerts": Counter(), "false_stops": Counter(), "events": [],
           "attack": Counter(), "attack_accepted": [], "compute_ms": [], "overruns": 0, "ecall": [],
           "bus": set(), "comms": set(), "ecu_failed_runs": 0,
           "foreign": Counter(), "false_alert_detail": [], "attack_by_kind": defaultdict(Counter)}
    sessions = []
    for p in paths:
        header, recs = load(p)
        runs = split_runs(recs)
        sessions.append({"file": p.name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()[:16], "cycles": len(recs),
                         "runs": len(runs), "git": header.get("session", {}).get("git"),
                         "key": header.get("session", {}).get("key")})
        for run in runs:
            a = analyse_run(run)
            for c, s in a["normal_s"].items():
                tot["normal_h"][c] += s / 3600
            tot["false_alerts"].update(a["alerts"])
            tot["false_stops"].update(a["stops"])
            tot["events"] += a["events"]
            tot["attack"].update(a["attack"])
            for k, c in a["attack_by_kind"].items():
                tot["attack_by_kind"][k].update(c)
            tot["foreign"].update(a["foreign"])
            tot["false_alert_detail"] += a["false_alert_detail"]
            tot["attack_accepted"] += a["attack_accepted"]
            tot["compute_ms"] += a["compute_ms"]
            tot["overruns"] = max(tot["overruns"], a["overruns"])
            tot["ecall"] += a["ecall"]
            tot["bus"] |= a["bus"]
            tot["comms"] |= a["comms"]
            tot["ecu_failed_runs"] += a["ecu_failed"]

    def per_class_events(cls):
        ev = [e for e in tot["events"] if e["class"] == cls]
        out = {}
        for kind in sorted({e["kind"] for e in ev}):
            k = [e for e in ev if e["kind"] == kind]
            lat = [e["alert_s"] for e in k if e["detected"]]
            out[kind] = {"n": len(k), "detected": sum(e["detected"] for e in k),
                         "correct_cause": sum(e["confirmed_as"].lower() == kind for e in k),
                         "alerted_before_onset": sum(e["alerted_before_onset"] for e in k),
                         "median_alert_s": None if not lat else float(np.median(lat)),
                         "median_takeover_s": None if not [e for e in k if e["takeover_s"] is not None] else
                         float(np.median([e["takeover_s"] for e in k if e["takeover_s"] is not None]))}
        return out

    ms = np.asarray(tot["compute_ms"], float)
    rejected = sum(v for k, v in tot["attack"].items() if k != "OK")
    by_class = {}
    for cls in ("LIVE", "MIXED", "SYNTHETIC"):
        h = tot["normal_h"].get(cls, 0.0)
        by_class[cls] = {
            "normal_hours": round(h, 3),
            "false_alerts": tot["false_alerts"].get(cls, 0), "false_stops": tot["false_stops"].get(cls, 0),
            "false_alerts_per_h": None if h == 0 else round(tot["false_alerts"].get(cls, 0) / h, 2),
            "events": per_class_events(cls)}
    return {
        "evidence": "bench sessions recorded by run_jury_demo.py; LIVE rows are bench measurements, SYNTHETIC rows "
                    "exercise the software with simulated signals, MIXED rows combine both and are not bench evidence",
        "sessions": sessions, "bus": sorted(tot["bus"]), "comms": sorted(tot["comms"]),
        "by_class": by_class,
        "events": tot["events"],
        "false_alert_detail": tot["false_alert_detail"],
        "attacks": {"frames": int(sum(tot["attack"].values())), "rejected": int(rejected),
                    "by_verdict": dict(tot["attack"]), "accepted": tot["attack_accepted"],
                    "by_kind": {k: dict(c) for k, c in sorted(tot["attack_by_kind"].items())}},
        "unmatched_frames": {"note": "received on the bus but not matched to a frame this dashboard sent "
                                     "(e.g. genuine frames delivered late in a burst); not attack frames",
                             "by_verdict": dict(tot["foreign"])},
        "ecall": tot["ecall"],
        "ecu_failed_runs": tot["ecu_failed_runs"],
        "cycle_ms": None if ms.size == 0 else {"n": int(ms.size), "median": round(float(np.median(ms)), 2),
                                               "p99": round(float(np.percentile(ms, 99)), 2),
                                               "max": round(float(ms.max()), 2), "deadline": 100,
                                               "max_overruns": tot["overruns"]},
    }


def print_summary(r: dict) -> None:
    print(f"sessions: {len(r['sessions'])}   bus: {'; '.join(r['bus'])}   emergency link: {'; '.join(r['comms'])}")
    for cls, c in r["by_class"].items():
        if c["normal_hours"] == 0 and not c["events"]:
            continue
        print(f"\n[{cls}]  normal driving {c['normal_hours'] * 60:.1f} min: false alerts {c['false_alerts']}, "
              f"false stops {c['false_stops']}" + (f" ({c['false_alerts_per_h']}/h)" if c["false_alerts_per_h"] is not None else ""))
        for kind, e in c["events"].items():
            print(f"   {kind}: detected {e['detected']}/{e['n']}, cause correct {e['correct_cause']}/{e['n']}, "
                  f"median alert {e['median_alert_s']} s, takeover {e['median_takeover_s']} s after onset, "
                  f"alerted before onset {e['alerted_before_onset']}")
    for fa in r["false_alert_detail"]:
        print(f"   false alert at {fa['t']} s [{fa['class']}]: {fa['cause']}; sensors lost {fa['sensors_lost'] or 'none'}"
              + (f"; injected {fa['injected']}" if fa["injected"] else ""))
    a = r["attacks"]
    if a["frames"]:
        print(f"\nattack frames on the bus: {a['frames']}, rejected {a['rejected']} ({a['by_verdict']}), "
              f"accepted {len(a['accepted'])}")
        for k, c in a["by_kind"].items():
            print(f"   {k}: {sum(c.values())} frames, {c}")
    u = r["unmatched_frames"]["by_verdict"]
    if u:
        print(f"frames on the bus not matched to this dashboard's sends (not attacks): {sum(u.values())} {u}")
    for e in r["ecall"]:
        print(f"emergency message: acknowledged {e['delivered_after_s']} s after the request, via {e['bearer']} "
              f"({e['psap']} centre, {e['failed_attempts']} failed attempts"
              + (", queued during an outage first)" if e["queued"] else ")"))
    if r["ecu_failed_runs"]:
        print(f"runs with the ECU failed silent (operator key H): {r['ecu_failed_runs']}")
    if r["cycle_ms"]:
        c = r["cycle_ms"]
        print(f"ECU cycle: median {c['median']} ms, p99 {c['p99']} ms, max {c['max']} ms of {c['deadline']} ms "
              f"({c['n']} cycles, overruns {c['max_overruns']})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("sessions", nargs="*", help="session files (default: all in data/demo_sessions/)")
    ap.add_argument("--out", default=str(RESULTS / "bench_report.json"))
    args = ap.parse_args()
    paths = [Path(p) for p in args.sessions] or sorted((DATA / "demo_sessions").glob("*.jsonl"))
    if not paths:
        raise SystemExit("no sessions: record some with  python run_jury_demo.py ... --record")
    r = report(paths)
    Path(args.out).write_text(json.dumps(r, indent=2))
    print_summary(r)
    print(f"\nwritten to {args.out}")


if __name__ == "__main__":
    main()
