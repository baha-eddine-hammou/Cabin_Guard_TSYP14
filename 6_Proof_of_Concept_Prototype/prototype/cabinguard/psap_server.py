"""The emergency centre (PSAP) as a network service, for the Phase 2 bench.

It holds the centre's private key, decrypts and verifies each sealed MEC that a
vehicle POSTs (ECIES, ECDSA signature, freshness, replay), and shows a
dispatcher page that a phone or a second laptop on the same network can open.

    GET  /           dispatcher page (polls /incidents every second)
    GET  /key        the centre's public key (PEM): the vehicle seals the MEC to it
    POST /register   a vehicle's pseudonymous signing key (PEM) becomes trusted
    POST /mec        a sealed MEC (raw bytes): 200 with the decoded fields, or 422 with the reason
    GET  /incidents  everything received and rejected, as JSON

Key distribution is simplified for the bench: in a deployment the centre's key
would be provisioned in the vehicle and the vehicle's key certified by a PKI,
not exchanged over these endpoints.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .emergency_link import PSAPReceiver, ems_guidance

NOT_INCLUDED = ["identity (no name, VIN or plate)", "location (it travels in the eCall MSD)",
                "raw physiological signals or video"]


def load_or_create_key(path: Path) -> ec.EllipticCurvePrivateKey:
    """The centre keeps its key across restarts, so a vehicle's sealed messages stay readable."""
    path = Path(path)
    if path.exists():
        return serialization.load_pem_private_key(path.read_bytes(), password=None)
    key = ec.generate_private_key(ec.SECP256R1())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    return key


def create_app(key_path: Path):
    receiver = PSAPReceiver(load_or_create_key(key_path))
    lock = threading.Lock()
    incidents: list[dict] = []
    vehicles: set[bytes] = set()
    app = FastAPI(title="CabinGuard emergency centre")

    @app.get("/key")
    def key():
        pem = receiver.public_key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        return Response(pem, media_type="application/x-pem-file")

    @app.post("/register")
    async def register(request: Request):
        pem = await request.body()
        pub = serialization.load_pem_public_key(pem)
        with lock:
            if pem not in vehicles:
                vehicles.add(pem)
                receiver.trusted.append(pub)
        return {"ok": True, "vehicles": len(vehicles)}

    @app.post("/mec")
    async def mec(request: Request):
        sealed = await request.body()
        with lock:
            before = dict(receiver.rejected)
            m = receiver.receive(sealed, int(time.time()))
            if m is None:
                reason = next((k for k, v in receiver.rejected.items() if v > before[k]), "unknown")
                return JSONResponse({"ok": False, "reason": reason}, status_code=422)
            rec = {"ok": True, "received_at": time.strftime("%H:%M:%S"), "etiology": m.etiology,
                   "confidence": round(m.confidence, 2), "latency_ms": m.latency_ms, "sensors_ok": list(m.sensors_ok),
                   "hr_bpm": m.hr_bpm, "seq": m.seq, "timestamp": m.timestamp, "sealed_bytes": len(sealed),
                   "guidance": ems_guidance(m.etiology), "not_included": NOT_INCLUDED}
            incidents.append(rec)
        return rec

    @app.get("/incidents")
    def list_incidents():
        with lock:
            return {"incidents": list(reversed(incidents)), "rejected": dict(receiver.rejected),
                    "vehicles": len(vehicles)}

    @app.get("/")
    def page():
        return HTMLResponse(PAGE)

    return app


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Emergency centre</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--text:#14171c;--muted:#5d6673;--line:#d9dee5;--alert:#c62828;--ok:#2e7d32}
@media (prefers-color-scheme:dark){:root{--bg:#101318;--card:#1a1f27;--text:#e9edf2;--muted:#9aa4b2;--line:#2b323d;--alert:#ff6b6b;--ok:#6fcf73}}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:16px}
h1{font-size:20px;margin:4px 0 2px}.muted{color:var(--muted);font-size:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin:14px 0}
.card.new{border:2px solid var(--alert)}
.big{font-size:26px;font-weight:700;color:var(--alert);margin:0 0 6px}
dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;margin:10px 0}dt{color:var(--muted)}dd{margin:0}
.guide{background:color-mix(in srgb,var(--alert) 10%,transparent);border-radius:8px;padding:10px 12px;margin-top:8px}
.ok{color:var(--ok)}
</style></head><body><main>
<h1>CabinGuard emergency centre</h1>
<div class="muted" id="status">waiting for vehicles…</div>
<div id="list"></div>
</main><script>
const NAMES={Syncope:"Cardiac syncope suspected",Seizure:"Convulsive seizure suspected",Unspecified:"Unresponsive driver, cause unknown"};
let seen=0;
async function tick(){
  try{
    const r=await (await fetch("/incidents",{cache:"no-store"})).json();
    const rej=Object.entries(r.rejected).filter(([,v])=>v>0).map(([k,v])=>`${k} ${v}`).join(", ")||"none";
    document.getElementById("status").textContent=`${r.vehicles} vehicle(s) registered · ${r.incidents.length} emergency message(s) · rejected: ${rej}`;
    document.getElementById("list").innerHTML=r.incidents.map((m,i)=>`<div class="card ${i===0&&r.incidents.length>seen?'new':''}">
      <div class="big">${NAMES[m.etiology]||m.etiology}</div>
      <div class="muted">received ${m.received_at} · signature, freshness and replay checks passed · ${m.sealed_bytes} B sealed (ECIES)</div>
      <div class="guide"><b>Dispatch:</b> ${m.guidance}</div>
      <dl><dt>Confidence</dt><dd>${Math.round(m.confidence*100)} %</dd>
      <dt>Heart rate</dt><dd>${m.hr_bpm==null?"unknown":m.hr_bpm===0?"no pulse":Math.round(m.hr_bpm)+" bpm"}</dd>
      <dt>Sent</dt><dd>${(m.latency_ms/1000).toFixed(1)} s after the first in-car alert</dd>
      <dt>Sensors working</dt><dd>${m.sensors_ok.join(", ")||"none"}</dd>
      <dt>Message no.</dt><dd>${m.seq}</dd>
      <dt>Not included</dt><dd>${m.not_included.join("; ")}</dd></dl></div>`).join("");
  }catch(e){document.getElementById("status").textContent="connection to the centre lost, retrying…";}
}
setInterval(tick,1000);tick();
</script></body></html>
"""
