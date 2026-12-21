"""very large scans: a light copy to look at, the original for everything
that is kept (see Session.view_mesh and pipeline.region_crop)."""

import numpy as np
import pytest
import trimesh
from PIL import Image

from craniumpy_core import pipeline, remesh
from craniumpy_core.io import load_mesh, read_plain_obj
from craniumpy_core.registration.rigid import REFERENCE_TRIANGLE
from tests.test_api import TEMPLATE_PATH, _run_clip, client, landmarks_payload  # noqa: F401 - fixtures


@pytest.fixture(scope="module")
def head():
    return load_mesh(TEMPLATE_PATH)


def _loop_lengths(mesh):
    edges = mesh.edges_sorted[trimesh.grouping.group_rows(mesh.edges_sorted, require_count=1)]
    groups = trimesh.graph.connected_components(edges, min_len=2)
    length = np.linalg.norm(mesh.vertices[edges[:, 0]] - mesh.vertices[edges[:, 1]], axis=1)
    return sorted(length[np.isin(edges[:, 0], g)].sum() for g in groups)


def _punched(mesh, center, radius):
    keep = np.linalg.norm(mesh.vertices - center, axis=1) > radius
    out = trimesh.Trimesh(mesh.vertices, mesh.faces[keep[mesh.faces].all(axis=1)], process=False)
    out.remove_unreferenced_vertices()
    return out


def test_repair_scan_fills_small_holes_and_leaves_large_ones(head):
    closed = remesh.repair_mesh(head)
    top = closed.vertices[closed.vertices[:, 1].argmax()]
    back = closed.vertices[closed.vertices[:, 2].argmin()]
    scan = _punched(_punched(closed, top, 12.0), back, 70.0)
    assert len(_loop_lengths(scan)) == 2
    repaired = remesh.repair_scan(scan)
    left = _loop_lengths(repaired)
    assert len(left) == 1 and left[0] > remesh.MAX_HOLE_PERIMETER
    # nothing new across the back
    distance = trimesh.proximity.closest_point(closed, repaired.triangles_center)[1]
    assert distance.max() < 3.0


@pytest.mark.parametrize("target", ["cranium", "face"])
def test_repair_scan_fills_every_hole_inside_the_clip(head, target):
    closed = remesh.repair_mesh(head)
    v = closed.vertices
    marks = np.asarray(REFERENCE_TRIANGLE, dtype=float)
    # one large hole where the clip keeps the surface, one where it doesn't
    kept = v[v[:, 1].argmax()] if target == "cranium" else v[np.argmax(v[:, 2] - np.abs(v[:, 1] - 20))]
    dropped = v[v[:, 1].argmin()] if target == "cranium" else v[v[:, 2].argmin()]
    scan = _punched(_punched(closed, kept, 60.0), dropped, 60.0)
    assert sum(length > remesh.MAX_HOLE_PERIMETER for length in _loop_lengths(scan)) == 2

    inside = pipeline.clip_region(marks, target)
    assert inside(kept[None])[0] and not inside(dropped[None])[0]
    repaired = remesh.repair_scan(scan, inside=inside)
    left = _loop_lengths(repaired)
    assert len(left) == 1 and left[0] > remesh.MAX_HOLE_PERIMETER
    edges = repaired.edges_sorted[trimesh.grouping.group_rows(repaired.edges_sorted, require_count=1)]
    assert np.linalg.norm(repaired.vertices[edges[:, 0]] - dropped, axis=1).max() < 70.0
    # by size alone both stay open
    assert len(_loop_lengths(remesh.repair_scan(scan))) == 2


def test_an_opening_mostly_outside_the_clip_stays_open_and_is_reported(head):
    closed = remesh.repair_mesh(head)
    v = closed.vertices
    marks = np.asarray(REFERENCE_TRIANGLE, dtype=float)
    inside = pipeline.clip_region(marks, "cranium")
    # the neck, and the back opened up to just above the landmark plane
    keep = (v[:, 1] > -40) & ((v[:, 2] > -60) | (v[:, 1] > 10))
    scan = trimesh.Trimesh(v, closed.faces[keep[closed.faces].all(axis=1)], process=False)
    scan.remove_unreferenced_vertices()
    shares = [inside(scan.vertices[np.unique(h)]).mean() for h in remesh.hole_edges(scan.vertices, scan.faces)]
    assert 0.3 < max(shares) <= 0.5

    repaired = remesh.repair_scan(scan, inside=inside)
    assert len(_loop_lengths(repaired)) == 2
    quality = pipeline.scan_quality(scan, repaired, inside)
    assert quality.open_at_cut and quality.score == 100

    # the same opening, a bit further up: mostly inside, so filled
    keep = (v[:, 1] > -40) & ((v[:, 2] > -60) | (v[:, 1] > 30))
    higher = trimesh.Trimesh(v, closed.faces[keep[closed.faces].all(axis=1)], process=False)
    higher.remove_unreferenced_vertices()
    assert len(_loop_lengths(remesh.repair_scan(higher, inside=inside))) == 1

    # a hole in the vault is filled, and counted
    top = _punched(closed, v[v[:, 1].argmax()], 40.0)
    quality = pipeline.scan_quality(top, remesh.repair_scan(top, inside=inside), inside)
    assert not quality.open_at_cut and 85 < quality.score < 100


