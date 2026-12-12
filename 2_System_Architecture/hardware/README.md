# Phase 2 bench prototype

The software in `6_Proof_of_Concept_Prototype/prototype/` already runs against real hardware through
`cabinguard/hardware.py`. This page lists what to buy, how to wire it, and how
to run the end-to-end bench that Phase 2 asks for: real sensors, data
acquisition, detection, safety decision, a vehicle response over CAN, and
secure emergency communication.

## Bill of materials (about 150 EUR without the host)

| Item | Role | Notes |
|---|---|---|
| Edge host: laptop, Raspberry Pi 5, or Jetson Orin Nano | ECU (`run_realtime.py`) | Cycle compute is ~3 ms on a laptop core; measure on the target |
| USB camera, 30 fps, with automatic IR-cut switching and 850 nm LEDs | Eyes, head pitch, rPPG | Mount on the steering column facing the driver. The pulse (POS rPPG) needs colour: it works in the daytime RGB mode, while the infrared night mode keeps eyes and head pitch only |
| 2 x ESP32 DevKit (WROOM-32) | Cabin node (`cabin_node/`: sensors and the edge host's CAN node) and the gateway's CAN node (`can_bridge/`) | USB serial 921600 baud |
| MPU6050 breakout | Headrest IMU | Inside the headrest foam, axes noted |
| 2 x FSR 406 (square, 38 mm) + 10 kOhm resistors | Seatback pressure, wheel-rim grip force | Voltage dividers into ADC1 pins |
| Copper tape, 2 pads | Capacitive touch zones on the rim | Left and right hand positions |
| 10 kOhm potentiometer or torque sensor | Steering-torque proxy | Bench stand-in for the EPS torque signal |
| 2 x MCP2551 CAN transceiver, each with a 1 kOhm + 2 kOhm divider and 100 nF; 2 x 120 Ohm | A real 500 kbit/s CAN bus between the two ESP32 | Replaces a commercial USB-CAN adapter (CANable, PCAN-USB) or an MCP2515 HAT, which also work with `--can slcan:` or `socketcan:` |
| Second machine or Pi | Gateway / actuator side (`run_gateway.py`) | Can be the same PC: on a virtual channel, or with one ESP32 CAN node per COM port |
| 4G USB modem (optional) | Real cellular bearer for the MEC | Not driven by the software yet: the cellular link and its SMS fallback are simulated |

## Wiring

```
                 USB 3.0 (UVC)
NIR camera  ───────────────────────────────┐
                                           │
MPU6050 ──I2C(21/22)──┐                    ▼
Seat FSR ──GPIO34─────┤               ┌──────────┐   CAN-H/L   ┌──────────────┐
Rim FSR  ──GPIO35─────┼─ ESP32 ─USB──▶│ ECU host │────────────▶│ Gateway host │──▶ actuator log /
Touch L/R─GPIO4/15────┤               └──────────┘             └──────────────┘    simulator
Steer pot─GPIO32──────┘                    │ cellular / SMS
                                           ▼
                                     PSAP endpoint
```

## Try the sensor wiring in a simulator first (Wokwi)

`wokwi/` holds the same pins in the free browser simulator at wokwi.com:
open a new ESP32 project, paste `wokwi/sketch.ino` and `wokwi/diagram.json`
over the two files it creates, and press play. The sketch configures the
MPU6050 exactly as `cabin_node` does and prints the acceleration in g and
the three ADC readings five times a second. Click the MPU6050 to change its
acceleration; drag the sliders (seat FSR on GPIO34, rim FSR on GPIO35) and
turn the knob (steering on GPIO32).

Wokwi has no FSR, no capacitive touch and no CAN transceiver, and it does not
simulate resistor dividers, so each FSR divider appears as a slider giving its
output voltage. The touch pads and the MCP2551 are checked on the bench
(`calibrate_bench.py`, `can_selftest/`). The same sketch, flashed to the real
board, is a quick check of a freshly wired breadboard (Serial Monitor at 115200).

## Bring-up

1. Flash `esp32_sensor_node.ino` (Arduino IDE, board "ESP32 Dev Module").
   Calibrate `TOUCH_THRESHOLD` by printing `touchRead` with and without a hand.
2. `pip install -e "prototype[hardware]"` on the ECU host.
3. Generate a SecOC key and copy it to both hosts, never into git:
   `python -c "import os,pathlib;p=pathlib.Path('secrets/secoc.key');p.parent.mkdir(exist_ok=True);p.write_text(os.urandom(16).hex())"`
   (written from Python, so PowerShell's UTF-16 redirection cannot corrupt it)
4. Bring up CAN on Linux: `sudo ip link set can0 up type can bitrate 500000`.
5. Gateway side: `python run_gateway.py --can socketcan:can0 --key-file secrets/secoc.key`
6. ECU side: `python run_realtime.py --source hardware --serial /dev/ttyUSB0 --camera 0 --can socketcan:can0 --key-file secrets/secoc.key`

Without CAN hardware, `--can virtual` on both commands runs the same frames
over python-can's in-process bus.

## Two ESP32 + two MCP2551: sensors and CAN without a USB-CAN adapter

The ESP32 has a CAN 2.0 controller built in (TWAI), so an ESP32 and an MCP2551
transceiver make a CAN node. Two of them make the bench:

| Board | Firmware (PlatformIO folder) | Wired to | Command on the PC |
|---|---|---|---|
| ESP32 #1, cabin node | `cabin_node/` | the sensors and MCP2551 #1; USB to the edge host | `python run_realtime.py --source hardware --serial COM5 --camera 0 --can node --key-file secrets/secoc.key` |
| ESP32 #2, gateway's CAN node | `can_bridge/` | MCP2551 #2; USB to the gateway (the same PC works) | `python run_gateway.py --can slcan:COM8@921600 --key-file secrets/secoc.key` |

The cabin node sends the 100 Hz sensor frames and carries the edge host's CAN
frames on one USB link: frames from the host (`0x120`, `0x121`, `0x122`) go onto
the bus, frames from the bus come back, and a status frame reports the bus
state every second. The formats are in `lib/cg_link/cg_link.h`; the host side
is `SerialSensorNode` and `NodeCanBus` in `cabinguard/hardware.py`. The gateway's
node speaks slcan (`lib/slcan_core/slcan_core.h`), which python-can drives
like a commercial adapter. With a third ESP32, `esp32_sensor_node/` (sensors
only) and two `can_bridge` nodes with `--can slcan:` on both sides also work.

The whole bench on one page (both ESP32, both MCP2551, every sensor):
`full_bench_wiring.png`.

### MCP2551 wiring (both nodes)

The MCP2551 runs on 5 V and the ESP32 on 3.3 V, so its RXD output (5 V) must go
through a divider before it reaches the ESP32.

| ESP32 pin (purple extender label) | Connection | MCP2551 pin |
|---|---|---|
| 5V | direct, plus 100 nF from VDD to GND | 3 VDD |
| GND | direct | 2 VSS |
| GPIO25 (P25, S row) | direct wire | 1 TXD |
| GPIO26 (P26, S row) | 1 kΩ from RXD to GPIO26, and 2 kΩ from GPIO26 to GND (5 V → 3.3 V) | 4 RXD |
| GND | direct (high-speed mode) | 8 Rs |
| – | not connected | 5 Vref |
| – | to the other node: CANH to CANH, CANL to CANL, GND to GND; 120 Ω across CANH and CANL at each end | 7 CANH, 6 CANL |

The MCP2551 datasheet asks for a TXD high level close to 5 V; a Schottky diode
from TXD to GPIO25 (band at GPIO25) with 10 kΩ from TXD to 5 V provides it. On
our bench MCP2551 the plain wire worked at 5 V (`can_probe/`: CANL fell from
2.66 V to 1.3 V on every dominant pulse), so the diode is optional in practice;
the RXD divider is not. At 3.3 V the MCP2551 keeps its bus driver off.

### Test tools

- `can_probe/` checks a node without any resistor: with the RXD wire unplugged
  it reads CANL (0 to 2.5 V) on GPIO34 while pulsing TXD, which tells a missing
  TX wire, an unpowered transceiver and a working one apart.
- `check_can_bus.py` (in the prototype folder) checks two flashed nodes
  together: 20 test frames each way through the cabin node and the bridge,
  the cabin node's error counters, and the likely faulty wire when frames
  do not cross. `--single-wire` for the `bench_single_wire/` builds.
- `can_selftest/` checks a complete node alone (divider and 120 Ω fitted): the
  receiver's idle level, a raw TX → bus → RX loopback, then `0x120` frames in
  the controller's no-acknowledge mode read back through the transceiver. Every
  failure prints the wire to check; the on-board LED stays on when it passes.

### Bring-up (VS Code + PlatformIO)

1. Wire both nodes as above and join the two CANH, the two CANL and the two GND,
   with a 120 Ω resistor at each end.
2. Run `can_selftest/` on each node until it reports `NODE OK`.
3. Upload `cabin_node/` to ESP32 #1 and `can_bridge/` to ESP32 #2; note their
   COM ports (Device Manager on Windows, `/dev/ttyUSB*` on Linux).
4. Calibrate the sensors once they are mounted (about a minute):
   `python calibrate_bench.py --serial COM5`, then check with
   `python calibrate_bench.py --serial COM5 --check`.
5. Gateway side: `python run_gateway.py --can slcan:COM8@921600 --key-file secrets/secoc.key`
6. Edge host: `python run_realtime.py --source hardware --serial COM5 --camera 0 --can node --key-file secrets/secoc.key`

### Before the transceivers arrive: two ESP32 on one wire

The two TWAI controllers can share one wire with no MCP2551 and no resistor.
The `bench_single_wire/` builds (same source, built with `CG_SINGLE_WIRE`,
`lib/can_wire/can_wire.h`) switch GPIO25 to open-drain with the internal
pull-up and read the bus back from the same pin: a node can only pull the wire
low (dominant), never drive it high, so two nodes cannot short each other, and
the wire-AND gives arbitration and the acknowledge slot as a real bus does. The
internal pull-up is weak (about 45 kΩ), so the bit rate is fixed at 125 kbit/s.
This is a bench stand-in for the physical layer only: no differential pair, no
noise immunity, a few tens of centimetres of wire at most. The frames, SecOC,
acknowledgements, error counters and attacks are the same as on the
transceiver bus.

| Wire | From | To |
|---|---|---|
| bus | ESP32 #1 GPIO25 (S row) | ESP32 #2 GPIO25 (S row) |
| ground | ESP32 #1 GND | ESP32 #2 GND |

Nothing else is connected to GPIO25 or GPIO26 (unplug the MCP2551). Flash
`bench_single_wire/cabin_node` to ESP32 #1 and `bench_single_wire/can_bridge`
to ESP32 #2; flash the transceiver builds back before rewiring the MCP2551.
Then, with both boards on USB:

1. `python check_can_bus.py --serial COM5 --gateway-can slcan:COM8@921600 --single-wire`
   sends 20 frames each way and prints `PASS`, or the wire to check.
2. `python run_jury_demo.py --serial COM5 --can node --gateway-can slcan:COM8@921600 --single-wire --sim-sensors`
   runs the dashboard on the real wire; `--sim-sensors` keeps the seat and
   headrest channels on simulation while no sensor is wired, and the bus
   label reads "REAL CAN 125 kbit/s between two nodes, one shared wire (no
   transceivers)".

### Calibration

Seats, wheels and sensors read differently, while the detector expects fixed
conventions: seatback pressure 0.85 sitting upright and 0.15 slumped, a grip
threshold a convulsing hand exceeds, 0 Nm with the wheel at rest, and touch
pads that tell a hand from no hand. `calibrate_bench.py` asks for five poses
(seat empty; sitting upright with hands on the pads; slumped forward; squeezing
the rim; turning the steering knob), records each for 3 s, and then:

| Sensor | What it derives | Where it goes |
|---|---|---|
| Touch pads | threshold halfway between hands off and hands on, per pad | sent to the cabin node, stored in its flash |
| Seatback FSR | upright reading → 0.85, slumped reading → 0.15 | `data/bench_calibration.json` |
| Rim FSR | CLENCHED threshold 60 % of the way from normal grip to a full squeeze | same file |
| Steering knob | centre at rest, ±10 Nm at the ends of its travel | same file |
| Headrest IMU | nothing to map (orientation-free features); checks it reads 1 g | warning only |

A sensor whose poses are too close to tell apart keeps its default and gets a
warning naming the wire or placement to check. `run_realtime.py` and
`run_jury_demo.py` load the file automatically (`--calibration` to choose
another); `--check` shows live what the detector will see.

The edge host prints `CAN running tx_ok=… tx_fail=0` every second, and the
gateway prints `ecu_fault=False` while the authenticated `0x120` frames arrive.
For the jury, the dashboard drives the same bus:
`python run_jury_demo.py --camera 0 --serial COM5 --can node --gateway-can slcan:COM8@921600`
(one PC, both ESP32 plugged in); its attack keys then put the forged, replayed,
tampered or implausible frames on the wire. For an attack from the command line:
`python run_realtime.py ... --can node --attack forge --attack-at 15`.
A node whose frames nobody acknowledges (the other node unplugged or the
wiring wrong) goes bus-off, which the edge host shows as `CAN bus-off`, and
recovers by itself once the bus is fixed.

### Simulator

`sim/node_sim.cpp` runs the firmware's protocol code (`lib/cg_link`,
`lib/slcan_core`, the same headers the ESP32 firmware includes) on Linux as
virtual nodes: a pseudo-terminal stands for each USB serial port and UDP
datagrams stand for the CAN bus; only the sensors and the TWAI controller are
simulated. `tests/test_firmware_sim.py` checks that the C++ frames match the
Python parser byte for byte, then runs a virtual cabin node, a virtual gateway
node and an attacker node that forges `0x120` without the SecOC key, with the
real `run_realtime.py --can node` and `run_gateway.py --can slcan:` on top: the
gateway receives the authenticated command stream, rejects every forged frame
by its MAC, never actuates, and raises the alive timeout when the edge host
stops. A third test runs the jury dashboard engine on the
simulated real bus: genuine `0x120` frames cross the wire and pass, forged and
replayed frames injected from the dashboard cross it and fail the MAC, and the
vehicle never brakes. It needs Linux and g++ (it runs in CI); on Windows use WSL.

