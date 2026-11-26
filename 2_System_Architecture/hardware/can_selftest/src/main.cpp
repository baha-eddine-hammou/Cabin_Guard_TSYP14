// CabinGuard-ADI: one-node test of an ESP32 + MCP2551 CAN interface.
//
// A CAN bus normally needs two nodes, because every frame must be acknowledged
// by another node. With a single node this test uses the ESP32's "no ACK" mode
// and self-reception: the frame leaves on GPIO25, goes through the MCP2551 onto
// CANH/CANL, comes back through the MCP2551 receiver and the divider to GPIO26,
// and is read back. That exercises every wire of the node.
//
// Wiring (same as 2_System_Architecture/hardware/README.md):
//   MCP2551 3 VDD  -> ESP32 5V (VIN), 100 nF to GND      MCP2551 2 VSS -> GND
//   MCP2551 1 TXD  -> diode to GPIO25 (band at GPIO25), and 10 kOhm to 5V
//   MCP2551 4 RXD  -> 1 kOhm -> GPIO26 -> 2 kOhm -> GND   (NEVER wire RXD straight to the ESP32)
//   MCP2551 8 Rs   -> GND                                 MCP2551 5 Vref: not connected
//   MCP2551 7 CANH and 6 CANL: one 120 Ohm resistor between them
//
// Serial monitor at 115200 baud. Step 1 and 2 run once, step 3 repeats every second.

#include <Arduino.h>
#include "driver/twai.h"

static const gpio_num_t PIN_TX = GPIO_NUM_25;
static const gpio_num_t PIN_RX = GPIO_NUM_26;
static const int PIN_LED = 2;              // on-board LED of most ESP32 DevKits

static bool step1_ok = false, step2_ok = false;
static uint32_t sent = 0, received = 0, mismatched = 0;

static void banner(const char *s) {
  Serial.println();
  Serial.println(s);
}

// Step 1: with nothing transmitting, the bus is recessive and RXD must be high.
static bool idle_level_test() {
  banner("STEP 1  RX idle level (expect HIGH)");
  pinMode(PIN_TX, INPUT);                   // TXD then rests at 5 V through its 10 kOhm pull-up
  pinMode(PIN_RX, INPUT);
  delay(5);
  int highs = 0;
  for (int i = 0; i < 20; i++) { highs += digitalRead(PIN_RX); delayMicroseconds(50); }
  bool ok = highs == 20;
  Serial.printf("  GPIO26 read HIGH %d/20 times -> %s\n", highs, ok ? "PASS" : "FAIL");
  if (!ok) {
    Serial.println("  Check: 5 V on MCP2551 pin 3 and GND on pin 2,");
    Serial.println("         pin 8 (Rs) to GND, the 1k/2k divider on pin 4 -> GPIO26,");
    Serial.println("         CANH and CANL not shorted together or to GND.");
  }
  return ok;
}

// Step 2: drive TXD low by hand for a few microseconds; the transceiver puts a dominant
// level on the bus and its receiver must report it on RXD. (Kept short: the MCP2551
// disables its driver if TXD stays low for more than about 1 ms.)
static bool raw_loopback_test() {
  banner("STEP 2  Raw loopback TX -> bus -> RX (expect RX to follow TX)");
  int follow_low = 0, follow_high = 0;
  pinMode(PIN_TX, OUTPUT);
  for (int i = 0; i < 20; i++) {
    digitalWrite(PIN_TX, LOW);
    delayMicroseconds(10);
    follow_low += digitalRead(PIN_RX) == LOW;
    digitalWrite(PIN_TX, HIGH);
    delayMicroseconds(40);
    follow_high += digitalRead(PIN_RX) == HIGH;
    delay(2);
  }
  pinMode(PIN_TX, INPUT);
  bool ok = follow_low == 20 && follow_high == 20;
  Serial.printf("  TX low -> RX low %d/20, TX high -> RX high %d/20 -> %s\n", follow_low, follow_high, ok ? "PASS" : "FAIL");
  if (follow_low < 20) {
    Serial.println("  RX did not go low: check the diode direction (band at GPIO25),");
    Serial.println("  the wire to MCP2551 pin 1 (TXD), and the 120 Ohm between CANH and CANL.");
  }
  if (follow_high < 20) {
    Serial.println("  RX did not return high: check the 10 kOhm pull-up from TXD to 5 V.");
  }
  return ok;
}

