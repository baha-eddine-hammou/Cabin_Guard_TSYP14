"""CabinGuard-ADI configuration constants.

Regulatory figures (UNECE R157 deceleration, phase timing) are design targets
for a prototype, not certified values.
"""

# Sampling Frequencies (Hz)
SAMPLE_RATE_CAMERA_HZ = 60.0       # Near-Infrared Video (60 FPS)
SAMPLE_RATE_IMU_HZ = 100.0         # Headrest MPU6050 Accelerometer
SAMPLE_RATE_FSR_HZ = 50.0          # Seatback Force-Sensing Resistors
SAMPLE_RATE_FUSION_HZ = 10.0       # Edge AI Bayesian Decision Loop (100 ms period)
FUSION_DT = 1.0 / SAMPLE_RATE_FUSION_HZ  # 0.100 seconds

# Algorithm 1: Watchdog & Decision Thresholds
CONFIDENCE_THRESHOLD_GAMMA = 0.85   # Posterior probability threshold for confirmation
VERIFICATION_DURATION_S = 2.0      # Required persistence time before safety action (seconds)
VERIFICATION_CYCLES = int(VERIFICATION_DURATION_S / FUSION_DT) # 20 consecutive cycles

# Optical / Camera Fault Thresholds
MIN_OPTICAL_SNR_DB = -15.0         # Below -15 dB: switch to Degraded Mode 1 (bypasses vision)
SPOOF_HR_MIN_TORQUE_NM = 1.0       # Anti-spoofing: steering torque that proves an active driver

# Vehicle Dynamics & UNECE R157 MRM Parameters
HIGHWAY_CRUISE_SPEED_KMH = 100.0   # 100 km/h initial speed
HIGHWAY_CRUISE_SPEED_MS = HIGHWAY_CRUISE_SPEED_KMH / 3.6  # 27.78 m/s
MRM_TARGET_DECEL_MSS = -3.2        # Controlled deceleration (-3.2 m/s^2, limit <= -4.0)
LANE_WIDTH_M = 3.5                 # Standard highway lane width (meters)
SHOULDER_OFFSET_M = -7.0           # Right emergency shoulder (2 lanes across = -7.0 m)

# UNECE R157 Phase Timings (seconds from t_event_verified)
PHASE_1_DURATION_S = 3.0           # Pre-alert: 0 to 3 s (chime, haptic pulse, override allowed)
# Escalation from 3 s: hazards on first, so traffic behind is warned before the car slows
PHASE_2_BRAKE_S = 4.0              # gentle in-lane braking from 4 s ...
PHASE_2_DECEL_MSS = -1.0           # ... at -1 m/s^2
PHASE_3_START_S = 5.0              # Active MRM from 5 s: -3.2 m/s^2 and the move to the shoulder
# The driver is already judged incapacitated when Phase 1 ends, so the stop does not wait for the
# ~10 s transition demand UN R157 gives a healthy driver asked to take back control.
DRIVER_OVERRIDE_TORQUE_NM = 4.0    # Manual torque > 4.0 Nm cancels MRM during Phase 1

# Unresponsive-driver path: a stop that needs no medical evidence. Active only while a sensor is
# lost (degraded level >= 1) and the steering channel still reports, so missing data never blocks
# a needed stop; it starts the normal Phase 1 alert, which the driver can cancel.
UNRESPONSIVE_S = 10.0              # no steering input this long starts the driver check
UNRESPONSIVE_TORQUE_STEP_NM = 0.15 # steering torque spanning this much within 1 s is driver input
UNRESPONSIVE_MIN_SPEED_MS = 2.0    # only while the vehicle moves

# Cause-specific response: a convulsing leg can hold the accelerator down, so for a seizure the
# gateway ignores the accelerator from Phase 1 on and the vehicle coasts until braking starts.
THROTTLE_CUT_COAST_MSS = -0.4      # drag and engine braking with the accelerator ignored

# Telematics & CAN-FD Specifications
CAN_MRM_MSG_ID = 0x120             # CAN-FD Arb ID for CabinGuard MRM Command
CAN_STATUS_MSG_ID = 0x121          # CAN-FD Arb ID for Sensor Telemetry Stream
MEC_PAYLOAD_SIZE_BYTES = 76        # Anonymized 76-byte Medical Extension Container

