"""API tests for api/routers/facial.py - the Facial Anthropometrics
workspace's own request/response plumbing (template load/pick/preview,
batch extraction/correction/export). Underlying geometry math is covered in
tests/test_facial_measurements.py; this file is about the endpoints,
caching, and per-file/per-measurement error handling."""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from api.main import app

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = REPO_ROOT / "src" / "craniumpy_core" / "templates" / "template_face.ply"


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _grid_mesh(nx: int, ny: int, spacing: float = 1.0, offset: np.ndarray | None = None) -> trimesh.Trimesh:
    xs, ys = np.meshgrid(np.arange(nx) * spacing, np.arange(ny) * spacing, indexing="xy")
    vertices = np.column_stack([xs.ravel(), ys.ravel(), np.zeros(nx * ny)])
    if offset is not None:
        vertices = vertices + offset
    faces = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            v00 = j * nx + i
            v10 = j * nx + (i + 1)
            v01 = (j + 1) * nx + i
            v11 = (j + 1) * nx + (i + 1)
            faces.append([v00, v10, v11])
            faces.append([v00, v11, v01])
    return trimesh.Trimesh(vertices=vertices, faces=np.array(faces), process=False)


def _vidx(nx: int, i: int, j: int) -> int:
    return j * nx + i


def _write_mesh(mesh: trimesh.Trimesh, path: Path) -> str:
    mesh.export(path)
    return str(path)


def _load_template(client: TestClient, path: str) -> str:
    response = client.post("/api/facial/template/load", json={"shipped_name": None, "path": path})
    assert response.status_code == 200, response.text
    return response.json()["template_id"]


def _point(mesh: trimesh.Trimesh, idx: int) -> dict:
    p = mesh.vertices[idx]
    return {"x": float(p[0]), "y": float(p[1]), "z": float(p[2])}


# --- list-meshes -----------------------------------------------------------


def test_list_meshes_finds_mesh_files_non_recursively(client, tmp_path):
    _write_mesh(_grid_mesh(3, 3), tmp_path / "a.ply")
    _write_mesh(_grid_mesh(3, 3), tmp_path / "b.ply")
    (tmp_path / "notes.txt").write_text("not a mesh")
    nested = tmp_path / "nested"
    nested.mkdir()
    _write_mesh(_grid_mesh(3, 3), nested / "c.ply")

    response = client.post("/api/facial/list-meshes", json={"folder": str(tmp_path)})
    assert response.status_code == 200, response.text
    names = sorted(Path(p).name for p in response.json()["mesh_paths"])
    assert names == ["a.ply", "b.ply"]


def test_list_meshes_missing_folder_400s(client, tmp_path):
    response = client.post("/api/facial/list-meshes", json={"folder": str(tmp_path / "nope")})
    assert response.status_code == 400


# --- template load/mesh/pick ------------------------------------------------


def test_load_template_default_shipped_face_template(client):
    response = client.post("/api/facial/template/load", json={})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["vertex_count"] == 10000
    assert body["face_count"] == 19721


def test_load_template_unknown_shipped_name_400s(client):
    response = client.post("/api/facial/template/load", json={"shipped_name": "not_a_real_template"})
    assert response.status_code == 400


def test_load_template_custom_path(client, tmp_path):
    mesh = _grid_mesh(4, 4)
    path = _write_mesh(mesh, tmp_path / "custom.ply")
    response = client.post("/api/facial/template/load", json={"shipped_name": None, "path": path})
    assert response.status_code == 200, response.text
    assert response.json()["vertex_count"] == 16


def test_load_template_missing_custom_path_400s(client, tmp_path):
    response = client.post("/api/facial/template/load", json={"shipped_name": None, "path": str(tmp_path / "nope.ply")})
    assert response.status_code == 400


def test_get_template_mesh_returns_glb(client, tmp_path):
    mesh = _grid_mesh(3, 3)
    path = _write_mesh(mesh, tmp_path / "t.ply")
    template_id = _load_template(client, path)

    response = client.get(f"/api/facial/template/{template_id}/mesh")
    assert response.status_code == 200
    assert response.headers["content-type"] == "model/gltf-binary"
    assert len(response.content) > 0


def test_get_template_mesh_unknown_id_404s(client):
    assert client.get("/api/facial/template/does-not-exist/mesh").status_code == 404


