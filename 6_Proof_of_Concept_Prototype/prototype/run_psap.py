"""CabinGuard emergency centre (PSAP) on the network, for the Phase 2 bench.

Run it on a second laptop (best: switching the Wi-Fi off then really cuts the
link) or on the same PC, then point the dashboard at it:

    python run_psap.py                                   # emergency centre, port 8770
    python run_jury_demo.py ... --psap http://<address printed here>:8770

Open the printed address on a phone in the same Wi-Fi to see the dispatcher
page: cause, confidence, pulse, what to bring, and what the message leaves out.
"""
from __future__ import annotations

import argparse
import socket

from cabinguard.paths import DATA


def lan_address() -> str:
    """The address other devices on this network reach (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--host", default="0.0.0.0", help="0.0.0.0 lets phones and other laptops connect")
    ap.add_argument("--key", default=str(DATA / "psap_key.pem"), help="the centre's private key (created if missing)")
    args = ap.parse_args()

    import uvicorn
    from cabinguard.psap_server import create_app

    url = f"http://{lan_address() if args.host in ('0.0.0.0', '') else args.host}:{args.port}"
    print(f"Emergency centre on {url}  (Ctrl+C to stop)")
    print(f"  dashboard: python run_jury_demo.py ... --psap {url}")
    print(f"  phone in the same Wi-Fi: open {url}")
    print("  Windows may ask to allow Python through the firewall: allow it on private networks.")
    uvicorn.run(create_app(args.key), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
