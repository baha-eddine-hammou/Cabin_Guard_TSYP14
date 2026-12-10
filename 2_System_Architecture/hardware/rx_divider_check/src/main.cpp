// CabinGuard-ADI: measures what reaches GPIO26 from the MCP2551's RXD (pin 4).
//
// check_bridge.py reports "rx=0/50" when GPIO26 reads low on an idle bus. This
// sketch says why, with the wiring left as it is (TXD on GPIO25, the RXD divider
// to GPIO26, the bus to the other node):
//   1. Does anything drive GPIO26? With nothing attached the pin follows the
//      ESP32's own weak pull-up and pull-down; a resistor chain overrides them.
//   2. Its voltage with the bus idle (expected about 2.9 V with 12k + 12k/4.7k).
//   3. Its voltage while this node sends dominant pulses (expected about 0 V).
// GPIO26 is an ADC2 pin, which works because this sketch never starts Wi-Fi.

#include <Arduino.h>

static const int PIN_TX = 25;
static const int PIN_RX = 26;

static int highs_with(int mode) {
  pinMode(PIN_RX, mode);
  delay(5);
  int h = 0;
  for (int i = 0; i < 20; i++) { h += digitalRead(PIN_RX); delayMicroseconds(50); }
  return h;
}

static void idle_mv(int *avg, int *spread) {
  long s = 0; int lo = 99999, hi = 0;
  for (int i = 0; i < 16; i++) {
    int v = analogReadMilliVolts(PIN_RX);
    s += v; lo = min(lo, v); hi = max(hi, v);
    delay(1);
  }
  *avg = (int)(s / 16); *spread = hi - lo;
}

// Short dominant pulses: the MCP2551 turns its driver off if TXD stays low too long.
static int dominant_mv() {
  long s = 0;
  for (int i = 0; i < 16; i++) {
    digitalWrite(PIN_TX, LOW);
    delayMicroseconds(40);
    s += analogReadMilliVolts(PIN_RX);
    digitalWrite(PIN_TX, HIGH);
    delay(2);
  }
  return (int)(s / 16);
}

void setup() {
  Serial.begin(115200);
  delay(1500);
  pinMode(PIN_TX, OUTPUT);
  digitalWrite(PIN_TX, HIGH);   // recessive
  analogSetPinAttenuation(PIN_RX, ADC_11db);
}

void loop() {
  int up = highs_with(INPUT_PULLUP), down = highs_with(INPUT_PULLDOWN);
  int idle, spread;
  idle_mv(&idle, &spread);
  int dom = dominant_mv();
  Serial.printf("\nGPIO26: with pull-up %d/20 high, with pull-down %d/20 high\n", up, down);
  Serial.printf("GPIO26: bus idle %d mV (spread %d), while sending dominant %d mV\n", idle, spread, dom);
  if (up >= 18 && down <= 2 && (idle < 300 || spread > 300))
    Serial.println("-> NOTHING is connected to GPIO26: the wire is not in S of P26, or its other end is not in the divider's middle line");
  else if (idle >= 2300 && dom < 800)
    Serial.println("-> the divider is RIGHT: about 2.9 V idle, low while sending. Re-run check_bridge.py (upload can_bridge first)");
  else if (idle >= 2300)
    Serial.println("-> 2.9 V idle but it does not go low when this node sends: TXD (pin 1) does not reach S of P25, or the chip has no 5 V");
  else if (idle >= 500 && idle < 1300)
    Serial.println("-> about 0.8 V: the P26 wire is where a 12 kOhm meets the 4.7 kOhm. Move it to the line where the TWO 12 kOhm meet");
  else if (idle < 500)
    Serial.println("-> GPIO26 is held near 0 V and gets nothing from RXD: pin 4's 12 kOhm is not in pin 4's line, pin 4 does not touch its hole, or the chip has no 5 V");
  else
    Serial.println("-> between 1.3 and 2.3 V: a resistor value is wrong; check the colours (12k brown red orange, 4.7k yellow purple red)");
  delay(2000);
}