def test_repair_scan_removes_crossing_triangles_without_closing_the_scan(head):
    closed = remesh.repair_mesh(head)
    scan = _punched(closed, closed.vertices[closed.vertices[:, 2].argmin()], 70.0)
    # drag a patch over and through the surface next to it
    top = scan.vertices[:, 1].argmax()
    near = np.argsort(np.linalg.norm(scan.vertices - scan.vertices[top], axis=1))[:30]
    scan.vertices[near] += [20.0, -6.0, 0.0]
    crossing = lambda m: len(remesh._crossing_faces(np.asarray(m.vertices, dtype=float), np.asarray(m.faces))[2])  # noqa: E731
    assert crossing(scan) > 0
    repaired = remesh.repair_scan(scan)
    assert crossing(repaired) < 0.5 * crossing(scan)
    assert _loop_lengths(repaired)[-1] > remesh.MAX_HOLE_PERIMETER


@pytest.mark.parametrize("target", ["cranium", "face"])
def test_the_region_crop_loses_nothing_the_clip_keeps(head, target):
    landmarks = np.asarray(REFERENCE_TRIANGLE, dtype=np.float64)
    crop = pipeline.region_crop(head, landmarks, target)
    assert len(crop.vertices) < len(head.vertices)
    clipped = []
    for mesh, overview in ((head, None), (crop, head)):
        reg = pipeline.register(mesh, landmarks, target=target, overview=overview)
        clipped.append(
            pipeline.harmonize(reg.mesh, target, reg.landmarks, n_vertices=None, repair=False, com_translation=False)
        )
    assert len(clipped[0].faces) == len(clipped[1].faces)
    assert clipped[0].area == pytest.approx(clipped[1].area)
    assert clipped[0].bounds == pytest.approx(clipped[1].bounds, abs=1e-6)


@pytest.mark.parametrize("target", ["cranium", "face"])
def test_a_large_scan_is_shown_light_but_clipped_from_the_original(client, landmarks_payload, head, monkeypatch, target):  # noqa: F811
    from api.sessions import store

    def run():
        with open(TEMPLATE_PATH, "rb") as f:
            uploaded = client.post("/api/sessions", files=[("files", ("scan.ply", f))]).json()
        assert _run_clip(client, uploaded["session_id"], {"target": target, "landmarks": landmarks_payload}) == "done"
        return uploaded, store.get(uploaded["session_id"])

    normal, a = run()
    assert normal["shown_vertex_count"] is None
    monkeypatch.setattr(remesh, "LARGE_SCAN", 5000)
    monkeypatch.setattr(remesh.light_copy, "__defaults__", (5000,))
    large, b = run()
    assert large["vertex_count"] == len(head.vertices)
    assert large["shown_vertex_count"] < 0.6 * large["vertex_count"]
    assert len(b.registered_mesh.vertices) < 0.6 * len(head.vertices)
    # same resolution and the same place as without the detour
    assert len(b.clipped_mesh.vertices) == pytest.approx(len(a.clipped_mesh.vertices), rel=0.01)
    # the center of mass comes from the light copy, very coarse here
    assert b.clipped_mesh.bounds == pytest.approx(a.clipped_mesh.bounds, abs=1.5)
    assert len(b.aligned_mesh.vertices) == len(head.vertices)
    if target == "face":
        assert b.hc_slice_height == pytest.approx(a.hc_slice_height, abs=1.0)


def test_light_copy_keeps_the_colors(head):
    painted = head.copy()
    left = painted.vertices[:, 0] > 0
    painted.visual.vertex_colors = np.where(left[:, None], [200, 0, 0, 255], [0, 0, 200, 255]).astype(np.uint8)
    light = remesh.light_copy(painted, 3000)
    assert len(light.vertices) < 3500
    clear = np.abs(light.vertices[:, 0]) > 5
    assert ((light.visual.vertex_colors[:, 0] == 200) == (light.vertices[:, 0] > 0))[clear].all()


QUAD = "v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\n"


@pytest.mark.parametrize(
    "text",
    [
        QUAD + "f 1 2 3\nf 1 3 4\n",
        QUAD + "vn 0 0 1\nf 1//1 2//1 3//1\nf 1//1 3//1 4//1\n",
        QUAD.replace("\n", " 0.5 0.25 1\n") + "f 1 2 3\nf 1 3 4\n",
        "mtllib a.mtl\r\n" + QUAD + "vt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\nusemtl m\nf 1/1 2/2 3/3\nf 1/4 3/3 4/4\n",
    ],
)
def test_the_quick_obj_reader_agrees_with_trimesh(text):
    import io

    from trimesh.resolvers import ZipResolver

    png = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(png, "PNG")

    def resolver():
        return ZipResolver(archive={"a.mtl": b"newmtl m\nmap_Kd a.png\n", "a.png": png.getvalue()})

    ours = read_plain_obj(text.encode(), resolver())
    theirs = trimesh.load(io.BytesIO(text.encode()), file_type="obj", process=False, force="mesh", resolver=resolver())
    assert np.array_equal(ours.vertices[ours.faces], theirs.vertices[theirs.faces])
    assert ours.visual.kind == theirs.visual.kind
    if ours.visual.kind == "texture":
        assert np.array_equal(ours.visual.uv[ours.faces], theirs.visual.uv[theirs.faces])
        assert ours.visual.material.image.size == (8, 8)
    if ours.visual.kind == "vertex":
        assert np.array_equal(ours.visual.vertex_colors, theirs.visual.vertex_colors)


@pytest.mark.parametrize("faces", ["f 1 2 3 4\n", "f 1 2 3\nf 1 2 3 4\n", "f -4 -3 -2\n", "usemtl a\nf 1 2 3\nusemtl b\nf 1 3 4\n", "f 1 2 9\n"])
def test_the_quick_obj_reader_leaves_the_rest_to_trimesh(faces):
    assert read_plain_obj((QUAD + faces).encode()) is None
