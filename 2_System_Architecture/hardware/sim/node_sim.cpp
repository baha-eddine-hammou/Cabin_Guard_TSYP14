// CabinGuard-ADI node simulator (Linux): runs the firmware's protocol code
// (lib/cg_link, lib/slcan_core) as a virtual ESP32.
//
// Each node exposes its "USB serial" as a pseudo-terminal that pyserial and
// python-can open like a COM port, and joins a virtual CAN bus made of UDP
// datagrams on 127.0.0.1. Only the hardware layer is simulated: sensors give
// a seated driver with small motion, and the bus delivers every frame to the
// other nodes.
//
//   node_sim --mode cabin    --port 47001 --peers 47002,47003 --link /path/cabin
//   node_sim --mode bridge   --port 47002 --peers 47001,47003 --link /path/bridge
//   node_sim --mode attacker --port 47003 --peers 47001,47002 --period-ms 500
//
// Build: g++ -std=c++17 -O2 -I ../lib/cg_link -I ../lib/slcan_core node_sim.cpp -o node_sim -lm

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#include <string>
#include <vector>

#include "cg_link.h"
#include "slcan_core.h"

static volatile sig_atomic_t stop_flag = 0;
static void on_signal(int) { stop_flag = 1; }

static double now_s() {
  timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return ts.tv_sec + ts.tv_nsec * 1e-9;
}

// ---------- virtual CAN bus: one UDP datagram per frame ----------
struct Bus {
  int fd = -1;
  std::vector<sockaddr_in> peers;
  uint32_t sent = 0, received = 0;

  bool open(int port, const std::vector<int> &peer_ports) {
    fd = socket(AF_INET, SOCK_DGRAM, 0);
    sockaddr_in a = {};
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a.sin_port = htons((uint16_t)port);
    if (bind(fd, (sockaddr *)&a, sizeof a) != 0) { perror("bind"); return false; }
    fcntl(fd, F_SETFL, O_NONBLOCK);
    for (int p : peer_ports) {
      sockaddr_in b = a;
      b.sin_port = htons((uint16_t)p);
      peers.push_back(b);
    }
    return true;
  }

  // wire format: id u32 LE, flags u8 (bit0 ext, bit1 rtr), dlc u8, data[8]
  void send(uint32_t id, bool ext, bool rtr, uint8_t dlc, const uint8_t *data) {
    uint8_t m[14] = {0};
    cglink::put32(m, id);
    m[4] = (ext ? 1 : 0) | (rtr ? 2 : 0);
    m[5] = dlc > 8 ? 8 : dlc;
    if (!rtr) memcpy(m + 6, data, m[5]);
    for (auto &p : peers) sendto(fd, m, sizeof m, 0, (sockaddr *)&p, sizeof p);
    sent++;
  }

  bool recv(uint32_t &id, bool &ext, bool &rtr, uint8_t &dlc, uint8_t *data) {
    uint8_t m[14];
    ssize_t n = ::recv(fd, m, sizeof m, 0);
    if (n != (ssize_t)sizeof m) return false;
    id = (uint32_t)(m[0] | (m[1] << 8) | (m[2] << 16) | ((uint32_t)m[3] << 24));
    ext = m[4] & 1;
    rtr = m[4] & 2;
    dlc = m[5] > 8 ? 8 : m[5];
    memcpy(data, m + 6, 8);
    received++;
    return true;
  }
};

// ---------- virtual USB serial: a pseudo-terminal ----------
struct Pty {
  int master = -1, slave = -1;
  std::string path;
  uint32_t dropped = 0;

  bool open(const std::string &link) {
    master = posix_openpt(O_RDWR | O_NOCTTY);
    if (master < 0 || grantpt(master) != 0 || unlockpt(master) != 0) { perror("pty"); return false; }
    path = ptsname(master);
    // Hold the slave open in raw mode, so no echo or line editing touches the binary
    // stream before (or between) host connections.
    slave = ::open(path.c_str(), O_RDWR | O_NOCTTY);
    termios t;
    tcgetattr(slave, &t);
    cfmakeraw(&t);
    tcsetattr(slave, TCSANOW, &t);
    fcntl(master, F_SETFL, O_NONBLOCK);
    if (!link.empty()) {
      unlink(link.c_str());
      if (symlink(path.c_str(), link.c_str()) != 0) { perror("symlink"); return false; }
    }
    return true;
  }

