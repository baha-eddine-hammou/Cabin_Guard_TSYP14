// CabinGuard-ADI cabin node (ESP32 DevKit WROOM-32 + MCP2551).
//
// One ESP32 does two jobs over one USB cable at 921600 baud:
//   * the sensor node: headrest MPU6050, seatback and rim FSRs, two touch pads
//     and the steering proxy, sampled at 100 Hz and sent as 24-byte frames;
//   * the edge host's CAN node: CAN frames from the host (0x120 MRM_Cmd,
//     0x121 Health, 0x122 Telematics) go out on the bus through the ESP32's TWAI
//     controller, frames from the bus come back to the host, and a status frame
//     reports the bus state every second;
//   * calibration: the raw touch-pad readings go to the host five times a second,
//     and the touch thresholds the host sends (calibrate_bench.py) are stored in
//     flash, so they survive a reset.
// Frame formats: lib/cg_link/cg_link.h. Host side: cabinguard/hardware.py
// (SerialSensorNode, NodeCanBus), selected by `run_realtime.py --can node`.
//
// Wiring (2_System_Architecture/hardware/README.md):
//   MPU6050  SDA=GPIO21 SCL=GPIO22, 3V3, GND
//   Seat FSR divider -> GPIO34, rim FSR divider -> GPIO35, steering pot -> GPIO32
//   Touch pads: left -> GPIO4, right -> GPIO15
//   MCP2551 (5 V): TXD (pin 1) <- GPIO25, RXD (pin 4) -> 1 kOhm -> GPIO26 -> 2 kOhm -> GND,
//                  Rs (pin 8) -> GND, VDD (pin 3) -> 5V, VSS (pin 2) -> GND,
//                  CANH/CANL to the bus, 120 Ohm at each end
//   No transceivers yet: build bench_single_wire/cabin_node instead (lib/can_wire/can_wire.h)

#include <Arduino.h>
#include <Preferences.h>
#include <Wire.h>
#include "driver/twai.h"
#include "can_wire.h"
#include "cg_link.h"

static const uint8_t MPU_ADDR = 0x68;
static const uint32_t PERIOD_US = 10000;      // 100 Hz
static const int PIN_SEAT = 34, PIN_RIM = 35, PIN_STEER = 32;
static const int PIN_TOUCH_L = 4, PIN_TOUCH_R = 15;
static const uint16_t TOUCH_THRESHOLD_DEFAULT = 30;   // lower reading = touched; calibrate_bench.py sets it

static uint16_t seq = 0;
static uint32_t next_us = 0, next_status_ms = 0, next_touch_ms = 0;
static uint16_t touch_thr[2] = {TOUCH_THRESHOLD_DEFAULT, TOUCH_THRESHOLD_DEFAULT};
static uint16_t touch_raw[2] = {0, 0};
static Preferences prefs;
static bool can_started = false;
static cglink::HostParser host;
static cglink::CanStatus st = {4, 0, 0, 0, 0, 0};

static bool mpu_write(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

static bool mpu_init() {
  return mpu_write(0x6B, 0x00)      // wake, internal clock
      && mpu_write(0x1A, 0x03)      // DLPF 44 Hz: removes aliasing above the 50 Hz Nyquist limit
      && mpu_write(0x1C, 0x08);     // accelerometer +-4 g, 8192 LSB/g
}

static bool mpu_read(int16_t a[3]) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(0x3B);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((int)MPU_ADDR, 6) != 6) return false;
  for (int i = 0; i < 3; i++) a[i] = (int16_t)((Wire.read() << 8) | Wire.read());
  // all three exactly 0: the chip answers but still sleeps (it was connected after
  // power-up, e.g. a loose pin); report a failure so the caller wakes it
  return a[0] != 0 || a[1] != 0 || a[2] != 0;
}

static bool can_start() {
  twai_general_config_t g = TWAI_GENERAL_CONFIG_DEFAULT(canwire::PIN_TX, canwire::PIN_RX, TWAI_MODE_NORMAL);
  g.rx_queue_len = 32;
  g.tx_queue_len = 16;
  g.alerts_enabled = TWAI_ALERT_BUS_OFF | TWAI_ALERT_BUS_RECOVERED;
#ifdef CG_SINGLE_WIRE
  twai_timing_config_t t = TWAI_TIMING_CONFIG_125KBITS();
#else
  twai_timing_config_t t = TWAI_TIMING_CONFIG_500KBITS();
#endif
  twai_filter_config_t f = TWAI_FILTER_CONFIG_ACCEPT_ALL();
  if (twai_driver_install(&g, &t, &f) != ESP_OK) return false;
  canwire::attach_pins();
  if (twai_start() != ESP_OK) { twai_driver_uninstall(); return false; }
  return true;
}

