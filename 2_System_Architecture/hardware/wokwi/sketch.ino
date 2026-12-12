// CabinGuard-ADI sensor check for the Wokwi ESP32 simulator (wokwi.com).
//
// Same pins and the same MPU6050 set-up as cabin_node, but it prints readable
// lines instead of binary frames, so the parts can be tried before buying them.
// Wiring: diagram.json in this folder (2_System_Architecture/hardware/README.md).
//   MPU6050  SDA=GPIO21 SCL=GPIO22, 3V3, GND
//   Seat FSR divider -> GPIO34, rim FSR divider -> GPIO35 (slide pots in Wokwi)
//   Steering pot -> GPIO32
// On the real bench the same sketch checks a freshly wired breadboard
// (Arduino IDE, board "ESP32 Dev Module", Serial Monitor at 115200).

#include <Wire.h>

static const uint8_t MPU_ADDR = 0x68;
static const int PIN_SEAT = 34, PIN_RIM = 35, PIN_STEER = 32;

static bool mpu_write(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

static bool mpu_read(uint8_t reg, uint8_t *buf, int n) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((int)MPU_ADDR, n) != n) return false;
  for (int i = 0; i < n; i++) buf[i] = Wire.read();
  return true;
}

static float lsb_per_g = 8192.0f;

static void mpu_setup() {
  uint8_t who = 0, cfg = 0;
  bool ok = mpu_write(0x6B, 0x00)      // wake, internal clock (as cabin_node)
         && mpu_write(0x1A, 0x03)      // DLPF 44 Hz
         && mpu_write(0x1C, 0x08)      // accelerometer +-4 g
         && mpu_read(0x75, &who, 1)
         && mpu_read(0x1C, &cfg, 1);
  if (!ok) {
    Serial.println("MPU6050: NOT FOUND at 0x68 -> check SDA=21, SCL=22, VCC=3V3, GND");
    return;
  }
  lsb_per_g = 16384.0f / (1 << ((cfg >> 3) & 0x03));   // scale from the range the chip reports
  Serial.printf("MPU6050: found, WHO_AM_I=0x%02X, range +-%d g\n", who, 2 << ((cfg >> 3) & 0x03));
}

void setup() {
  Serial.begin(115200);
  Wire.begin(21, 22, 400000);
  analogReadResolution(12);
  delay(100);
  Serial.println("CabinGuard sensor check: seat GPIO34, rim GPIO35, steering GPIO32, IMU on I2C 21/22");
  mpu_setup();
}

void loop() {
  uint8_t b[6];
  float g[3] = {0, 0, 0};
  bool imu = mpu_read(0x3B, b, 6);
  if (imu && !(b[0] | b[1] | b[2] | b[3] | b[4] | b[5])) {
    imu = false;                       // answers but still asleep: connected after power-up
    mpu_setup();
  }
  if (imu)
    for (int i = 0; i < 3; i++) g[i] = (int16_t)((b[2 * i] << 8) | b[2 * i + 1]) / lsb_per_g;
  int seat = analogRead(PIN_SEAT), rim = analogRead(PIN_RIM), steer = analogRead(PIN_STEER);
  if (imu)
    Serial.printf("IMU g: x=%+.2f y=%+.2f z=%+.2f | ", g[0], g[1], g[2]);
  else
    Serial.print("IMU: no answer | ");
  Serial.printf("seat=%4d (%3d%%)  rim=%4d (%3d%%)  steer=%4d (%3d%%)\n",
                seat, seat * 100 / 4095, rim, rim * 100 / 4095, steer, steer * 100 / 4095);
  delay(200);   // 5 lines a second
}
