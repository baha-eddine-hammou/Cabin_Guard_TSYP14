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
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace cglink {

static const uint8_t SYNC = 0xA5;
static const uint8_t T_SENSOR = 0x5A, T_CAN = 0x5C, T_STATUS = 0x5E;
static const size_t SENSOR_LEN = 24, CAN_LEN = 15, STATUS_LEN = 13;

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

// Host -> node direction: only CAN frames travel this way. Feed one byte at a time.
class HostParser {
 public:
  uint32_t crc_errors = 0;

  // Returns true when `b` completes a valid CAN frame, written to `out`.
  bool feed(uint8_t b, CanFrame &out) {
    if (n_ == 0) {
      if (b == SYNC) buf_[n_++] = b;
      return false;
    }
    if (n_ == 1) {
      if (b == T_CAN) buf_[n_++] = b;
      else n_ = (b == SYNC) ? 1 : 0;      // a repeated 0xA5 may start the real frame
      return false;
    }
    buf_[n_++] = b;
    if (n_ < CAN_LEN) return false;
    n_ = 0;
    if (crc16_ccitt(buf_, 13) != get16(buf_ + 13) || buf_[4] > 8) {
      crc_errors++;
      return false;
    }
    out.id = get16(buf_ + 2) & 0x7FF;
    out.dlc = buf_[4];
    memcpy(out.data, buf_ + 5, 8);
    return true;
  }

 private:
  uint8_t buf_[CAN_LEN];
  size_t n_ = 0;
};

}  // namespace cglink
