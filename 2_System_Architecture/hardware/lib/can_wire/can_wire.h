// How the ESP32's TWAI controller meets the bus. Shared by cabin_node and can_bridge.
//
// Default build: an MCP2551 transceiver, TX on GPIO25, RX on GPIO26 (through the
// 1 k / 2 k divider), 500 kbit/s.
//
// CG_SINGLE_WIRE build (folder bench_single_wire/): no transceivers. Every node's
// GPIO25 joins one shared wire, plus a common GND. The pad is switched to
// open-drain with the internal pull-up, so a node can only pull the wire low
// (dominant) and never drive it high: two nodes cannot short each other, and the
// wire-AND gives CAN arbitration and the ACK slot as a real bus does. The same pad
// feeds the controller's RX, as a transceiver's loopback would. The internal
// pull-up (about 45 kOhm per node) makes the rising edge slow, so the bit rate is
// fixed at 125 kbit/s whatever the host asks for.
#pragma once

#include "driver/gpio.h"
#include "driver/twai.h"
#include "esp_rom_gpio.h"
#include "soc/gpio_sig_map.h"

namespace canwire {

static const gpio_num_t PIN_TX = GPIO_NUM_25, PIN_RX = GPIO_NUM_26;

#ifdef CG_SINGLE_WIRE
static const bool SINGLE_WIRE = true;
static const int KBPS = 125;
#else
static const bool SINGLE_WIRE = false;
static const int KBPS = 500;
#endif

// The slcan bit-rate code the controller will actually run (S4 = 125k, S6 = 500k).
inline char bitrate_code(char requested) { return SINGLE_WIRE ? '4' : requested; }

// Call between twai_driver_install() and twai_start(): the driver has just set the
// pads up for a transceiver; in the single-wire build TX and RX move onto one
// open-drain pad with a pull-up. Nothing to do in the default build.
inline void attach_pins() {
  if (!SINGLE_WIRE) return;
  gpio_set_direction(PIN_TX, GPIO_MODE_INPUT_OUTPUT_OD);
  gpio_set_pull_mode(PIN_TX, GPIO_PULLUP_ONLY);
  esp_rom_gpio_connect_out_signal(PIN_TX, TWAI_TX_IDX, false, false);   // the controller drives the pad
  esp_rom_gpio_connect_in_signal(PIN_TX, TWAI_RX_IDX, false);           // and reads the wire back from it
}

}  // namespace canwire
