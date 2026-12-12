"""Assemble the GitHub Pages site: the jury dashboard with the Python engine running in the browser.

    python 6_Proof_of_Concept_Prototype/prototype/cabinguard/demo/build_web.py _site

Copies the dashboard page (static/), the ``cabinguard`` package sources and the two branch
models into one folder, points the page at ``online.js`` instead of the local server, and
writes ``manifest.json``, the list of files ``online.js`` loads into the browser's Python.
Nothing is duplicated in the repository: the site is built from these files on every deploy
(.github/workflows/pages.yml). Standard library only, so the workflow needs no install step.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

DEMO = Path(__file__).resolve().parent
PACKAGE = DEMO.parent                 # cabinguard/
PROTOTYPE = PACKAGE.parent            # 6_Proof_of_Concept_Prototype/prototype/
MODELS = ("cardiac_branch.joblib", "motion_branch.joblib")    # the two the fusion loads


def build(out: Path) -> list[str]:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for name in ("app.js", "style.css", "online.js"):
        shutil.copy2(DEMO / "static" / name, out / name)
    page = (DEMO / "static" / "index.html").read_text(encoding="utf-8")
    for old, new in (('href="/static/style.css"', 'href="style.css"'),
                     ('<script src="/static/app.js"></script>', '<script src="online.js"></script>\n<script src="app.js"></script>'),
                     ("<title>CabinGuard-ADI live demo</title>", "<title>CabinGuard-ADI online demo</title>")):
        if old not in page:
            raise SystemExit(f"index.html no longer contains {old!r}: update build_web.py")
        page = page.replace(old, new)
    (out / "index.html").write_text(page, encoding="utf-8")

    files = []
    for src in sorted(PACKAGE.rglob("*.py")):
        if "__pycache__" in src.parts:
            continue
        rel = src.relative_to(PROTOTYPE).as_posix()
        files.append(rel)
    files += [f"models/{m}" for m in MODELS]
    for rel in files:
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PROTOTYPE / rel, dst)
    (out / "manifest.json").write_text(json.dumps(files, indent=1), encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")      # serve __init__.py; Jekyll skips names with "_"
    return files


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "_site")
    n = len(build(target))
    print(f"site in {target}: page, {n} engine files")
