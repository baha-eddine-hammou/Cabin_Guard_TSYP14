// CabinGuard-ADI: resistor-free probe of an MCP2551 CAN transceiver on an ESP32.
//
// Separates the three causes of "RX never goes low" without any resistor:
//   A. the TXD or RXD wire does not reach the chip,
//   B. the transceiver does not drive the bus (e.g. its supply is below ~4 V,
//      where the MCP2551 keeps its driver off),
//   C. the receiver path.
// It reads the CANL line with the ESP32's ADC: CANL stays between about 0 and
// 2.5 V, so it can go straight to an input pin with no resistor.
//
// Pins: GPIO25 -> MCP2551 pin 1 (TXD)
//       GPIO26 -> MCP2551 pin 4 (RXD)   ONLY while the MCP2551 runs on 3.3 V
//       GPIO34 -> MCP2551 pin 6 (CANL)  (input-only pin, ADC1)
//       MCP2551 pin 2 and pin 8 -> GND, pin 3 -> 3.3 V (run 1) or 5 V (run 2)
// At 5 V, unplug the RXD wire first: 5 V on GPIO26 can damage the ESP32.
//
// The whole check repeats every 3 seconds, so wiring can be changed with the
// board running only if you are careful; unplugging USB first is safer.

#include <Arduino.h>

static const int PIN_TX = 25;
static const int PIN_RX = 26;
static const int PIN_CANL = 34;

static int read_with_pulldown(int pin) {
  pinMode(pin, INPUT_PULLDOWN);
  delay(2);
  int highs = 0;
  for (int i = 0; i < 20; i++) { highs += digitalRead(pin); delayMicroseconds(50); }
  return highs;
}

static int canl_mv() {
  long sum = 0;
  for (int i = 0; i < 8; i++) sum += analogReadMilliVolts(PIN_CANL);
  return (int)(sum / 8);
}

void setup() {
  Serial.begin(115200);
  delay(1500);
  analogSetPinAttenuation(PIN_CANL, ADC_11db);   // 0 to about 3.1 V range
}

void loop() {
  Serial.println("\n=== MCP2551 probe ===");

  // A1. RX wire: if MCP2551 RXD is connected it drives the line HIGH at rest and beats the
  //     ESP32's weak pull-down; an unconnected wire reads LOW.
  int rx_highs = read_with_pulldown(PIN_RX);
  Serial.printf("A1  RX wire (GPIO26 -> pin 4): %s  (%d/20 high)\n",
                rx_highs == 20 ? "CONNECTED, RXD high" : rx_highs == 0 ? "reads LOW: not connected (expected in run 2)" : "UNSTABLE: loose contact?",
                rx_highs);

  // A2. TX wire: the MCP2551 TXD input is pulled up inside the chip; if the wire reaches it,
  //     that pull-up beats the ESP32's pull-down.
  int tx_highs = read_with_pulldown(PIN_TX);
  Serial.printf("A2  TX wire (GPIO25 -> pin 1): %s  (%d/20 high)\n",
                tx_highs == 20 ? "CONNECTED (chip pull-up seen)" : tx_highs == 0 ? "reads LOW: not connected, or no pull-up in this chip" : "UNSTABLE: loose contact?",
                tx_highs);

  // B. Drive TXD: recessive (high) then dominant (low, kept under 0.3 ms: the MCP2551 switches
  //    its driver off if TXD stays low for more than about 1 ms), and read CANL each time.
  pinMode(PIN_TX, OUTPUT);
  digitalWrite(PIN_TX, HIGH);
  delay(5);
  int rec = canl_mv();
  int dom_sum = 0, rx_low_during_dom = 0;
  pinMode(PIN_RX, INPUT);
  for (int i = 0; i < 10; i++) {
    digitalWrite(PIN_TX, LOW);
    delayMicroseconds(60);
    dom_sum += analogReadMilliVolts(PIN_CANL);
    rx_low_during_dom += digitalRead(PIN_RX) == LOW;
    digitalWrite(PIN_TX, HIGH);
    delay(3);
  }
  int dom = dom_sum / 10;
  int drop = rec - dom;
  Serial.printf("B   CANL (GPIO34 -> pin 6): recessive %d mV, dominant %d mV, drop %d mV\n", rec, dom, drop);

  if (rec < 300 && dom < 300) {
    Serial.println("    CANL reads ~0 V: the GPIO34 wire is not on pin 6, or the transceiver is off (supply < ~4 V).");
  } else if (drop > 400) {
    Serial.println("    TRANSCEIVER DRIVES THE BUS: the MCP2551 works.");
    if (rx_highs == 20) Serial.printf("    RX followed the dominant level %d/10 times\n", rx_low_during_dom);
    else Serial.println("    (RX wire unplugged: receiver not checked, as it must be at 5 V without the divider)");
  } else {
    Serial.println("    CANL does not move: the chip does not drive the bus.");
    Serial.println("    On 3.3 V this is expected (the MCP2551 keeps its driver off below ~4 V).");
    Serial.println("    On 5 V: check pin 8 (Rs) to GND and the TX wire result A2 above.");
  }
  delay(3000);
}