## Phase 2 validation plan

Each row produces a number the Phase 2 paper must report; the scripts that
produce the software-only versions of these numbers are listed.

| Requirement | Bench procedure | Metric | Software analogue |
|---|---|---|---|
| Normal driving, false alarms | Volunteers drive a simulator rig for 2 h each | MRM starts per hour, pre-alerts per hour | `realdata/evaluate_fusion.py` |
| Syncope class | Volunteer simulates collapse (eyes closed, head drop, hands off) with a recorded pulseless rPPG trace replayed into the camera path | Sensitivity, onset-to-MRM latency | composite syncope episodes |
| Seizure class | Volunteer performs a scripted convulsion mimic on the instrumented seat; IMU amplitude logged | Sensitivity vs measured headrest amplitude | `motion_injected.npz` sweep |
| rPPG accuracy | Camera vs finger PPG reference, still and with simulated road vibration | MAE in bpm, beat detection F1 | `vision.RPPGTracker` |
| Real-time | 1 h continuous run on the target host | Cycle compute median, p99, max vs 100 ms | `run_realtime.py` summary |
| Sensor failure / missing data | Unplug the IMU, cover the camera, disconnect the seat FSR mid-run | Mode reported, false MRM count | `fault_matrix.py` |
| Processing failure | Kill or stall the ECU process during normal driving and during an MRM | Gateway reaction time, fail-silent vs fail-operational | `fault_matrix.py` |
| Tampered, replayed, forged, implausible frames | `cansend`/python-can attacker node on the bus | Rejection rate, vehicle reaction | `fault_matrix.py` |
| Communication failure | Pull the modem antenna / disable data | Delivery time with retries and SMS fallback | `fault_matrix.py` |

Recruiting volunteers needs ethics approval and informed consent; no patient
data is needed for the bench, and no raw video or physiological waveform is
stored by the software (only the 10 s feature buffers in memory).
