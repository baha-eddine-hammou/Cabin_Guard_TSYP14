"""The dashboard server shuts down cleanly while a browser is still watching the video stream."""
import logging
import socket
import threading
import time
import urllib.request
from types import SimpleNamespace

import pytest

uvicorn = pytest.importorskip("uvicorn")

from cabinguard.demo.server import create_app  # noqa: E402


def test_video_stream_ends_by_itself_at_shutdown(caplog):
    cam = SimpleNamespace(latest_jpeg=b"\xff\xd8jpeg\xff\xd9")
    runner = SimpleNamespace(engine=SimpleNamespace(camera=cam), latest=None, submit=lambda *a: None)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = None
    app = create_app(runner, stopping=lambda: server is not None and server.should_exit)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           timeout_graceful_shutdown=3))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    stream = urllib.request.urlopen(f"http://127.0.0.1:{port}/video.mjpg", timeout=5)
    assert stream.read(7) == b"--frame"                       # a browser is watching
    caplog.set_level(logging.ERROR)
    t0 = time.time()
    server.should_exit = True                                  # what Ctrl+C does
    th.join(timeout=5)
    assert not th.is_alive() and time.time() - t0 < 2.0
    assert not [r for r in caplog.records if "ASGI" in r.getMessage() or "Cancel" in r.getMessage()]
    stream.close()
