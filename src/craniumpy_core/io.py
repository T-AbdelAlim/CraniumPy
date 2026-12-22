"""mesh load/save.

just a thin wrapper around trimesh so nothing else in this package has to
import trimesh directly - keeps the mesh library swappable if I ever need to.
replaces the old registration/write_ply.py and nicp/write_ply.py (three
hand-rolled ASCII PLY writers between the two of them, for some reason) plus
all the pyvista read/write calls scattered around the old gui code.
"""

from pathlib import Path

import numpy as np
import trimesh
from trimesh.exchange.obj import parse_mtl
from trimesh.visual import TextureVisuals
from trimesh.visual.material import SimpleMaterial


def strip_uninteresting_vertex_colors(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """clears a uniform (every vertex the exact same value, almost always
    plain white) vertex-color visual, in place - mutates and returns the
    same mesh for convenient chaining at a load call site.

    some .ply files carry an explicit but uniform vertex-color array (every
    vertex literally [255, 255, 255, 255]) even though they're not really
    vertex-painted. trimesh keeps that as real per-vertex color data, which
    round-trips into the exported GLB as a COLOR_0 attribute - the frontend
    then renders it through a plain white material instead of the usual
    beige, which looks grey and doesn't match the later pipeline stages
    (repair_mesh drops visual data, so registered/clipped/final always
    render beige). a real per-vertex-painted scan varies from vertex to
    vertex, so a uniform color is never legitimate data - clearing it here
    means the frontend's own beige fallback applies everywhere, not just
    after repair. leaves a real texture (visual.kind == "texture") alone."""
    if mesh.visual.kind == "vertex":
        colors = mesh.visual.vertex_colors
        if len(colors) > 0 and np.all(colors == colors[0]):
            mesh.visual = trimesh.visual.color.ColorVisuals(mesh=mesh)
    return mesh


def load_mesh(path: str | Path) -> trimesh.Trimesh:
    """load a mesh from .ply/.obj/.stl. process=False is important here - it
    stops trimesh from merging/deduping vertices, which would break the
    vertex index correspondence that landmark-based registration relies on."""
    mesh = trimesh.load(path, process=False, force="mesh")
    if not isinstance(mesh, trimesh.Trimesh):
        raise ValueError(f"{path} did not load as a single triangle mesh (got {type(mesh)!r})")
    return strip_uninteresting_vertex_colors(mesh)


def _numbers(lines: list[bytes], dtype) -> np.ndarray | None:
    """the numbers on these lines, one row per line - None if they don't
    all have the same count or something isn't a number"""
    try:
        values = np.array(b" ".join(lines).replace(b"/", b" ").split(), dtype=dtype)
    except ValueError:
        return None
    if len(values) % len(lines):
        return None
    return values.reshape(len(lines), -1)


def _obj_parts(data: bytes, chunk: int = 1 << 23):
    """the vertices, texture coordinates and face corners of an .obj as
    arrays, read a few MB at a time so a scan of millions of lines never
    turns into millions of python objects at once. None if a line doesn't
    fit the plain triangle layout read_plain_obj handles."""
    parts = {b"v ": [], b"vt": [], b"f ": []}
    materials, library, slashes, doubles = set(), None, set(), set()
    start = 0
    while start < len(data):
        end = data.find(b"\n", min(start + chunk, len(data)))
        end = len(data) if end < 0 else end + 1
        lines = data[start:end].split(b"\n")
        start = end
        v = [line[2:] for line in lines if line[:2] == b"v "]
        vt = [line[3:] for line in lines if line[:2] == b"vt"]
        f = [line[2:] for line in lines if line[:2] == b"f "]
        # every corner written the same way: "1", "1/2", "1/2/3" or "1//3"
        if any(len(line.split()) != 3 for line in f):
            return None
        slashes.update(line.count(b"/") for line in f)
        doubles.update(line.count(b"//") for line in f)
        for kind, part, dtype in ((b"v ", v, np.float64), (b"vt", vt, np.float64), (b"f ", f, np.int64)):
            if part:
                values = _numbers(part, dtype)
                if values is None:
                    return None
                parts[kind].append(values)
        for line in lines:
            kind = line[:2]
            if kind == b"us":
                materials.add(line.strip())
            elif kind == b"mt" and library is None:
                library = line[6:].decode("utf-8", "replace").strip()
        if len(slashes) > 1 or len(doubles) > 1 or doubles - {0, 3} or len(materials) > 1:
            return None
    try:
        points, uv, index = (np.concatenate(parts[k]) if parts[k] else None for k in (b"v ", b"vt", b"f "))
    except ValueError:
        return None
    without_uv = 3 in doubles
    return points, uv, index, without_uv, library


def read_plain_obj(data: bytes, resolver=None) -> trimesh.Trimesh | None:
    """a .obj of nothing but triangles with at most one material - what
    scanners export - read about 20 times faster than trimesh does it, which
    is over a minute on a scan of a million vertices. None for anything out
    of the ordinary (quads, several materials, relative indices), that's for
    trimesh to work out."""
    found = _obj_parts(data)
    if found is None:
        return None
    points, uv, index, without_uv, library = found
    if points is None or index is None:
        return None
    index = index.reshape(len(index), 3, -1)
    if index.min() < 1 or index[:, :, 0].max() > len(points):
        return None
    corners = index[:, :, 0] - 1
    uv_index = index[:, :, 1] - 1 if index.shape[2] > 1 and not without_uv else None
    del index
    if uv_index is not None:
        if uv is None or uv_index.max() >= len(uv):
            return None
        uv = uv[:, :2]
    else:
        uv = None
    if points.shape[1] not in (3, 6):
        return None

    colors = points[:, 3:] if points.shape[1] == 6 else None
    points = points[:, :3]
    if uv is None:
        mesh = trimesh.Trimesh(vertices=points, faces=corners, process=False)
        if colors is not None:
            colors = colors if colors.max() <= 1 else colors / 255
            mesh.visual = trimesh.visual.ColorVisuals(mesh=mesh, vertex_colors=(colors * 255).round().astype(np.uint8))
        return mesh

    # one vertex per combination of position and texture coordinate
    _, first, faces = np.unique(
        corners.ravel() * len(uv) + uv_index.ravel(), return_index=True, return_inverse=True
    )
    material = None
    if library:
        try:
            found = list(parse_mtl(resolver[library], resolver=resolver).values())
            material = SimpleMaterial(**found[0]) if len(found) == 1 else None
        except Exception:  # noqa: BLE001 - no .mtl next to it, same as trimesh: just no texture
            material = None
    return trimesh.Trimesh(
        vertices=points[corners.ravel()[first]],
        faces=faces.reshape(-1, 3),
        process=False,
        visual=TextureVisuals(uv=uv[uv_index.ravel()[first]], material=material),
    )


def save_mesh(mesh: trimesh.Trimesh, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh.export(path)


def mesh_to_glb(mesh: trimesh.Trimesh) -> bytes:
    """GLB export for the web viewer - corrects real per-vertex color
    (visual.kind == "vertex", e.g. a 3dMD scanner's .ply export) for glTF's
    COLOR_0 accessor before handing off to trimesh's exporter.

    a scanner's captured vertex color is sRGB-encoded display-ready bytes,
    the same as any ordinary photo/texture - but unlike a texture map
    (which three.js's GLTFLoader knows to flag sRGB via colorSpace),
    glTF's spec defines COLOR_0 as already linear, and three.js takes that
    at face value with no decode step. writing the raw captured bytes
    straight through means the renderer's own linear->sRGB *output*
    encoding lands on top of data that's *already* sRGB - colors get
    washed out toward gray, same failure mode a texture would hit if it
    weren't flagged. pre-decoding sRGB->linear here means what actually
    reaches COLOR_0 is genuinely linear, so the renderer's single
    encoding step reproduces the original captured color once, correctly,
    instead of twice.

    leaves the mesh itself untouched - only affects what this specific
    GLB response contains, not session.mesh or anything saved to disk."""
    if mesh.visual.kind == "vertex":
        colors = mesh.visual.vertex_colors
        rgb = colors[:, :3].astype(np.float64) / 255.0
        linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
        corrected = colors.copy()
        corrected[:, :3] = np.clip(linear * 255.0, 0, 255).round().astype(np.uint8)
        mesh = mesh.copy()
        mesh.visual.vertex_colors = corrected

    # include_normals=True matters - trimesh leaves the NORMAL accessor out
    # entirely otherwise, and without normals the mesh renders solid black
    # in the browser no matter what color it's supposed to be.
    return mesh.export(file_type="glb", include_normals=True)
