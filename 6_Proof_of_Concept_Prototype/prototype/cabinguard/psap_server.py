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
:root{color-scheme:light;--bg:#eef2f6;--card:#fff;--text:#0f1b2d;--muted:#5b6778;--line:#dde3ea;
--alert:#c62828;--alert-bg:#fdecec;--ok:#1b7f3b;--ok-bg:#e6f4ea;--accent:#0b5cad;--accent-bg:#e7f0fb}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header{background:#0f1b2d;color:#fff;padding:14px 24px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
header h1{font-size:18px;margin:0;font-weight:650;letter-spacing:.2px}
header .sub{color:#a9b7c9;font-size:13px}
.pill{display:inline-flex;align-items:center;gap:6px;border-radius:999px;padding:3px 10px;font-size:12.5px;font-weight:600}
.pill.on{background:#16a34a;color:#fff}.pill.off{background:#b45309;color:#fff}
.dot{width:7px;height:7px;border-radius:50%;background:currentColor}
.stats{margin-left:auto;display:flex;gap:18px;font-size:13px;color:#d6dfeb}.stats b{color:#fff;font-size:15px}
main{max-width:980px;margin:0 auto;padding:20px 16px}
.empty{background:var(--card);border:1px dashed var(--line);border-radius:14px;padding:40px;text-align:center;color:var(--muted)}
.card{background:var(--card);border:1px solid var(--line);border-left:6px solid var(--alert);border-radius:14px;padding:18px 20px;margin:0 0 16px;box-shadow:0 1px 2px rgba(15,27,45,.06)}
.card.old{border-left-color:#9aa6b6;opacity:.85}
.top{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.big{font-size:24px;font-weight:750;color:var(--alert);margin:0}
.card.old .big{color:var(--text)}
.badge{background:var(--alert);color:#fff;border-radius:6px;padding:2px 8px;font-size:12px;font-weight:700;letter-spacing:.5px}
.time{margin-left:auto;color:var(--muted);font-size:13px}
.checks{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0 14px}
.chk{background:var(--ok-bg);color:var(--ok);border-radius:999px;padding:3px 10px;font-size:12.5px;font-weight:600}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.tile{background:var(--bg);border-radius:10px;padding:10px 12px}
.tile .k{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.5px}
.tile .v{font-size:20px;font-weight:700;margin-top:2px}
.tile .v.small{font-size:14px;font-weight:600}
.guide{background:var(--alert-bg);border-radius:10px;padding:12px 14px;margin-top:14px}
.guide b{color:var(--alert)}
.priv{margin-top:12px;background:var(--accent-bg);color:#123a66;border-radius:10px;padding:10px 14px;font-size:13.5px}
.priv b{color:var(--accent)}
.foot{color:var(--muted);font-size:12.5px;margin-top:10px}
@media (max-width:640px){header{padding:12px 16px;gap:10px}header h1{font-size:17px}header .sub{font-size:12px}.stats{margin-left:0;gap:12px}main{padding:12px 10px}.card{padding:14px 14px;border-left-width:5px}.big{font-size:20px}.time{margin-left:0;width:100%;font-size:12px}.checks{gap:5px;margin:8px 0 10px}.chk{font-size:11px;padding:2px 8px}.tiles{grid-template-columns:repeat(2,1fr);gap:8px}.tile{padding:8px 10px}.tile .v{font-size:18px}.tile .v.small{font-size:13px}.guide,.priv{padding:10px 12px;font-size:13.5px;margin-top:10px}}
</style></head><body>
<header><div><h1>CabinGuard &middot; Emergency centre</h1><div class="sub">Medical messages from vehicles, verified and decrypted on arrival</div></div>
<span class="pill on" id="conn"><span class="dot"></span>Online</span>
<div class="stats"><span><b id="nveh">0</b> <span id="lveh">vehicles</span></span><span><b id="nmsg">0</b> <span id="lmsg">messages</span></span><span><b id="nrej">0</b> rejected</span></div></header>
<main><div id="list"><div class="empty">Waiting for an emergency message&hellip;</div></div></main>
<script>
const NAMES={Syncope:"Cardiac syncope suspected",Seizure:"Convulsive seizure suspected",
  Unspecified:"Unresponsive driver, cause unknown",Unknown:"Unresponsive driver, cause unknown"};
let seen=0;
function hr(m){return m.hr_bpm==null?"unknown":m.hr_bpm===0?"no pulse":Math.round(m.hr_bpm)+" bpm";}
async function tick(){
  const conn=document.getElementById("conn");
  try{
    const r=await (await fetch("/incidents",{cache:"no-store"})).json();
    conn.className="pill on";conn.innerHTML='<span class="dot"></span>Online';
    const rej=Object.values(r.rejected).reduce((a,b)=>a+b,0);
    document.getElementById("nveh").textContent=r.vehicles;
    document.getElementById("nmsg").textContent=r.incidents.length;
    document.getElementById("nrej").textContent=rej;
    document.getElementById("lveh").textContent=r.vehicles===1?"vehicle":"vehicles";
    document.getElementById("lmsg").textContent=r.incidents.length===1?"message":"messages";
    if(!r.incidents.length)return;
    const fresh=r.incidents.length>seen;
    document.getElementById("list").innerHTML=r.incidents.map((m,i)=>`<div class="card ${i===0?'':'old'}">
      <div class="top"><p class="big">${NAMES[m.etiology]||m.etiology}</p>${i===0&&fresh?'<span class="badge">NEW</span>':''}
        <span class="time">received ${m.received_at} &middot; message no. ${m.seq}</span></div>
      <div class="checks"><span class="chk">&#10003; Signature verified (ECDSA P-256)</span><span class="chk">&#10003; Fresh, not a replay</span>
        <span class="chk">&#10003; Decrypted (ECIES), ${m.sealed_bytes} B</span></div>
      <div class="tiles">
        <div class="tile"><div class="k">Confidence</div><div class="v">${Math.round(m.confidence*100)} %</div></div>
        <div class="tile"><div class="k">Heart rate</div><div class="v">${hr(m)}</div></div>
        <div class="tile"><div class="k">Sent after alert</div><div class="v">${(m.latency_ms/1000).toFixed(1)} s</div></div>
        <div class="tile"><div class="k">Sensors working</div><div class="v small">${m.sensors_ok.join(", ")||"none"}</div></div>
      </div>
      <div class="guide"><b>Dispatch:</b> ${m.guidance}</div>
      <div class="priv"><b>Not in the message:</b> ${m.not_included.join("; ")}</div></div>`).join("");
    seen=r.incidents.length;
  }catch(e){conn.className="pill off";conn.innerHTML='<span class="dot"></span>Connection lost, retrying';}
}
setInterval(tick,1000);tick();
</script></body></html>
"""
