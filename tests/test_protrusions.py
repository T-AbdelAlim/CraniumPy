"""finding what sticks out of the cranial vault and pulling it back, on the
template head with a cap tip put on it."""

from __future__ import annotations

import json

import numpy as np
import pytest
import trimesh
from scipy.spatial.transform import Rotation

from api.sessions import store
from craniumpy_core import protrusions
from craniumpy_core.io import load_mesh
from craniumpy_core.registration.rigid import REFERENCE_TRIANGLE
from craniumpy_core.template_registry import TEMPLATES_DIR
from tests.test_api import _clip_and_run, _run_align

TIP = np.array([0.35, 0.9, -0.25]) / np.linalg.norm([0.35, 0.9, -0.25])


def _bump(mesh, height, width):
    """raises the head around TIP, returns how much every vertex moved"""
    q = np.asarray(mesh.vertices) - protrusions.CENTRE
    d = q / np.linalg.norm(q, axis=1)[:, None]
    along = np.arccos(np.clip(d @ TIP, -1, 1)) * np.linalg.norm(q, axis=1)
    rise = height * np.exp(-((along / width) ** 2)) * (along < 4 * width)
    out = mesh.copy()
    out.vertices = np.asarray(mesh.vertices) + d * rise[:, None]
    return out, rise


@pytest.fixture(scope="module")
def head():
    return load_mesh(TEMPLATES_DIR / "template_xy.ply").subdivide()


@pytest.fixture(scope="module")
def capped(head):
    return _bump(head, height=9.0, width=6.0)


def test_a_clean_head_is_left_alone(head):
    assert [a for a in protrusions.find_protrusions(head, REFERENCE_TRIANGLE).areas if a.kind == "sharp"] == []


@pytest.mark.parametrize("seed", [None, 4])
def test_a_cap_tip_is_found_and_pulled_back_in_any_orientation(head, capped, seed):
    mesh, rise = capped
    R = np.eye(3) if seed is None else Rotation.random(random_state=seed).as_matrix()
    t = np.zeros(3) if seed is None else np.array([150.0, -60.0, 400.0])
    moved = trimesh.Trimesh(mesh.vertices @ R.T + t, mesh.faces, process=False)
    scan = protrusions.find_protrusions(moved, REFERENCE_TRIANGLE @ R.T + t)
    sharp = [a for a in scan.areas if a.kind == "sharp"]
    assert len(sharp) == 1
    assert sharp[0].location == "top left"
    assert sharp[0].height_mm == pytest.approx(9.0, abs=1.5)

    out = protrusions.remove_protrusions(moved, scan, [sharp[0].id])
    error = np.linalg.norm((out.vertices - t) @ R - head.vertices, axis=1)
    assert error[rise > 2].max() < 1.5
    untouched = np.setdiff1d(np.arange(len(moved.vertices)), sharp[0].vertices)
    assert np.array_equal(out.vertices[untouched], moved.vertices[untouched])
    assert np.array_equal(out.faces, moved.faces)


def test_vertices_split_along_a_texture_seam_stay_together(capped):
    mesh, _ = capped
    # every triangle its own three vertices, the extreme case of a seam
    split = trimesh.Trimesh(mesh.vertices[mesh.faces].reshape(-1, 3), np.arange(3 * len(mesh.faces)).reshape(-1, 3), process=False)
    whole = protrusions.find_protrusions(mesh, REFERENCE_TRIANGLE)
    scan = protrusions.find_protrusions(split, REFERENCE_TRIANGLE)
    out = protrusions.remove_protrusions(split, scan, [0])
    expected = protrusions.remove_protrusions(mesh, whole, [0])
    assert np.allclose(out.vertices, expected.vertices[mesh.faces].reshape(-1, 3), atol=1e-6)


