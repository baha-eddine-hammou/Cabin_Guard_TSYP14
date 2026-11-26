// CabinGuard-ADI CAN bridge (ESP32 + MCP2551, Arduino core 2.x or 3.x).
//
// Turns an ESP32 DevKit (WROOM-32) and an MCP2551 transceiver into a USB-CAN
// adapter that speaks the slcan (Lawicel) text protocol, so python-can's
// "slcan" interface drives it like a commercial adapter:
//
//   python run_realtime.py ... --can slcan:COM7@921600      (Windows)
//   python run_gateway.py  ... --can slcan:/dev/ttyUSB0@921600 (Linux)
//
// The CAN controller is the ESP32's own TWAI peripheral (classic CAN 2.0),
// 500 kbit/s by default. Two bridges on one twisted pair, 120 Ohm at each end,
// form the bench bus between the edge host and the gateway.
//
// Wiring (see 2_System_Architecture/hardware/README.md). The MCP2551 is a 5 V
// part and the ESP32 a 3.3 V part, hence the diode and the divider:
//   MCP2551 VDD (pin 3) -> ESP32 5V/VIN, VSS (pin 2) -> GND, 100 nF VDD-GND
//   MCP2551 TXD (pin 1) -> 10 kOhm pull-up to 5 V, and a Schottky diode
//                          (1N5819/BAT85) to GPIO25, cathode (band) at GPIO25
//   MCP2551 RXD (pin 4) -> 1 kOhm -> GPIO26 -> 2 kOhm -> GND
//   MCP2551 Rs  (pin 8) -> GND (high-speed mode), Vref (pin 5) unconnected
//   MCP2551 CANH (pin 7), CANL (pin 6) -> bus pair; 120 Ohm across them at
//                          each end of the bus; share GND between the nodes
//
// Supported commands: Sn (bitrate), O (open), L (listen only), C (close),
// tIIILDD.. / TIIIIIIIILDD.. / rIIIL / RIIIIIIIIL (send), V, v, N, F, Z.
// Received frames are sent to the host as tIIILDD..\r (or T/r/R).

#include <Arduino.h>
#include "driver/twai.h"

static const gpio_num_t PIN_CAN_TX = GPIO_NUM_25;
static const gpio_num_t PIN_CAN_RX = GPIO_NUM_26;
static const uint32_t TTY_BAUD = 921600;

static twai_timing_config_t timing = TWAI_TIMING_CONFIG_500KBITS();
static bool bus_open = false;
static char line[48];
static uint8_t len = 0;

static int hexval(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  return -1;
}

static bool parse_hex(const char *s, int n, uint32_t *out) {
  uint32_t v = 0;
  for (int i = 0; i < n; i++) {
    int h = hexval(s[i]);
    if (h < 0) return false;
    v = (v << 4) | (uint32_t)h;
  }
  *out = v;
  return true;
}

static void ok() { Serial.write('\r'); }
static void err() { Serial.write('\a'); }

static bool can_start(bool listen_only) {
  twai_general_config_t g = TWAI_GENERAL_CONFIG_DEFAULT(PIN_CAN_TX, PIN_CAN_RX,
      listen_only ? TWAI_MODE_LISTEN_ONLY : TWAI_MODE_NORMAL);
  g.rx_queue_len = 64;
  g.tx_queue_len = 16;
  g.alerts_enabled = TWAI_ALERT_BUS_OFF | TWAI_ALERT_BUS_RECOVERED;
  twai_filter_config_t f = TWAI_FILTER_CONFIG_ACCEPT_ALL();
  if (twai_driver_install(&g, &timing, &f) != ESP_OK) return false;
  if (twai_start() != ESP_OK) {
    twai_driver_uninstall();
    return false;
  }
  return true;
}

static void can_stop() {
  twai_stop();
  twai_driver_uninstall();
}

#define USE_TIMING(cfg) do { twai_timing_config_t t_ = cfg; timing = t_; } while (0)

