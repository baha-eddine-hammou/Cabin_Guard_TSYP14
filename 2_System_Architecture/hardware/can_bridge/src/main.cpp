// CabinGuard-ADI CAN bridge (ESP32 DevKit WROOM-32 + MCP2551).
//
// Makes the ESP32 a USB-CAN adapter speaking slcan, so python-can drives it:
//   python run_gateway.py --can slcan:COM8@921600      (Windows)
//   python run_gateway.py --can slcan:/dev/ttyUSB0@921600   (Linux)
// The protocol engine is lib/slcan_core/slcan_core.h (also run by the Linux
// simulator in hardware/sim); this file only connects it to the TWAI controller.
//
// Wiring: MCP2551 TXD (pin 1) <- GPIO25; RXD (pin 4) -> 1 kOhm -> GPIO26 -> 2 kOhm -> GND;
//         Rs (pin 8) -> GND; VDD (pin 3) -> 5V; VSS (pin 2) -> GND; CANH/CANL to the bus.
// No transceivers yet: build bench_single_wire/can_bridge instead (lib/can_wire/can_wire.h).

#include <Arduino.h>
#include "driver/twai.h"
#include "can_wire.h"
#include "slcan_core.h"

#define USE_TIMING(cfg) do { twai_timing_config_t t_ = cfg; *t = t_; } while (0)

static void timing_for(char code, twai_timing_config_t *t) {
  switch (code) {
    case '2': USE_TIMING(TWAI_TIMING_CONFIG_50KBITS()); break;
    case '3': USE_TIMING(TWAI_TIMING_CONFIG_100KBITS()); break;
    case '4': USE_TIMING(TWAI_TIMING_CONFIG_125KBITS()); break;
    case '5': USE_TIMING(TWAI_TIMING_CONFIG_250KBITS()); break;
    case '8': USE_TIMING(TWAI_TIMING_CONFIG_1MBITS()); break;
    default: USE_TIMING(TWAI_TIMING_CONFIG_500KBITS()); break;
  }
}

struct TwaiPort : slcan::Port {
  bool running = false;

  bool open(bool listen_only, char bitrate_code) override {
    twai_general_config_t g = TWAI_GENERAL_CONFIG_DEFAULT(canwire::PIN_TX, canwire::PIN_RX,
        listen_only ? TWAI_MODE_LISTEN_ONLY : TWAI_MODE_NORMAL);
    g.rx_queue_len = 64;
    g.tx_queue_len = 16;
    g.alerts_enabled = TWAI_ALERT_BUS_OFF | TWAI_ALERT_BUS_RECOVERED;
    twai_timing_config_t t;
    timing_for(canwire::bitrate_code(bitrate_code), &t);
    twai_filter_config_t f = TWAI_FILTER_CONFIG_ACCEPT_ALL();
    if (twai_driver_install(&g, &t, &f) != ESP_OK) return false;
    canwire::attach_pins();
    if (twai_start() != ESP_OK) { twai_driver_uninstall(); return false; }
    running = true;
    return true;
  }

  void close() override {
    if (!running) return;
    twai_stop();
    twai_driver_uninstall();
    running = false;
  }

  bool send(uint32_t id, bool ext, bool rtr, uint8_t dlc, const uint8_t *data) override {
    twai_message_t m = {};
    m.identifier = id;
    m.extd = ext;
    m.rtr = rtr;
    m.data_length_code = dlc;
    if (!rtr) memcpy(m.data, data, dlc);
    return twai_transmit(&m, pdMS_TO_TICKS(5)) == ESP_OK;
  }

  void write(const char *s, size_t n) override { Serial.write((const uint8_t *)s, n); }

  // "E kbps=500 rx=50/50 state=running tec=0 rec=0 txq=0 txfail=0 buserr=0 arblost=0 rxmiss=0\r"
  // rx: how many of 50 reads of the RX pin were high (recessive). On an idle bus it must be
  // 50/50; a pin stuck low makes the controller wait forever for the bus to go idle.
  bool status(char *out, size_t n) override {
    if (!running) gpio_set_direction(canwire::PIN_RX, GPIO_MODE_INPUT);   // the driver does it once open
    int high = 0;
    for (int k = 0; k < 50; k++) { high += gpio_get_level(canwire::PIN_RX); delayMicroseconds(20); }
    if (!running) { snprintf(out, n, "E kbps=%d rx=%d/50 state=closed\r", canwire::KBPS, high); return true; }
    twai_status_info_t i;
    if (twai_get_status_info(&i) != ESP_OK) return false;
    const char *st = i.state == TWAI_STATE_RUNNING ? "running" : i.state == TWAI_STATE_BUS_OFF ? "busoff"
                   : i.state == TWAI_STATE_RECOVERING ? "recovering" : "stopped";
    snprintf(out, n, "E kbps=%d rx=%d/50 state=%s tec=%lu rec=%lu txq=%lu txfail=%lu buserr=%lu arblost=%lu rxmiss=%lu\r",
             canwire::KBPS, high, st, (unsigned long)i.tx_error_counter, (unsigned long)i.rx_error_counter,
             (unsigned long)i.msgs_to_tx, (unsigned long)i.tx_failed_count, (unsigned long)i.bus_error_count,
             (unsigned long)i.arb_lost_count, (unsigned long)i.rx_missed_count);
    return true;
  }
};

static TwaiPort port;
static slcan::Engine engine(port);

void setup() {
  Serial.begin(921600);
}

void loop() {
  while (Serial.available()) engine.feed((char)Serial.read());
  if (!port.running) return;
  twai_message_t m;
  while (twai_receive(&m, 0) == ESP_OK) engine.received(m.identifier, m.extd, m.rtr, m.data_length_code, m.data);
  uint32_t alerts;
  if (twai_read_alerts(&alerts, 0) == ESP_OK) {
    if (alerts & TWAI_ALERT_BUS_OFF) twai_initiate_recovery();   // e.g. no other node acknowledged
    if (alerts & TWAI_ALERT_BUS_RECOVERED) twai_start();
  }
}
