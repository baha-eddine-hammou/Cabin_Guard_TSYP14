"""Assemble the GitHub Pages site: the jury dashboard with the Python engine running in the browser.

    python 6_Proof_of_Concept_Prototype/prototype/cabinguard/demo/build_web.py _site --pyodide pyodide

Copies the dashboard page (static/), the ``cabinguard`` package sources and the two branch
models into one folder, points the page at ``online.js`` instead of the local server, and
writes ``manifest.json``, the list of files ``online.js`` loads into the browser's Python.
With ``--pyodide`` (an extracted Pyodide release) it also copies the Python runtime and the
packages the engine needs (about 46 MB) into ``pyodide/``, so the page depends on no CDN:
some networks and browser blockers refuse cdn.jsdelivr.net. Without it the page falls back
to the CDN.
Nothing is duplicated in the repository: the site is built from these files on every deploy
(.github/workflows/pages.yml). Standard library only, so the workflow needs no install step.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

DEMO = Path(__file__).resolve().parent
PACKAGE = DEMO.parent                 # cabinguard/
PROTOTYPE = PACKAGE.parent            # 6_Proof_of_Concept_Prototype/prototype/
MODELS = ("cardiac_branch.joblib", "motion_branch.joblib")    # the two the fusion loads
PACKAGES = ("numpy", "scipy", "scikit-learn", "cryptography", "joblib", "threadpoolctl")   # as online.js
PYODIDE_CORE = ("pyodide.js", "pyodide.mjs", "pyodide.asm.js", "pyodide.asm.wasm", "python_stdlib.zip",
                "pyodide-lock.json")


def copy_pyodide(src: Path, dst: Path) -> list[str]:
    """Runtime plus the dependency closure of PACKAGES, each package checked against the lock file."""
    lock = json.loads((src / "pyodide-lock.json").read_text(encoding="utf-8"))["packages"]
    need, todo = set(), list(PACKAGES)
    while todo:
        p = todo.pop()
        if p not in need:
            need.add(p)
            todo += lock[p]["depends"]
    names = list(PYODIDE_CORE)
    for p in sorted(need):
        f = lock[p]["file_name"]
        if hashlib.sha256((src / f).read_bytes()).hexdigest() != lock[p]["sha256"]:
            raise SystemExit(f"{f} does not match pyodide-lock.json")
        names.append(f)
    dst.mkdir(parents=True, exist_ok=True)
    for f in names:
        shutil.copy2(src / f, dst / f)
    return names


def build(out: Path, pyodide: Path | None = None) -> list[str]:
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
    if pyodide is not None:
        copy_pyodide(pyodide, out / "pyodide")
        page = page.replace('<script src="online.js">', '<script>window.CG_PYODIDE = "pyodide/";</script>\n<script src="online.js">')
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
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", nargs="?", default="_site", type=Path)
    ap.add_argument("--pyodide", type=Path, help="extracted Pyodide 0.27.7 release, served from the site")
    a = ap.parse_args()
    n = len(build(a.out, a.pyodide))
    print(f"site in {a.out}: page, {n} engine files, Pyodide {'self-hosted' if a.pyodide else 'from the CDN'}")
