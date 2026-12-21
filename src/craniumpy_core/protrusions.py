"""finds what sticks out of the cranial vault - cap tips, folds, tufts of
hair - and pulls it back onto the smooth head surface around it.

a smooth surface is fitted to the vault that ignores anything pointing
outwards: first a low-order spherical harmonic fit of the radius, then a
local robust quadratic on what is left, so real skull shape (a ridge, a flat
side, frontal bossing) is followed and only sharp local bumps stand out. the
bumps are moved onto that surface instead of being cut out, so there's no
hole left to patch and the vertices (and their texture) stay as they are.

works on the full-resolution scan, before repair and clipping. the landmarks
are only used to know where the vault is, a few mm off makes no difference.

three kinds of areas:
    sharp   steep-sided, clearly not skull. selected by default.
    bulge   wide and smooth (hair under a cap, a rounded cap tip). can't be
            told apart from real skull shape by geometry alone, so these are
            only suggested.
    added   pointed out by the user.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import trimesh
from scipy.interpolate import RBFInterpolator
from scipy.ndimage import label as label_grid
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
from scipy.special import sph_harm_y

from .registration.rigid import landmark_align

# all in mm, in the registered frame (y up, z forward, tragi at y = 0)
CENTRE = np.array([0.0, 35.0, 0.0])
FIT_MIN_Y = 12.0  # what the smooth surface is fitted to
VAULT_MIN_Y = 45.0  # what is searched - above the brow and the neck hair
SEED_HEIGHT = 1.6  # a bump has to rise this much somewhere...
EDGE_HEIGHT = 0.7  # ...and runs down to here
MIN_AREA = 15.0  # mm2
MIN_STEEPNESS = 25.0  # degrees between the bump's sides and the smooth surface
MARGIN = 2.5  # taken along around every bump
BULGE_EDGE, BULGE_HEIGHT, BULGE_MIN_AREA, BULGE_MAX_AREA = 1.8, 5.0, 300.0, 4000.0
BULGE_FOOT, BULGE_REACH = 0.3, 14.0  # a bulge is followed down to here, at most this far out
RING = 12.0  # width of the head around a bulge / added area that shapes the fill
MAX_MISSING = 0.02  # share of the vault without surface before it's reported


@dataclass
class ProtrusionArea:
    id: int
    kind: str  # "sharp" | "bulge" | "added"
    vertices: np.ndarray  # indices into the scan
    area_cm2: float
    height_mm: float
    location: str


@dataclass
class ProtrusionScan:
    """a scan with its smooth vault surface and the areas found on it. the
    geometry is kept with coinciding vertices merged (a textured .obj splits
    them along texture seams); `to_scan` maps back to the scan's own ones."""

    points: np.ndarray  # merged vertices, registered frame
    to_scan: np.ndarray
    vertex_area: np.ndarray
    vault: np.ndarray  # indices of the points the surface was fitted to
    smooth: np.ndarray  # every point's place on the smooth surface
    rotation: np.ndarray
    translation: np.ndarray
    missing: float  # share of the vault with no surface at all
    areas: list[ProtrusionArea] = field(default_factory=list)
    _members: dict[int, np.ndarray] = field(default_factory=dict, repr=False)


def _harmonics(directions: np.ndarray, degree: int) -> np.ndarray:
    theta = np.arccos(np.clip(directions[:, 1], -1, 1))
    phi = np.arctan2(directions[:, 0], directions[:, 2])
    columns = []
    for n in range(degree + 1):
        for m in range(n + 1):
            y = sph_harm_y(n, m, theta, phi)
            columns.append(y.real)
            if m:
                columns.append(y.imag)
    return np.array(columns).T


