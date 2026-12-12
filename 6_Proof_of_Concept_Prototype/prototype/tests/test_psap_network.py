"""The emergency centre on a real network: run_psap.py's server and the vehicle's network bearer."""
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

from cabinguard.demo.engine import DemoEngine  # noqa: E402
from cabinguard.pipeline import VehicleSide  # noqa: E402
from cabinguard.psap_server import create_app  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def psap(tmp_path):
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(tmp_path / "psap_key.pem"), host="127.0.0.1", port=port,
                                           log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url + "/key", timeout=0.5)
            break
        except OSError:
            time.sleep(0.05)
    yield url
    server.should_exit = True
    th.join(timeout=5)


def _incidents(url):
    return json.loads(urllib.request.urlopen(url + "/incidents", timeout=2).read())


def _run_until(engine, t, pred, max_s):
    rec = None
    end = t + max_s
    while t < end:
        t += 0.1
        rec = engine.step(t)
        time.sleep(0.002)                      # let the network thread work, as the 100 ms pacing would
        if pred(rec):
            break
    return rec, t


def test_sealed_message_crosses_the_network_and_reaches_the_dispatcher(psap):
    e = DemoEngine(psap_url=psap)
    rec, t = _run_until(e, 100.0, lambda r: False, 1.0)
    assert rec["provenance"]["comms"].startswith("REAL IP network")
    e.submit("event", "seizure")
    rec, t = _run_until(e, t, lambda r: r["telematics"]["state"] == "Acknowledged", 90.0)
    assert rec["telematics"]["state"] == "Acknowledged" and rec["telematics"]["psap"] == "remote"
    assert rec["telematics"]["mec"]["etiology"] == "Seizure" and "airway" in rec["telematics"]["mec"]["guidance"]
    r = _incidents(psap)
    assert r["vehicles"] == 1 and len(r["incidents"]) == 1
    inc = r["incidents"][0]
    assert inc["etiology"] == "Seizure" and inc["sealed_bytes"] == 137 and "airway" in inc["guidance"]
    assert any("identity" in x for x in inc["not_included"])
    assert rec["vehicle"]["throttle_cut"] in (True, False)       # recorded for the dashboard


def test_network_cut_queues_the_message_and_delivers_it_when_the_link_returns(psap):
    e = DemoEngine(psap_url=psap)
    link = e.vehicle.remote
    link.url = f"http://127.0.0.1:{_free_port()}"                # Wi-Fi off: nothing answers there
    e.submit("event", "syncope")
    rec, t = _run_until(e, 100.0, lambda r: r["telematics"]["state"] == "Queued", 120.0)
    tm = rec["telematics"]
    assert tm["state"] == "Queued"
    assert [b for _, b, ok in tm["bearer_log"]][-5:] == ["IP network"] * 4 + ["sms (no modem on the bench)"]
    assert not any(ok for _, _, ok in tm["bearer_log"])
    assert rec["mrm"]["state"] in ("PHASE_3_ACTIVE_MRM", "PHASE_4_STANDSTILL")   # the stop never waited
    assert _incidents(psap)["incidents"] == []
    link.url = psap                                                # Wi-Fi back
    rec, t = _run_until(e, t, lambda r: r["telematics"]["state"] == "Acknowledged", 40.0)
    assert rec["telematics"]["state"] == "Acknowledged"
    assert [i["etiology"] for i in _incidents(psap)["incidents"]] == ["Syncope"]


def test_unreachable_centre_is_reported_at_start(tmp_path):
    with pytest.raises(ConnectionError, match="run_psap.py"):
        VehicleSide(bytes(16), psap_url=f"http://127.0.0.1:{_free_port()}")


def test_centre_rejects_a_tampered_message(psap):
    req = urllib.request.Request(psap + "/mec", data=bytes(137), method="POST")
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=2)
    assert err.value.code == 422 and json.loads(err.value.read())["reason"] == "decrypt"
    assert _incidents(psap)["rejected"]["decrypt"] == 1


def _serve(key_path, port):
    server = uvicorn.Server(uvicorn.Config(create_app(key_path), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url + "/key", timeout=0.5)
            return server, th, url
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("centre did not start")


def test_centre_restart_during_an_outage_still_accepts_the_queued_message(tmp_path):
    key, port = tmp_path / "psap_key.pem", _free_port()
    server, th, url = _serve(key, port)
    e = DemoEngine(psap_url=url)
    server.should_exit = True                                       # the centre goes down (Ctrl+C on run_psap.py)
    th.join(timeout=5)
    e.submit("event", "syncope")
    rec, t = _run_until(e, 100.0, lambda r: r["telematics"]["state"] == "Queued", 120.0)
    assert rec["telematics"]["state"] == "Queued"
    server, th, url = _serve(key, port)                             # restarted: same key file, no vehicles known
    try:
        assert _incidents(url)["vehicles"] == 0
        rec, t = _run_until(e, t, lambda r: r["telematics"]["state"] == "Acknowledged", 40.0)
        assert rec["telematics"]["state"] == "Acknowledged"
        assert [i["etiology"] for i in _incidents(url)["incidents"]] == ["Syncope"]
    finally:
        server.should_exit = True
        th.join(timeout=5)


def test_reset_while_the_centre_is_down_keeps_the_dashboard_running(tmp_path):
    key, port = tmp_path / "psap_key.pem", _free_port()
    server, th, url = _serve(key, port)
    e = DemoEngine(psap_url=url)
    server.should_exit = True                                       # centre stopped, then the operator presses Esc
    th.join(timeout=5)
    e.submit("reset")
    rec, t = _run_until(e, 100.0, lambda r: False, 0.5)
    assert rec["k"] >= 1 and rec["telematics"]["psap"] == "remote"
    e.submit("event", "syncope")
    rec, t = _run_until(e, t, lambda r: r["telematics"]["state"] == "Queued", 120.0)
    assert rec["telematics"]["state"] == "Queued"
    server, th, url = _serve(key, port)
    try:
        rec, t = _run_until(e, t, lambda r: r["telematics"]["state"] == "Acknowledged", 40.0)
        assert rec["telematics"]["state"] == "Acknowledged"
    finally:
        server.should_exit = True
        th.join(timeout=5)
