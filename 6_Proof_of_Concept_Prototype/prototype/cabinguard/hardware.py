"""Phase 2 hardware front ends: ESP32 sensor node, camera, and CAN bus.

Everything here produces or consumes the same objects the simulator and the
pipeline use (``SensorSnapshot`` and the ``Bus`` interface), so the detection,
watchdog and safety code runs unchanged on a bench or in a vehicle.

Optional dependencies are imported lazily: ``pyserial`` for the sensor node,
``opencv-contrib-python`` and ``mediapipe`` (0.10.30+, Tasks FaceLandmarker) for the camera, ``python-can`` for CAN.

Sensor-node frame (little endian, 24 bytes, 100 Hz):

    0   2  sync 0xA5 0x5A
    2   2  sequence number (wraps)
    4   4  node time, ms
    8   6  acceleration x, y, z, int16, MPU6050 at +-4 g (8192 LSB/g)
    14  2  seatback FSR, 12-bit ADC
    16  2  wheel-rim grip force FSR, 12-bit ADC
    18  1  capacitive touch zones (bit 0 left, bit 1 right)
    19  2  steering proxy, 12-bit ADC (bench potentiometer or torque sensor)
    21  1  status flags (bit 0 IMU I2C error)
    22  2  CRC-16/CCITT-FALSE over bytes 0..21
"""
from __future__ import annotations

import logging
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .simulator import SensorSnapshot
from .vision import (CHIN, FOREHEAD, LEFT_EYE, NOSE_TIP, RIGHT_EYE, RPPGTracker, eye_aspect_ratio,
                     head_pitch_deg)

clock = time.perf_counter          # one high-resolution clock for every timestamp on the host

SYNC = b"\xA5\x5A"
FRAME = struct.Struct("<2sHI3hHHBHBH")
# The cabin node (2_System_Architecture/hardware/cabin_node) also carries CAN over the same
# USB link; lib/cg_link/cg_link.h is the firmware side of these three formats.
CAN_SYNC = b"\xA5\x5C"
CAN_FRAME = struct.Struct("<2sHB8sH")            # id, dlc, data[8], CRC: 15 bytes, both directions
STATUS_FRAME = struct.Struct("<2sBBBHHHH")       # state, tec, rec, tx_ok, tx_fail, rx, CRC: 13 bytes
TOUCH_FRAME = struct.Struct("<2sHHHHH")         # raw left, raw right, threshold left, right, CRC: 12 bytes
SETTINGS_FRAME = struct.Struct("<2sHHH")         # touch threshold left, right, CRC: 8 bytes, host to node
CAN_STATES = {0: "stopped", 1: "running", 2: "bus-off", 3: "recovering", 4: "not started"}
_FRAME_LEN = {0x5A: FRAME.size, 0x5C: CAN_FRAME.size, 0x5E: STATUS_FRAME.size, 0x5B: TOUCH_FRAME.size}
ACC_LSB_PER_G = 8192.0
IMU_FS = 100.0
FSR_FULL_SCALE = 4095.0
GRIP_CLENCH_ADC = 3000          # rim force above which the grip counts as clenched
STEER_NM_PER_COUNT = 10.0 / 2048.0   # bench proxy: full potentiometer travel = +-10 Nm


def crc16_ccitt(data: bytes, crc: int = 0xFFFF) -> int:
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


@dataclass
class NodeSample:
    seq: int
    node_ms: int
    acc_g: tuple
    fsr: float
    grip_force: int
    touch: int
    steer_nm: float
    imu_error: bool
    host_t: float
    seat_adc: int = 0              # raw 12-bit readings, for the bench calibration
    steer_adc: int = 2048


def encode_node_frame(seq, node_ms, acc_raw, fsr, grip_force, touch, steer, flags=0) -> bytes:
    """Reference encoder (used by tests and the firmware's documentation)."""
    body = FRAME.pack(SYNC, seq & 0xFFFF, node_ms & 0xFFFFFFFF, *acc_raw, fsr, grip_force, touch, steer, flags, 0)[:-2]
    return body + struct.pack("<H", crc16_ccitt(body))


