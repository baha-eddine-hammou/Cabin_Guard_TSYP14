"""CAN attacks on the 0x120 command, as injected by the jury demo and the bench.

One definition serves the dashboard (``demo.engine``) and the command-line ECU
(``run_realtime.py --attack``), on the in-process bus or on a physical CAN bus:

* ``forge``: a node without the SecOC key claims the next freshness value and
  sends a full stop; the MAC fails.
* ``replay``: a genuine frame captured 3 s earlier is sent again; its freshness
  value is stale.
* ``tamper``: the latest genuine frame with its phase bits flipped and the next
  freshness value claimed; the MAC no longer matches.
* ``implausible``: a compromised ECU with the valid key asks for -6 m/s2,
  beyond the gateway's -4 m/s2 limit; authenticated but rejected as implausible.
"""
from __future__ import annotations

from .can_messages import MRMCommand, MRMCommandTx

ATTACKS = ("forge", "replay", "tamper", "implausible")
REPLAY_AGE = 30                    # the replayed frame was captured this many cycles (3 s) earlier
ATTACKER_KEY = b"\xA5" * 16        # any key but the vehicle's


class AttackInjector:
    """Keeps the genuine 0x120 frames an eavesdropper would capture and builds attack frames."""

    def __init__(self, attacker_key: bytes = ATTACKER_KEY):
        self.attacker = MRMCommandTx(attacker_key)
        self.genuine: list[bytes] = []

    def capture(self, frame: bytes) -> None:
        self.genuine.append(bytes(frame))
        del self.genuine[:-200]

    def ready(self, kind: str) -> bool:
        if kind == "replay":
            return len(self.genuine) > REPLAY_AGE
        if kind == "tamper":
            return bool(self.genuine)
        return kind in ATTACKS

    def frame(self, kind: str, ecu) -> tuple[bytes, str] | None:
        """The attack frame and the name of its sender, or None if it cannot be built yet."""
        if not self.ready(kind):
            return None
        stop = MRMCommand(phase=3, active=True, hazards=True, decel_mss=-4.0, etiology="Seizure", shoulder=True)
        if kind == "forge":
            self.attacker.secoc.fv = ecu.tx.secoc.fv                  # claims the next freshness value
            return self.attacker.frame(stop), "ATTACKER"
        if kind == "replay":
            return self.genuine[-REPLAY_AGE], "ATTACKER"
        if kind == "tamper":
            g = bytearray(self.genuine[-1])
            g[0] ^= 0x0B                                              # flip phase/active bits of a copied frame
            g[4] = (g[4] + 1) & 0xFF                                  # claim the next freshness value
            return bytes(g), "ATTACKER"
        # implausible: -6 m/s^2 is beyond the gateway's -4 m/s^2 limit, so the frame is implausible in every phase
        harsh = MRMCommand(phase=3, active=True, hazards=True, decel_mss=-6.0, etiology="Seizure", shoulder=True)
        return ecu.tx.frame(harsh), "ECU (compromised)"
