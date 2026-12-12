"""unit tests for src/craniumpy_core/facial_measurements.py - pure geometry,
no FastAPI needed, same style as test_cohort.py. router-level plumbing
(api/routers/facial.py) is covered separately in test_facial_api.py."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import trimesh

from craniumpy_core.facial_measurements import (
    angle_degrees,
    build_area_boundary,
    build_topology,
    compute_measurement,
    enclosed_area,
    geodesic_distance,
    geodesic_path_vertices,
    nearest_vertex_index,
    half_vertex_mask,
    smooth_boundary_vertices,
    smooth_closed_curve,
    straight_distance,
)

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "src" / "craniumpy_core" / "templates" / "template_face.ply"


def _grid_mesh(nx: int, ny: int, spacing: float = 1.0) -> trimesh.Trimesh:
    """a flat nx*ny grid in the z=0 plane, each unit cell split into 2
    triangles - lets area/distance expectations be computed by hand exactly
    (every cell has area spacing**2, every grid-line hop has length spacing)."""
    xs, ys = np.meshgrid(np.arange(nx) * spacing, np.arange(ny) * spacing, indexing="xy")
    vertices = np.column_stack([xs.ravel(), ys.ravel(), np.zeros(nx * ny)])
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


def _vertex_index(nx: int, i: int, j: int) -> int:
    return j * nx + i


# --- nearest_vertex_index --------------------------------------------------


def test_nearest_vertex_index_snaps_to_the_closest_vertex():
    mesh = _grid_mesh(3, 3)
    idx = nearest_vertex_index(mesh, [1.1, 0.9, 0.4])
    assert idx == _vertex_index(3, 1, 1)


# --- straight_distance / angle_degrees -------------------------------------


def test_straight_distance_matches_hand_computed_value():
    mesh = _grid_mesh(3, 3)
    d = straight_distance(mesh, _vertex_index(3, 0, 0), _vertex_index(3, 2, 0))
    assert d == pytest.approx(2.0)


def test_angle_degrees_right_angle():
    vertices = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    mesh = trimesh.Trimesh(vertices=vertices, faces=np.array([[0, 1, 2]]), process=False)
    assert angle_degrees(mesh, 1, 0, 2) == pytest.approx(90.0)


def test_angle_degrees_straight_line_is_180():
    vertices = np.array([[-1.0, 0.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0]])
    mesh = trimesh.Trimesh(vertices=vertices, faces=np.array([[0, 1, 2]]), process=False)
    assert angle_degrees(mesh, 0, 1, 2) == pytest.approx(180.0)


def test_angle_degrees_rejects_coincident_points():
    vertices = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0]])
    mesh = trimesh.Trimesh(vertices=vertices, faces=np.array([[0, 1, 2]]), process=False)
    with pytest.raises(ValueError, match="coincide"):
        angle_degrees(mesh, 0, 1, 2)


# --- geodesic_distance / geodesic_path_vertices -----------------------------


def test_geodesic_distance_between_directly_connected_vertices_equals_the_edge_length():
    mesh = _grid_mesh(3, 3)
    topology = build_topology(mesh)
    d = geodesic_distance(mesh, topology, _vertex_index(3, 0, 0), _vertex_index(3, 1, 0))
    assert d == pytest.approx(1.0)


def test_geodesic_distance_along_a_straight_grid_line_matches_straight_distance():
    # a straight run along a grid axis has a mesh edge at every step, so the
    # shortest surface path exactly equals the straight-line distance - a
    # clean exact-match case distinct from the "detour" inequality below.
    mesh = _grid_mesh(4, 4)
    topology = build_topology(mesh)
    a, b = _vertex_index(4, 0, 0), _vertex_index(4, 3, 0)
    assert geodesic_distance(mesh, topology, a, b) == pytest.approx(straight_distance(mesh, a, b))


def test_geodesic_distance_is_never_shorter_than_straight_distance_on_a_real_curved_mesh():
    mesh = trimesh.load(TEMPLATE_PATH, process=False, force="mesh")
    topology = build_topology(mesh)
    a, b = 0, 5000
    geo = geodesic_distance(mesh, topology, a, b)
    straight = straight_distance(mesh, a, b)
    assert geo >= straight - 1e-6


def test_geodesic_distance_same_vertex_is_zero():
    mesh = _grid_mesh(3, 3)
    topology = build_topology(mesh)
    v = _vertex_index(3, 1, 1)
    assert geodesic_distance(mesh, topology, v, v) == 0.0


def test_geodesic_distance_raises_on_disconnected_islands():
    island_a = _grid_mesh(2, 2)
    island_b = _grid_mesh(2, 2)
    island_b.vertices += np.array([100.0, 100.0, 0.0])  # far away, no shared vertices/edges
    combined = trimesh.Trimesh(
        vertices=np.vstack([island_a.vertices, island_b.vertices]),
        faces=np.vstack([island_a.faces, island_b.faces + len(island_a.vertices)]),
        process=False,
    )
    topology = build_topology(combined)

    with pytest.raises(ValueError, match="disconnected"):
        geodesic_distance(combined, topology, 0, len(island_a.vertices))


def test_geodesic_path_vertices_starts_and_ends_at_the_query_points():
    # a 4x2 grid's bottom row (y=0) is a direct chain of mesh edges - any
    # route via row 1 would be longer, so the shortest path is provably
    # exactly the bottom row itself.
    mesh = _grid_mesh(4, 2)
    topology = build_topology(mesh)
    a, b = _vertex_index(4, 0, 0), _vertex_index(4, 3, 0)
    path = geodesic_path_vertices(mesh, topology, a, b)
    assert path[0] == a
    assert path[-1] == b
    assert path == [
        _vertex_index(4, 0, 0),
        _vertex_index(4, 1, 0),
        _vertex_index(4, 2, 0),
        _vertex_index(4, 3, 0),
    ]


# --- build_area_boundary / enclosed_area ------------------------------------


def test_enclosed_area_of_a_grid_sub_region_matches_hand_computed_area():
    # a 5x5 grid of cells (6x6 vertices); the boundary loop around the
    # interior 3x3-cell block (corners (1,1)-(4,1)-(4,4)-(1,4)) encloses
    # exactly 3*3 = 9 unit cells, each of area 1.0 - an exact expected value.
    mesh = _grid_mesh(6, 6)
    topology = build_topology(mesh)
    corners = [
        _vertex_index(6, 1, 1),
        _vertex_index(6, 4, 1),
        _vertex_index(6, 4, 4),
        _vertex_index(6, 1, 4),
    ]
    boundary = build_area_boundary(mesh, topology, corners)
    assert enclosed_area(mesh, boundary) == pytest.approx(9.0)


def test_enclosed_area_reuses_the_same_boundary_topology_across_different_meshes():
    # THE central efficiency claim: a BoundaryTopology computed once (on the
    # template) gives correct, DIFFERENT areas when reused unchanged against
    # two different meshes sharing that same topology - no re-flood-fill.
    template = _grid_mesh(6, 6)
    topology = build_topology(template)
    corners = [
        _vertex_index(6, 1, 1),
        _vertex_index(6, 4, 1),
        _vertex_index(6, 4, 4),
        _vertex_index(6, 1, 4),
    ]
    boundary = build_area_boundary(template, topology, corners)

    stretched = trimesh.Trimesh(vertices=template.vertices * [2.0, 1.0, 1.0], faces=template.faces, process=False)

    area_template = enclosed_area(template, boundary)
    area_stretched = enclosed_area(stretched, boundary)
    assert area_template == pytest.approx(9.0)
    assert area_stretched == pytest.approx(18.0)  # doubled in x -> doubled area
    assert area_stretched != area_template


def test_build_area_boundary_rejects_fewer_than_3_points():
    mesh = _grid_mesh(3, 3)
    topology = build_topology(mesh)
    with pytest.raises(ValueError, match="at least 3"):
        build_area_boundary(mesh, topology, [0, 1])


def test_build_area_boundary_rejects_a_boundary_that_does_not_enclose_anything():
    # the mesh's own OUTER perimeter is never part of face_adjacency (a
    # boundary edge only ever belongs to one face) - tracing it removes
    # nothing from the graph, so it can't separate the mesh into two pieces.
    mesh = _grid_mesh(4, 4)
    topology = build_topology(mesh)
    outer_corners = [
        _vertex_index(4, 0, 0),
        _vertex_index(4, 3, 0),
        _vertex_index(4, 3, 3),
        _vertex_index(4, 0, 3),
    ]
    with pytest.raises(ValueError, match="doesn't enclose"):
        build_area_boundary(mesh, topology, outer_corners)


# --- compute_measurement dispatch ------------------------------------------


def test_compute_measurement_linear_straight_vs_geodesic():
    mesh = _grid_mesh(4, 4)
    topology = build_topology(mesh)
    a, b = _vertex_index(4, 0, 0), _vertex_index(4, 3, 0)
    straight = compute_measurement(mesh, topology, "linear", [a, b], geodesic=False)
    geo = compute_measurement(mesh, topology, "linear", [a, b], geodesic=True)
    assert straight == pytest.approx(3.0)
    assert geo == pytest.approx(3.0)


def test_compute_measurement_linear_rejects_wrong_point_count():
    mesh = _grid_mesh(3, 3)
    topology = build_topology(mesh)
    with pytest.raises(ValueError, match="exactly 2"):
        compute_measurement(mesh, topology, "linear", [0, 1, 2])


def test_compute_measurement_angular_rejects_wrong_point_count():
    mesh = _grid_mesh(3, 3)
    topology = build_topology(mesh)
    with pytest.raises(ValueError, match="exactly 3"):
        compute_measurement(mesh, topology, "angular", [0, 1])


def test_compute_measurement_area_requires_a_precomputed_boundary():
    mesh = _grid_mesh(3, 3)
    topology = build_topology(mesh)
    with pytest.raises(ValueError, match="boundary topology precomputed"):
        compute_measurement(mesh, topology, "area", [0, 1, 2])


def test_compute_measurement_rejects_unknown_type():
    mesh = _grid_mesh(3, 3)
    topology = build_topology(mesh)
    with pytest.raises(ValueError, match="unknown measurement type"):
        compute_measurement(mesh, topology, "volume", [0, 1])


# --- smooth outlines / region asymmetry -------------------------------------


def test_smooth_closed_curve_passes_through_every_control_point_and_closes():
    square = np.array([[0.0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]])
    curve = smooth_closed_curve(square, samples_per_segment=8)
    assert len(curve) == 32
    for k, p in enumerate(square):
        assert np.allclose(curve[k * 8], p)
    # rounder than the square: the curve bulges past the straight edges
    assert curve[:, 0].max() > 10.0 and curve[:, 0].min() < 0.0


def test_smooth_boundary_encloses_the_region_inside_the_points():
    nx = 21
    mesh = _grid_mesh(nx, nx)
    ring = [_vertex_index(nx, i, j) for i, j in ((5, 10), (10, 5), (15, 10), (10, 15))]
    loop = smooth_boundary_vertices(mesh, ring)
    assert len(loop) > 20
    assert all(idx in loop for idx in ring)
    topology = build_topology(mesh)
    from craniumpy_core.facial_measurements import build_smooth_boundary

    boundary = build_smooth_boundary(mesh, topology, ring)
    inside = set(np.unique(mesh.faces[boundary.face_indices]).tolist())
    assert _vertex_index(nx, 10, 10) in inside
    assert _vertex_index(nx, 0, 0) not in inside


def test_half_vertex_mask_patient_right_is_negative_x():
    mesh = trimesh.Trimesh(vertices=np.array([[-1.0, 0, 0], [1, 0, 0], [0, 1, 0]]), faces=np.array([[0, 1, 2]]), process=False)
    assert half_vertex_mask(mesh, "right").tolist() == [True, False, False]
    assert half_vertex_mask(mesh, "left").tolist() == [False, True, False]


def _centred_grid(nx: int) -> trimesh.Trimesh:
    mesh = _grid_mesh(nx, nx)
    half = (nx - 1) / 2
    mesh.vertices = np.asarray(mesh.vertices) - [half, half, 0.0]  # centred on x = 0
    return mesh


def _shoelace(curve: np.ndarray) -> float:
    x, y = curve[:, 0], curve[:, 1]
    return 0.5 * abs(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1)))


def test_smooth_region_area_is_the_area_inside_the_smooth_curve():
    from craniumpy_core.facial_measurements import build_smooth_boundary, smooth_region, smooth_region_area

    nx = 21
    mesh = _grid_mesh(nx, nx)
    ring = [_vertex_index(nx, i, j) for i, j in ((4, 4), (15, 5), (16, 16), (6, 14))]
    boundary = build_smooth_boundary(mesh, build_topology(mesh), ring)
    region = smooth_region(mesh, boundary, ring)
    exact = _shoelace(smooth_closed_curve(mesh.vertices[ring], 2000))
    assert smooth_region_area(mesh, region) == pytest.approx(exact, rel=0.002)
    # the filled triangles cover the same area
    tris = region.triangles(mesh)
    assert 0.5 * np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1).sum() == pytest.approx(
        smooth_region_area(mesh, region)
    )


def test_outline_curve_with_a_side_stays_on_that_half():
    from craniumpy_core.facial_measurements import outline_curve

    nx = 21
    mesh = _centred_grid(nx)
    # a rectangle with one side on the midline - the curve through
    # its corners bulges over it
    corners = ((10, 2), (2, 2), (2, 18), (10, 18))
    ring = [_vertex_index(nx, i, j) for i, j in corners]
    assert outline_curve(mesh, ring)[:, 0].max() > 0.0
    assert outline_curve(mesh, ring, "right")[:, 0].max() <= 1e-9
    mirrored = [_vertex_index(nx, 20 - i, j) for i, j in corners]
    assert outline_curve(mesh, mirrored)[:, 0].min() < 0.0
    assert outline_curve(mesh, mirrored, "left")[:, 0].min() >= -1e-9


def test_smooth_region_asymmetry_is_the_area_weighted_mean_on_the_chosen_half():
    from craniumpy_core.facial_measurements import build_smooth_boundary, smooth_region, smooth_region_asymmetry

    nx = 21
    mesh = _centred_grid(nx)
    ring = [_vertex_index(nx, i, j) for i, j in ((2, 10), (10, 2), (18, 10), (10, 18))]
    boundary = build_smooth_boundary(mesh, build_topology(mesh), ring)
    x = np.asarray(mesh.vertices)[:, 0]

    right = smooth_region(mesh, boundary, ring, "right")
    tris = right.triangles(mesh)
    assert tris.mean(axis=1)[:, 0].max() <= 1e-9
    assert smooth_region_asymmetry(mesh, right, np.full(len(x), 2.0), "right") == pytest.approx(2.0)
    # a distance that is linear over each triangle (|x| on this half) is
    # averaged exactly: the area-weighted mean of the triangle centres' |x|
    areas = 0.5 * np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1)
    expected = (areas * -tris.mean(axis=1)[:, 0]).sum() / areas.sum()
    assert smooth_region_asymmetry(mesh, right, -x, "right") == pytest.approx(expected)

    left = smooth_region(mesh, boundary, ring, "left")
    assert smooth_region_asymmetry(mesh, left, np.where(x >= 0, 5.0, 0.0), "left") == pytest.approx(5.0)


def test_compute_measurement_asymmetry_needs_its_side_and_distances():
    nx = 9
    mesh = _grid_mesh(nx, nx)
    ring = [_vertex_index(nx, i, j) for i, j in ((2, 4), (4, 2), (6, 4), (4, 6))]
    from craniumpy_core.facial_measurements import build_smooth_boundary

    boundary = build_smooth_boundary(mesh, build_topology(mesh), ring)
    with pytest.raises(ValueError):
        compute_measurement(mesh, build_topology(mesh), "asymmetry", ring, boundary=boundary)


def test_an_outline_traced_on_the_template_lands_at_the_same_place_on_a_registered_mesh():
    from craniumpy_core.facial_measurements import build_smooth_boundary, outline_curve, region_candidates, trace_outline

    nx = 21
    template = _grid_mesh(nx, nx)
    ring = [_vertex_index(nx, i, j) for i, j in ((4, 4), (15, 5), (16, 16), (6, 14))]
    boundary = build_smooth_boundary(template, build_topology(template), ring)
    trace = trace_outline(template, boundary, ring)
    near = region_candidates(template, boundary)
    # on the template itself it is the template's own outline
    assert np.allclose(outline_curve(template, ring, near_faces=near, reference=trace), outline_curve(template, ring, near_faces=near))

    # a registered mesh (same topology) with a bump: every sample sits in
    # the same face, at the same barycentric position
    bumped = template.copy()
    v = bumped.vertices
    bumped.vertices = np.column_stack([v[:, 0], v[:, 1], 3.0 * np.exp(-((v[:, 0] - 10) ** 2 + (v[:, 1] - 10) ** 2) / 20.0)])
    curve = outline_curve(bumped, ring, near_faces=near, reference=trace)
    expected = (bumped.vertices[bumped.faces[trace.faces]] * trace.bary[:, :, None]).sum(axis=1)
    assert np.allclose(curve, expected)

    # a corrected point moves only the two segments next to it
    moved = list(ring)
    moved[2] = _vertex_index(nx, 18, 18)
    shifted = outline_curve(bumped, moved, near_faces=near, reference=trace)
    per_segment = len(curve) // len(ring)
    untouched = np.r_[0 : per_segment + 1, 3 * per_segment + 1 : len(curve)]
    assert np.allclose(shifted[untouched], curve[untouched])
    assert np.allclose(shifted[2 * per_segment], bumped.vertices[moved[2]], atol=1e-6)


def test_half_face_region_is_exactly_one_half_also_where_the_midline_cuts_faces():
    from craniumpy_core.facial_measurements import half_face_region, smooth_region_area

    mesh = _centred_grid(20)  # x from -9.5 to 9.5: the midline runs through faces
    total = float(mesh.area)
    for side in ("right", "left"):
        half = half_face_region(mesh, side)
        assert len(half.part_faces) > 0
        assert smooth_region_area(mesh, half) == pytest.approx(total / 2)
        tris = half.triangles(mesh)
        x = tris.mean(axis=1)[:, 0]
        assert (x <= 1e-9).all() if side == "right" else (x >= -1e-9).all()


def test_region_asymmetry_summary_against_its_half_of_the_face():
    from craniumpy_core.facial_measurements import (
        build_smooth_boundary,
        region_asymmetry_summary,
        smooth_region,
        smooth_region_area,
    )

    nx = 21
    mesh = _centred_grid(nx)
    ring = [_vertex_index(nx, i, j) for i, j in ((2, 10), (10, 2), (18, 10), (10, 18))]
    region = smooth_region(mesh, build_smooth_boundary(mesh, build_topology(mesh), ring), ring, "right")
    half_area = float(mesh.area) / 2

    # the same distance everywhere: the region holds exactly its share of the surface
    flat = region_asymmetry_summary(mesh, region, np.full(len(mesh.vertices), 2.0), "right")
    assert flat.mean == pytest.approx(2.0) and flat.half_mean == pytest.approx(2.0)
    assert flat.surface_pct == pytest.approx(100 * smooth_region_area(mesh, region) / half_area)
    assert flat.share_pct == pytest.approx(flat.surface_pct)
    assert flat.index == pytest.approx(1.0)

    # the asymmetry concentrated inside the region: a larger share
    inside_vertices = np.unique(np.asarray(mesh.faces)[region.full_faces])
    distances = np.isin(np.arange(len(mesh.vertices)), inside_vertices).astype(float)
    concentrated = region_asymmetry_summary(mesh, region, distances, "right")
    assert concentrated.share_pct > flat.share_pct
    assert concentrated.mean > concentrated.half_mean
    assert concentrated.index == pytest.approx(concentrated.share_pct / concentrated.surface_pct)
    doubled = region_asymmetry_summary(mesh, region, 2 * distances, "right")
    assert doubled.index == pytest.approx(concentrated.index)  # no unit: the scale drops out
    assert concentrated.size_norm_pct == pytest.approx(100 * concentrated.mean / half_area**0.5)
    assert concentrated.half_size_norm_pct == pytest.approx(100 * concentrated.half_mean / half_area**0.5)

    # the same shape 20% larger: more mm, the same size-normalised values
    larger = mesh.copy()
    larger.apply_scale(1.2)
    region = smooth_region(larger, build_smooth_boundary(larger, build_topology(larger), ring), ring, "right")
    grown = region_asymmetry_summary(larger, region, 1.2 * distances, "right")
    assert grown.mean == pytest.approx(1.2 * concentrated.mean)
    assert grown.size_norm_pct == pytest.approx(concentrated.size_norm_pct)
    assert grown.half_size_norm_pct == pytest.approx(concentrated.half_size_norm_pct)