def encode_settings_frame(touch_threshold_left: int, touch_threshold_right: int) -> bytes:
    """Touch thresholds for a cabin node, which stores them in its flash."""
    body = SETTINGS_FRAME.pack(b"\xA5\x5D", int(touch_threshold_left) & 0xFFFF, int(touch_threshold_right) & 0xFFFF, 0)[:-2]
    return body + struct.pack("<H", crc16_ccitt(body))


def encode_can_frame(arb_id: int, data: bytes) -> bytes:
    """A CAN frame on the cabin node's USB link (host to node or node to host)."""
    data = bytes(data)
    if len(data) > 8:
        raise ValueError("classic CAN carries at most 8 data bytes")
    body = CAN_FRAME.pack(CAN_SYNC, arb_id & 0x7FF, len(data), data.ljust(8, b"\0"), 0)[:-2]
    return body + struct.pack("<H", crc16_ccitt(body))


class NodeParser:
    """Byte-stream parser with resynchronisation, CRC check and gap counting.

    Sensor samples are returned by ``feed``; CAN frames and bus-status frames from a cabin
    node are collected in ``can_frames`` and ``can_status``.
    """

    def __init__(self):
        self.buf = bytearray()
        self.crc_errors = 0
        self.lost = 0
        self._last_seq: int | None = None
        self.can_frames: list[tuple[int, bytes]] = []
        self.can_status: dict | None = None
        self.touch_report: dict | None = None

    def feed(self, data: bytes, host_t: float) -> list[NodeSample]:
        self.buf += data
        out = []
        while True:
            i = self.buf.find(0xA5)
            if i < 0:
                self.buf.clear()
                return out
            if len(self.buf) - i < 2:
                del self.buf[:i]
                return out
            kind = self.buf[i + 1]
            size = _FRAME_LEN.get(kind)
            if size is None:
                del self.buf[:i + 1]
                continue
            if len(self.buf) - i < size:
                del self.buf[:i]
                return out
            raw = bytes(self.buf[i:i + size])
            if crc16_ccitt(raw[:-2]) != struct.unpack("<H", raw[-2:])[0]:
                self.crc_errors += 1
                del self.buf[:i + 1]
                continue
            del self.buf[:i + size]
            if kind == 0x5C:
                _, arb, dlc, payload, _ = CAN_FRAME.unpack(raw)
                if dlc <= 8:
                    self.can_frames.append((arb & 0x7FF, payload[:dlc]))
                continue
            if kind == 0x5B:
                _, raw_l, raw_r, thr_l, thr_r, _ = TOUCH_FRAME.unpack(raw)
                self.touch_report = {"raw": (raw_l, raw_r), "threshold": (thr_l, thr_r), "host_t": host_t}
                continue
            if kind == 0x5E:
                _, state, tec, rec, tx_ok, tx_fail, rx, _ = STATUS_FRAME.unpack(raw)
                self.can_status = {"state": CAN_STATES.get(state, str(state)), "tec": tec, "rec": rec,
                                   "tx_ok": tx_ok, "tx_fail": tx_fail, "rx": rx, "host_t": host_t}
                continue
            _, seq, ms, ax, ay, az, fsr, grip, touch, steer, flags, _ = FRAME.unpack(raw)
            if self._last_seq is not None:
                self.lost += (seq - self._last_seq - 1) & 0xFFFF
            self._last_seq = seq
            out.append(NodeSample(seq, ms, (ax / ACC_LSB_PER_G, ay / ACC_LSB_PER_G, az / ACC_LSB_PER_G),
                                  fsr / FSR_FULL_SCALE, grip, touch, (steer - 2048) * STEER_NM_PER_COUNT,
                                  bool(flags & 1), host_t, fsr, steer))


