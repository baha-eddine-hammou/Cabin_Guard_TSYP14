"""Online demo build: the page loads online.js, the manifest carries the engine and its models, the
browser accepts no command the server would refuse, and the runner ticks without its thread."""
import json
import re
from pathlib import Path

from cabinguard.demo import build_web
from cabinguard.demo.engine import DemoEngine, to_json
from cabinguard.demo.runner import SCRIPT, DemoRunner
from cabinguard.demo.server import ALLOWED

STATIC = Path(build_web.DEMO) / "static"


def test_site_has_page_engine_and_models(tmp_path):
    out = tmp_path / "site"
    files = build_web.build(out)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert page.index('src="online.js"') < page.index('src="app.js"')
    assert "/static/" not in page                        # relative paths: Pages serves under /<repo>/
    assert json.loads((out / "manifest.json").read_text()) == files
    for f in ("cabinguard/demo/engine.py", "cabinguard/demo/runner.py", "cabinguard/fusion.py",
              "models/cardiac_branch.joblib", "models/motion_branch.joblib"):
        assert f in files
    assert all((out / f).is_file() for f in files)
    assert (out / ".nojekyll").exists()                  # or Pages drops every __init__.py


def test_online_commands_are_a_subset_of_the_server():
    js = (STATIC / "online.js").read_text(encoding="utf-8")
    allowed = set(re.findall(r'"(\w+)"', re.search(r"const ALLOWED = new Set\(\[(.*?)\]\)", js).group(1)))
    assert allowed and allowed <= ALLOWED
    assert "staged" not in allowed                       # live mimic needs the bench's live channels


def test_runner_ticks_without_its_thread():
    r = DemoRunner(DemoEngine())
    r.submit("script", "seizure")
    recs = [r.tick() for _ in range(3)]
    assert [x["k"] for x in recs] == [1, 2, 3]
    assert recs[-1]["script_running"] and recs[-1]["cue"] == SCRIPT[0][3]
    assert r.latest is recs[-1] and recs[-1]["timing"]["compute_p99_ms"] is not None
    to_json(recs[-1])
