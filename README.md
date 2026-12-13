<h1 align="center">CabinGuard-ADI</h1>

<p align="center">
<b>In-cabin detection of acute driver incapacitation, connected to an authenticated minimum-risk manoeuvre and a privacy-preserving emergency call.</b><br>
Cardiac syncope and convulsive seizure versus normal driving · IEEE VTS TSYP14 CabinGuard-ADI challenge, Phase 2
</p>

<p align="center">
<a href="https://baha-eddine-hammou.github.io/Cabin_Guard_TSYP14/"><b>▶ Try the live dashboard in your browser</b></a> &nbsp;·&nbsp;
<a href="1_IEEE_Research_Paper/IEEE_Research_Paper_CabinGuard.pdf"><b>Read the paper</b></a> &nbsp;·&nbsp;
<a href="6_Proof_of_Concept_Prototype/media/cabinguard_demo.mp4"><b>Watch the 64-second demo</b></a> &nbsp;·&nbsp;
<a href="#quick-start"><b>Run it</b></a>
</p>

<p align="center">
<img src="2_System_Architecture/figures/architecture.png" alt="CabinGuard-ADI architecture: camera, headrest IMU and seat sensors feed features and bounded evidence; fusion, watchdog and the MRM state machine run on the edge host; an authenticated CAN command goes to the gateway and actuators, and the telematics unit sends a signed message to the emergency centre and a DENM to nearby vehicles" width="100%">
</p>

**On the bench** (Phase 2: live webcam, headrest accelerometer, seat and wheel sensors on ESP32 nodes, a physical CAN bus, one actor mimicking each event over a simulated pulse; [`bench_report.json`](6_Proof_of_Concept_Prototype/prototype/results/bench_report.json)):

<table align="center">
<tr>
<td align="center"><h3>4 / 5 · 5 / 6</h3>seizure · syncope mimics detected live<br><sub>alert 14.1–26.1 s · 4.9–5.3 s after onset</sub></td>
<td align="center"><h3>0</h3>detection alerts in 27.7 min<br><sub>of normal driving on the bench; the unresponsive-driver check fired 7 times, each with the IMU lost</sub></td>
<td align="center"><h3>265 / 265</h3>attack frames rejected<br><sub>on the physical CAN bus: forged, replayed, tampered, implausible</sub></td>
<td align="center"><h3>15</h3>emergency messages acknowledged<br><sub>0.1 s on a working link; 53.3 s through a centre outage</sub></td>
</tr>
</table>

**On public data** (held-out patients and records; [`fusion_metrics.json`](6_Proof_of_Concept_Prototype/prototype/results/fusion_metrics.json), [`fault_matrix.json`](6_Proof_of_Concept_Prototype/prototype/results/fault_matrix.json)):

<table align="center">
<tr>
<td align="center"><h3>0 in 22.2 h</h3>false manoeuvres on real driving<br><sub>public datasets, composite episodes</sub></td>
<td align="center"><h3>79 / 80</h3>syncope episodes detected<br><sub>PhysioNet arrhythmia onsets; 1 episode triggered in the 30 s before its onset</sub></td>
<td align="center"><h3>8 / 10</h3>seizures with clinical motion<br><sub>SeizeIT2 neck accelerometry</sub></td>
<td align="center"><h3>140 / 140</h3>fault and attack runs passed<br><sub>synthetic sensors, full pipeline</sub></td>
</tr>
</table>

<p align="center"><sub>Every number names its evidence class. The bench runs test the integration with one actor, not detection on patients; the pulse is simulated on the bench and the eye, head and seat likelihoods are modelled. Nothing synthetic is reported as clinical or vehicle performance.</sub></p>

---

The repository is organised by deliverable, one folder each:

| # | Deliverable | Folder |
|---|---|---|
| 1 | IEEE-style research paper, updated for Phase 2 (max. 6 pages) | [`1_IEEE_Research_Paper`](1_IEEE_Research_Paper) |
| 2 | Proposed system architecture | [`2_System_Architecture`](2_System_Architecture) |
| 3 | Detection and AI methodology | [`3_Detection_AI_Methodology`](3_Detection_AI_Methodology) |
| 4 | Security and threat model | [`4_Security_Threat_Model`](4_Security_Threat_Model) |
| 5 | Validation and benchmarking | [`5_Validation_Benchmarking`](5_Validation_Benchmarking) |
| 6 | Proof-of-concept prototype | [`6_Proof_of_Concept_Prototype`](6_Proof_of_Concept_Prototype) |

The code lives once, in the prototype folder; the other folders document their
part and point to the modules, scripts and result files behind it.

Where each Phase 2 requirement of the spec book is met:

| Phase 2 requirement | What we show | Where |
|---|---|---|
| Updated paper | six pages: final method, implemented architecture, bench setup, results, latency, safety and cybersecurity evaluation, limitations | [`1_IEEE_Research_Paper`](1_IEEE_Research_Paper) |
| Functional end-to-end prototype | real sensors → ESP32 → CAN bus → edge host → detection and fusion → MRM decision → gateway → vehicle response → emergency centre | [`6_Proof_of_Concept_Prototype`](6_Proof_of_Concept_Prototype), [`2_System_Architecture`](2_System_Architecture) |
| Real-time detection | syncope, seizure and normal driving every 100 ms, class posterior and evidence per branch, alert latency measured | [`3_Detection_AI_Methodology`](3_Detection_AI_Methodology), [`5_Validation_Benchmarking`](5_Validation_Benchmarking) |
| Vehicle / safety response | alert the driver can cancel, hazards, braking at 3.2 m/s² to the hard shoulder, parking brake, doors unlocked | [`2_System_Architecture`](2_System_Architecture), MATLAB/Simulink in [`5_Validation_Benchmarking`](5_Validation_Benchmarking) |
| Secure emergency communication | signed (ECDSA) and encrypted (ECIES) minimal message, no identity, queued and retried through a link outage | [`4_Security_Threat_Model`](4_Security_Threat_Model) |
| Safety and cybersecurity validation | sensor loss, ECU hang, cellular down, forged, replayed, tampered and implausible frames, each with its safe or rejecting response | [`5_Validation_Benchmarking`](5_Validation_Benchmarking) |

## 1. IEEE-Style Research Paper

<img src="1_IEEE_Research_Paper/figures/paper_page1.png" alt="First page of the paper" width="260" align="right">

[`1_IEEE_Research_Paper`](1_IEEE_Research_Paper): the six-page Phase 2 paper
(`IEEEtran`, conference), its PDF, and the macro files that carry every number
it quotes. Those files are generated from the committed results by
`export_paper_numbers.py`; no number is typed by hand. Authors: Baha Eddine
Hammou, Mohamed Amine Elyanoubli, Molka Weslati and Nourhene Nsir (ENSIT,
University of Tunis).

It covers the problem and requirements, the architecture, the detection
method with its equations, safety and fault handling, the threat model, the
evaluation on public datasets, the bench results, and the limitations.

<br clear="right">

## 2. Proposed System Architecture

[`2_System_Architecture`](2_System_Architecture): three physical sensors (an
850 nm steering-column camera, a headrest accelerometer, seat and wheel sensors
on an ESP32 node), an edge host that runs detection, the watchdog and the
minimum-risk manoeuvre (MRM) state machine, and a gateway that owns the
actuators and accepts only one authenticated CAN command (the diagram at the
top). Includes the hardware and architecture specification, the ESP32
firmware, the bill of materials and the wiring.

## 3. Detection & AI Methodology

[`3_Detection_AI_Methodology`](3_Detection_AI_Methodology): four evidence
branches (pulse rhythm, eyes and head, headrest motion, seat and wheel), a
logistic-regression cardiac model and a gradient-boosted motion model trained
on public recordings, and bounded-evidence fusion in which no single sensor can
start a manoeuvre: a manoeuvre needs two agreeing physical sensors for 2 s.