def _smooth_surface(v: np.ndarray, exclude: np.ndarray | None = None, degree: int = 7) -> tuple[np.ndarray, np.ndarray]:
    """returns (points on the smooth surface, height above the global fit
    alone). `exclude` marks points the surface should bridge instead of
    follow."""
    q = v - CENTRE
    r = np.linalg.norm(q, axis=1)
    d = q / r[:, None]
    # 3 mm averages are plenty for a smooth surface, and a lot faster
    key = np.unique(np.floor(v / 3.0).astype(int), axis=0, return_inverse=True)[1].ravel()
    count = np.bincount(key)
    qn = np.array([np.bincount(key, v[:, i]) / count for i in range(3)]).T - CENTRE
    rn = np.linalg.norm(qn, axis=1)
    dn = qn / rn[:, None]
    allowed = np.ones(len(rn), bool)
    if exclude is not None:
        allowed = np.bincount(key, exclude.astype(float)) == 0
    if allowed.sum() < 500:
        raise ValueError("too little of the cranial vault on this scan")

    basis = _harmonics(dn, degree)
    ridge = 1e-3 * len(rn) * np.diag(np.linspace(0, 1, basis.shape[1]) ** 2)
    w = allowed.astype(float)
    for _ in range(12):
        weighted = (basis * w[:, None]).T
        coef = np.linalg.solve(weighted @ basis + ridge, weighted @ rn)
        e = rn - basis @ coef
        # outward deviations lose their say much faster than inward ones
        w = allowed * np.where(e > 0, 1 / (1 + e**2) ** 2, 1 / (1 + (e / 2) ** 2))
    left = rn - basis @ coef

    reach = 30.0 / np.median(rn)
    keep = (left < 3.0) & allowed
    for _ in range(4):
        idx = np.flatnonzero(keep)
        dist, nb = cKDTree(dn[idx]).query(dn, k=min(160, len(idx)))
        x = dn[idx][nb] - dn[:, None]
        e1 = np.cross(dn, [0, 0, 1.0])
        e1 /= np.linalg.norm(e1, axis=1)[:, None] + 1e-9
        e2 = np.cross(dn, e1)
        a = np.einsum("nki,ni->nk", x, e1) * 80
        b = np.einsum("nki,ni->nk", x, e2) * 80
        A = np.stack([np.ones_like(a), a, b, a * a / 30, a * b / 30, b * b / 30], -1)
        y = left[idx][nb]
        near = (1 - np.minimum(dist / np.maximum(dist[:, -1:] * 1.01, reach), 1) ** 2) ** 2
        w = near.copy()
        for _ in range(5):
            M = np.einsum("nk,nki,nkj->nij", w, A, A) + np.eye(6) * 1e-2 * np.array([0, 1, 1, 1, 1, 1])
            z = np.einsum("nk,nki,nk->ni", w, A, y)
            p = np.linalg.solve(M, z[..., None])[..., 0]
            e = y - np.einsum("nki,ni->nk", A, p)
            w = near * np.where(e > 0, 1 / (1 + (e / 0.5) ** 2) ** 2, 1 / (1 + e**2))
        base = p[:, 0]
        updated = (left - base < 1.0) & allowed
        if (updated == keep).all():
            break
        keep = updated

    dist, nb = cKDTree(dn).query(d, k=4)
    w = 1 / (dist + 1e-6)
    fitted = _harmonics(d, degree) @ coef
    radius = fitted + (base[nb] * w).sum(1) / w.sum(1)
    return CENTRE + d * radius[:, None], r - fitted


def _pieces(edges: np.ndarray, on: np.ndarray) -> np.ndarray:
    e = edges[on[edges].all(1)]
    return connected_components(coo_matrix((np.ones(len(e)), e.T), shape=(len(on),) * 2), directed=False)[1]


def _clusters(points: np.ndarray, gap: float = 4.0) -> np.ndarray:
    """groups points that lie (almost) against each other, so one ragged cap
    tip made of loose fragments is one area to the user, not twenty."""
    cell = np.floor(points / gap).astype(int)
    cell -= cell.min(0)
    grid = np.zeros(cell.max(0) + 1, bool)
    grid[tuple(cell.T)] = True
    return label_grid(grid, np.ones((3, 3, 3)))[0][tuple(cell.T)]