static void send_sample() {
  cglink::SensorSample s = {};
  s.seq = seq++;
  s.ms = millis();
  if (!mpu_read(s.acc)) {
    s.flags |= 0x01;                 // IMU I2C error: host marks the IMU unavailable
    s.acc[0] = s.acc[1] = s.acc[2] = 0;
    mpu_init();                      // try to recover a reset or reconnected sensor
  }
  touch_raw[0] = touchRead(PIN_TOUCH_L);
  touch_raw[1] = touchRead(PIN_TOUCH_R);
  if (touch_raw[0] < touch_thr[0]) s.touch |= 0x01;
  if (touch_raw[1] < touch_thr[1]) s.touch |= 0x02;
  s.seat = analogRead(PIN_SEAT);
  s.rim = analogRead(PIN_RIM);
  s.steer = analogRead(PIN_STEER);
  uint8_t f[cglink::SENSOR_LEN];
  Serial.write(f, cglink::encode_sensor(s, f));
}

static void apply_settings(const cglink::Settings &set) {
  touch_thr[0] = set.touch_threshold[0];
  touch_thr[1] = set.touch_threshold[1];
  prefs.putUShort("thr_l", touch_thr[0]);
  prefs.putUShort("thr_r", touch_thr[1]);
}

static void host_to_bus() {
  cglink::CanFrame c;
  cglink::Settings set;
  while (Serial.available()) {
    cglink::HostMsg kind = host.feed((uint8_t)Serial.read(), c, set);
    if (kind == cglink::HOST_SETTINGS) { apply_settings(set); continue; }
    if (kind != cglink::HOST_CAN) continue;
    if (!can_started) { st.tx_fail++; continue; }
    twai_message_t m = {};
    m.identifier = c.id;
    m.data_length_code = c.dlc;
    memcpy(m.data, c.data, c.dlc);
    if (twai_transmit(&m, 0) == ESP_OK) st.tx_ok++;
    else st.tx_fail++;               // queue full or bus-off: the gateway's alive timeout covers it
  }
}

static void bus_to_host() {
  if (!can_started) return;
  twai_message_t m;
  while (twai_receive(&m, 0) == ESP_OK) {
    if (m.extd || m.rtr) continue;   // the CabinGuard frames are standard data frames
    cglink::CanFrame c = {};
    c.id = (uint16_t)m.identifier;
    c.dlc = m.data_length_code > 8 ? 8 : m.data_length_code;
    memcpy(c.data, m.data, c.dlc);
    uint8_t f[cglink::CAN_LEN];
    Serial.write(f, cglink::encode_can(c, f));
    st.rx++;
  }
}

static void report_touch() {
  if ((int32_t)(millis() - next_touch_ms) < 0) return;
  next_touch_ms += 200;                // 5 Hz
  cglink::TouchReport t = {{touch_raw[0], touch_raw[1]}, {touch_thr[0], touch_thr[1]}};
  uint8_t f[cglink::TOUCH_LEN];
  Serial.write(f, cglink::encode_touch(t, f));
}

static void supervise_bus() {
  if (!can_started) return;
  uint32_t alerts;
  if (twai_read_alerts(&alerts, 0) == ESP_OK) {
    if (alerts & TWAI_ALERT_BUS_OFF) twai_initiate_recovery();   // e.g. no other node acknowledged
    if (alerts & TWAI_ALERT_BUS_RECOVERED) twai_start();
  }
  if ((int32_t)(millis() - next_status_ms) >= 0) {
    next_status_ms += 1000;
    twai_status_info_t i;
    if (twai_get_status_info(&i) == ESP_OK) {
      st.state = i.state == TWAI_STATE_RUNNING ? 1 : i.state == TWAI_STATE_BUS_OFF ? 2 : i.state == TWAI_STATE_RECOVERING ? 3 : 0;
      st.tec = i.tx_error_counter > 255 ? 255 : i.tx_error_counter;
      st.rec = i.rx_error_counter > 255 ? 255 : i.rx_error_counter;
    }
    uint8_t f[cglink::STATUS_LEN];
    Serial.write(f, cglink::encode_status(st, f));
  }
}

void setup() {
  Serial.begin(921600);
  Wire.begin(21, 22, 400000);
  analogReadResolution(12);
  mpu_init();
  prefs.begin("cabinguard", false);
  touch_thr[0] = prefs.getUShort("thr_l", TOUCH_THRESHOLD_DEFAULT);
  touch_thr[1] = prefs.getUShort("thr_r", TOUCH_THRESHOLD_DEFAULT);
  can_started = can_start();         // without a transceiver the sensors still stream
  next_us = micros();
  next_status_ms = millis() + 1000;
  next_touch_ms = millis() + 200;
}

void loop() {
  host_to_bus();
  bus_to_host();
  supervise_bus();
  report_touch();
  if ((int32_t)(micros() - next_us) < 0) return;
  next_us += PERIOD_US;
  send_sample();
}
