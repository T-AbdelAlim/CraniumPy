"""tests for asymmetry.py.

a perfectly symmetric mesh (icosphere, symmetric across x=0 just by how
it's built) should score close to zero, and pushing one side out should
clearly raise the score. just checking this behaves sensibly, no need for
a real registered face scan for that.
"""

import numpy as np
import pytest
import trimesh

from craniumpy_core.asymmetry import calculate_asymmetry, mirror_mesh, outer_border_fade


def test_mirror_mesh_flips_x_only():
    mesh = trimesh.creation.icosphere(radius=10)
    mirrored = mirror_mesh(mesh)
    np.testing.assert_allclose(mirrored.vertices[:, 0], -mesh.vertices[:, 0])
    np.testing.assert_allclose(mirrored.vertices[:, 1:], mesh.vertices[:, 1:])


def test_symmetric_mesh_has_near_zero_asymmetry():
    mesh = trimesh.creation.icosphere(subdivisions=3, radius=30)
    result = calculate_asymmetry(mesh)
    assert result.mean_asymmetry_index < 0.5
    assert np.abs(result.heatmap).max() < 1.0


def test_asymmetric_mesh_scores_higher_than_symmetric():
    mesh = trimesh.creation.icosphere(subdivisions=3, radius=30)
    symmetric_score = calculate_asymmetry(mesh).mean_asymmetry_index

    v = np.asarray(mesh.vertices).copy()
    left = v[:, 0] < 0
    v[left] *= 1.3  # push the whole left side outward
    lopsided = trimesh.Trimesh(vertices=v, faces=mesh.faces, process=False)
    lopsided_score = calculate_asymmetry(lopsided).mean_asymmetry_index

    assert lopsided_score > symmetric_score + 1.0


def test_heatmap_is_zero_on_left_half_by_construction():
    # heatmap always zeroes the left half (x<0) no matter what half_face
    # is - see asymmetry.py's docstring for the whole "this doesn't match
    # the scalar" story
    mesh = trimesh.creation.icosphere(subdivisions=3, radius=30)
    result = calculate_asymmetry(mesh, half_face="right")
    left_mask = np.asarray(mesh.vertices)[:, 0] < 0
    assert np.all(result.heatmap[left_mask] == 0.0)


def _open_dome(radius=40.0, subdivisions=4):
    """the front half of a sphere (z > 0): one open outer border"""
    sphere = trimesh.creation.icosphere(subdivisions=subdivisions, radius=radius)
    keep = sphere.vertices[sphere.faces].mean(axis=1)[:, 2] > 0
    dome = sphere.submesh([np.nonzero(keep)[0]], append=True)
    return dome


def test_outer_border_fade_is_zero_on_the_border_and_one_inside():
    dome = _open_dome()
    fade = outer_border_fade(dome, fade_mm=8.0)
    edges = np.sort(dome.edges, axis=1)
    unique, counts = np.unique(edges, axis=0, return_counts=True)
    border = np.unique(unique[counts == 1])
    assert np.allclose(fade[border], 0.0)
    assert np.all(fade[dome.vertices[:, 2] > 15] == 1.0)


def test_outer_border_fade_leaves_closed_meshes_and_small_holes_alone():
    assert np.all(outer_border_fade(trimesh.creation.icosphere(subdivisions=3, radius=30)) == 1.0)
    dome = _open_dome()
    # a small hole near the top of the dome is not the outer border
    top = np.argsort(-dome.vertices[:, 2])[0]
    holed = dome.copy()
    holed.update_faces(~np.any(holed.faces == top, axis=1))
    holed.remove_unreferenced_vertices()
    fade = outer_border_fade(holed, fade_mm=8.0)
    assert fade[np.argmax(holed.vertices[:, 2])] == 1.0


def test_asymmetry_heatmap_fades_out_towards_the_open_border():
    dome = _open_dome()
    bumped = dome.copy()
    v = bumped.vertices.copy()
    v[v[:, 0] > 0] *= 1.08   # the right half pushed out everywhere, up to its border
    bumped.vertices = v
    result = calculate_asymmetry(bumped)
    edges = np.sort(bumped.edges, axis=1)
    unique, counts = np.unique(edges, axis=0, return_counts=True)
    border = np.unique(unique[counts == 1])
    assert np.allclose(result.heatmap[border], 0.0)
    inside = (bumped.vertices[:, 0] > 5) & (bumped.vertices[:, 2] > 20)
    assert np.abs(result.heatmap[inside]).mean() > 0.5



def test_mirror_point_distances_match_the_asymmetry_index_on_its_half():
    from craniumpy_core.asymmetry import mirror_point_distances

    mesh = trimesh.creation.icosphere(subdivisions=3, radius=50.0)
    v = np.asarray(mesh.vertices).copy()
    v[v[:, 0] < 0, 2] *= 1.08   # one side pushed out
    mesh = trimesh.Trimesh(vertices=v, faces=mesh.faces, process=False)
    distances = mirror_point_distances(mesh)
    index = calculate_asymmetry(mesh).mean_asymmetry_index
    assert distances.shape == (len(v),)
    assert float(distances[v[:, 0] < 0].mean()) == pytest.approx(index, rel=1e-6)


def test_deviation_is_the_heatmap_on_both_halves():
    from craniumpy_core.asymmetry import mirror_analysis

    mesh = trimesh.creation.icosphere(subdivisions=3, radius=50.0)
    vertices = np.asarray(mesh.vertices).copy()
    vertices[vertices[:, 0] < 0] *= 1.02  # the patient's right stands out further
    mesh.vertices = vertices
    result, _ = mirror_analysis(mesh)
    x = np.asarray(mesh.vertices)[:, 0]
    np.testing.assert_array_equal(result.deviation[x > 0], result.heatmap[x > 0])
    assert result.deviation[x < -20].mean() > 0 > result.deviation[x > 20].mean()