def grip_state(touch: int, grip_force: int, clench_adc: float = GRIP_CLENCH_ADC) -> str:
    if grip_force >= clench_adc:
        return "CLENCHED"
    return "ACTIVE" if touch else "DISENGAGED"


class SerialSensorNode:
    """Reads the ESP32 node on a background thread and keeps the last 2 s of IMU data."""

    def __init__(self, port: str, baud: int = 921600, calibration=None):
        import serial  # pyserial
        self.ser = serial.serial_for_url(port, baudrate=baud, timeout=0.02)
        self.calibration = calibration                # cabinguard.calibration.BenchCalibration, or None
        self.history: deque = deque(maxlen=1000)      # last 10 s of samples, for calibrate_bench.py
        self.touch_history: deque = deque(maxlen=100)
        self.touch_report: dict | None = None
        self.parser = NodeParser()
        self.acc: deque = deque(maxlen=int(2 * IMU_FS))
        self.last: NodeSample | None = None
        self.can_rx: deque = deque(maxlen=512)       # frames a cabin node received on the bus
        self.can_status: dict | None = None
        self._lock = threading.Lock()
        self._wlock = threading.Lock()
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop:
            data = self.ser.read(256)
            if data:
                samples = self.parser.feed(data, clock())
                with self._lock:
                    for s in samples:
                        if not s.imu_error:
                            self.acc.append(s.acc_g)
                        self.last = s
                        self.history.append(s)
                    if self.parser.touch_report is not None and self.parser.touch_report is not self.touch_report:
                        self.touch_report = self.parser.touch_report
                        self.touch_history.append(self.touch_report)
                    if self.parser.can_frames:
                        self.can_rx.extend(self.parser.can_frames)
                        self.parser.can_frames.clear()
                    self.can_status = self.parser.can_status

    def send_settings(self, touch_threshold_left: int, touch_threshold_right: int) -> None:
        """Store new touch thresholds on a cabin node (it keeps them across resets)."""
        with self._wlock:
            self.ser.write(encode_settings_frame(touch_threshold_left, touch_threshold_right))

    def send_can(self, arb_id: int, data: bytes) -> None:
        """Ask a cabin node to put one frame on the CAN bus."""
        with self._wlock:
            self.ser.write(encode_can_frame(arb_id, data))

    def take_can(self) -> list[tuple[int, bytes]]:
        with self._lock:
            out = list(self.can_rx)
            self.can_rx.clear()
        return out

    def fill(self, snap: SensorSnapshot) -> None:
        with self._lock:
            s = self.last
            if s is None:
                return
            if not s.imu_error and len(self.acc) == self.acc.maxlen:
                snap.imu_t, snap.imu_window_g = s.host_t, np.array(self.acc)
            snap.seat_t = s.host_t
            cal = self.calibration
            if cal is None:
                snap.fsr_pressure = s.fsr
                snap.grip = grip_state(s.touch, s.grip_force)
                snap.steering_torque_nm = s.steer_nm
            else:
                snap.fsr_pressure = cal.fsr_pressure(s.seat_adc)
                snap.grip = cal.grip(s.touch, s.grip_force)
                snap.steering_torque_nm = cal.steer_nm(s.steer_adc)

    def close(self):
        self._stop = True
        self._thread.join(timeout=1.0)       # let the reader finish its read before the port closes
        self.ser.close()


FACE_MODEL = Path(__file__).resolve().parents[1] / "models" / "face_landmarker.task"
FACE_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/"
                  "face_landmarker/float16/1/face_landmarker.task")


