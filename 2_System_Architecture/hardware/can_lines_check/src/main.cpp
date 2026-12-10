// CabinGuard-ADI: checks the CANH and CANL joints of an MCP2551 module from the ESP32.
//
// The self-test (can_selftest/) reads the bus inside the transceiver, before the
// module's header pins, so it passes even when a CANH or CANL joint is open. This
// sketch reads the two bus lines on the breadboard side of the joints with the ADC
// while it pulses TXD:
//   both joints good  -> on a dominant bit CANH rises and CANL falls
//   CANH joint open   -> both lines fall together (CANH only follows CANL through the 120 ohm)
//   CANL joint open   -> both lines rise together
//   both open         -> nothing moves
//
// Wiring (the other node's bus wires unplugged, the module's 120 ohm left in):
//   GPIO25 -> module CTX (as for cabin_node)
//   GPIO34 -> 220 ohm -> the CANH line (the resistor keeps a dominant CANH above 3.3 V
//             from pushing current into the pin)
//   GPIO35 -> the CANL line (CANL stays below 2.5 V)
// GPIO34 and GPIO35 are the seat and rim inputs on the cabin node: unplug those two
// sensor wires for this test and plug them back afterwards.

#include <Arduino.h>

static const int PIN_TX = 25;
static const int PIN_H = 34;
static const int PIN_L = 35;
static const int MOVE_MV = 150;   // a line that moves less than this on a dominant bit counts as still
static const int TOP_MV = 3050;   // the ADC tops out near 3.1 V: a reading at or above this is "3.1 V or more"

static int recessive_mv(int pin) {
  long s = 0;
  for (int i = 0; i < 16; i++) s += analogReadMilliVolts(pin);
  return (int)(s / 16);
}

// Short dominant pulses (about 0.1 ms each): the MCP2551 turns its driver off if TXD stays low too long.
static int dominant_mv(int pin) {
  long s = 0;
  for (int i = 0; i < 16; i++) {
    digitalWrite(PIN_TX, LOW);
    delayMicroseconds(40);
    s += analogReadMilliVolts(pin);
    digitalWrite(PIN_TX, HIGH);
    delay(2);
  }
  return (int)(s / 16);
}

void setup() {
  Serial.begin(115200);
  delay(1500);
  analogSetPinAttenuation(PIN_H, ADC_11db);   // 0 to about 3.1 V
  analogSetPinAttenuation(PIN_L, ADC_11db);
  pinMode(PIN_TX, OUTPUT);
  digitalWrite(PIN_TX, HIGH);                 // recessive
}

void loop() {
  delay(5);
  int hr = recessive_mv(PIN_H), lr = recessive_mv(PIN_L);
  int hd = dominant_mv(PIN_H), ld = dominant_mv(PIN_L);
  int dh = hd - hr, dl = ld - lr;
  Serial.printf("\nCANH: recessive %4d mV, dominant %4d mV (%+d)\n", hr, hd, dh);
  Serial.printf("CANL: recessive %4d mV, dominant %4d mV (%+d)\n", lr, ld, dl);
  if (hr < 300 && lr < 300)
    Serial.println("-> both lines read about 0 V: the GPIO34/35 wires are not in the CANH/CANL lines, or the module has no 5 V");
  else if (dh > MOVE_MV && dl < -MOVE_MV)
    Serial.println("-> CANH rises, CANL falls: BOTH JOINTS GOOD, the module drives the bus");
  else if (hd >= TOP_MV && dl < -MOVE_MV)
    // CANH sits at the top of the ADC range, so its rise cannot be seen; with an open CANH joint
    // the 120 ohm would pull it down along with CANL instead.
    Serial.println("-> CANL falls and CANH stays at the top (3.1 V or more) instead of following it: BOTH JOINTS GOOD");
  else if (dh < -MOVE_MV && dl < -MOVE_MV)
    Serial.println("-> both lines fall together: the CANH joint (or its 100 ohm resistor) is OPEN");
  else if (dh > MOVE_MV && dl > MOVE_MV)
    Serial.println("-> both lines rise together: the CANL joint (or its 100 ohm resistor) is OPEN");
  else
    Serial.println("-> the lines do not move: both joints open, or the wires are not in the CANH/CANL lines");
  delay(2000);
}