  // A real USB-UART bridge drops data nobody reads; so does this one.
  void write(const void *d, size_t n) {
    ssize_t w = ::write(master, d, n);
    if (w != (ssize_t)n) dropped++;
  }

  ssize_t read(uint8_t *buf, size_t n) { return ::read(master, buf, n); }
};

// ---------- the bridge: slcan engine on the virtual bus ----------
struct SimPort : slcan::Port {
  Bus &bus;
  Pty &pty;
  bool running = false;
  SimPort(Bus &b, Pty &p) : bus(b), pty(p) {}
  bool open(bool, char) override { running = true; return true; }
  void close() override { running = false; }
  bool send(uint32_t id, bool ext, bool rtr, uint8_t dlc, const uint8_t *data) override {
    if (!running) return false;
    bus.send(id, ext, rtr, dlc, data);
    return true;
  }
  void write(const char *s, size_t n) override { pty.write(s, n); }
};

// ---------- the cabin node's simulated sensors: a seated, steering driver ----------
static cglink::SensorSample sample(uint16_t seq, double t) {
  cglink::SensorSample s = {};
  s.seq = seq;
  s.ms = (uint32_t)(t * 1000.0);
  double noise = ((rand() % 2001) - 1000) / 1000.0;
  s.acc[0] = (int16_t)(8192 * (0.02 * sin(2 * M_PI * 0.3 * t) + 0.004 * noise));   // fore-aft sway
  s.acc[1] = (int16_t)(8192 * (0.03 * sin(2 * M_PI * 0.2 * t)));                     // lateral, curves
  s.acc[2] = (int16_t)(8192 * (1.0 + 0.01 * sin(2 * M_PI * 1.7 * t)));               // gravity, road
  s.seat = 2000 + (uint16_t)(50 * sin(2 * M_PI * 0.1 * t));                          // leaning on the seatback
  s.rim = 1200;                                                                      // light grip
  s.touch = 0x03;                                                                    // both hands on the rim
  s.steer = (uint16_t)(2048 + 80 * sin(2 * M_PI * 0.15 * t));                        // small corrections
  return s;
}

static std::vector<int> parse_ports(const char *s) {
  std::vector<int> v;
  while (s && *s) {
    v.push_back(atoi(s));
    const char *c = strchr(s, ',');
    s = c ? c + 1 : nullptr;
  }
  return v;
}