class FaceLandmarks:
    """MediaPipe Tasks FaceLandmarker returning 478 landmarks in pixels, or None.

    The 478 points keep the Face Mesh numbering, so the EAR, forehead, nose and
    chin indices in ``vision`` apply unchanged. ``mp.solutions.face_mesh`` is
    gone from mediapipe 0.10.30 onwards, and the older releases that still ship
    it require numpy < 2, which cannot load the trained models.
    """

    def __init__(self, model_path: Path | str = FACE_MODEL, video: bool = True):
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions
        from mediapipe.tasks.python import vision as mpv
        if not Path(model_path).exists():
            raise FileNotFoundError(f"{model_path} missing; download it from {FACE_MODEL_URL}")
        self.mp, self.video = mp, video
        mode = mpv.RunningMode.VIDEO if video else mpv.RunningMode.IMAGE
        self.det = mpv.FaceLandmarker.create_from_options(mpv.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(model_path)), running_mode=mode, num_faces=1))
        self._last_ms = -1

    def __call__(self, rgb: np.ndarray, t: float | None = None) -> np.ndarray | None:
        img = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        if self.video:
            ms = max(self._last_ms + 1, int((t if t is not None else clock()) * 1000))   # strictly increasing
            self._last_ms = ms
            res = self.det.detect_for_video(img, ms)
        else:
            res = self.det.detect(img)
        if not res.face_landmarks:
            return None
        h, w = rgb.shape[:2]
        return np.array([[q.x * w, q.y * h, q.z * w] for q in res.face_landmarks[0]])

    def close(self) -> None:
        self.det.close()


def face_measures(frame_bgr: np.ndarray, p: np.ndarray) -> dict:
    """EAR, head pitch, forehead colour mean and exposure check from one frame's landmarks.

    The exposure check reads -20 dB for a forehead patch near saturation or near
    black (laser, low light) and +10 dB otherwise; the watchdog compares it with
    ``MIN_OPTICAL_SNR_DB``.
    """
    h, w = frame_bgr.shape[:2]
    ear = 0.5 * (eye_aspect_ratio(p[list(LEFT_EYE), :2]) + eye_aspect_ratio(p[list(RIGHT_EYE), :2]))
    pitch = head_pitch_deg(p[FOREHEAD], p[NOSE_TIP], p[CHIN])
    fx, fy = int(p[FOREHEAD, 0]), int(p[FOREHEAD, 1])
    r = max(4, int(0.04 * w))
    box = (max(0, fx - r), max(0, fy), min(w, fx + r), min(h, fy + 2 * r))
    patch = frame_bgr[box[1]:box[3], box[0]:box[2]]
    if patch.size == 0:
        return {"ear": ear, "pitch": pitch, "rgb": None, "snr": -20.0, "box": box}
    mean_bgr = patch.reshape(-1, 3).mean(axis=0)
    snr = -20.0 if (mean_bgr.max() > 245 or mean_bgr.mean() < 15) else 10.0
    return {"ear": float(ear), "pitch": float(pitch), "rgb": mean_bgr[::-1], "snr": snr, "box": box}


