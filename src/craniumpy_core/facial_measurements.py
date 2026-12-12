"""geometry primitives for the Facial Anthropometrics workspace: point-to-point
straight/geodesic distance, angle, and enclosed mesh surface area, given
landmarks as VERTEX INDICES (not free 3D points) on a mesh.

vertex indices, not raw points, is the load-bearing design choice here - it's
the same guarantee registration.nicp.register_template already relies on
(see that module, and cohort.py's own docstring): any mesh fit to the same
template shares that template's exact vertex count, order, and face
connectivity. so a landmark defined once, as a nearest-vertex snap on the
template (see nearest_vertex_index), transfers to every other same-template
mesh as a plain O(1) index lookup - no per-mesh re-registration, no nearest-
point search, ever.

that same fact is what makes the expensive parts of this module cheap in
practice: MeshTopology (the edge graph) and BoundaryTopology (which faces an
area boundary encloses) depend only on face CONNECTIVITY, which is identical
across every mesh sharing a template - so both are meant to be computed once
per template and reused, unchanged, for every batch mesh. only the numeric
parts that actually depend on a mesh's own geometry (edge weights for
geodesic distance, per-face areas for the area sum) are cheap, vectorized,
per-mesh work. this module itself holds no cache - see api/routers/facial.py
for where MeshTopology/BoundaryTopology actually get reused across a batch.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import trimesh
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components, dijkstra
from matplotlib.path import Path as MplPath
from scipy.spatial import cKDTree


@dataclass
class MeshTopology:
    """the parts of a mesh's connectivity that stay identical across every
    mesh sharing the same NICP template - build_topology(template) once,
    reuse for every batch mesh's own geodesic_distance/build_area_boundary
    call (passing that mesh's own vertices for the actual distances)."""

    edges_unique: np.ndarray  # (E, 2) int - vertex index pairs, from trimesh's own edges_unique
    face_adjacency: np.ndarray  # (A, 2) int - adjacent face-index pairs
    face_adjacency_edges: np.ndarray  # (A, 2) int - the shared vertex-index edge per adjacent face pair
    n_vertices: int
    n_faces: int


def build_topology(template: trimesh.Trimesh) -> MeshTopology:
    return MeshTopology(
        edges_unique=np.asarray(template.edges_unique),
        face_adjacency=np.asarray(template.face_adjacency),
        face_adjacency_edges=np.asarray(template.face_adjacency_edges),
        n_vertices=len(template.vertices),
        n_faces=len(template.faces),
    )


def nearest_vertex_index(mesh: trimesh.Trimesh, point, kdtree: cKDTree | None = None) -> int:
    """snaps a raw 3D point (e.g. a raycast hit from ctrl-click picking) to
    its nearest vertex on `mesh` - same cKDTree-nearest-neighbor pattern
    already used throughout this package (pipeline.py, registration/rigid.py,
    registration/nicp.py) for point matching. pass a prebuilt kdtree (e.g.
    cached per template) to avoid rebuilding it on every pick."""
    tree = kdtree if kdtree is not None else cKDTree(mesh.vertices)
    _, idx = tree.query(np.asarray(point, dtype=float))
    return int(idx)


def straight_distance(mesh: trimesh.Trimesh, a: int, b: int) -> float:
    """plain 3D Euclidean distance between two vertices - the Linear
    measurement's default mode, and always what Angular's two segments use."""
    verts = np.asarray(mesh.vertices)
    return float(np.linalg.norm(verts[a] - verts[b]))


def angle_degrees(mesh: trimesh.Trimesh, a: int, vertex: int, c: int) -> float:
    """the angle at `vertex`, between straight 3D rays to `a` and `c` - always
    straight-line, never geodesic (Angular measurements have no surface-path
    toggle, per the workspace's own spec)."""
    verts = np.asarray(mesh.vertices)
    v1 = verts[a] - verts[vertex]
    v2 = verts[c] - verts[vertex]
    n1 = np.linalg.norm(v1)
    n2 = np.linalg.norm(v2)
    if n1 < 1e-9 or n2 < 1e-9:
        raise ValueError("angle is undefined - two of the three points coincide")
    cos_theta = float(np.clip(np.dot(v1, v2) / (n1 * n2), -1.0, 1.0))
    return float(np.degrees(np.arccos(cos_theta)))


def _weighted_graph(mesh: trimesh.Trimesh, topology: MeshTopology) -> csr_matrix:
    """the per-mesh part of geodesic distance: topology.edges_unique (fixed,
    shared across every same-template mesh) gives WHICH vertex pairs are
    edges; only the edge LENGTHS depend on this specific mesh's own vertex
    positions, so that's the only thing recomputed here. undirected (each
    edge written both ways) since surface distance has no direction."""
    edges = topology.edges_unique
    verts = np.asarray(mesh.vertices)
    weights = np.linalg.norm(verts[edges[:, 0]] - verts[edges[:, 1]], axis=1)
    rows = np.concatenate([edges[:, 0], edges[:, 1]])
    cols = np.concatenate([edges[:, 1], edges[:, 0]])
    data = np.concatenate([weights, weights])
    n = topology.n_vertices
    return csr_matrix((data, (rows, cols)), shape=(n, n))


def geodesic_distance(mesh: trimesh.Trimesh, topology: MeshTopology, a: int, b: int) -> float:
    """shortest path along the mesh surface (graph distance over mesh edges,
    Dijkstra) between two vertices - Linear measurement's "shortest distance
    along the mesh surface" mode. raises ValueError if the mesh's edge graph
    doesn't actually connect a to b (a genuinely disconnected mesh, or a
    or b sitting on an isolated component)."""
    if a == b:
        return 0.0
    graph = _weighted_graph(mesh, topology)
    dist = dijkstra(graph, indices=[a], directed=False)
    d = float(dist[0, b])
    if not np.isfinite(d):
        raise ValueError(
            f"no path along the mesh surface between vertex {a} and vertex {b} - "
            "these two landmarks sit on disconnected parts of the mesh"
        )
    return d


def _geodesic_path_from_graph(graph: csr_matrix, a: int, b: int, limit: float = np.inf) -> list[int]:
    """geodesic_path_vertices' actual path-tracing logic, against an
    already-built weighted graph - split out so a caller tracing several
    segments against the same mesh (see _closed_geodesic_loop) can build
    that graph once and reuse it, instead of geodesic_path_vertices'
    own per-call _weighted_graph rebuild."""
    if a == b:
        return [a]
    dist, predecessors = dijkstra(graph, indices=[a], directed=False, return_predecessors=True, limit=limit)
    if not np.isfinite(dist[0, b]) and np.isfinite(limit):
        # not reached within the search radius - search the whole mesh
        dist, predecessors = dijkstra(graph, indices=[a], directed=False, return_predecessors=True)
    if not np.isfinite(dist[0, b]):
        raise ValueError(
            f"no path along the mesh surface between vertex {a} and vertex {b} - "
            "these two landmarks sit on disconnected parts of the mesh"
        )
    path = [b]
    current = b
    while current != a:
        current = int(predecessors[0, current])
        path.append(current)
    path.reverse()
    return path


def geodesic_path_vertices(mesh: trimesh.Trimesh, topology: MeshTopology, a: int, b: int) -> list[int]:
    """the actual ordered vertex-index route of geodesic_distance's shortest
    path (not just its length) - used to trace a Surface Area boundary
    between consecutive landmark points. raises the same ValueError
    geodesic_distance does when a and b aren't connected."""
    return _geodesic_path_from_graph(_weighted_graph(mesh, topology), a, b)


def _closed_geodesic_loop(mesh: trimesh.Trimesh, topology: MeshTopology, vertex_indices: list[int]) -> list[int]:
    """chains a geodesic path between each consecutive pair of landmarks,
    wrapping back from the last to the first - one continuous ordered
    vertex loop tracing the boundary along the mesh surface. builds the
    weighted graph once for this mesh and reuses it across every segment,
    rather than geodesic_path_vertices' own per-call rebuild (this is the
    one place that's wasteful - a boundary with N landmarks otherwise
    rebuilds the same graph N times over)."""
    graph = _weighted_graph(mesh, topology)
    verts = np.asarray(mesh.vertices)
    edge = float(np.mean(graph.data)) if graph.nnz else 1.0
    loop = [vertex_indices[0]]
    n = len(vertex_indices)
    for i in range(n):
        a = vertex_indices[i]
        b = vertex_indices[(i + 1) % n]
        # the search only has to reach b - a radius of a few times the
        # straight distance keeps it local (the points of a smooth outline
        # are a few vertices apart); a miss falls back to the whole mesh
        limit = 3.0 * float(np.linalg.norm(verts[a] - verts[b])) + 4.0 * edge
        segment = _geodesic_path_from_graph(graph, a, b, limit)
        loop.extend(segment[1:])  # segment[0] == a == loop[-1] already
    return loop


@dataclass
class BoundaryTopology:
    """which faces a Surface Area measurement's landmark boundary encloses -
    topology-only (face indices), computed once on the template (see
    build_area_boundary) and reused unchanged for every same-template batch
    mesh's own enclosed_area call. a per-mesh landmark correction needs a
    fresh BoundaryTopology of its own, built against that one mesh - never
    reuses another mesh's."""

    boundary_vertex_loop: list[int]
    face_indices: np.ndarray  # (K,) int - indices into mesh.faces of the enclosed region


def build_area_boundary(mesh: trimesh.Trimesh, topology: MeshTopology, vertex_indices: list[int]) -> BoundaryTopology:
    """traces a closed geodesic loop through `vertex_indices` (see
    _closed_geodesic_loop), then flood-fills the mesh's face-adjacency graph
    with every adjacency that crosses the loop's own edges removed - this
    necessarily splits the mesh into (at least) two connected pieces, an
    "inside" and an "outside" of the loop. the SMALLER piece (by face count)
    is taken as the enclosed region, since a real anthropometric area
    measurement is a sub-region of the face, never "most of it."

    raises ValueError if fewer than 3 points are given, or if removing the
    boundary's edges doesn't actually separate the mesh into more than one
    piece - an open (non-closing) or self-intersecting boundary, or a mesh
    that was already disconnected in a way the loop can't meaningfully
    partition."""
    if len(vertex_indices) < 3:
        raise ValueError("a surface-area measurement needs at least 3 points")

    loop = _closed_geodesic_loop(mesh, topology, vertex_indices)

    n_verts = topology.n_vertices
    boundary_edge_ids = np.unique(
        np.array(
            [min(loop[i], loop[i + 1]) * n_verts + max(loop[i], loop[i + 1]) for i in range(len(loop) - 1)],
            dtype=np.int64,
        )
    )

    face_adj = topology.face_adjacency
    adj_edges_sorted = np.sort(topology.face_adjacency_edges, axis=1)
    adj_edge_ids = adj_edges_sorted[:, 0].astype(np.int64) * n_verts + adj_edges_sorted[:, 1].astype(np.int64)
    keep = ~np.isin(adj_edge_ids, boundary_edge_ids)
    kept_adj = face_adj[keep]

    n_faces = topology.n_faces
    rows = np.concatenate([kept_adj[:, 0], kept_adj[:, 1]])
    cols = np.concatenate([kept_adj[:, 1], kept_adj[:, 0]])
    data = np.ones(len(rows))
    graph = csr_matrix((data, (rows, cols)), shape=(n_faces, n_faces))
    n_components, labels = connected_components(graph, directed=False)

    if n_components < 2:
        raise ValueError(
            "this boundary doesn't enclose a region - it may not close into a loop, or it crosses itself"
        )
    counts = np.bincount(labels, minlength=n_components)
    smallest_label = int(np.argmin(counts))
    face_indices = np.flatnonzero(labels == smallest_label)
    return BoundaryTopology(boundary_vertex_loop=loop, face_indices=face_indices)


SMOOTH_SAMPLES_PER_SEGMENT = 24


def smooth_closed_curve(points: np.ndarray, samples_per_segment: int = SMOOTH_SAMPLES_PER_SEGMENT) -> np.ndarray:
    """a closed Catmull-Rom spline through every control point, sampled
    samples_per_segment times between each pair - the same curve the viewer
    draws (three.js CatmullRomCurve3, "catmullrom", tension 0.5), so the
    outline that is measured is the outline that is shown. t = 0 of every
    segment is its control point itself, so the curve passes through all
    of them."""
    points = np.asarray(points, dtype=float)
    n = len(points)
    t = np.linspace(0.0, 1.0, samples_per_segment, endpoint=False)[:, None]
    out = []
    for i in range(n):
        p0, p1, p2, p3 = points[(i - 1) % n], points[i], points[(i + 1) % n], points[(i + 2) % n]
        out.append(0.5 * (2 * p1 + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t**2 + (-p0 + 3 * p1 - 3 * p2 + p3) * t**3))
    return np.concatenate(out)


def smooth_boundary_vertices(mesh: trimesh.Trimesh, vertex_indices: list[int], kdtree: cKDTree | None = None) -> list[int]:
    """the smooth closed curve through the given landmark vertices, snapped
    to the mesh: the nearest vertex of every curve sample, in order, with
    repeats dropped. chaining geodesic paths between these (close together)
    vertices - see build_area_boundary - follows the curve along the
    surface."""
    if len(vertex_indices) < 3:
        raise ValueError("an outlined region needs at least 3 points")
    verts = np.asarray(mesh.vertices)
    curve = smooth_closed_curve(verts[list(vertex_indices)])
    tree = kdtree if kdtree is not None else cKDTree(verts)
    _, nearest = tree.query(curve)
    loop: list[int] = []
    for idx in nearest:
        if not loop or loop[-1] != idx:
            loop.append(int(idx))
    if len(loop) > 1 and loop[-1] == loop[0]:
        loop.pop()
    if len(loop) < 3:
        raise ValueError("the points are too close together to outline a region")
    return loop


def build_smooth_boundary(
    mesh: trimesh.Trimesh, topology: MeshTopology, vertex_indices: list[int], kdtree: cKDTree | None = None
) -> BoundaryTopology:
    """build_area_boundary along the smooth curve through the landmarks
    instead of straight geodesic hops between them - the "asymmetry"
    measurement's outline. topology-only like any other BoundaryTopology:
    built once on the template, reused for every same-template mesh."""
    return build_area_boundary(mesh, topology, smooth_boundary_vertices(mesh, vertex_indices, kdtree))


def half_vertex_mask(mesh: trimesh.Trimesh, side: str) -> np.ndarray:
    """the vertices on one half of the face: "right" is the patient's right
    (x < 0 on the registered face template - its right-hand landmarks, ftR,
    soR, ioR, all sit at negative x), "left" the patient's left (x > 0)."""
    if side not in ("left", "right"):
        raise ValueError("side must be 'left' or 'right'")
    x = np.asarray(mesh.vertices)[:, 0]
    return x < 0 if side == "right" else x > 0


def enclosed_area(mesh: trimesh.Trimesh, boundary: BoundaryTopology) -> float:
    """the real mesh surface area of a Surface Area measurement's enclosed
    region - sum of actual triangle areas, never a flat/projected polygon
    approximation. the only per-mesh work here (boundary.face_indices is
    reused topology, shared across every same-template mesh) - O(len(face_indices))."""
    return float(np.asarray(mesh.area_faces)[boundary.face_indices].sum())


# --- smooth outlined regions -------------------------------------------------
#
# a Surface Area or Asymmetry region is bounded by the smooth closed curve
# through its landmarks (smooth_closed_curve), laid onto the surface - not by
# the jagged vertex-to-vertex loop build_smooth_boundary snaps it to. that
# snapped loop (topology only, built once on the template) is used only to
# know roughly where the region is; per mesh, the curve is rebuilt from that
# mesh's own landmark vertices. faces well inside count whole; every face the
# curve (or, for Asymmetry, the midline) runs through is cut exactly along
# it. a region is whole faces plus the cut pieces: its area and its mean
# asymmetry are integrals over exactly the outline that is drawn, and the
# batch keeps working as before, since all a mesh needs is its own landmark
# vertices and the template's topology.

REGION_DILATION_RINGS = 3
CURVE_DENSIFY_MM = 0.2  # spacing of the curve copy used to find the faces it runs through


@dataclass
class SmoothRegion:
    curve: np.ndarray  # (S, 3) the closed outline on the surface, without a repeated end point
    full_faces: np.ndarray  # (F,) faces entirely inside
    part_faces: np.ndarray  # (P,) the face each cut piece (a triangle) lies in
    part_bary: np.ndarray  # (P, 3, 3) barycentric coordinates of each cut piece's corners in its face
    part_fraction: np.ndarray  # (P,) each piece's share of its face's area

    def triangles(self, mesh: trimesh.Trimesh) -> np.ndarray:
        """(T, 3, 3) every triangle of the region, whole and cut - what the
        viewer fills in."""
        verts = np.asarray(mesh.vertices)
        faces = np.asarray(mesh.faces)
        whole = verts[faces[self.full_faces]]
        parts = np.einsum("pab,pbd->pad", self.part_bary, verts[faces[self.part_faces]])
        return np.concatenate([whole, parts]) if len(parts) else whole


def _inside_polygon(points: np.ndarray, polygon: np.ndarray) -> np.ndarray:
    """which 2D points lie inside a closed 2D polygon."""
    return MplPath(np.asarray(polygon)).contains_points(np.asarray(points))


def _clip(polygon: np.ndarray, f: np.ndarray) -> np.ndarray:
    """one Sutherland-Hodgman step: the part of a closed polygon where the
    affine function f (its values at the polygon's corners) is <= 0."""
    if len(polygon) == 0:
        return polygon
    inside = f <= 0
    if inside.all():
        return polygon
    if not inside.any():
        return polygon[:0]
    prev = np.concatenate([polygon[-1:], polygon[:-1]])
    f_prev = np.concatenate([f[-1:], f[:-1]])
    crosses = inside != (f_prev <= 0)
    t = f_prev / np.where(crosses, f_prev - f, 1.0)
    crossing = prev + (polygon - prev) * t[:, None]
    points = np.stack([crossing, polygon], axis=1).reshape(-1, polygon.shape[1])
    return points[np.stack([crosses, inside], axis=1).ravel()]


def _on_side(x: np.ndarray, side: str) -> np.ndarray:
    return x <= 0 if side == "right" else x >= 0


def _closest_on_faces(triangles: np.ndarray, points: np.ndarray, k: int = 12, with_index: bool = False):
    """the closest point on any of the given triangles, for each point -
    checked against the k triangles with the nearest centres. with_index,
    also which triangle (an index into `triangles`) each one is on."""
    k = min(k, len(triangles))
    _, nearest = cKDTree(triangles.mean(axis=1)).query(points, k=k)
    nearest = np.asarray(nearest).reshape(len(points), k)
    on = trimesh.triangles.closest_point(triangles[nearest.ravel()], np.repeat(points, k, axis=0)).reshape(len(points), k, 3)
    best = np.argmin(np.linalg.norm(on - points[:, None, :], axis=2), axis=1)
    closest = on[np.arange(len(points)), best]
    if with_index:
        return closest, nearest[np.arange(len(points)), best]
    return closest


def _midline_points(triangles: np.ndarray) -> np.ndarray:
    """points where the given triangles' edges cross x = 0, with the
    midpoints of each crossing face's two crossings - the midline section."""
    out = []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        a, b = triangles[:, i], triangles[:, j]
        crosses = (a[:, 0] < 0) != (b[:, 0] < 0)
        t = a[crosses, 0] / (a[crosses, 0] - b[crosses, 0])
        out.append(a[crosses] + (b[crosses] - a[crosses]) * t[:, None])
    points = np.concatenate(out)
    points[:, 0] = 0.0
    return points


@dataclass
class OutlineTrace:
    """an outline traced once on the template, kept as the face and the
    barycentric position of every curve sample. meshes registered to the
    template (same topology) get the same outline at the same anatomical
    place this way, instead of each finding its own closest surface to the
    spline - which, where the spline runs through the head (behind an eye,
    across the nose), lands above the eye on one face and below it on the
    next."""

    vertex_indices: list[int]  # the template vertices it was traced through
    faces: np.ndarray  # (S,) the face of each curve sample
    bary: np.ndarray  # (S, 3) its barycentric position in that face


def region_candidates(mesh: trimesh.Trimesh, boundary: BoundaryTopology) -> np.ndarray:
    """the faces an outlined region is looked for in: the boundary's own,
    and REGION_DILATION_RINGS rings around them."""
    verts = np.asarray(mesh.vertices)
    faces = np.asarray(mesh.faces)
    candidate = np.zeros(len(faces), dtype=bool)
    candidate[boundary.face_indices] = True
    for _ in range(REGION_DILATION_RINGS):
        near = np.zeros(len(verts), dtype=bool)
        near[faces[candidate].ravel()] = True
        candidate = near[faces].any(axis=1)
    return np.flatnonzero(candidate)


def trace_outline(mesh: trimesh.Trimesh, boundary: BoundaryTopology, vertex_indices: list[int]) -> OutlineTrace:
    """the smooth closed curve through the landmark vertices on this
    (template) mesh, as an OutlineTrace - see outline_curve's reference."""
    if len(vertex_indices) < 3:
        raise ValueError("an outlined region needs at least 3 points")
    verts = np.asarray(mesh.vertices)
    candidate = region_candidates(mesh, boundary)
    triangles = verts[np.asarray(mesh.faces)[candidate]]
    points, which = _closest_on_faces(triangles, smooth_closed_curve(verts[list(vertex_indices)]), with_index=True)
    bary = trimesh.triangles.points_to_barycentric(triangles[which], points)
    return OutlineTrace(vertex_indices=list(vertex_indices), faces=candidate[which], bary=bary)


def _transferred_curve(
    verts: np.ndarray, faces: np.ndarray, triangles: np.ndarray, vertex_indices: list[int], reference: OutlineTrace
) -> np.ndarray:
    """the reference outline at the same place on this mesh. a landmark
    that sits elsewhere than on the template (corrected) pulls the two
    segments next to it along, fading out towards their other ends, and
    those samples are put back on the surface."""
    curve = (verts[faces[reference.faces]] * reference.bary[:, :, None]).sum(axis=1)
    moved = verts[list(vertex_indices)] - verts[reference.vertex_indices]
    if np.abs(moved).max() > 0:
        n = len(vertex_indices)
        per_segment = len(curve) // n
        sample = np.arange(len(curve))
        segment = sample // per_segment
        t = (sample % per_segment / per_segment)[:, None]
        curve = curve + (1.0 - t) * moved[segment] + t * moved[(segment + 1) % n]
        shifted = np.linalg.norm(moved[segment], axis=1) + np.linalg.norm(moved[(segment + 1) % n], axis=1) > 0
        curve[shifted] = _closest_on_faces(triangles, curve[shifted])
    return curve


def outline_curve(
    mesh: trimesh.Trimesh,
    vertex_indices: list[int],
    side: str | None = None,
    near_faces: np.ndarray | None = None,
    reference: OutlineTrace | None = None,
) -> np.ndarray:
    """the smooth closed curve through the landmark vertices, each sample
    moved onto the closest point of the surface (of near_faces only, when
    given - the faces around the region, much quicker than the whole
    mesh). with a reference (the same outline traced on the template, see
    OutlineTrace), the curve is that one carried over instead, so it runs
    over the same anatomy on every mesh. with a side, samples that swing
    over to the other half (the curve bulges between the points) are put on
    the midline instead - the closest point of the mesh's own x = 0
    section - so the outline never crosses it."""
    if len(vertex_indices) < 3:
        raise ValueError("an outlined region needs at least 3 points")
    verts = np.asarray(mesh.vertices)
    faces = np.asarray(mesh.faces)
    triangles = verts[faces if near_faces is None else faces[near_faces]]
    if (
        reference is not None
        and len(reference.vertex_indices) == len(vertex_indices)
        and int(reference.faces.max(initial=-1)) < len(faces)
    ):
        curve = _transferred_curve(verts, faces, triangles, vertex_indices, reference)
    else:
        curve = _closest_on_faces(triangles, smooth_closed_curve(verts[list(vertex_indices)]))
    if side is not None:
        wrong = ~_on_side(curve[:, 0], side)
        if wrong.any():
            midline = _midline_points(triangles)
            if len(midline):
                _, nearest = cKDTree(midline).query(curve[wrong])
                curve[wrong] = midline[nearest]
            else:
                curve[wrong, 0] = 0.0
    return curve


def _cut_face(polygon_bary: np.ndarray, x_corners: np.ndarray, side: str | None) -> np.ndarray:
    """the part of one face inside the outline (given as the whole outline
    polygon in the face's own barycentric coordinates), and on the chosen
    half - a polygon in barycentric coordinates, possibly empty."""
    poly = polygon_bary
    for i in range(3):
        poly = _clip(poly, -poly[:, i])
    if side is not None and len(poly):
        x = poly @ x_corners
        poly = _clip(poly, x if side == "right" else -x)
    return poly


def smooth_region(
    mesh: trimesh.Trimesh,
    boundary: BoundaryTopology,
    vertex_indices: list[int],
    side: str | None = None,
    reference: OutlineTrace | None = None,
) -> SmoothRegion:
    """the region inside outline_curve (see the comment above
    REGION_DILATION_RINGS), searched among the faces near `boundary`'s
    snapped region. inside/outside is decided in the plane that fits the
    curve best; each cut is exact within its face. with a side, only what
    lies on that half counts. reference: see outline_curve."""
    verts = np.asarray(mesh.vertices)
    faces = np.asarray(mesh.faces)
    candidate = region_candidates(mesh, boundary)
    cand_faces = faces[candidate]

    curve = outline_curve(mesh, vertex_indices, side, near_faces=candidate, reference=reference)
    centre = curve.mean(axis=0)
    _, singular, vt = np.linalg.svd(curve - centre, full_matrices=False)
    if singular[1] < 1e-9:
        raise ValueError("the points lie on one line and don't outline a region")
    basis = vt[:2]
    polygon = (curve - centre) @ basis.T

    used = np.unique(cand_faces)
    flat = np.zeros(len(verts), dtype=bool)
    flat[used] = _inside_polygon((verts[used] - centre) @ basis.T, polygon)
    if side is not None:
        flat[used] &= _on_side(verts[used, 0], side)
    vertex_in = flat[cand_faces]  # (C, 3)

    # faces the curve runs through: those holding a point of a densified
    # copy of it (in the curve's plane) - besides those whose corners lie
    # on both sides of it, which catches nearly all of them already
    closed = np.vstack([polygon, polygon[:1]])
    seg = np.diff(closed, axis=0)
    steps = np.maximum(1, np.ceil(np.linalg.norm(seg, axis=1) / CURVE_DENSIFY_MM)).astype(int)
    dense = np.concatenate([closed[i] + seg[i] * (np.arange(n)[:, None] / n) for i, n in enumerate(steps)])
    tri = verts[cand_faces]
    tri2d = (tri - centre) @ basis.T  # (C, 3, 2)
    _, nearest = cKDTree(tri2d.mean(axis=1)).query(dense, k=min(8, len(candidate)))
    nearest = np.atleast_2d(nearest).reshape(len(dense), -1)
    a2, b2, c2 = (tri2d[nearest, i] for i in range(3))  # (D, k, 2)
    p = dense[:, None, :]
    d1 = (b2 - a2)[..., 0] * (p - a2)[..., 1] - (b2 - a2)[..., 1] * (p - a2)[..., 0]
    d2 = (c2 - b2)[..., 0] * (p - b2)[..., 1] - (c2 - b2)[..., 1] * (p - b2)[..., 0]
    d3 = (a2 - c2)[..., 0] * (p - c2)[..., 1] - (a2 - c2)[..., 1] * (p - c2)[..., 0]
    holds = ((d1 >= 0) & (d2 >= 0) & (d3 >= 0)) | ((d1 <= 0) & (d2 <= 0) & (d3 <= 0))
    near_curve = np.zeros(len(candidate), dtype=bool)
    near_curve[nearest[holds]] = True
    crosses_midline = np.zeros(len(candidate), dtype=bool)
    if side is not None:
        x = tri[..., 0]
        crosses_midline = (x.min(axis=1) < 0) & (x.max(axis=1) > 0)
    cut = near_curve | crosses_midline | (vertex_in.any(axis=1) & ~vertex_in.all(axis=1))
    full = ~cut & vertex_in.all(axis=1)

    part_faces, part_bary, part_fraction = [], [], []
    for row in np.flatnonzero(cut):
        a, b, c = tri2d[row]
        frame = np.column_stack([b - a, c - a])
        det = np.linalg.det(frame)
        if abs(det) < 1e-12:  # a face seen edge-on from the curve's plane
            if vertex_in[row].all():
                full[row] = True
            continue
        l12 = np.linalg.solve(frame, (polygon - a).T).T
        poly = _cut_face(np.column_stack([1.0 - l12.sum(axis=1), l12]), tri[row, :, 0], side)
        if len(poly) < 3:
            continue
        # fan triangulation; each piece's share of the face is its area in
        # (l1, l2) coordinates over the whole face's 1/2
        for k in range(1, len(poly) - 1):
            piece = np.array([poly[0], poly[k], poly[k + 1]])
            share = abs(np.linalg.det(piece[1:, 1:] - piece[0, 1:])) # 2 * area in (l1, l2)
            if share <= 1e-12:
                continue
            part_faces.append(candidate[row])
            part_bary.append(piece)
            part_fraction.append(share)

    return SmoothRegion(
        curve=curve,
        full_faces=candidate[full],
        part_faces=np.asarray(part_faces, dtype=int),
        part_bary=np.asarray(part_bary, dtype=float).reshape(-1, 3, 3),
        part_fraction=np.asarray(part_fraction, dtype=float),
    )


def smooth_region_area(mesh: trimesh.Trimesh, region: SmoothRegion) -> float:
    """surface area (mm2) of a SmoothRegion - real triangle areas, each cut
    piece its share of its face."""
    area_faces = np.asarray(mesh.area_faces)
    return float(area_faces[region.full_faces].sum() + (area_faces[region.part_faces] * region.part_fraction).sum())


def _region_integral(mesh: trimesh.Trimesh, region: SmoothRegion, mirror_distances: np.ndarray) -> tuple[float, float]:
    """(area in mm2, integral of the mirror distance in mm3) over a region -
    the distance is linear over each triangle, so a piece's mean is the
    value at its centre."""
    d = np.asarray(mirror_distances)
    faces = np.asarray(mesh.faces)
    area_faces = np.asarray(mesh.area_faces)
    full_weight = area_faces[region.full_faces]
    full_value = d[faces[region.full_faces]].mean(axis=1)
    part_weight = area_faces[region.part_faces] * region.part_fraction
    part_value = (region.part_bary.mean(axis=1) * d[faces[region.part_faces]]).sum(axis=1)
    area = float(full_weight.sum() + part_weight.sum())
    return area, float((full_weight * full_value).sum() + (part_weight * part_value).sum())


def smooth_region_asymmetry(mesh: trimesh.Trimesh, region: SmoothRegion, mirror_distances: np.ndarray, side: str) -> float:
    """the asymmetry of an outlined region: the area-weighted mean distance
    (mm) to the face's aligned mirror image (asymmetry.
    mirror_point_distances) over the region, on the chosen half."""
    area, integral = _region_integral(mesh, region, mirror_distances)
    if area <= 0:
        raise ValueError(f"the outlined region has no surface on the patient's {side} half of the face")
    return integral / area


def half_face_region(mesh: trimesh.Trimesh, side: str) -> SmoothRegion:
    """the whole of one half of the face (the patient's `side`) as a
    SmoothRegion: faces entirely on that half, and the part of each face
    the midline runs through."""
    verts = np.asarray(mesh.vertices)
    faces = np.asarray(mesh.faces)
    x = verts[faces][..., 0]  # (F, 3)
    on = _on_side(x, side)
    full = np.flatnonzero(on.all(axis=1))
    part_faces, part_bary, part_fraction = [], [], []
    for row in np.flatnonzero(on.any(axis=1) & ~on.all(axis=1)):
        poly = _cut_face(np.eye(3), x[row], side)
        for k in range(1, len(poly) - 1):
            piece = np.array([poly[0], poly[k], poly[k + 1]])
            share = abs(np.linalg.det(piece[1:, 1:] - piece[0, 1:]))
            if share > 1e-12:
                part_faces.append(row)
                part_bary.append(piece)
                part_fraction.append(share)
    return SmoothRegion(
        curve=np.zeros((0, 3)),
        full_faces=full,
        part_faces=np.asarray(part_faces, dtype=int),
        part_bary=np.asarray(part_bary, dtype=float).reshape(-1, 3, 3),
        part_fraction=np.asarray(part_fraction, dtype=float),
    )


@dataclass
class RegionAsymmetry:
    """an asymmetry region against the half of the face it lies on (the
    patient's side - 100%): how much of that half was selected, the
    region's own mean asymmetry, the half's, and which part of the half's
    total asymmetry (the integral of the mirror distance over its surface)
    lies inside the region. index is the dimensionless one: the region's mean
    over the half's (the same as share / surface) - 1 when the region is as
    asymmetric as its half on average, 2 when twice as much. size_norm_pct
    and half_size_norm_pct are the two means as a percentage of the face's
    size, the square root of the half's surface area: the same shape at
    another size keeps the same value, where mm grow along with the face.
    Only comparable between meshes that cover the same part of the face."""

    mean: float  # mm, over the region
    surface_pct: float  # region area / half-face area * 100
    half_mean: float  # mm, over the whole half
    share_pct: float  # region integral / half-face integral * 100
    index: float  # mean / half_mean
    size_norm_pct: float  # mean / sqrt(half-face area) * 100
    half_size_norm_pct: float  # half_mean / sqrt(half-face area) * 100


def region_asymmetry_summary(
    mesh: trimesh.Trimesh, region: SmoothRegion, mirror_distances: np.ndarray, side: str
) -> RegionAsymmetry:
    area, integral = _region_integral(mesh, region, mirror_distances)
    if area <= 0:
        raise ValueError(f"the outlined region has no surface on the patient's {side} half of the face")
    half_area, half_integral = _region_integral(mesh, half_face_region(mesh, side), mirror_distances)
    return RegionAsymmetry(
        mean=integral / area,
        surface_pct=100.0 * area / half_area if half_area > 0 else float("nan"),
        half_mean=half_integral / half_area if half_area > 0 else float("nan"),
        share_pct=100.0 * integral / half_integral if half_integral > 0 else float("nan"),
        index=(integral / area) / (half_integral / half_area) if half_integral > 0 else float("nan"),
        size_norm_pct=100.0 * (integral / area) / half_area**0.5 if half_area > 0 else float("nan"),
        half_size_norm_pct=100.0 * (half_integral / half_area) / half_area**0.5 if half_area > 0 else float("nan"),
    )


def compute_measurement(
    mesh: trimesh.Trimesh,
    topology: MeshTopology,
    point_type: str,
    vertex_indices: list[int],
    geodesic: bool = False,
    boundary: BoundaryTopology | None = None,
    side: str | None = None,
    mirror_distances: np.ndarray | None = None,
) -> float:
    """dispatches to the right primitive for one measurement, given its
    already-transferred vertex indices on `mesh`. `boundary` is required for
    "area" and "asymmetry", `side` and `mirror_distances` (this mesh's own,
    see asymmetry.mirror_point_distances) for "asymmetry" (the caller -
    api/routers/facial.py - owns deciding whether to reuse a cached
    BoundaryTopology or build a fresh one, this function never caches
    anything itself)."""
    if point_type == "linear":
        if len(vertex_indices) != 2:
            raise ValueError("a linear measurement needs exactly 2 points")
        a, b = vertex_indices
        return geodesic_distance(mesh, topology, a, b) if geodesic else straight_distance(mesh, a, b)
    if point_type == "angular":
        if len(vertex_indices) != 3:
            raise ValueError("an angular measurement needs exactly 3 points")
        a, vertex, c = vertex_indices
        return angle_degrees(mesh, a, vertex, c)
    if point_type == "area":
        if len(vertex_indices) < 3:
            raise ValueError("a surface-area measurement needs at least 3 points")
        if boundary is None:
            raise ValueError("a surface-area measurement needs its boundary topology precomputed")
        return smooth_region_area(mesh, smooth_region(mesh, boundary, vertex_indices))
    if point_type == "asymmetry":
        if len(vertex_indices) < 3:
            raise ValueError("an asymmetry measurement needs at least 3 points")
        if boundary is None or mirror_distances is None or side is None:
            raise ValueError("an asymmetry measurement needs its outline, its side and the mesh's mirror distances")
        region = smooth_region(mesh, boundary, vertex_indices, side)
        return smooth_region_asymmetry(mesh, region, mirror_distances, side)
    raise ValueError(f"unknown measurement type {point_type!r}")
