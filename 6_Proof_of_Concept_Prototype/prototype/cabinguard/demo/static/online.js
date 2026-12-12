// GitHub Pages build of the jury dashboard. The page cannot reach a Python server, so the same
// engine (cabinguard.demo.runner + engine, same models) runs in the browser on Pyodide, and this
// file hands app.js a socket-like object: app.js renders the records exactly as from the server.
// Every sensor is simulated here; the bench adds the webcam, the ESP32 nodes and a real CAN bus.
"use strict";
(function () {
  // Pyodide 0.27.7 ships scikit-learn 1.6.1, the version the saved models were trained with
  // served from this site when the build copied it (build_web.py --pyodide), else from the CDN
  const PYODIDE = window.CG_PYODIDE ? new URL(window.CG_PYODIDE, location.href).href
    : "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";
  const PACKAGES = ["numpy", "scipy", "scikit-learn", "cryptography", "joblib", "threadpoolctl"];
  const ROOT = "/home/pyodide/prototype";
  const ALLOWED = new Set(["reset", "event", "attack", "fault", "script"]);   // as the server, minus live mimic
  const DT_MS = 100;

  const box = document.createElement("div");
  box.id = "online";
  box.innerHTML = `<div class="card"><h1>CabinGuard-ADI <span>online demo</span></h1>
    <p id="onlineText">Loading Python in your browser: about 30 MB the first time, cached after.</p>
    <div class="bar"><i id="onlineBar"></i></div>
    <p class="small">The same Python engine as the bench prototype runs on this page. Every sensor is
    simulated (synthetic scenario signals); the bench adds a webcam, two ESP32 nodes and a real CAN bus.</p>
    <button id="onlineStart" type="button" hidden>Start</button></div>`;
  const style = document.createElement("style");
  style.textContent = `#online{position:fixed;inset:0;z-index:50;display:grid;place-items:center;
      background:color-mix(in srgb,var(--bg) 88%,transparent)}
    #online .card{max-width:520px;margin:16px;padding:24px 28px;background:var(--surface);
      border:1px solid var(--line);border-radius:10px}
    #online h1{margin:0 0 12px;font-size:22px}#online h1 span{color:var(--muted);font-weight:400}
    #online .small{color:var(--text-2);font-size:13px}
    #online .bar{height:6px;background:var(--surface-2);border-radius:3px;overflow:hidden}
    #online .bar i{display:block;height:100%;width:0;background:var(--normal);transition:width .3s}
    #online button{margin-top:8px;font-size:16px;padding:8px 22px}`;
  document.head.appendChild(style);
  const say = (text, pct) => {
    document.getElementById("onlineText").textContent = text;
    if (pct != null) document.getElementById("onlineBar").style.width = pct + "%";
  };

  function loadScript(src) {
    return new Promise((ok, fail) => {
      const s = document.createElement("script");
      s.src = src; s.onload = ok; s.onerror = () => fail(new Error("could not load " + src));
      document.head.appendChild(s);
    });
  }

  async function boot(sock) {
    document.body.appendChild(box);
    const staged = document.getElementById("stagedBtn");
    if (staged) staged.hidden = true;             // live mimic needs the bench's live channels
    const sub = document.querySelector(".brand .sub");
    if (sub) sub.textContent = "online demo, all sensors simulated";
    await loadScript(PYODIDE + "pyodide.js");
    const py = await loadPyodide({ indexURL: PYODIDE });
    say("Loading numpy, scipy, scikit-learn and cryptography.", 35);
    await py.loadPackage(PACKAGES);
    say("Loading the CabinGuard-ADI engine and its two models.", 80);
    const files = await (await fetch("manifest.json", { cache: "no-cache" })).json();
    await Promise.all(files.map(async (f) => {
      const r = await fetch(f, { cache: "no-cache" });
      if (!r.ok) throw new Error(`${f}: HTTP ${r.status}`);
      const path = `${ROOT}/${f}`;
      py.FS.mkdirTree(path.slice(0, path.lastIndexOf("/")));
      py.FS.writeFile(path, new Uint8Array(await r.arrayBuffer()));
    }));
    py.runPython(`
import sys
sys.path.insert(0, "${ROOT}")
from cabinguard.demo.engine import DemoEngine, to_json
from cabinguard.demo.runner import DemoRunner
runner = DemoRunner(DemoEngine())
def tick():
    return to_json(runner.tick())
def submit(name, arg):
    runner.submit(name, arg)
`);
    const tick = py.globals.get("tick");
    const submit = py.globals.get("submit");
    sock.send = (text) => {
      const m = JSON.parse(text);
      if (m && ALLOWED.has(m.cmd) && (m.arg == null || typeof m.arg === "string")) submit(m.cmd, m.arg ?? null);
    };
    say("Ready. Try the 2-minute runs, then Forge, Replay, Blind camera or Cellular down.", 100);
    const start = document.getElementById("onlineStart");
    start.hidden = false;
    start.focus();
    start.addEventListener("click", () => {
      box.remove();
      sock.readyState = 1;
      if (sock.onopen) sock.onopen();
      document.getElementById("conn").textContent = "in your browser";
      let due = performance.now();
      const loop = () => {
        try {
          const text = tick();
          if (sock.onmessage) sock.onmessage({ data: text });
        } catch (e) {
          console.error(e);              // keep pacing: the clock stops on the page, the console says why
        }
        due += DT_MS;
        const wait = due - performance.now();
        if (wait < -1000) due = performance.now();      // background tab: re-anchor instead of bursting
        setTimeout(loop, Math.max(0, wait));
      };
      loop();
    }, { once: true });
  }

  window.CGOnline = {
    open() {
      const sock = { readyState: 0, onopen: null, onmessage: null, onclose: null, send() {} };
      boot(sock).catch((e) => {
        console.error(e);
        say("Could not start the engine in this browser: " + e.message + ". Reload the page; if it persists, try a recent Chrome, Edge or Firefox.");
      });
      return sock;
    },
  };
})();