def test_an_area_added_by_hand_bridges_a_wide_bulge(head):
    mesh, rise = _bump(head, height=8.0, width=18.0)
    scan = protrusions.find_protrusions(mesh, REFERENCE_TRIANGLE)
    assert not [a for a in scan.areas if a.kind == "sharp"]
    top = mesh.vertices[np.argmax(rise)]
    area = protrusions.add_area(scan, top, 38.0)
    out = protrusions.remove_protrusions(mesh, scan, [area.id])
    error = np.linalg.norm(out.vertices - head.vertices, axis=1)[rise > 4]
    assert error.max() < 3.0
    with pytest.raises(ValueError):
        protrusions.add_area(scan, REFERENCE_TRIANGLE[0] - [0, 40, 0], 10.0)


def test_a_wide_bulge_is_removed_without_leaving_a_rim(head):
    mesh, _ = _bump(head, height=9.0, width=16.0)
    scan = protrusions.find_protrusions(mesh, REFERENCE_TRIANGLE)
    assert [a.kind for a in scan.areas] == ["bulge"]
    out = protrusions.remove_protrusions(mesh, scan, [0])
    left = protrusions._radius(out.vertices) - protrusions._radius(head.vertices)
    q = head.vertices - protrusions.CENTRE
    along = np.arccos(np.clip(q @ TIP / np.linalg.norm(q, axis=1), -1, 1)) * np.linalg.norm(q, axis=1)
    rings = np.array([left[(along >= r) & (along < r + 4)].mean() for r in range(0, 44, 4)])
    # lower and lower towards the edge - a rim shows up as a rise
    assert (np.diff(rings) < 0.05).all()


def test_missing_surface_is_reported(head):
    assert protrusions.find_protrusions(head, REFERENCE_TRIANGLE).missing < 0.01
    centers = head.triangles_center
    holed = trimesh.Trimesh(head.vertices, head.faces[~((centers[:, 0] > 10) & (centers[:, 1] > 60))], process=False)
    assert protrusions.find_protrusions(holed, REFERENCE_TRIANGLE).missing > 0.1


def _points(p):
    return [{"x": float(x), "y": float(y), "z": float(z)} for x, y, z in p]


def test_api_find_remove_undo(capped, tmp_path):
    from fastapi.testclient import TestClient

    from api.main import app

    client = TestClient(app)
    mesh, _ = capped
    path = tmp_path / "capped.ply"
    mesh.export(path)
    session_id = client.post("/api/sessions/from-paths", json={"paths": [str(path)]}).json()["session_id"]
    url = f"/api/sessions/{session_id}/protrusions"
    body = {"target": "cranium", "landmarks": _points(REFERENCE_TRIANGLE)}
    assert client.post(url).status_code == 409  # not aligned yet
    assert _run_align(client, session_id, body) == "done"

    found = client.post(url).json()
    assert found["missing_percent"] is None
    area = found["areas"][0]
    assert area["kind"] == "sharp" and len(area["triangles"]) % 9 == 0 and area["triangles"]
    assert client.post(f"{url}/remove", json={"ids": [99]}).status_code == 400
    added = client.post(f"{url}/add", json={"point": _points([[0, 135.0, 0]])[0], "radius": 10}).json()
    assert added["kind"] == "added"

    session = store.get(session_id)
    uploaded = session.mesh
    assert client.post(f"{url}/remove", json={"ids": [area["id"]]}).json() == {"removed": 1}
    assert session.mesh is not uploaded and not session.repair_cache
    assert _clip_and_run(client, session_id, body) == "done"
    for what in ("save", "save/meshes"):
        assert client.post(f"/api/sessions/{session_id}/{what}", json={}).status_code == 200
    report = json.loads(next(tmp_path.rglob("*_report_cranial.json")).read_text())
    assert [p["kind"] for p in report["settings"]["protrusions_removed"]] == ["sharp"]
    record = json.loads(next(tmp_path.rglob("*_rg_landmarks.json")).read_text())
    assert [p["location"] for p in record["protrusions_removed"]] == ["top left"]

    # undo brings back the very same scan, and drops what was built from the other
    assert client.post(f"{url}/remove", json={"ids": []}).json() == {"removed": 0}
    assert session.mesh is uploaded and session.result_mesh is None and session.protrusions_removed == []
