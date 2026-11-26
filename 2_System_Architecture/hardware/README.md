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
| ESP32 DevKit (WROOM-32) | Sensor node (`hardware/esp32_sensor_node`) | USB serial 921600 baud |
| MPU6050 breakout | Headrest IMU | Inside the headrest foam, axes noted |
| 2 x FSR 406 (square, 38 mm) + 10 kOhm resistors | Seatback pressure, wheel-rim grip force | Voltage dividers into ADC1 pins |
| Copper tape, 2 pads | Capacitive touch zones on the rim | Left and right hand positions |
| 10 kOhm potentiometer or torque sensor | Steering-torque proxy | Bench stand-in for the EPS torque signal |
| 2 x CAN node: ESP32 DevKit (WROOM-32) + MCP2551 transceiver, each with a Schottky diode (1N5819/BAT85), 10 kOhm, 1 kOhm and 2 kOhm resistors and 100 nF | ECU and gateway on a real CAN bus (`esp32_can_bridge`) | 120 Ohm termination at both ends. Replaces a commercial USB-CAN adapter (CANable, PCAN-USB) or an MCP2515 HAT, which also work |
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

## CAN without a USB-CAN adapter: ESP32 + MCP2551

The ESP32 has a CAN 2.0 controller built in (TWAI), so an ESP32 DevKit and an
MCP2551 transceiver make a CAN node. `esp32_can_bridge/esp32_can_bridge.ino`
makes it behave like a USB-CAN adapter: it speaks the slcan (Lawicel) text
protocol over USB, which python-can drives as `--can slcan:<port>@921600`.
Build two, one for the edge host and one for the gateway; both can plug into
the same PC.

The MCP2551 runs on 5 V and the ESP32 on 3.3 V: its RXD output would exceed
the ESP32 pin rating, and a 3.3 V level on TXD is below the 3.5 V the MCP2551
needs to read a high level, hence the divider and the diode.

| ESP32 DevKit pin | Connection | MCP2551 pin |
|---|---|---|
| 5V (VIN) | direct, plus 100 nF from VDD to GND | 3 VDD |
| GND | direct | 2 VSS |
| GPIO25 (CAN TX) | Schottky diode, band (cathode) at GPIO25, anode at TXD; plus 10 kΩ from TXD to 5V | 1 TXD |
| GPIO26 (CAN RX) | 1 kΩ from RXD to GPIO26, and 2 kΩ from GPIO26 to GND (5 V → 3.3 V) | 4 RXD |
| GND | direct (high-speed mode) | 8 Rs |
| – | not connected | 5 Vref |
| – | twisted pair to the other node; 120 Ω across CANH and CANL at each end of the bus | 7 CANH, 6 CANL |

When GPIO25 is low it pulls TXD low through the diode (about 0.3 V, a valid
low); when it is high the diode blocks and the 10 kΩ pulls TXD to a full 5 V.
On our bench MCP2551 a plain wire from GPIO25 to TXD also worked at 5 V
(`can_probe/`: CANL fell from 2.66 V to 1.3 V on every dominant pulse), so the
diode and its pull-up are optional in practice; the RXD divider is not.

`can_probe/` (PlatformIO) checks a node without any resistor: with the RXD wire
unplugged it reads CANL (0 to 2.5 V) on GPIO34 while pulsing TXD, which tells a
missing TX wire, an unpowered transceiver and a working one apart.

Test each node alone first: `can_selftest/` is a PlatformIO project (open the
folder in VS Code, Upload, Monitor at 115200 baud). With one ESP32, one MCP2551
and one 120 Ω between CANH and CANL, it checks the receiver's idle level, a
raw TX → bus → RX loopback, then sends `0x120` frames in the controller's
no-acknowledge mode and reads each one back through the transceiver. Every
failure prints the wire to check; the on-board LED stays on when the node passes.

Bring-up (Arduino IDE, board "ESP32 Dev Module", core 2.x or 3.x):

1. Flash `esp32_can_bridge.ino` on both boards and wire them as above; join the
   two CANH, the two CANL and the two GND, with a 120 Ω resistor at each end.
2. Note the two COM ports (Device Manager on Windows, `/dev/ttyUSB*` on Linux).
3. Gateway side: `python run_gateway.py --can slcan:COM8@921600 --key-file secrets/secoc.key`
4. ECU side: `python run_realtime.py --source hardware --serial COM5 --camera 1 --can slcan:COM7@921600 --key-file secrets/secoc.key`

The gateway should print the verified `0x120` frames every 100 ms. A bridge
whose frames nobody acknowledges (the other node unplugged or the wiring
wrong) goes bus-off and recovers by itself once the bus is fixed.
`tests/test_hardware.py::test_slcan_transport_used_by_the_esp32_can_bridge`
checks the slcan framing on the host side.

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
