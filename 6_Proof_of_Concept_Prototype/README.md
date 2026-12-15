# 6. Proof-of-Concept Prototype

A Python package that implements the whole chain, from sensor frames to
authenticated CAN commands and the emergency message, plus a live dashboard
that runs the same code for the jury.

**Demo video:** [`media/cabinguard_demo.mp4`](media/cabinguard_demo.mp4) (64 s): the scripted syncope run on synthetic signals, from cruising at 100 km/h through the forged-frame attack, the alert, the eCall and the manoeuvre to the stop on the hard shoulder.

![Prototype dashboard during the minimum risk manoeuvre of a scripted seizure on synthetic signals](figures/dashboard_full.png)

*The dashboard during the scripted seizure run, on synthetic signals (every
panel says where its data comes from): the vehicle braking and moving to the
hard shoulder, the cabin signals, the detection evidence, the CAN frames with
the gateway's verdicts (including forged frames rejected), and the sealed
emergency message received at the emergency centre. Regenerate it with
`python prototype/experiments/dashboard_figure.py`.*

## Layout

```
prototype/
  cabinguard/            package: features, fusion, watchdog, MRM controller,
                         SecOC CAN, gateway, eCall/MEC, simulator, hardware front ends
  cabinguard/demo/       jury dashboard: engine, runner, web server, static page
  experiments/realdata/  dataset extraction, branch training, fused evaluation
  experiments/           fault matrix, paper numbers, demo timing, dashboard figure
  experiments/colab/     Colab notebook and auxiliary dataset scripts
  models/                trained branch models and the MediaPipe face model
  results/               every number quoted in the paper
  tests/                 pytest suite
  run_demo.py            scenarios through the full pipeline
  run_realtime.py        10 Hz real-time ECU loop (simulated or hardware sensors, CAN)
  run_gateway.py         actuator-side gateway for the CAN bench
  run_jury_demo.py       the jury dashboard
  check_can_bus.py       test frames both ways between the two ESP32 CAN nodes
  carla_bridge.py        CARLA co-simulation bridge, for Phase 2
  cabinguard_mrm.dbc     CAN database, bit-exact with cabinguard/can_messages.py
```

## Quick start

Python 3.11 or newer, from the repository root:

```
pip install -e "6_Proof_of_Concept_Prototype/prototype[dev,demo]"   # add ,hardware for the webcam and the ESP32
cd 6_Proof_of_Concept_Prototype/prototype
python -m pytest -q
python run_demo.py                  # all scenarios
python run_demo.py --scenario seizure
python run_demo.py --scenario normal --attack forge
python run_realtime.py --scenario syncope --can virtual
```

## Jury dashboard

Runs the same ECU, gateway, SecOC, eCall and DENM code at 10 Hz on wall clock,
with every input switchable between the scenario simulator and live hardware.
It needs no GPU and no internet, and binds to 127.0.0.1 only.

```
python run_jury_demo.py                             # all synthetic; opens http://127.0.0.1:8765
python run_jury_demo.py --camera 0                  # live face channel from the laptop webcam
python run_jury_demo.py --camera 1 --serial COM5    # USB webcam and the ESP32 sensor node
python run_jury_demo.py --record                    # also writes every cycle to data/demo_sessions/*.jsonl
python run_jury_demo.py --camera 0 --serial COM5 --can node --gateway-can slcan:COM8@921600   # real CAN bus
python run_jury_demo.py --serial COM5 --can node --gateway-can slcan:COM8@921600 --single-wire --sim-sensors
                                                    # two ESP32 on one wire, no transceivers or sensors yet
```

With `--can` and `--gateway-can` the ECU's frames and the F/R/T/I attacks leave
through the cabin node (ESP32 #1) and the dashboard's gateway reads only what
arrives through the gateway's ESP32 (#2), so every row of the CAN panel crossed
the physical bus; the panel then reads `REAL CAN 500 kbit/s between two nodes`
with the node's CAN state. The bench wiring and firmware are in
[`2_System_Architecture/hardware`](../2_System_Architecture/hardware).
Before a live demo, calibrate the mounted sensors once with
`python calibrate_bench.py --serial COM5` (five poses, about a minute); both
runners then load `data/bench_calibration.json` automatically.
The command-line ECU injects the same attacks on its bus with
`run_realtime.py --attack forge|replay|tamper|implausible --attack-at 15`.

Keys in the browser: P plays the scripted run (forged frame at 6 s, seizure at
14 s, stop on the hard shoulder about 45 s after play), S seizure, Y syncope,
M live-mimic mode (S/Y then mark the onset of an actor's mimic and the live
channels stay live), F/R/T/I CAN attacks (forge, replay, tamper, compromised
ECU), B/U/H/C faults (blinded camera, IMU unplugged, ECU hang, cellular down),
Esc reset, L light or dark theme, A warning sounds on or off (an alert beep while the
driver can cancel, then a gong and the hazard relay until the car stops).

Emergency centre on a second device: run `python run_psap.py` there (it prints
its address), start the dashboard with `--psap http://<that address>:8770`, and
open the address on a phone in the same Wi-Fi for the dispatcher page.
Switching that Wi-Fi off shows the retries and the queue; the stop never waits
for the message. `python experiments/bench_report.py` turns recorded sessions
into the Phase 2 bench numbers.

Every input carries a chip the engine computes: SYNTHETIC (simulator signals,
which exercise the software and are not detection performance), LIVE (a device
now) or INJECTED (an operator fault or attack). The vehicle is a point mass
with a kinematic lateral model on an in-process bus, and the bearers and the
emergency centre are simulated; the dashboard says so on each panel. A recorded
session holds derived signals and decisions, never camera frames.

## Hardware

The ESP32 sensor-node firmware, bill of materials and wiring are in
[`2_System_Architecture/hardware`](../2_System_Architecture/hardware).
