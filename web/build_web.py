"""builds the browser version into build/web/.

    python web/build_web.py
    python web/serve.py        # then open http://127.0.0.1:8765

needs, next to this file, web/vendor/pyodide/ (the Pyodide release, with
the packages listed in PACKAGES) and web/vendor/wheels/ (the wheels listed
in WHEELS - pymeshfix and fast-simplification compiled for Pyodide, the
rest pure Python). the pure-Python api dependencies come from the
installed environment.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
OUT = ROOT / "build" / "web"
VENDOR = WEB / "vendor"

# from the Pyodide release (their dependencies come along through pyodide-lock.json)
PACKAGES = ["numpy", "scipy", "shapely", "networkx", "matplotlib", "pillow", "pydantic"]
WHEELS = [
    "trimesh-5.0.0-py3-none-any.whl",
    "openpyxl-3.1.5-py2.py3-none-any.whl",
    "et_xmlfile-2.0.0-py3-none-any.whl",
    "pymeshfix-0.18.1-cp312-abi3-pyemscripten_2026_0_wasm32.whl",
    "fast_simplification-0.1.13-cp311-abi3-pyemscripten_2026_0_wasm32.whl",
]
# pure Python, taken from the installed environment
DEPS = ["fastapi", "starlette", "anyio", "python_multipart", "multipart", "annotated_doc", "idna", "typing_extensions"]
PYODIDE_CORE = ["pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]

# the network lock: the page and its python worker may only connect to the
# address they were loaded from, so nothing can be sent anywhere else - the
# browser refuses it, whatever code asks. the page gets it in index.html,
# the worker through sw.js, which also adds it to the page's own response.
# python needs to compile webassembly (and pyodide evaluates some js)
_LOCK = [
    "default-src 'self'",
    "connect-src 'self' blob: data:",
    "img-src 'self' blob: data:",
    "font-src 'self' data:",
    "media-src 'self' blob:",
    "worker-src 'self' blob:",
    "frame-src 'self' blob:",
    "style-src 'self' 'unsafe-inline'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
]
PAGE_POLICY = "; ".join([*_LOCK, "script-src 'self' 'wasm-unsafe-eval'"])
WORKER_POLICY = "; ".join([*_LOCK, "script-src 'self' 'wasm-unsafe-eval' 'unsafe-eval'"])


def _skip(path: Path) -> bool:
    return "__pycache__" in path.parts or path.suffix == ".pyc"


def _zip_tree(archive: zipfile.ZipFile, folder: Path, arc_root: str) -> None:
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not _skip(path):
            archive.write(path, f"{arc_root}/{path.relative_to(folder).as_posix()}")


def _frontend() -> None:
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    env = dict(os.environ, VITE_WEB="1")
    subprocess.run([npm, "run", "build", "--", "--outDir", str(OUT), "--emptyOutDir"], cwd=ROOT / "frontend", env=env, check=True)
    sw = (WEB / "sw.js").read_text(encoding="utf8")
    sw = sw.replace("__PAGE_POLICY__", PAGE_POLICY).replace("__WORKER_POLICY__", WORKER_POLICY)
    (OUT / "sw.js").write_text(sw, encoding="utf8")
    index = OUT / "index.html"
    html = index.read_text(encoding="utf8")
    meta = f'<meta http-equiv="Content-Security-Policy" content="{PAGE_POLICY}" />'
    assert "<head>" in html
    index.write_text(html.replace("<head>", f"<head>\n    {meta}", 1), encoding="utf8")


def _pyodide() -> None:
    source = VENDOR / "pyodide"
    target = OUT / "pyodide"
    target.mkdir(parents=True, exist_ok=True)
    lock = json.loads((source / "pyodide-lock.json").read_text())["packages"]
    wanted, todo = set(), [p.lower().replace("_", "-") for p in PACKAGES]
    while todo:
        name = todo.pop()
        if name not in wanted:
            wanted.add(name)
            todo.extend(d.lower().replace("_", "-") for d in lock[name]["depends"])
    for name in PYODIDE_CORE + sorted(lock[n]["file_name"] for n in wanted):
        shutil.copy2(source / name, target / name)


def _python() -> None:
    target = OUT / "py"
    target.mkdir(parents=True, exist_ok=True)
    for wheel in WHEELS:
        shutil.copy2(VENDOR / "wheels" / wheel, target / wheel)
    with zipfile.ZipFile(target / "app.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        _zip_tree(archive, ROOT / "src" / "craniumpy_core", "craniumpy_core")
        _zip_tree(archive, ROOT / "api", "api")
        archive.write(WEB / "craniumpy_web.py", "craniumpy_web.py")
    with zipfile.ZipFile(target / "deps.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for name in DEPS:
            spec = importlib.util.find_spec(name)
            if spec is None:
                sys.exit(f"{name} isn't installed - pip install -r requirements.txt first")
            if spec.submodule_search_locations:
                _zip_tree(archive, Path(next(iter(spec.submodule_search_locations))), name)
            else:
                archive.write(spec.origin, Path(spec.origin).name)
    manifest = {"packages": PACKAGES, "wheels": WHEELS, "archives": ["deps.zip", "app.zip"]}
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2))


def main() -> None:
    _frontend()
    _pyodide()
    _python()
    size = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    print(f"built {OUT} ({size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