int main(int argc, char **argv) {
  std::string mode = "cabin", link;
  int port = 47001, period_ms = 500;
  double duration = 0;
  std::vector<int> peers;
  for (int i = 1; i + 1 < argc; i += 2) {
    std::string k = argv[i];
    if (k == "--mode") mode = argv[i + 1];
    else if (k == "--port") port = atoi(argv[i + 1]);
    else if (k == "--peers") peers = parse_ports(argv[i + 1]);
    else if (k == "--link") link = argv[i + 1];
    else if (k == "--period-ms") period_ms = atoi(argv[i + 1]);
    else if (k == "--duration") duration = atof(argv[i + 1]);
  }
  signal(SIGINT, on_signal);
  signal(SIGTERM, on_signal);
  srand((unsigned)port);

  Bus bus;
  if (!bus.open(port, peers)) return 1;
  Pty pty;
  if (mode != "attacker" && !pty.open(link)) return 1;
  printf("node_sim %s ready: serial %s, bus port %d\n", mode.c_str(), mode == "attacker" ? "-" : pty.path.c_str(), port);
  fflush(stdout);

  SimPort sp(bus, pty);
  slcan::Engine engine(sp);
  cglink::HostParser host;
  cglink::CanStatus st = {1, 0, 0, 0, 0, 0};
  uint16_t touch_thr[2] = {30, 30};          // firmware default until the host calibrates
  const uint16_t touch_raw[2] = {14, 17};    // both hands on the pads (an untouched pad reads ~60)
  uint16_t seq = 0;
  uint32_t forged = 0;
  const double t0 = now_s();
  double next_sample = t0, next_status = t0 + 1.0, next_attack = t0 + period_ms / 1000.0;
  double next_touch = t0 + 0.2;

  while (!stop_flag && (duration <= 0 || now_s() - t0 < duration)) {
    pollfd p[2] = {{bus.fd, POLLIN, 0}, {pty.master, POLLIN, 0}};
    int nfds = mode == "attacker" ? 1 : 2;
    poll(p, nfds, 2);

    // bus -> node -> host
    uint32_t id;
    bool ext, rtr;
    uint8_t dlc, data[8];
    while (bus.recv(id, ext, rtr, dlc, data)) {
      if (mode == "bridge") engine.received(id, ext, rtr, dlc, data);
      else if (mode == "cabin" && !ext && !rtr) {
        cglink::CanFrame c = {};
        c.id = (uint16_t)id;
        c.dlc = dlc;
        memcpy(c.data, data, dlc);
        uint8_t f[cglink::CAN_LEN];
        pty.write(f, cglink::encode_can(c, f));
        st.rx++;
      }
    }

    // host -> node -> bus
    if (mode != "attacker") {
      uint8_t buf[512];
      ssize_t n;
      while ((n = pty.read(buf, sizeof buf)) > 0) {
        for (ssize_t i = 0; i < n; i++) {
          if (mode == "bridge") {
            engine.feed((char)buf[i]);
          } else {
            cglink::CanFrame c;
            cglink::Settings set;
            cglink::HostMsg m = host.feed(buf[i], c, set);
            if (m == cglink::HOST_CAN) { bus.send(c.id, false, false, c.dlc, c.data); st.tx_ok++; }
            if (m == cglink::HOST_SETTINGS) { touch_thr[0] = set.touch_threshold[0]; touch_thr[1] = set.touch_threshold[1]; }
          }
        }
      }
    }

    double t = now_s();
    if (mode == "cabin") {
      while (t >= next_sample) {                       // 100 Hz, catching up after a stall
        cglink::SensorSample s = sample(seq++, next_sample - t0);
        s.touch = (touch_raw[0] < touch_thr[0] ? 1 : 0) | (touch_raw[1] < touch_thr[1] ? 2 : 0);
        uint8_t f[cglink::SENSOR_LEN];
        pty.write(f, cglink::encode_sensor(s, f));
        next_sample += 0.01;
      }
      if (t >= next_touch) {
        next_touch += 0.2;
        cglink::TouchReport tr = {{touch_raw[0], touch_raw[1]}, {touch_thr[0], touch_thr[1]}};
        uint8_t f[cglink::TOUCH_LEN];
        pty.write(f, cglink::encode_touch(tr, f));
      }
      if (t >= next_status) {
        next_status += 1.0;
        uint8_t f[cglink::STATUS_LEN];
        pty.write(f, cglink::encode_status(st, f));
      }
    }
    if (mode == "attacker" && t >= next_attack) {
      // A node without the SecOC key forges an MRM_Cmd: brake at -4 m/s2, hazards on.
      next_attack += period_ms / 1000.0;
      uint8_t d[8];
      for (int i = 0; i < 8; i++) d[i] = (uint8_t)rand();
      d[0] = 0x31;                                     // phase 1, active, hazards
      d[1] = 48;                                       // -4.0 m/s2 with 0.05 m/s2/bit, offset -6.4
      bus.send(0x120, false, false, 8, d);
      forged++;
      fprintf(stderr, "attacker: forged 0x120 #%u\n", forged);
    }
  }
  printf("node_sim %s stopped: bus sent %u received %u, serial writes dropped %u, host CRC errors %u\n",
         mode.c_str(), bus.sent, bus.received, pty.dropped, host.crc_errors);
  if (!link.empty()) unlink(link.c_str());
  return 0;
}