static bool set_bitrate(char code) {
  switch (code) {
    case '2': USE_TIMING(TWAI_TIMING_CONFIG_50KBITS()); return true;
    case '3': USE_TIMING(TWAI_TIMING_CONFIG_100KBITS()); return true;
    case '4': USE_TIMING(TWAI_TIMING_CONFIG_125KBITS()); return true;
    case '5': USE_TIMING(TWAI_TIMING_CONFIG_250KBITS()); return true;
    case '6': USE_TIMING(TWAI_TIMING_CONFIG_500KBITS()); return true;
    case '8': USE_TIMING(TWAI_TIMING_CONFIG_1MBITS()); return true;
    default: return false;   // 10k, 20k, 750k and 83.3k are not offered by the TWAI timing presets
  }
}

// tIIIL DD.. (standard), TIIIIIIIIL DD.. (extended), r/R: remote frames
static void send_frame(const char *s, uint8_t n) {
  bool ext = (s[0] == 'T' || s[0] == 'R');
  bool rtr = (s[0] == 'r' || s[0] == 'R');
  int id_len = ext ? 8 : 3;
  uint32_t id, dlc;
  if (!bus_open || n < 1 + id_len + 1 || !parse_hex(s + 1, id_len, &id) || !parse_hex(s + 1 + id_len, 1, &dlc) || dlc > 8) {
    err();
    return;
  }
  twai_message_t m = {};
  m.identifier = id;
  m.extd = ext;
  m.rtr = rtr;
  m.data_length_code = dlc;
  if (!rtr) {
    if (n != 1 + id_len + 1 + 2 * dlc) { err(); return; }
    for (uint32_t i = 0; i < dlc; i++) {
      uint32_t b;
      if (!parse_hex(s + 2 + id_len + 2 * i, 2, &b)) { err(); return; }
      m.data[i] = (uint8_t)b;
    }
  }
  if (twai_transmit(&m, pdMS_TO_TICKS(5)) == ESP_OK) {
    Serial.write(ext ? "Z\r" : "z\r");
  } else {
    err();
  }
}

static void command(const char *s, uint8_t n) {
  if (n == 0) { ok(); return; }
  switch (s[0]) {
    case 'S':
      // a host that crashed without sending C leaves the bus open: close it first
      if (bus_open) { can_stop(); bus_open = false; }
      if (n != 2 || !set_bitrate(s[1])) err(); else ok();
      break;
    case 'O':
    case 'L':
      if (bus_open) { ok(); break; }
      bus_open = can_start(s[0] == 'L');
      if (bus_open) ok(); else err();
      break;
    case 'C':
      if (bus_open) { can_stop(); bus_open = false; }
      ok();
      break;
    case 't': case 'T': case 'r': case 'R':
      send_frame(s, n);
      break;
    case 'V': Serial.print("V0101\r"); break;
    case 'v': Serial.print("vCG01\r"); break;
    case 'N': Serial.print("NCG01\r"); break;
    case 'F': Serial.print("F00\r"); break;
    case 'Z': ok(); break;        // timestamps are not added; accepted for compatibility
    default: err(); break;
  }
}

static void forward_received() {
  twai_message_t m;
  char out[32];
  while (bus_open && twai_receive(&m, 0) == ESP_OK) {
    int k;
    if (m.extd) k = snprintf(out, sizeof out, "%c%08lX%d", m.rtr ? 'R' : 'T', (unsigned long)m.identifier, m.data_length_code);
    else k = snprintf(out, sizeof out, "%c%03lX%d", m.rtr ? 'r' : 't', (unsigned long)m.identifier, m.data_length_code);
    if (!m.rtr) for (int i = 0; i < m.data_length_code && i < 8; i++) k += snprintf(out + k, sizeof out - k, "%02X", m.data[i]);
    out[k++] = '\r';
    Serial.write((const uint8_t *)out, k);
  }
}

static void supervise_bus() {
  uint32_t alerts;
  if (!bus_open || twai_read_alerts(&alerts, 0) != ESP_OK) return;
  if (alerts & TWAI_ALERT_BUS_OFF) twai_initiate_recovery();   // e.g. no other node acknowledged our frames
  if (alerts & TWAI_ALERT_BUS_RECOVERED) twai_start();
}

void setup() {
  Serial.begin(TTY_BAUD);
}

void loop() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\r') {
      line[len] = 0;
      command(line, len);
      len = 0;
    } else if (c != '\n') {
      if (len < sizeof(line) - 1) line[len++] = c;
      else { len = 0; err(); }
    }
  }
  forward_received();
  supervise_bus();
}