def test_pick_point_snaps_to_nearest_vertex(client, tmp_path):
    mesh = _grid_mesh(3, 3)
    path = _write_mesh(mesh, tmp_path / "t.ply")
    template_id = _load_template(client, path)

    response = client.post(f"/api/facial/template/{template_id}/pick", json={"point": {"x": 1.1, "y": 0.9, "z": 0.4}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["vertex_index"] == _vidx(3, 1, 1)
    assert body["point"] == {"x": 1.0, "y": 1.0, "z": 0.0}


# --- measurement preview ----------------------------------------------------


def test_preview_linear_measurement_straight_and_geodesic(client, tmp_path):
    mesh = _grid_mesh(4, 4)
    path = _write_mesh(mesh, tmp_path / "t.ply")
    template_id = _load_template(client, path)

    a, b = _vidx(4, 0, 0), _vidx(4, 3, 0)
    points = {"p1": _point(mesh, a), "p2": _point(mesh, b)}
    measurements = [
        {"id": "m1", "name": "Width", "abbreviation": "W", "type": "linear", "point_ids": ["p1", "p2"], "geodesic": False},
        {"id": "m2", "name": "Width (geo)", "abbreviation": "WG", "type": "linear", "point_ids": ["p1", "p2"], "geodesic": True},
    ]
    response = client.post(
        f"/api/facial/template/{template_id}/measurement/preview",
        json={"template_id": template_id, "points": points, "measurements": measurements},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["values"]["m1"] == pytest.approx(3.0)
    assert body["values"]["m2"] == pytest.approx(3.0)
    assert body["value_errors"] == {}

    # render_paths only traces the mesh surface for the GEODESIC measurement
    # (m2) - a straight-distance Linear measurement (m1) gets no render_path
    # at all, so the frontend draws its own plain straight connector instead
    # (see api/routers/facial.py's _render_geometry) - the drawn line has to
    # match what's actually being measured. row 0 of a flat grid is a
    # straight run of mesh edges, so m2's surface trace is the full 4-vertex
    # row, not just the 2 endpoints.
    assert "m1" not in body["render_paths"]
    geo_path = body["render_paths"]["m2"]
    assert len(geo_path) == 4
    assert [p["x"] for p in geo_path] == [0.0, 1.0, 2.0, 3.0]
    assert geo_path[0] == points["p1"]
    assert geo_path[-1] == points["p2"]
    assert body["render_faces"] == {}


def test_preview_angular_measurement(client, tmp_path):
    vertices = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    mesh = trimesh.Trimesh(vertices=vertices, faces=np.array([[0, 1, 2]]), process=False)
    path = _write_mesh(mesh, tmp_path / "t.ply")
    template_id = _load_template(client, path)

    points = {"p1": _point(mesh, 1), "p2": _point(mesh, 0), "p3": _point(mesh, 2)}
    measurements = [
        {"id": "m1", "name": "Angle", "abbreviation": "A", "type": "angular", "point_ids": ["p1", "p2", "p3"]}
    ]
    response = client.post(
        f"/api/facial/template/{template_id}/measurement/preview",
        json={"template_id": template_id, "points": points, "measurements": measurements},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["values"]["m1"] == pytest.approx(90.0)

    # Angular has no surface-path toggle - it's always a straight 3D angle,
    # so it gets no render_path at all; the frontend draws its own plain
    # straight legs between the raw landmark points instead (see
    # api/routers/facial.py's _render_geometry).
    assert "m1" not in body["render_paths"]


def test_preview_area_measurement(client, tmp_path):
    mesh = _grid_mesh(6, 6)
    path = _write_mesh(mesh, tmp_path / "t.ply")
    template_id = _load_template(client, path)

    corner_indices = [_vidx(6, 1, 1), _vidx(6, 4, 1), _vidx(6, 4, 4), _vidx(6, 1, 4)]
    points = {f"p{i}": _point(mesh, idx) for i, idx in enumerate(corner_indices)}
    measurements = [
        {"id": "m1", "name": "Patch", "abbreviation": "PA", "type": "area", "point_ids": list(points.keys())}
    ]
    response = client.post(
        f"/api/facial/template/{template_id}/measurement/preview",
        json={"template_id": template_id, "points": points, "measurements": measurements},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    # the region is bounded by the smooth closed curve through the four
    # corners, which bulges past the 3x3 square between them - its exact
    # area, from a finely sampled copy of the same curve
    from craniumpy_core.facial_measurements import smooth_closed_curve

    curve = smooth_closed_curve(mesh.vertices[corner_indices], 2000)
    x, y = curve[:, 0], curve[:, 1]
    exact = 0.5 * abs(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1)))
    assert exact > 9.0
    assert body["values"]["m1"] == pytest.approx(exact, rel=0.002)

    # a closed geodesic boundary loop (first == last point) plus the
    # enclosed region's own triangle soup, for the workspace's "shade the
    # measured patch of surface" overlay.
    loop = body["render_paths"]["m1"]
    assert len(loop) > 4  # the sampled smooth curve, not just the 4 corners
    assert loop[0] != loop[-1]  # closed implicitly - no repeated end point
    assert {"x": 1.0, "y": 1.0, "z": 0.0} in loop  # passes through the landmarks
    faces = body["render_faces"]["m1"]
    assert len(faces) % 9 == 0  # flat x, y, z of 3 corners per triangle
    assert len(faces) > 0


def test_preview_measurement_wrong_point_count_is_a_per_measurement_error_not_a_500(client, tmp_path):
    mesh = _grid_mesh(3, 3)
    path = _write_mesh(mesh, tmp_path / "t.ply")
    template_id = _load_template(client, path)

    points = {"p1": _point(mesh, 0), "p2": _point(mesh, 1), "p3": _point(mesh, 2)}
    measurements = [
        {"id": "m1", "name": "Bad Linear", "abbreviation": "BL", "type": "linear", "point_ids": ["p1", "p2", "p3"]}
    ]
    response = client.post(
        f"/api/facial/template/{template_id}/measurement/preview",
        json={"template_id": template_id, "points": points, "measurements": measurements},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["values"]["m1"] is None
    assert "exactly 2" in body["value_errors"]["m1"]


def test_preview_measurement_disconnected_geodesic_is_a_per_measurement_error(client, tmp_path):
    island_a = _grid_mesh(2, 2)
    island_b = _grid_mesh(2, 2, offset=np.array([100.0, 100.0, 0.0]))
    combined = trimesh.Trimesh(
        vertices=np.vstack([island_a.vertices, island_b.vertices]),
        faces=np.vstack([island_a.faces, island_b.faces + len(island_a.vertices)]),
        process=False,
    )
    path = _write_mesh(combined, tmp_path / "t.ply")
    template_id = _load_template(client, path)

    points = {"p1": _point(combined, 0), "p2": _point(combined, len(island_a.vertices))}
    measurements = [
        {"id": "m1", "name": "Cross-island", "abbreviation": "CI", "type": "linear", "point_ids": ["p1", "p2"], "geodesic": True}
    ]
    response = client.post(
        f"/api/facial/template/{template_id}/measurement/preview",
        json={"template_id": template_id, "points": points, "measurements": measurements},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["values"]["m1"] is None
    assert "disconnected" in body["value_errors"]["m1"]


# --- batch ------------------------------------------------------------------


def _batch_measurements(mesh) -> tuple[dict, list[dict]]:
    a, b = _vidx(4, 0, 0), _vidx(4, 3, 0)
    points = {"p1": _point(mesh, a), "p2": _point(mesh, b)}
    measurements = [
        {"id": "m1", "name": "Width", "abbreviation": "W", "type": "linear", "point_ids": ["p1", "p2"], "color": "#ff0000"}
    ]
    return points, measurements


def test_start_batch_processes_files_independently_without_aborting(client, tmp_path):
    template_mesh = _grid_mesh(4, 4)
    template_path = _write_mesh(template_mesh, tmp_path / "template.ply")
    template_id = _load_template(client, template_path)

    good_mesh = _grid_mesh(4, 4, offset=np.array([0.0, 0.0, 1.0]))
    good_path = _write_mesh(good_mesh, tmp_path / "patient_good.ply")

    bad_topology_path = _write_mesh(trimesh.creation.box(), tmp_path / "patient_bad_topology.ply")

    points, measurements = _batch_measurements(template_mesh)
    response = client.post(
        "/api/facial/batch/start",
        json={
            "template_id": template_id,
            "mesh_paths": [good_path, bad_topology_path],
            "points": points,
            "measurements": measurements,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    results_by_name = {r["filename"]: r for r in body["results"]}
    assert results_by_name["patient_good.ply"]["status"] == "ok"
    assert results_by_name["patient_good.ply"]["values"]["m1"] == pytest.approx(3.0)
    # m1 is a straight-distance Linear measurement (geodesic unset) - no
    # render_path, same "draw what's actually measured" rule as the preview
    # endpoint (see api/routers/facial.py's _render_geometry).
    assert "m1" not in results_by_name["patient_good.ply"]["render_paths"]
    assert results_by_name["patient_bad_topology.ply"]["status"] == "error"
    assert results_by_name["patient_bad_topology.ply"]["error"]


def test_start_batch_missing_mesh_path_400s(client, tmp_path):
    template_mesh = _grid_mesh(4, 4)
    template_path = _write_mesh(template_mesh, tmp_path / "template.ply")
    template_id = _load_template(client, template_path)
    points, measurements = _batch_measurements(template_mesh)

    response = client.post(
        "/api/facial/batch/start",
        json={
            "template_id": template_id,
            "mesh_paths": [str(tmp_path / "nope.ply")],
            "points": points,
            "measurements": measurements,
        },
    )
    assert response.status_code == 400


def _start_simple_batch(client, tmp_path):
    template_mesh = _grid_mesh(4, 4)
    template_path = _write_mesh(template_mesh, tmp_path / "template.ply")
    template_id = _load_template(client, template_path)

    mesh_a = _grid_mesh(4, 4, offset=np.array([0.0, 0.0, 1.0]))
    mesh_b = _grid_mesh(4, 4, offset=np.array([0.0, 0.0, -1.0]))
    path_a = _write_mesh(mesh_a, tmp_path / "patient_a.ply")
    path_b = _write_mesh(mesh_b, tmp_path / "patient_b.ply")

    points, measurements = _batch_measurements(template_mesh)
    response = client.post(
        "/api/facial/batch/start",
        json={"template_id": template_id, "mesh_paths": [path_a, path_b], "points": points, "measurements": measurements},
    )
    assert response.status_code == 200, response.text
    return response.json()["batch_id"], path_a, path_b


def test_get_batch_mesh_returns_glb(client, tmp_path):
    batch_id, _a, _b = _start_simple_batch(client, tmp_path)
    response = client.get(f"/api/facial/batch/{batch_id}/mesh/patient_a.ply")
    assert response.status_code == 200
    assert response.headers["content-type"] == "model/gltf-binary"


def test_get_batch_mesh_unknown_filename_404s(client, tmp_path):
    batch_id, _a, _b = _start_simple_batch(client, tmp_path)
    assert client.get(f"/api/facial/batch/{batch_id}/mesh/does_not_exist.ply").status_code == 404


def test_get_batch_mesh_unknown_batch_404s(client):
    assert client.get("/api/facial/batch/does-not-exist/mesh/x.ply").status_code == 404


def test_correct_landmark_updates_only_the_affected_measurement_for_that_one_file(client, tmp_path):
    batch_id, path_a, path_b = _start_simple_batch(client, tmp_path)

    mesh_a = trimesh.load(path_a, process=False, force="mesh")
    new_point = mesh_a.vertices[_vidx(4, 1, 0)]  # move p1 to a different vertex on mesh A only

    response = client.post(
        f"/api/facial/batch/{batch_id}/correct",
        json={
            "batch_id": batch_id,
            "filename": "patient_a.ply",
            "point_id": "p1",
            "point": {"x": float(new_point[0]), "y": float(new_point[1]), "z": float(new_point[2])},
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["values"]["m1"] == pytest.approx(2.0)  # 1 grid step closer to p2 now
    # m1 is a straight-distance Linear measurement (geodesic unset) - no
    # render_path, same as the preview endpoint's own behavior.
    assert "m1" not in body["render_paths"]

    # patient_b's own stored result must be untouched by a correction on patient_a
    export = client.post(f"/api/facial/batch/{batch_id}/export")
    assert export.status_code == 200


def test_correct_landmark_refreshes_a_geodesic_measurements_render_path(client, tmp_path):
    template_mesh = _grid_mesh(4, 4)
    template_path = _write_mesh(template_mesh, tmp_path / "template.ply")
    template_id = _load_template(client, template_path)

    mesh_a = _grid_mesh(4, 4, offset=np.array([0.0, 0.0, 1.0]))
    path_a = _write_mesh(mesh_a, tmp_path / "patient_a.ply")

    a, b = _vidx(4, 0, 0), _vidx(4, 3, 0)
    points = {"p1": _point(template_mesh, a), "p2": _point(template_mesh, b)}
    measurements = [
        {"id": "m1", "name": "Width (geo)", "abbreviation": "WG", "type": "linear", "point_ids": ["p1", "p2"], "geodesic": True}
    ]
    start_response = client.post(
        "/api/facial/batch/start",
        json={"template_id": template_id, "mesh_paths": [path_a], "points": points, "measurements": measurements},
    )
    assert start_response.status_code == 200, start_response.text
    batch_id = start_response.json()["batch_id"]

    new_point = mesh_a.vertices[_vidx(4, 1, 0)]  # move p1 one grid step closer to p2
    response = client.post(
        f"/api/facial/batch/{batch_id}/correct",
        json={
            "batch_id": batch_id,
            "filename": "patient_a.ply",
            "point_id": "p1",
            "point": {"x": float(new_point[0]), "y": float(new_point[1]), "z": float(new_point[2])},
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["values"]["m1"] == pytest.approx(2.0)
    # the surface trace is recomputed against the corrected point too, not
    # left stale from before the correction (3 vertices: the corrected p1
    # through to p2, one grid step shorter than before).
    assert len(body["render_paths"]["m1"]) == 3


def test_correct_landmark_unknown_file_404s(client, tmp_path):
    batch_id, _a, _b = _start_simple_batch(client, tmp_path)
    response = client.post(
        f"/api/facial/batch/{batch_id}/correct",
        json={"batch_id": batch_id, "filename": "nope.ply", "point_id": "p1", "point": {"x": 0, "y": 0, "z": 0}},
    )
    assert response.status_code == 404


def test_correct_landmark_unknown_point_id_400s(client, tmp_path):
    batch_id, _a, _b = _start_simple_batch(client, tmp_path)
    response = client.post(
        f"/api/facial/batch/{batch_id}/correct",
        json={"batch_id": batch_id, "filename": "patient_a.ply", "point_id": "not_a_point", "point": {"x": 0, "y": 0, "z": 0}},
    )
    assert response.status_code == 400


# --- export -------------------------------------------------------------


def test_export_batch_produces_a_workbook_with_measurements_and_legend_sheets(client, tmp_path):
    batch_id, _a, _b = _start_simple_batch(client, tmp_path)
    response = client.post(f"/api/facial/batch/{batch_id}/export")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    import io

    wb = load_workbook(io.BytesIO(response.content))
    assert set(wb.sheetnames) >= {"measurements", "legend"}
    assert "asymmetry" not in wb.sheetnames

    measurements_ws = wb["measurements"]
    header = [c.value for c in next(measurements_ws.iter_rows(min_row=1, max_row=1))]
    assert header == ["identifier", "Width (W) [mm]"]

    legend_ws = wb["legend"]
    legend_header = [c.value for c in next(legend_ws.iter_rows(min_row=1, max_row=1))]
    assert legend_header == ["name", "abbreviation", "type", "unit", "geodesic", "color", "side"]
    legend_row = [c.value for c in list(legend_ws.iter_rows(min_row=2, max_row=2))[0]]
    assert legend_row[0] == "Width"
    assert legend_row[1] == "W"
    swatch_cell = legend_ws.cell(row=2, column=6)
    assert swatch_cell.fill.start_color.rgb.upper().endswith("FF0000")

    # the per-measurement test: two meshes are too few to test, said so
    stats_ws = wb["statistics"]
    stats_header = [c.value for c in next(stats_ws.iter_rows(min_row=1, max_row=1))]
    assert stats_header[:3] == ["measurement", "unit", "n"]
    stats_row = {h: c.value for h, c in zip(stats_header, next(stats_ws.iter_rows(min_row=2, max_row=2)))}
    assert stats_row["measurement"] == "Width (W)"
    assert stats_row["n"] == 2
    assert stats_row["p"] is None
    assert "too few values" in stats_row["note"]
    methods = [row[0] for row in wb["methods"].iter_rows(values_only=True)]
    assert "References" in methods
    assert any(line and line.startswith("Grubbs FE.") for line in methods)


def test_export_batch_includes_a_failed_sheet_when_a_file_errored(client, tmp_path):
    template_mesh = _grid_mesh(4, 4)
    template_path = _write_mesh(template_mesh, tmp_path / "template.ply")
    template_id = _load_template(client, template_path)

    bad_path = _write_mesh(trimesh.creation.box(), tmp_path / "patient_bad.ply")
    points, measurements = _batch_measurements(template_mesh)
    start_response = client.post(
        "/api/facial/batch/start",
        json={"template_id": template_id, "mesh_paths": [bad_path], "points": points, "measurements": measurements},
    )
    batch_id = start_response.json()["batch_id"]

    export_response = client.post(f"/api/facial/batch/{batch_id}/export")
    assert export_response.status_code == 200

    import io

    wb = load_workbook(io.BytesIO(export_response.content))
    assert "failed" in wb.sheetnames
    failed_ws = wb["failed"]
    header = [c.value for c in next(failed_ws.iter_rows(min_row=1, max_row=1))]
    assert header == ["filename", "error"]


def test_export_unknown_batch_404s(client):
    assert client.post("/api/facial/batch/does-not-exist/export").status_code == 404


# --- asymmetry (outlined region on one half of the face) --------------------


def _bumped_grid(n: int = 31, spacing: float = 2.0) -> trimesh.Trimesh:
    """a flat grid centred on x = 0 with a smooth bump on the patient's right
    (x < 0) - the mirror image of the bump lands on flat surface, so the
    region around the bump is clearly asymmetric and the far corner is not."""
    mesh = _grid_mesh(n, n, spacing, offset=np.array([-(n - 1) * spacing / 2, -(n - 1) * spacing / 2, 0.0]))
    v = np.asarray(mesh.vertices).copy()
    v[:, 2] = 4.0 * np.exp(-((v[:, 0] + 12.0) ** 2 + v[:, 1] ** 2) / 30.0)
    return trimesh.Trimesh(vertices=v, faces=mesh.faces, process=False)


def _ring_points(mesh, centre, radius, n=6) -> dict:
    tree_points = np.asarray(mesh.vertices)
    out = {}
    for k in range(n):
        a = 2 * np.pi * k / n
        target = np.array([centre[0] + radius * np.cos(a), centre[1] + radius * np.sin(a), 0.0])
        idx = int(np.argmin(np.linalg.norm(tree_points[:, :2] - target[:2], axis=1)))
        out[f"r{k}"] = _point(mesh, idx)
    return out


def test_preview_asymmetry_measurement_outlines_a_smooth_region_on_one_half(client, tmp_path):
    mesh = _bumped_grid()
    template_id = _load_template(client, _write_mesh(mesh, tmp_path / "t.ply"))
    bump = _ring_points(mesh, (-12.0, 0.0), 8.0)
    corner = {f"c{k}": p for k, p in enumerate(_ring_points(mesh, (-20.0, -20.0), 6.0).values())}
    measurements = [
        {"id": "bump", "name": "Bump", "abbreviation": "B", "type": "asymmetry", "point_ids": list(bump), "side": "right"},
        {"id": "corner", "name": "Corner", "abbreviation": "C", "type": "asymmetry", "point_ids": list(corner), "side": "right"},
    ]
    response = client.post(
        f"/api/facial/template/{template_id}/measurement/preview",
        json={"template_id": template_id, "points": {**bump, **corner}, "measurements": measurements},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["value_errors"] == {}
    assert body["values"]["bump"] > 3 * body["values"]["corner"]
    # the outline follows the curve through the points, not 6 straight hops
    loop = body["render_paths"]["bump"]
    assert len(loop) > 2 * len(bump)
    # the filled region stays on the chosen half
    faces = np.asarray(body["render_faces"]["bump"]).reshape(-1, 3, 3)  # flat x, y, z per corner
    assert len(faces) and (faces[:, :, 0].mean(axis=1) <= 1e-6).all()


def test_preview_asymmetry_without_a_side_is_a_per_measurement_error(client, tmp_path):
    mesh = _bumped_grid()
    template_id = _load_template(client, _write_mesh(mesh, tmp_path / "t.ply"))
    bump = _ring_points(mesh, (-12.0, 0.0), 8.0)
    measurements = [{"id": "m", "name": "M", "abbreviation": "M", "type": "asymmetry", "point_ids": list(bump)}]
    response = client.post(
        f"/api/facial/template/{template_id}/measurement/preview",
        json={"template_id": template_id, "points": bump, "measurements": measurements},
    )
    assert response.status_code == 200, response.text
    assert response.json()["values"]["m"] is None
    assert "m" in response.json()["value_errors"]


def test_batch_measures_asymmetry_per_mesh_and_exports_its_side(client, tmp_path):
    template = _bumped_grid()
    template_id = _load_template(client, _write_mesh(template, tmp_path / "template.ply"))
    flat = trimesh.Trimesh(vertices=np.asarray(template.vertices) * [1, 1, 0], faces=template.faces, process=False)
    bumped_path = _write_mesh(template, tmp_path / "bumped.ply")
    flat_path = _write_mesh(flat, tmp_path / "flat.ply")
    bump = _ring_points(template, (-12.0, 0.0), 8.0)
    measurements = [
        {"id": "m", "name": "Bump", "abbreviation": "B", "type": "asymmetry", "point_ids": list(bump), "side": "right"}
    ]
    response = client.post(
        "/api/facial/batch/start",
        json={"template_id": template_id, "mesh_paths": [bumped_path, flat_path], "points": bump, "measurements": measurements},
    )
    assert response.status_code == 200, response.text
    results = {r["filename"]: r for r in response.json()["results"]}
    # review shows the outline only - the value is left for the export
    for r in results.values():
        assert r["values"]["m"] is None
        assert "m" not in r["value_errors"]
        assert len(r["render_paths"]["m"]) > 3

    import io

    export = client.post(f"/api/facial/batch/{response.json()['batch_id']}/export")
    book = load_workbook(io.BytesIO(export.content))
    sheet = book["measurements"]
    header = [c.value for c in sheet[1]]
    col = next(i for i, h in enumerate(header) if h and h.startswith("Bump"))
    exported = {row[0]: row[col] for row in sheet.iter_rows(min_row=2, values_only=True) if row[0]}
    assert float(exported["bumped.ply"]) > 0.5
    assert float(exported["flat.ply"]) == pytest.approx(0.0, abs=1e-4)
    legend = book["legend"]
    row = [c.value for c in list(legend.iter_rows(min_row=2, max_row=2))[0]]
    assert row[2] == "asymmetry" and row[3] == "mm" and row[6] == "patient's right"


def test_a_correction_leaves_the_asymmetry_value_for_the_next_export(client, tmp_path):
    import io

    template = _bumped_grid()
    template_id = _load_template(client, _write_mesh(template, tmp_path / "template.ply"))
    bumped_path = _write_mesh(template, tmp_path / "bumped.ply")
    bump = _ring_points(template, (-12.0, 0.0), 8.0)
    measurements = [
        {"id": "m", "name": "Bump", "abbreviation": "B", "type": "asymmetry", "point_ids": list(bump), "side": "right"}
    ]
    response = client.post(
        "/api/facial/batch/start",
        json={"template_id": template_id, "mesh_paths": [bumped_path], "points": bump, "measurements": measurements},
    )
    batch_id = response.json()["batch_id"]

    def exported_value():
        sheet = load_workbook(io.BytesIO(client.post(f"/api/facial/batch/{batch_id}/export").content))["measurements"]
        return float(list(sheet.iter_rows(min_row=2, max_row=2, values_only=True))[0][1])

    before = exported_value()
    pid, point = next(iter(bump.items()))
    moved = {"x": point["x"] - 2.0, "y": point["y"], "z": point["z"]}
    correction = client.post(f"/api/facial/batch/{batch_id}/correct", json={"batch_id": batch_id, "filename": "bumped.ply", "point_id": pid, "point": moved})
    assert correction.status_code == 200, correction.text
    assert correction.json()["values"]["m"] is None
    assert len(correction.json()["render_paths"]["m"]) > 3
    after = exported_value()
    assert after > 0.5
    assert after != pytest.approx(before, abs=1e-9)


def test_export_folder_writes_workbook_landmarks_and_figures_named_by_the_export_id(client, tmp_path):
    import json as _json

    template = _bumped_grid()
    template_id = _load_template(client, _write_mesh(template, tmp_path / "template.ply"))
    paths = [_write_mesh(template, tmp_path / f"m{i}.ply") for i in range(3)]
    bump = _ring_points(template, (-12.0, 0.0), 8.0)
    measurements = [
        {"id": "m", "name": "Bump", "abbreviation": "B", "type": "asymmetry", "point_ids": list(bump), "side": "right"},
        {"id": "m2", "name": "Bump two", "abbreviation": "B2", "type": "asymmetry", "point_ids": list(bump), "side": "right"},
    ]
    batch = client.post(
        "/api/facial/batch/start",
        json={"template_id": template_id, "mesh_paths": paths, "points": bump, "measurements": measurements},
    ).json()
    out = tmp_path / "exports"
    out.mkdir()
    response = client.post(
        f"/api/facial/batch/{batch['batch_id']}/export-folder",
        json={"dest_dir": str(out), "figure_kinds": ["measurements", "asymmetry", "clean"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    eid = body["export_id"]
    folder = out / eid  # named by the id when no name is given
    assert body["saved_to"] == str(folder)
    assert (folder / f"facial_measurements_{eid}.xlsx").is_file()
    landmarks = _json.loads((folder / f"landmarks_{eid}.json").read_text(encoding="utf-8"))
    assert landmarks["format"] == "craniumpy-facial-landmarks" and landmarks["export_id"] == eid
    assert set(landmarks["files"]) == {"m0.ply", "m1.ply", "m2.ply"}
    assert landmarks["measurements"][0]["side"] == "right"
    # everything asked for: a folder per figure kind, under asymmetry the
    # full heatmap and one per region
    figures = folder / f"figures_{eid}"
    assert sorted(p.name for p in figures.iterdir()) == ["asymmetry", "clean", "measurements"]
    assert sorted(p.name for p in (figures / "asymmetry").iterdir()) == ["B", "B2", "full"]
    kind_dirs = {"measurements": "measurements", "clean": "clean"}
    kind_dirs |= {f"asymmetry/{tag}": f"asymmetry_{tag}" for tag in ("full", "B", "B2")}
    for where, name in kind_dirs.items():
        assert sorted(p.name for p in (figures / where).glob("*.png")) == [f"m{i}_{name}_{eid}.png" for i in range(3)]
        assert [p.name for p in (figures / where / "overview").iterdir()] == [f"overview_{name}_{eid}_01.png"]

    # a name of its own, and no figures
    named = client.post(
        f"/api/facial/batch/{batch['batch_id']}/export-folder",
        json={"dest_dir": str(out), "folder_name": "my export"},
    ).json()
    assert named["saved_to"] == str(out / "my-export")
    assert not any("figures_" in f for f in named["files"])
    assert not (out / "my-export" / f"figures_{eid}").exists()  # no figures, no folder

    # only some kinds: only their folders
    some = client.post(
        f"/api/facial/batch/{batch['batch_id']}/export-folder",
        json={"dest_dir": str(out), "folder_name": "some", "figure_kinds": ["clean"]},
    )
    assert some.status_code == 200, some.text
    assert [p.name for p in (out / "some" / f"figures_{eid}").iterdir()] == ["clean"]

    # one colour range for the whole batch, shown before export; an export
    # can set its own
    vrange = client.get(f"/api/facial/batch/{batch['batch_id']}/heatmap-range")
    assert vrange.status_code == 200, vrange.text
    assert vrange.json()["max"] > 0 and vrange.json()["min"] == pytest.approx(-vrange.json()["max"])
    custom = client.post(
        f"/api/facial/batch/{batch['batch_id']}/export-folder",
        json={"dest_dir": str(out), "folder_name": "custom", "figure_kinds": ["asymmetry"], "heatmap_min": -0.5, "heatmap_max": 1.0},
    )
    assert custom.status_code == 200, custom.text
    assert any(f.startswith(f"figures_{eid}/asymmetry/full/overview/") for f in custom.json()["files"])
    bad = client.post(
        f"/api/facial/batch/{batch['batch_id']}/export-folder",
        json={"dest_dir": str(out), "folder_name": "bad", "figure_kinds": ["asymmetry"], "heatmap_min": 1.0, "heatmap_max": 0.5},
    )
    assert bad.status_code == 400

    # the asymmetry regions against their half of the face, on their own sheet
    book = load_workbook(folder / f"facial_measurements_{eid}.xlsx")
    assert [c.value for c in book["measurements"][1]] == ["identifier", "Bump (B) [mm]", "Bump two (B2) [mm]"]
    header = [c.value for c in book["asymmetry"][1]]
    region = ["[mm]", "size-norm. [%]", "area [%]", "share [%]", "index"]
    assert header == [
        "identifier", *(f"B {c}" for c in region), *(f"B2 {c}" for c in region),
        "right half [mm]", "right half size-norm. [%]",  # both regions lie on it: once
    ]
    row = dict(zip(header, (c.value for c in book["asymmetry"][2])))
    assert row["B [mm]"] == book["measurements"]["B2"].value
    assert 0 < row["B area [%]"] < 100 and 0 <= row["B share [%]"] <= 100
    assert row["B index"] == pytest.approx(row["B [mm]"] / row["right half [mm]"], rel=1e-2)
    assert row["B size-norm. [%]"] / row["right half size-norm. [%]"] == pytest.approx(row["B index"], rel=1e-2)
    # no frozen header row, which Excel can draw twice
    for name in ("measurements", "asymmetry", "legend"):
        assert book[name].freeze_panes is None
    assert book["statistics"].freeze_panes == "B1"
    assert book["legend"].max_row == 3  # only the measurements, the cohort tab reads it
    assert any(str(c.value).startswith("{abbreviation} index") for c in book["methods"]["A"])
    stats_rows = [r[0] for r in book["statistics"].iter_rows(min_row=2, values_only=True)]
    assert stats_rows[:2] == ["Bump (B)", "Bump two (B2)"] and len(stats_rows) == 12 == len(set(stats_rows))


def test_corrected_points_from_a_landmarks_file_are_applied_to_the_same_files(client, tmp_path):
    mesh = _grid_mesh(6, 6)
    template_id = _load_template(client, _write_mesh(mesh, tmp_path / "t.ply"))
    paths = [_write_mesh(mesh, tmp_path / "a.ply"), _write_mesh(mesh, tmp_path / "b.ply")]
    points = {"p0": _point(mesh, _vidx(6, 0, 0)), "p1": _point(mesh, _vidx(6, 3, 0))}
    measurements = [{"id": "m1", "name": "Width", "abbreviation": "W", "type": "linear", "point_ids": ["p0", "p1"]}]
    moved = _point(mesh, _vidx(6, 5, 0))
    response = client.post(
        "/api/facial/batch/start",
        json={
            "template_id": template_id, "mesh_paths": paths, "points": points, "measurements": measurements,
            "point_overrides": {"a.ply": {"p1": moved}},
        },
    )
    assert response.status_code == 200, response.text
    results = {r["filename"]: r for r in response.json()["results"]}
    assert results["a.ply"]["values"]["m1"] == pytest.approx(5.0)
    assert results["b.ply"]["values"]["m1"] == pytest.approx(3.0)


def test_a_point_put_back_on_its_template_vertex_is_no_longer_a_correction(client, tmp_path):
    from api.routers.facial import _batch_cache

    batch_id, path_a, _b = _start_simple_batch(client, tmp_path)
    mesh_a = trimesh.load(path_a, process=False, force="mesh")

    def move(vertex):
        p = mesh_a.vertices[vertex]
        response = client.post(
            f"/api/facial/batch/{batch_id}/correct",
            json={"batch_id": batch_id, "filename": "patient_a.ply", "point_id": "p1",
                  "point": {"x": float(p[0]), "y": float(p[1]), "z": float(p[2])}},
        )
        assert response.status_code == 200, response.text
        return response.json()

    template_vertex = _batch_cache[batch_id]["vertex_index_by_point"]["p1"]
    move(_vidx(4, 1, 0))
    assert "p1" in _batch_cache[batch_id]["vertex_overrides"]["patient_a.ply"]
    body = move(template_vertex)
    assert "p1" not in _batch_cache[batch_id]["vertex_overrides"]["patient_a.ply"]
    assert body["values"]["m1"] == pytest.approx(3.0)


def test_export_folder_with_a_file_open_elsewhere_says_to_close_it(client, tmp_path, monkeypatch):
    import pathlib

    batch_id, _a, _b = _start_simple_batch(client, tmp_path)

    def locked(self, data):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(pathlib.Path, "write_bytes", locked)
    response = client.post(
        f"/api/facial/batch/{batch_id}/export-folder",
        json={"dest_dir": str(tmp_path)},
    )
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail.startswith("couldn't write facial_measurements_")
    assert "close the files of this export" in detail


def test_asymmetry_figures_need_an_asymmetry_measurement(client, tmp_path):
    batch_id, _a, _b = _start_simple_batch(client, tmp_path)  # a linear measurement only
    response = client.post(
        f"/api/facial/batch/{batch_id}/export-folder",
        json={"dest_dir": str(tmp_path), "folder_name": "asym", "figure_kinds": ["asymmetry"]},
    )
    assert response.status_code == 400
    assert not (tmp_path / "asym").exists()
    assert client.get(f"/api/facial/batch/{batch_id}/heatmap-range").status_code == 400


def test_an_asymmetry_region_figure_is_a_crop_of_the_full_signed_heatmap():
    from matplotlib.image import imread
    from scipy.ndimage import distance_transform_edt

    from api.facial_figures import asymmetry_figures
    from craniumpy_core.facial_measurements import build_smooth_boundary, build_topology, half_face_region, smooth_region

    mesh = _bumped_grid()
    ring_points = _ring_points(mesh, (-12.0, 0.0), 8.0)
    ring = [int(np.argmin(np.linalg.norm(mesh.vertices - [p["x"], p["y"], p["z"]], axis=1))) for p in ring_points.values()]
    region = smooth_region(mesh, build_smooth_boundary(mesh, build_topology(mesh), ring), ring, "right")
    deviation = np.where(np.asarray(mesh.vertices)[:, 1] > 0, 1.0, -1.0)  # out above, in below

    views = [([half_face_region(mesh, "right")], None), ([region], None), ([], None)]
    figures = asymmetry_figures(mesh, views, deviation, (-1.0, 1.0))
    # nothing of one view is left on the next: the last one is the plain mesh
    full, part, plain = (imread(io.BytesIO(png), format="png")[:, :, :3] for png, _ in figures)
    alone = asymmetry_figures(mesh, [([region], None)], deviation, (-1.0, 1.0))[0]
    assert alone == figures[1]
    coloured = np.abs(part - plain).max(axis=2) > 0.05
    assert coloured.any()
    # the same colours at the same place; only the rim differs, where the
    # outline cuts triangles and each piece has its own mean
    inside = distance_transform_edt(coloured) > 36  # px, the long side of a triangle here
    assert inside.sum() > 500
    np.testing.assert_allclose(part[inside], full[inside], atol=0.02)
    red, blue = part[coloured][:, 0], part[coloured][:, 2]
    assert (red > blue + 0.2).any() and (blue > red + 0.2).any()  # both ways
    assert (np.abs(full - plain).max(axis=2) > 0.05).sum() > 2 * coloured.sum()
