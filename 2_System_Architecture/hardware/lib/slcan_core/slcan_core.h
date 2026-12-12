// CabinGuard-ADI slcan (Lawicel) engine: the text protocol python-can's "slcan"
// interface speaks to a USB-CAN adapter.
//
// Plain C++ (no Arduino). The ESP32 bridge (hardware/can_bridge) plugs the TWAI
// controller in through slcan::Port; the Linux simulator (hardware/sim) plugs in
// a virtual bus. Supported: Sn, O, L, C, t/T/r/R, V, v, N, F, Z, and E (not Lawicel:
// the controller's state and error counters, for check_bridge.py).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

namespace slcan {

// Hardware hooks.
struct Port {
  virtual bool open(bool listen_only, char bitrate_code) = 0;   // '2' 50k ... '6' 500k, '8' 1M
  virtual void close() = 0;
  virtual bool send(uint32_t id, bool ext, bool rtr, uint8_t dlc, const uint8_t *data) = 0;
  virtual void write(const char *s, size_t n) = 0;              // to the host
  // One line "E...\r" describing the controller (state, error counters); false if unsupported.
  virtual bool status(char *out, size_t n) { (void)out; (void)n; return false; }
  virtual ~Port() {}
};

inline bool valid_bitrate(char c) { return c == '2' || c == '3' || c == '4' || c == '5' || c == '6' || c == '8'; }

class Engine {
 public:
  explicit Engine(Port &p) : p_(p) {}
  bool is_open() const { return open_; }

  // One character from the host.
  void feed(char c) {
    if (c == '\r') {
      line_[len_] = 0;
      command(line_, len_);
      len_ = 0;
    } else if (c != '\n') {
      if (len_ < sizeof(line_) - 1) line_[len_++] = c;
      else { len_ = 0; err(); }
    }
  }

  // A frame received on the bus, forwarded to the host as tIIILDD..\r (or T/r/R).
  void received(uint32_t id, bool ext, bool rtr, uint8_t dlc, const uint8_t *data) {
    if (!open_) return;
    char out[32];
    int k = ext ? snprintf(out, sizeof out, "%c%08lX%u", rtr ? 'R' : 'T', (unsigned long)id, (unsigned)dlc)
                : snprintf(out, sizeof out, "%c%03lX%u", rtr ? 'r' : 't', (unsigned long)(id & 0x7FF), (unsigned)dlc);
    if (!rtr)
      for (int i = 0; i < dlc && i < 8; i++) k += snprintf(out + k, sizeof out - k, "%02X", data[i]);
    out[k++] = '\r';
    p_.write(out, k);
  }

 private:
  Port &p_;
  char line_[48];
  size_t len_ = 0;
  bool open_ = false;
  char bitrate_ = '6';

  void ok() { p_.write("\r", 1); }
  void err() { p_.write("\a", 1); }
  void say(const char *s) { size_t n = 0; while (s[n]) n++; p_.write(s, n); }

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

  void send_frame(const char *s, size_t n) {
    bool ext = (s[0] == 'T' || s[0] == 'R');
    bool rtr = (s[0] == 'r' || s[0] == 'R');
    size_t id_len = ext ? 8 : 3;
    uint32_t id, dlc;
    if (!open_ || n < 1 + id_len + 1 || !parse_hex(s + 1, (int)id_len, &id) || !parse_hex(s + 1 + id_len, 1, &dlc) || dlc > 8) {
      err();
      return;
    }
    uint8_t data[8] = {0};
    if (!rtr) {
      if (n != 1 + id_len + 1 + 2 * dlc) { err(); return; }
      for (uint32_t i = 0; i < dlc; i++) {
        uint32_t b;
        if (!parse_hex(s + 2 + id_len + 2 * i, 2, &b)) { err(); return; }
        data[i] = (uint8_t)b;
      }
    }
    if (p_.send(id, ext, rtr, (uint8_t)dlc, data)) say(ext ? "Z\r" : "z\r");
    else err();
  }

  void command(const char *s, size_t n) {
    if (n == 0) { ok(); return; }
    switch (s[0]) {
      case 'S':
        // a host that crashed without sending C leaves the bus open: close it first
        if (open_) { p_.close(); open_ = false; }
        if (n != 2 || !valid_bitrate(s[1])) err();
        else { bitrate_ = s[1]; ok(); }
        break;
      case 'O':
      case 'L':
        if (open_) { ok(); break; }
        open_ = p_.open(s[0] == 'L', bitrate_);
        if (open_) ok(); else err();
        break;
      case 'C':
        if (open_) { p_.close(); open_ = false; }
        ok();
        break;
      case 't': case 'T': case 'r': case 'R': send_frame(s, n); break;
      case 'V': say("V0101\r"); break;
      case 'v': say("vCG01\r"); break;
      case 'N': say("NCG01\r"); break;
      case 'F': say("F00\r"); break;
      case 'Z': ok(); break;
      case 'E': { char b[128]; if (p_.status(b, sizeof b)) say(b); else err(); break; }
      default: err(); break;
    }
  }
};

}  // namespace slcan
