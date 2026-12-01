// CabinGuard-ADI node link: the binary frames between an ESP32 node and the edge host.
//
// Plain C++ (no Arduino), so the same code runs on the ESP32 and in the Linux
// simulator (hardware/sim). The host-side reference is
// 6_Proof_of_Concept_Prototype/prototype/cabinguard/hardware.py (NodeParser,
// encode_can_frame); tests check that both agree byte for byte.
//
// Every frame starts with 0xA5, a type byte, and ends with a CRC-16/CCITT
// (poly 0x1021, init 0xFFFF) over all preceding bytes, little-endian fields:
//   0xA5 0x5A  sensor sample, 24 bytes   node -> host  (unchanged from esp32_sensor_node)
//   0xA5 0x5C  CAN frame,     15 bytes   both ways     id u16, dlc u8, data[8]
//   0xA5 0x5E  CAN status,    13 bytes   node -> host  state, tec, rec, tx_ok u16, tx_fail u16, rx u16
//   0xA5 0x5B  touch report,  12 bytes   node -> host  raw left u16, raw right u16, threshold left u16, right u16
//   0xA5 0x5D  settings,       8 bytes   host -> node  touch threshold left u16, right u16 (stored on the node)
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace cglink {

static const uint8_t SYNC = 0xA5;
static const uint8_t T_SENSOR = 0x5A, T_CAN = 0x5C, T_STATUS = 0x5E, T_TOUCH = 0x5B, T_SETTINGS = 0x5D;
static const size_t SENSOR_LEN = 24, CAN_LEN = 15, STATUS_LEN = 13, TOUCH_LEN = 12, SETTINGS_LEN = 8;

inline uint16_t crc16_ccitt(const uint8_t *d, size_t n, uint16_t crc = 0xFFFF) {
  for (size_t i = 0; i < n; i++) {
    crc ^= (uint16_t)d[i] << 8;
    for (int b = 0; b < 8; b++) crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
  }
  return crc;
}

inline void put16(uint8_t *p, uint16_t v) { p[0] = v & 0xFF; p[1] = v >> 8; }
inline void put32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (v >> (8 * i)) & 0xFF; }
inline uint16_t get16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }

struct SensorSample {
  uint16_t seq;
  uint32_t ms;
  int16_t acc[3];      // MPU6050 raw, 8192 LSB/g
  uint16_t seat;       // seatback FSR, 12-bit ADC
  uint16_t rim;        // wheel-rim FSR, 12-bit ADC
  uint8_t touch;       // bit 0 left pad, bit 1 right pad
  uint16_t steer;      // steering proxy, 12-bit ADC, 2048 = centre
  uint8_t flags;       // bit 0: IMU read error
};

struct CanFrame {
  uint16_t id;         // 11-bit identifier
  uint8_t dlc;         // 0..8
  uint8_t data[8];
};

struct CanStatus {
  uint8_t state;       // 0 stopped, 1 running, 2 bus-off, 3 recovering, 4 not started
  uint8_t tec, rec;    // transmit and receive error counters (saturated at 255)
  uint16_t tx_ok, tx_fail, rx;
};

struct TouchReport {
  uint16_t raw[2];         // touchRead() of the left and right pad: lower = touched
  uint16_t threshold[2];   // a pad counts as touched below its threshold
};

struct Settings {
  uint16_t touch_threshold[2];
};

inline size_t encode_sensor(const SensorSample &s, uint8_t *f) {
  f[0] = SYNC; f[1] = T_SENSOR;
  put16(f + 2, s.seq);
  put32(f + 4, s.ms);
  for (int i = 0; i < 3; i++) put16(f + 8 + 2 * i, (uint16_t)s.acc[i]);
  put16(f + 14, s.seat);
  put16(f + 16, s.rim);
  f[18] = s.touch;
  put16(f + 19, s.steer);
  f[21] = s.flags;
  put16(f + 22, crc16_ccitt(f, 22));
  return SENSOR_LEN;
}

inline size_t encode_can(const CanFrame &c, uint8_t *f) {
  f[0] = SYNC; f[1] = T_CAN;
  put16(f + 2, c.id & 0x7FF);
  f[4] = c.dlc > 8 ? 8 : c.dlc;
  memset(f + 5, 0, 8);
  memcpy(f + 5, c.data, f[4]);
  put16(f + 13, crc16_ccitt(f, 13));
  return CAN_LEN;
}

inline size_t encode_status(const CanStatus &s, uint8_t *f) {
  f[0] = SYNC; f[1] = T_STATUS;
  f[2] = s.state; f[3] = s.tec; f[4] = s.rec;
  put16(f + 5, s.tx_ok); put16(f + 7, s.tx_fail); put16(f + 9, s.rx);
  put16(f + 11, crc16_ccitt(f, 11));
  return STATUS_LEN;
}

inline size_t encode_touch(const TouchReport &t, uint8_t *f) {
  f[0] = SYNC; f[1] = T_TOUCH;
  put16(f + 2, t.raw[0]); put16(f + 4, t.raw[1]);
  put16(f + 6, t.threshold[0]); put16(f + 8, t.threshold[1]);
  put16(f + 10, crc16_ccitt(f, 10));
  return TOUCH_LEN;
}

inline size_t encode_settings(const Settings &s, uint8_t *f) {
  f[0] = SYNC; f[1] = T_SETTINGS;
  put16(f + 2, s.touch_threshold[0]); put16(f + 4, s.touch_threshold[1]);
  put16(f + 6, crc16_ccitt(f, 6));
  return SETTINGS_LEN;
}

// Host -> node direction: CAN frames and settings. Feed one byte at a time.
enum HostMsg { HOST_NONE = 0, HOST_CAN = 1, HOST_SETTINGS = 2 };

class HostParser {
 public:
  uint32_t crc_errors = 0;

  // Returns HOST_CAN or HOST_SETTINGS when `b` completes a valid frame, written to `can` or `settings`.
  HostMsg feed(uint8_t b, CanFrame &can, Settings &settings) {
    if (n_ == 0) {
      if (b == SYNC) buf_[n_++] = b;
      return HOST_NONE;
    }
    if (n_ == 1) {
      if (b == T_CAN) { len_ = CAN_LEN; buf_[n_++] = b; }
      else if (b == T_SETTINGS) { len_ = SETTINGS_LEN; buf_[n_++] = b; }
      else n_ = (b == SYNC) ? 1 : 0;      // a repeated 0xA5 may start the real frame
      return HOST_NONE;
    }
    buf_[n_++] = b;
    if (n_ < len_) return HOST_NONE;
    n_ = 0;
    if (crc16_ccitt(buf_, len_ - 2) != get16(buf_ + len_ - 2)) {
      crc_errors++;
      return HOST_NONE;
    }
    if (buf_[1] == T_SETTINGS) {
      settings.touch_threshold[0] = get16(buf_ + 2);
      settings.touch_threshold[1] = get16(buf_ + 4);
      return HOST_SETTINGS;
    }
    if (buf_[4] > 8) { crc_errors++; return HOST_NONE; }
    can.id = get16(buf_ + 2) & 0x7FF;
    can.dlc = buf_[4];
    memcpy(can.data, buf_ + 5, 8);
    return HOST_CAN;
  }

 private:
  uint8_t buf_[CAN_LEN];
  size_t n_ = 0, len_ = CAN_LEN;
};

}  // namespace cglink