class CameraFrontEnd:
    """OpenCV capture + MediaPipe FaceLandmarker -> EAR, head pitch, rPPG beats.

    Frames are stamped with ``clock()`` (``time.perf_counter``): on Windows
    with Python 3.12 ``time.monotonic`` ticks in about 15.6 ms steps, which
    would quantise the beat times. The rPPG tracker resamples the colour trace
    from its own frame timestamps, so a drifting frame rate does not detune it.
    ``latest_jpeg`` holds the last annotated frame (landmarks drawn) for a
    display. An error in one frame is logged and skipped; it never ends the
    channel.
    """

    def __init__(self, index: int = 0, fps: float = 30.0, model_path: Path | str = FACE_MODEL,
                 annotate: bool = True):
        import cv2
        self.cv2, self.index, self.annotate = cv2, index, annotate
        self.cap = cv2.VideoCapture(index)
        self.cap.set(cv2.CAP_PROP_FPS, fps)
        self.landmarks = FaceLandmarks(model_path, video=True)
        self.rppg = RPPGTracker(fps)
        self.state = {"t": None, "face": False, "snr": -20.0, "ear": None, "pitch": None}
        self.beats: list[float] = []
        self.latest_jpeg: bytes | None = None
        self.frames = 0
        self.errors = 0
        self._lock = threading.Lock()
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="camera")
        self._thread.start()

    def _read(self):
        ok, frame = self.cap.read()
        if ok:
            self._fails = 0
            return frame
        self._fails = getattr(self, "_fails", 0) + 1
        time.sleep(0.05)                     # never busy-loop on a dead camera
        if self._fails % 40 == 0:            # about 2 s without frames: reopen the device
            self.cap.release()
            self.cap = self.cv2.VideoCapture(self.index)
        return None

    def _run(self):
        while not self._stop:
            frame = self._read()
            if frame is None:
                continue
            try:
                self._process(frame, clock())
            except Exception:                     # one bad frame must not end the live channel
                self.errors += 1
                if self.errors in (1, 10, 100):
                    logging.getLogger("cabinguard.camera").exception("frame %d failed", self.frames)

    def _process(self, frame, t: float) -> None:
        cv2 = self.cv2
        self.frames += 1
        p = self.landmarks(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), t)
        if p is None:
            with self._lock:                      # no face: no eye or head values either
                self.state.update(t=t, face=False, ear=None, pitch=None)
            self._keep_jpeg(frame, None, None)
            return
        m = face_measures(frame, p)
        beats = []
        if m["rgb"] is not None:
            self.rppg.push(t, m["rgb"])
            beats, _ = self.rppg.new_beats()
        with self._lock:
            self.state.update(t=t, face=True, snr=m["snr"], ear=m["ear"], pitch=m["pitch"])
            self.beats += beats
        self._keep_jpeg(frame, p, m["box"])

    def _keep_jpeg(self, frame, p, box) -> None:
        if not self.annotate or self.frames % 3:
            return
        cv2 = self.cv2
        img = frame.copy()
        if p is not None:
            for i in LEFT_EYE + RIGHT_EYE:
                cv2.circle(img, (int(p[i, 0]), int(p[i, 1])), 2, (0, 255, 0), -1)
            for i in (NOSE_TIP, CHIN, FOREHEAD):
                cv2.circle(img, (int(p[i, 0]), int(p[i, 1])), 3, (255, 160, 0), -1)
            cv2.rectangle(img, box[:2], box[2:], (0, 200, 255), 1)
        ok, buf = cv2.imencode(".jpg", cv2.resize(img, (640, int(640 * img.shape[0] / img.shape[1]))),
                               [cv2.IMWRITE_JPEG_QUALITY, 70])
        if ok:
            self.latest_jpeg = buf.tobytes()

    def fill(self, snap: SensorSnapshot) -> None:
        with self._lock:
            s = self.state
            snap.camera_t, snap.face_detected, snap.optical_snr_db = s["t"], s["face"], s["snr"]
            snap.ear, snap.pitch_deg = s["ear"], s["pitch"]
            snap.new_beats, self.beats = self.beats, []

    def close(self) -> None:
        self._stop = True
        self._thread.join(timeout=2.0)            # never release the device under a running frame
        self.cap.release()
        self.landmarks.close()


class HardwareSource:
    """Iterates SensorSnapshots at 10 Hz from the live front ends."""

    def __init__(self, node: SerialSensorNode | None, camera: CameraFrontEnd | None):
        self.node, self.camera = node, camera

    def snapshot(self) -> SensorSnapshot:
        snap = SensorSnapshot(t=clock(), camera_t=None, imu_t=None, seat_t=None)
        if self.camera:
            self.camera.fill(snap)
        if self.node:
            self.node.fill(snap)
        return snap


class NodeCanBus:
    """The pipeline's ``Bus`` interface through a cabin node: the ESP32 that reads the sensors
    also carries the edge host's CAN traffic on the same USB link (``run_realtime.py --can node``)."""

    def __init__(self, node: SerialSensorNode):
        self.node = node
        self.frames: list = []

    def send(self, arb_id: int, data: bytes) -> None:
        self.node.send_can(arb_id, data)

    def drain(self) -> list[tuple[int, bytes]]:
        return self.node.take_can()

    def close(self):
        pass                             # the node owns the serial port