def _missing_share(v: np.ndarray, smooth: np.ndarray) -> float:
    """share of the vault above VAULT_MIN_Y where the scan has no surface."""
    i = np.arange(6000) + 0.5
    phi, y = np.pi * (1 + 5**0.5) * i, 1 - 2 * i / 6000
    s = np.sqrt(1 - y**2)
    d = np.column_stack([s * np.cos(phi), y, s * np.sin(phi)])
    q = smooth - CENTRE
    r = np.linalg.norm(q, axis=1)
    gap, near = cKDTree(q / r[:, None]).query(d)
    on_vault = CENTRE[1] + d[:, 1] * r[near] > VAULT_MIN_Y + 5
    return float((gap * r[near] > 6.0)[on_vault].mean())


def _location(p: np.ndarray) -> str:
    x, y, z = (p - CENTRE) / np.linalg.norm(p - CENTRE)
    words = ["top"] if y > 0.8 else []
    if abs(z) > 0.35:
        words.append("front" if z > 0 else "back")
    if abs(x) > 0.2:
        words.append("right" if x < 0 else "left")  # the patient's
    return " ".join(words) or "side"


def _add_area(scan: ProtrusionScan, members: np.ndarray, kind: str, height: float) -> ProtrusionArea:
    member = np.zeros(len(scan.points), bool)
    member[members] = True
    area = ProtrusionArea(
        id=len(scan.areas),
        kind=kind,
        vertices=np.flatnonzero(member[scan.to_scan]),
        area_cm2=float(scan.vertex_area[members].sum() / 100),
        height_mm=float(height),
        location=_location(scan.points[members].mean(0)),
    )
    scan.areas.append(area)
    scan._members[area.id] = members
    return area


def find_protrusions(mesh: trimesh.Trimesh, landmarks: np.ndarray) -> ProtrusionScan:
    """`landmarks` are sellion, left and right tragus on `mesh` as it is."""
    transform = landmark_align(landmarks)
    points, to_scan = np.unique(np.asarray(mesh.vertices), axis=0, return_inverse=True)
    to_scan = to_scan.ravel()
    points = transform.apply(points)
    faces = to_scan[np.asarray(mesh.faces)]
    faces = faces[(faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])]
    merged = trimesh.Trimesh(points, faces, process=False)
    n = len(points)

    ears = (np.abs(points[:, 0]) > 45) & (np.hypot(points[:, 1] - 12, points[:, 2] + 35) < 42)
    used = np.zeros(n, bool)  # loose vertices without a face aren't surface
    used[faces] = True
    vault = np.flatnonzero((points[:, 1] > FIT_MIN_Y) & ~ears & used)
    if len(vault) < 500:
        raise ValueError("too little of the cranial vault on this scan")
    on_surface, wide = _smooth_surface(points[vault])

    smooth = points.copy()
    smooth[vault] = on_surface
    height = np.full(n, -9.0)
    height[vault] = np.linalg.norm(points[vault] - CENTRE, axis=1) - np.linalg.norm(on_surface - CENTRE, axis=1)
    broad = np.full(n, -9.0)
    broad[vault] = wide
    vertex_area = np.bincount(faces.ravel(), np.repeat(merged.area_faces / 3, 3), n)
    scan = ProtrusionScan(
        points=points, to_scan=to_scan, vertex_area=vertex_area, vault=vault, smooth=smooth,
        rotation=np.asarray(transform.rotation), translation=np.asarray(transform.translation),
        missing=_missing_share(points[vault], on_surface),
    )

    # everything above EDGE_HEIGHT that's connected to something above SEED_HEIGHT
    on = height > EDGE_HEIGHT
    piece = _pieces(merged.edges_unique, on)
    k = piece.max() + 1
    has_seed = np.zeros(k, bool)
    has_seed[piece[height > SEED_HEIGHT]] = True
    on &= has_seed[piece]
    idx = np.flatnonzero(on)
    if len(idx):
        # only with its highest part on the vault itself, and with steep sides:
        # that leaves the brow, neck hair and broad real bumps alone
        peak = np.full(k, -9.0)
        np.maximum.at(peak, piece[idx], height[idx])
        top = np.full(k, -99.0)
        np.maximum.at(top, piece[idx], np.where(height[idx] > 0.8 * peak[piece[idx]], points[idx, 1], -99))
        flat = trimesh.Trimesh(smooth, faces, process=False).vertex_normals
        angle = np.degrees(np.arccos(np.clip((merged.vertex_normals[idx] * flat[idx]).sum(1), -1, 1)))
        steep = np.zeros(k)
        for p in np.unique(piece[idx]):
            steep[p] = np.percentile(angle[piece[idx] == p], 90)
        on &= (top[piece] > VAULT_MIN_Y) & (steep[piece] > MIN_STEEPNESS) & (points[:, 1] > VAULT_MIN_Y - 10)
        on &= np.bincount(piece, vertex_area * on)[piece] > MIN_AREA
    if on.any():
        dist = cKDTree(points[on]).query(points[vault], distance_upper_bound=MARGIN)[0]
        on[vault[dist <= MARGIN]] = True
        idx = np.flatnonzero(on)
        cluster = _clusters(points[idx])
        for c in np.unique(cluster):
            members = idx[cluster == c]
            _add_area(scan, members, "sharp", height[members].max())
    scan.areas.sort(key=lambda a: -a.area_cm2)

    rise = (broad > BULGE_EDGE) & (points[:, 1] > VAULT_MIN_Y)
    piece = _pieces(merged.edges_unique, rise)
    size = np.bincount(piece, vertex_area * rise)
    unexplained = np.bincount(piece, vertex_area * (rise & ~on))
    peak = np.full(len(size), -9.0)
    idx = np.flatnonzero(rise)
    np.maximum.at(peak, piece[idx], np.where(on[idx], -9.0, broad[idx]))
    for p in np.flatnonzero((peak > BULGE_HEIGHT) & (size < BULGE_MAX_AREA) & (unexplained > BULGE_MIN_AREA)):
        _add_area(scan, _to_foot(scan, np.flatnonzero(rise & (piece == p))), "bulge", peak[p])
    return scan