<p align="center">
<img src="3_Detection_AI_Methodology/figures/fusion_bound.png" alt="Posterior of an event against the evidence bound: one branch at its bound stays below the decision threshold, two agreeing branches exceed it" width="75%">
</p>

## 4. Security & Threat Model

[`4_Security_Threat_Model`](4_Security_Threat_Model): assets, attackers and
controls. AUTOSAR SecOC profile 1 (24-bit AES-CMAC, freshness value) on the
command frame, a gateway plausibility gate and alive supervision, a signed
(ECDSA P-256) and encrypted (ECIES) medical message for the emergency centre
only, a V2X warning that never carries the diagnosis, and the residual risks
stated plainly.

<p align="center">
<img src="4_Security_Threat_Model/figures/trust_boundaries.png" alt="Trust boundaries: the cabin and edge host, the untrusted CAN bus, cellular and radio channels, and the gateway as the trusted boundary in front of the actuators" width="90%">
</p>

## 5. Validation / Benchmarking

[`5_Validation_Benchmarking`](5_Validation_Benchmarking): held-out evaluation
on public datasets (PhysioNet, SeizeIT2, UEA Epilepsy, UCI MHEALTH and HAR),
fused results on composite episodes, a 14-case fault and attack matrix through
the full software pipeline, the Phase 2 bench report from recorded dashboard
sessions, cycle timing, and a closed-loop MATLAB/Simulink vehicle simulation. Includes the commands that reproduce every result.

<p align="center">
<img src="5_Validation_Benchmarking/figures/fused_detector.png" alt="Fused detector per configuration: false manoeuvres per hour, syncope and clinical-motion seizure detection" width="100%">
</p>

<p align="center">
<img src="5_Validation_Benchmarking/figures/fault_matrix.png" alt="Fault and attack matrix: 14 cases, 140 of 140 runs reached the required outcome" width="49%">
<img src="5_Validation_Benchmarking/matlab_simulation/figures/simulink_top_level.png" alt="Top level of the closed-loop Simulink model" width="49%">
</p>

## 6. Proof-of-Concept Prototype

[`6_Proof_of_Concept_Prototype`](6_Proof_of_Concept_Prototype): the Python
package that implements everything above, its tests, the 10 Hz real-time loop,
the CAN gateway, and a live jury dashboard that runs the same code with
synthetic, webcam or ESP32 inputs. The bench: a webcam, a headrest IMU, seat
pressure sensors and a steering potentiometer on an ESP32 sensor node, a second
ESP32 as the gateway node, MCP2551 transceivers on a 500 kbit/s CAN bus, a
laptop standing in for the in-car computer, and the emergency centre on a phone
over the network. ▶ [Demo video](6_Proof_of_Concept_Prototype/media/cabinguard_demo.mp4)
(64 s, scripted syncope run on synthetic signals).

▶ [Try the dashboard in your browser](https://baha-eddine-hammou.github.io/Cabin_Guard_TSYP14/):
the same Python engine and models run on the page (Pyodide), with every sensor
simulated; nothing to install. Built from this repository by
[`.github/workflows/pages.yml`](.github/workflows/pages.yml).

<p align="center">
<img src="6_Proof_of_Concept_Prototype/figures/bench_photo.jpg" alt="The bench prototype: breadboards with the ESP32 sensor and gateway nodes, CAN transceivers, seat pressure sensors and the steering potentiometer" width="100%">
</p>

<p align="center">
<img src="6_Proof_of_Concept_Prototype/figures/dashboard_full.png" alt="Prototype dashboard during the minimum risk manoeuvre of a scripted seizure on synthetic signals" width="100%">
</p>

## Quick start

Python 3.11 or newer, from the repository root:

```
pip install -e "6_Proof_of_Concept_Prototype/prototype[dev,demo]"
cd 6_Proof_of_Concept_Prototype/prototype
python -m pytest -q                 # features, fusion rules, pipeline, faults, CAN, crypto, demo
python run_demo.py --scenario seizure
python run_jury_demo.py             # live dashboard on http://127.0.0.1:8765
```
