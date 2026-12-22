"""writes frontend/public/licenses.txt: CraniumPy's own license notice plus
the license of everything the desktop app and the browser version ship with.
the app links to it from the header, and vite copies it into both builds.

    python scripts/third_party_licenses.py

run it from the project's .venv (with the desktop extra installed) after
adding or updating a dependency, so the versions and texts stay current.
"""

from __future__ import annotations

import json
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "frontend" / "public" / "licenses.txt"
NODE = ROOT / "frontend" / "node_modules"
MPL = NODE / "lightningcss" / "LICENSE"  # the plain MPL-2.0 text, for Pyodide

# what the app itself depends on at run time - everything they pull in comes along
PYTHON_ROOTS = [
    "numpy", "scipy", "trimesh", "shapely", "fast-simplification", "networkx", "rtree", "pillow",
    "pymeshfix", "matplotlib", "openpyxl", "fastapi", "uvicorn[standard]", "python-multipart", "pywebview",
]
# bundled into the page (frontend/package.json's dependencies; scheduler comes with react-dom)
NODE_PACKAGES = ["react", "react-dom", "scheduler", "three", "lucide-react", "mp4-muxer",
                 "@fontsource/ibm-plex-sans", "@fontsource/ibm-plex-mono"]

HEADER = """CraniumPy
Copyright (C) 2021-2026 Tareq Abdel-Alim
https://github.com/T-AbdelAlim/CraniumPy

This program is free software: you can redistribute it and/or modify it
under the terms of the GNU General Public License version 3, as published
by the Free Software Foundation (the full text is in LICENSE.md in the
source code, and under pymeshfix below).

This program is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for
more details.

The source code is available at https://github.com/T-AbdelAlim/CraniumPy.

Research use only, not a medical device.


THIRD-PARTY SOFTWARE
====================

CraniumPy includes the software below. Each part keeps its own license,
given in full. The browser version runs Pyodide's builds of the same
Python packages (and Python itself) inside the browser.
"""

RULE = "=" * 78

# the templates in src/craniumpy_core/templates/ come from DINED's 3D manikins
DINED = """The template meshes in src/craniumpy_core/templates/ were generated with
DINED Mannequin (Copyright TU Delft, https://dined.io.tudelft.nl/en/mannequin),
from the population "Dutch children, 0.5-7.0 years", and modified for
CraniumPy.

DINED is licensed under the Creative Commons Attribution 4.0 International
License (CC BY 4.0): https://creativecommons.org/licenses/by/4.0/"""


def _license_name(meta) -> str:
    expression = meta.get("License-Expression")
    if expression:
        return expression
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    if classifiers:
        return ", ".join(classifiers)
    text = (meta.get("License") or "").strip()
    return text if text and "\n" not in text and len(text) < 60 else "see below"


def _is_license_file(path: str) -> bool:
    name = path.lower().replace("\\", "/")
    stem = name.rsplit("/", 1)[-1]
    return ".dist-info/" in name and any(k in stem for k in ("licen", "copying", "notice", "authors")) or (
        stem.startswith("license_") and "/fonts/" in name
    )


def python_packages() -> list[tuple[str, str, str, str, list[tuple[str, str]]]]:
    env = default_environment()
    seen: dict[str, object] = {}
    todo = [Requirement(r) for r in PYTHON_ROOTS]
    while todo:
        req = todo.pop()
        key = req.name.lower().replace("_", "-")
        if key in seen:
            continue
        try:
            dist = distribution(req.name)
        except PackageNotFoundError:
            sys.exit(f"{req.name} isn't installed - run this from the project's .venv with the desktop extra")
        seen[key] = dist
        for raw in dist.requires or []:
            sub = Requirement(raw)
            extras = req.extras or {""}
            if sub.marker is None or any(sub.marker.evaluate({**env, "extra": e}) for e in extras):
                todo.append(sub)

    out = []
    for key in sorted(seen):
        dist = seen[key]
        meta = dist.metadata
        home = meta.get("Home-page") or ""
        if not home:
            for url in meta.get_all("Project-URL") or []:
                label, _, link = url.partition(",")
                if label.strip().lower() in ("homepage", "source", "repository", "source code", "documentation"):
                    home = link.strip()
                    break
        texts = []
        for f in dist.files or []:
            if _is_license_file(str(f)):
                texts.append((str(f).replace("\\", "/"), Path(dist.locate_file(f)).read_text(encoding="utf8", errors="replace")))
        if not texts:
            texts.append(("", f"{_license_name(meta)} - the package ships no license file. Copyright {meta.get('Author') or 'its authors'}."))
        name = _license_name(meta)
        if key == "pymeshfix":
            name = "GPL-3.0 (its license file; its package metadata says AGPL-3.0)"
        out.append((meta["Name"], dist.version, name, home, texts))
    return out


def node_packages() -> list[tuple[str, str, str, str, list[tuple[str, str]]]]:
    out = []
    for name in NODE_PACKAGES:
        folder = NODE / name
        info = json.loads((folder / "package.json").read_text(encoding="utf8"))
        repo = info.get("repository")
        home = info.get("homepage") or (repo.get("url") if isinstance(repo, dict) else repo) or ""
        texts = [(p.name, p.read_text(encoding="utf8", errors="replace")) for p in sorted(folder.iterdir()) if p.name.lower().startswith("licen")]
        out.append((name, info["version"], info.get("license", "see below"), home, texts))
    return out


def extras() -> list[tuple[str, str, str, str, list[tuple[str, str]]]]:
    python = Path(sys.base_prefix) / "LICENSE.txt"
    lock = json.loads((ROOT / "web" / "vendor" / "pyodide" / "pyodide-lock.json").read_text(encoding="utf8")) if (
        ROOT / "web" / "vendor" / "pyodide" / "pyodide-lock.json"
    ).exists() else {}
    pyodide_version = json.loads((ROOT / "web" / "vendor" / "pyodide" / "package.json").read_text(encoding="utf8"))["version"] if (
        ROOT / "web" / "vendor" / "pyodide" / "package.json"
    ).exists() else ""
    return [
        ("Python", lock.get("info", {}).get("python", sys.version.split()[0]), "PSF-2.0", "https://www.python.org",
         [("LICENSE.txt", python.read_text(encoding="utf8", errors="replace"))]),
        ("Pyodide", pyodide_version, "MPL-2.0", "https://pyodide.org",
         [("", "Copyright (c) Pyodide contributors and Mozilla. Used unchanged.\n\n" + MPL.read_text(encoding="utf8"))]),
        ("DINED Mannequin (the templates)", "", "CC BY 4.0", "https://dined.io.tudelft.nl/en/mannequin",
         [("", DINED)]),
    ]


def main() -> None:
    entries = extras() + python_packages() + node_packages()
    parts = [HEADER, ""]
    parts.append("Contents:")
    parts += [f"  {name} {version}".rstrip() + f" - {lic}" for name, version, lic, _, _ in entries]
    for name, version, lic, home, texts in entries:
        parts += ["", "", RULE, f"{name} {version}".rstrip(), f"License: {lic}"]
        if home:
            parts.append(home)
        parts.append(RULE)
        for label, text in texts:
            if label and len(texts) > 1:
                parts += ["", f"--- {label} ---"]
            parts += ["", text.strip()]
    OUT.write_text("\n".join(parts) + "\n", encoding="utf8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)} ({len(entries)} entries, {OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