def add_area(scan: ProtrusionScan, point: np.ndarray, radius: float) -> ProtrusionArea:
    """an area the user points out: everything on the vault within `radius`
    of `point` (in the scan's own coordinates)."""
    p = scan.rotation @ np.asarray(point, float) + scan.translation
    members = scan.vault[np.linalg.norm(scan.points[scan.vault] - p, axis=1) < radius]
    if len(members) < 3 or p[1] < FIT_MIN_Y:
        raise ValueError("areas can only be added on the cranial vault")
    smooth = _bridged(scan, members)[0][np.searchsorted(scan.vault, members)]
    height = _radius(scan.points[members]) - _radius(smooth)
    return _add_area(scan, members, "added", max(height.max(), 0.0))


def _bridged(scan: ProtrusionScan, members: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """the smooth surface under the whole vault, fitted without `members`,
    and the radius of its global part alone."""
    out = np.zeros(len(scan.points), bool)
    out[members] = True
    vault = scan.points[scan.vault]
    surface, above_global = _smooth_surface(vault, exclude=out[scan.vault])
    return surface, _radius(vault) - above_global


def _radius(points: np.ndarray) -> np.ndarray:
    return np.linalg.norm(points - CENTRE, axis=1)


def _to_foot(scan: ProtrusionScan, members: np.ndarray) -> np.ndarray:
    """takes a bulge's lower slopes along. it's found by height, so what is
    marked first stops partway down and would leave a rim behind."""
    vault = scan.points[scan.vault]
    near = cKDTree(scan.points[members]).query(vault, distance_upper_bound=BULGE_REACH)[0] < BULGE_REACH
    for _ in range(2):
        above = _radius(vault) - _radius(_bridged(scan, members)[0]) > BULGE_FOOT
        inside = np.zeros(len(scan.points), bool)
        inside[members] = True
        idx = np.flatnonzero((near & above) | inside[scan.vault])
        cluster = _clusters(vault[idx], gap=2.0)
        own = np.unique(cluster[inside[scan.vault[idx]]])
        grown = scan.vault[idx[np.isin(cluster, own)]]
        if len(grown) == len(members):
            break
        members = grown
    return members


def _fill(
    scan: ProtrusionScan, points: np.ndarray, members: np.ndarray, surface: np.ndarray, head: np.ndarray, rest: np.ndarray
) -> np.ndarray:
    """places `members` on a surface that leaves the head around them in the
    same direction the head has there, so the edge doesn't show: a thin plate
    through the ring around the area, on top of the global head shape. the
    local fit isn't used inside: it has nothing there to hold on to, and
    creases where it switches from one side of the gap to the other."""
    centre = points[members].mean(0) - CENTRE
    centre /= np.linalg.norm(centre)
    side = np.cross(centre, [0, 0, 1.0] if abs(centre[2]) < 0.9 else [1.0, 0, 0])
    side /= np.linalg.norm(side)
    axes = np.column_stack([side, np.cross(centre, side)])

    dist = cKDTree(points[members]).query(points[scan.vault], distance_upper_bound=RING)[0]
    ring = np.flatnonzero((dist < RING) & rest)
    radius = _radius(points[scan.vault[ring]])
    ok = np.abs(radius - _radius(surface[ring])) < 2.0  # something else that sticks out
    ring, offset = ring[ok], (radius - head[ring])[ok]
    at = np.searchsorted(scan.vault, members)
    if len(ring) < 30:
        return surface[at]
    # one averaged point per 2.5 mm: enough to carry the shape, not the noise
    cell = np.unique(np.floor(points[scan.vault[ring]] / 2.5).astype(int), axis=0, return_inverse=True)[1].ravel()
    count = np.bincount(cell)

    def flat(p):
        d = (p - CENTRE) / _radius(p)[:, None]
        return d @ axes / np.maximum(1 + d @ centre, 0.2)[:, None] * 100

    uv = flat(points[scan.vault[ring]])
    uv = np.column_stack([np.bincount(cell, uv[:, i]) / count for i in range(2)])
    plate = RBFInterpolator(uv, np.bincount(cell, offset) / count, smoothing=1.0, neighbors=None)
    radius = head[at] + plate(flat(points[members]))
    return CENTRE + (points[members] - CENTRE) / _radius(points[members])[:, None] * radius[:, None]


def remove_protrusions(mesh: trimesh.Trimesh, scan: ProtrusionScan, ids: list[int]) -> trimesh.Trimesh:
    """a copy of the scan with the chosen areas pulled back onto the head.
    same vertices, faces and texture, only positions change."""
    chosen = [a for a in scan.areas if a.id in set(ids)]
    points = scan.points.copy()
    moved = np.zeros(len(points), bool)
    for a in chosen:
        if a.kind == "sharp":
            m = scan._members[a.id]
            points[m] = scan.smooth[m]
            moved[m] = True

    # the first fit follows a wide bulge, so those need a surface that
    # bridges them. areas that touch are filled as one.
    wide = [scan._members[a.id] for a in chosen if a.kind != "sharp"]
    if wide:
        m = np.unique(np.concatenate(wide))
        surface, head = _bridged(scan, m)
        inside = np.zeros(len(points), bool)
        inside[m] = True
        rest = ~inside[scan.vault]
        cluster = _clusters(points[m])
        filled = points.copy()
        for c in np.unique(cluster):
            members = m[cluster == c]
            filled[members] = _fill(scan, points, members, surface, head, rest)
        points = filled
        moved[m] = True

    out = mesh.copy()
    change = moved[scan.to_scan]
    vertices = np.asarray(mesh.vertices, dtype=np.float64).copy()
    # row vectors: undoing x' = R x + t
    vertices[change] = (points[scan.to_scan[change]] - scan.translation) @ scan.rotation
    out.vertices = vertices
    return out