static bool start_twai() {
  twai_general_config_t g = TWAI_GENERAL_CONFIG_DEFAULT(PIN_TX, PIN_RX, TWAI_MODE_NO_ACK);
  twai_timing_config_t t = TWAI_TIMING_CONFIG_500KBITS();
  twai_filter_config_t f = TWAI_FILTER_CONFIG_ACCEPT_ALL();
  if (twai_driver_install(&g, &t, &f) != ESP_OK) return false;
  return twai_start() == ESP_OK;
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_LED, OUTPUT);
  delay(1500);
  Serial.println("\n=== CabinGuard-ADI CAN node self-test (ESP32 + MCP2551, 500 kbit/s) ===");
  step1_ok = idle_level_test();
  step2_ok = raw_loopback_test();
  banner("STEP 3  CAN frames through the transceiver (self-reception, no second node needed)");
  if (!start_twai()) {
    Serial.println("  FAIL: could not start the TWAI controller");
    while (true) delay(1000);
  }
  Serial.println("  Sending frame 0x120 every second; each must come back identical.");
}

void loop() {
  twai_message_t tx = {};
  tx.identifier = 0x120;                     // the CabinGuard MRM_Cmd identifier
  tx.data_length_code = 8;
  tx.self = 1;                               // ask the controller to receive its own frame
  for (int i = 0; i < 8; i++) tx.data[i] = (uint8_t)(sent + i * 17);

  bool tx_ok = twai_transmit(&tx, pdMS_TO_TICKS(100)) == ESP_OK;
  if (tx_ok) sent++;

  twai_message_t rx;
  bool rx_ok = tx_ok && twai_receive(&rx, pdMS_TO_TICKS(100)) == ESP_OK;
  bool same = rx_ok && rx.identifier == tx.identifier && rx.data_length_code == tx.data_length_code &&
              memcmp(rx.data, tx.data, 8) == 0;
  if (same) received++;
  else if (rx_ok) mismatched++;

  twai_status_info_t st;
  twai_get_status_info(&st);
  const char *state = st.state == TWAI_STATE_RUNNING ? "running" : st.state == TWAI_STATE_BUS_OFF ? "BUS-OFF"
                    : st.state == TWAI_STATE_RECOVERING ? "recovering" : "stopped";

  Serial.printf("  #%lu  tx:%s rx:%s  data %02X %02X %02X ..  | sent %lu, back %lu, wrong %lu | %s, TEC %lu REC %lu, bus errors %lu\n",
                (unsigned long)sent, tx_ok ? "ok" : "FAIL", same ? "ok" : (rx_ok ? "WRONG" : "none"),
                tx.data[0], tx.data[1], tx.data[2],
                (unsigned long)sent, (unsigned long)received, (unsigned long)mismatched,
                state, (unsigned long)st.tx_error_counter, (unsigned long)st.rx_error_counter, (unsigned long)st.bus_error_count);

  if (!same) {
    Serial.println("    No frame back: steps 1-2 above say which wire to check.");
  }
  if (st.state == TWAI_STATE_BUS_OFF) twai_initiate_recovery();
  if (st.state == TWAI_STATE_STOPPED && sent > 0) twai_start();

  bool all_ok = step1_ok && step2_ok && same;
  digitalWrite(PIN_LED, all_ok ? HIGH : !digitalRead(PIN_LED));   // steady = all good, blinking = problem
  if (sent % 10 == 0 && sent > 0) {
    Serial.printf("  SUMMARY: step1 %s, step2 %s, frames %lu/%lu back -> %s\n",
                  step1_ok ? "PASS" : "FAIL", step2_ok ? "PASS" : "FAIL",
                  (unsigned long)received, (unsigned long)sent,
                  (step1_ok && step2_ok && received == sent) ? "NODE OK" : "NODE NOT OK");
  }
  delay(1000);
}
