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


def read_plain_obj(data: bytes, resolver=None) -> trimesh.Trimesh | None:
    """a .obj of nothing but triangles with at most one material - what
    scanners export - read about 20 times faster than trimesh does it, which
    is over a minute on a scan of a million vertices. None for anything out
    of the ordinary (quads, several materials, relative indices), that's for
    trimesh to work out."""
    v, vt, f = [], [], []
    materials = set()
    library = None
    for line in data.split(b"\n"):
        kind = line[:2]
        if kind == b"v ":
            v.append(line[2:])
        elif kind == b"f ":
            f.append(line[2:])
        elif kind == b"vt":
            vt.append(line[3:])
        elif kind == b"us":
            materials.add(line.strip())
        elif kind == b"mt" and library is None:
            library = line[6:].decode("utf-8", "replace").strip()
    if not v or not f or len(materials) > 1:
        return None

    try:
        points = np.array(b" ".join(v).split(), dtype=np.float64).reshape(len(v), -1)
        # every corner written the same way: "1", "1/2", "1/2/3" or "1//3"
        if {len(line.split()) for line in f} != {3}:
            return None
        text = b" ".join(f)
        slashes = {line.count(b"/") for line in f}
        without_uv = b"//" in text
        if len(slashes) != 1 or (without_uv and text.count(b"//") != 3 * len(f)):
            return None
        index = np.array(text.replace(b"/", b" ").split(), dtype=np.int64).reshape(len(f), 3, -1)
        if index.min() < 1 or index[:, :, 0].max() > len(points):
            return None
        corners = index[:, :, 0] - 1
        uv_index = index[:, :, 1] - 1 if index.shape[2] > 1 and not without_uv else None
        uv = np.array(b" ".join(vt).split(), dtype=np.float64).reshape(len(vt), -1)[:, :2] if uv_index is not None else None
        if uv is not None and uv_index.max() >= len(uv):
            return None
    except ValueError:
        return None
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