class CanBus:
    """python-can backed implementation of the pipeline's ``Bus`` interface."""

    def __init__(self, interface: str = "virtual", channel: str = "cabinguard", bitrate: int = 500000, **extra):
        import can
        kw = {"bitrate": bitrate} if interface in ("socketcan", "slcan", "pcan") else {}
        kw.update(extra)
        self.can = can
        self.bus = can.Bus(interface=interface, channel=channel, receive_own_messages=False, **kw)
        if interface == "slcan":
            # An ESP32 bridge (2_System_Architecture/hardware/can_bridge) can reset when its
            # port opens; drop its boot text and the command acknowledgements before the first frame.
            self.bus.flush()
        self.frames: list = []
        self.garbled = 0                 # slcan lines dropped because they were not ASCII
        # python-can 4.7 reads whole lines out of the slcan buffer, so waiting bytes can be pulled
        # in and checked first; 4.6 reads the port byte by byte and needs that buffer left alone
        self._prefill = interface == "slcan" and tuple(int(x) for x in can.__version__.split(".")[:2]) >= (4, 7)

    def send(self, arb_id: int, data: bytes) -> None:
        self.bus.send(self.can.Message(arbitration_id=arb_id, data=data, is_extended_id=False))

    def _drop_garbled_lines(self, buf) -> None:
        # A non-ASCII line (USB noise, a bridge reset's boot output) is dropped and counted here,
        # before python-can 4.7 ignores it silently; the gateway's freshness check covers what it held.
        port = self.bus.serialPortOrig
        waiting = port.in_waiting
        if waiting:
            buf.extend(port.read(waiting))
        while True:
            ends = [i for i in (buf.find(b"\r"), buf.find(b"\a")) if i >= 0]
            if not ends:
                return
            end = min(ends) + 1
            if max(buf[:end]) < 0x80:
                return
            del buf[:end]
            self.garbled += 1
            if self.garbled == 1 or self.garbled % 100 == 0:
                print(f"slcan: dropped {self.garbled} garbled line(s) from the CAN bridge", flush=True)

    def drain(self) -> list[tuple[int, bytes]]:
        out = []
        buf = getattr(self.bus, "_buffer", None)
        port = getattr(self.bus, "serialPortOrig", None)
        while True:
            if self._prefill:
                self._drop_garbled_lines(buf)
            try:
                msg = self.bus.recv(timeout=0.0)
            except self.can.CanOperationError:
                # python-can 4.6 decodes a line before clearing its buffer, so one non-ASCII byte
                # would fail every later read: drop the garbled line and keep the bus
                if buf is None:
                    raise
                buf.clear()
                self.garbled += 1
                if self.garbled == 1 or self.garbled % 100 == 0:
                    print(f"slcan: dropped {self.garbled} garbled line(s) from the CAN bridge", flush=True)
                continue
            if msg is None:
                # python-can also answers None for a line that is not a frame (the bridge's "z\r"
                # transmit acknowledgement, a dropped line): keep reading while more input waits,
                # whole lines in the buffer (4.7) or bytes still in the port (4.6)
                if buf is not None and (b"\r" in buf or b"\a" in buf or port.in_waiting):
                    continue
                return out
            out.append((msg.arbitration_id, bytes(msg.data)))

    def controller_status(self) -> str | None:
        """The slcan bridge's own controller state (its E command), or None if it has none.

        Reads the port directly, so call it only when no frames are expected.
        """
        port = getattr(self.bus, "serialPortOrig", None)
        if port is None:
            return None
        port.write(b"E\r")
        port.flush()
        got, end = b"", time.monotonic() + 0.5
        while time.monotonic() < end:
            got += port.read(port.in_waiting or 1)
            for line in got.split(b"\r"):
                line = line.lstrip(b"\a")       # a refused frame answers BEL with no line end
                if line.startswith(b"E "):
                    return line.decode(errors="replace")
        return None

    def close(self):
        self.bus.shutdown()
