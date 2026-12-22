"""closest point on a mesh, exact, without rtree.

trimesh.proximity.closest_point gathers every triangle whose box lies
within the nearest vertex's distance of a point. for a point a few mm off
the surface - the mirrored face in asymmetry.py, say - that's hundreds of
triangles per point, which on a full-resolution scan took minutes and
tens of GB. here the 16 nearest triangles give a close answer first, and
only triangles that could still beat it are checked after that.
"""

from __future__ import annotations

import numpy as np
import trimesh
from scipy.spatial import cKDTree

# triangle-point pairs checked at once in the second pass - keeps memory
# flat however far the points lie from the surface
BATCH = 250_000


def closest_point(mesh: trimesh.Trimesh, points: np.ndarray, k: int = 16) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(closest points, distances, triangle index) - same as
    trimesh.proximity.closest_point"""
    points = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    triangles = np.asarray(mesh.triangles, dtype=np.float64)
    centers = triangles.mean(axis=1)
    # no point of a triangle is further from its center than this
    reach = np.linalg.norm(triangles - centers[:, None], axis=2).max(axis=1) * (1 + 1e-9)
    tree = cKDTree(centers)

    k = min(k, len(triangles))
    center_dist, nearest = tree.query(points, k)
    center_dist = center_dist.reshape(len(points), k)
    nearest = nearest.reshape(len(points), k)
    best_point = np.empty_like(points)
    best_dist = np.empty(len(points))
    best_tri = np.empty(len(points), dtype=np.intp)
    step = max(1, BATCH // k)
    for start in range(0, len(points), step):
        rows = slice(start, start + step)
        part, near = points[rows], nearest[rows]
        on = trimesh.triangles.closest_point(triangles[near.ravel()], np.repeat(part, k, axis=0)).reshape(len(part), k, 3)
        dist = np.linalg.norm(on - part[:, None], axis=2)
        j = dist.argmin(axis=1)
        index = np.arange(len(part))
        best_point[rows], best_dist[rows], best_tri[rows] = on[index, j], dist[index, j], near[index, j]

    if k == len(triangles):
        return best_point, best_dist, best_tri
    # second pass, per size class: a triangle outside the k nearest has its
    # center at least the k-th distance away, and none of its points is
    # further than its class's reach from that center. grouping by size
    # keeps the search radius small for the many ordinary triangles.
    limits = np.unique(np.quantile(reach, [0.9, 0.999, 1.0]))
    lower_limit = 0.0
    for limit in limits:
        members = np.nonzero((reach > lower_limit) & (reach <= limit))[0] if lower_limit else np.nonzero(reach <= limit)[0]
        lower_limit = limit
        if len(members):
            _check_class(points, triangles, centers, reach, members, center_dist[:, -1], best_point, best_dist, best_tri)
    return best_point, best_dist, best_tri


def _check_class(points, triangles, centers, reach, members, kth, best_point, best_dist, best_tri) -> None:
    """updates the best answers in place with any triangle of `members`
    that is closer"""
    widest = reach[members].max()
    todo = np.nonzero(best_dist > kth - widest)[0]
    if len(todo) == 0:
        return
    tree = cKDTree(centers[members])
    radius = best_dist[todo] + widest
    counts = tree.query_ball_point(points[todo], radius, return_length=True)
    start = 0
    while start < len(todo):
        stop = start + max(1, int(np.searchsorted(np.cumsum(counts[start : start + BATCH]), BATCH)))
        part = todo[start:stop]
        groups = tree.query_ball_point(points[part], radius[start:stop])
        sizes = np.fromiter((len(g) for g in groups), dtype=np.intp, count=len(groups))
        candidates = members[np.fromiter((i for g in groups for i in g), dtype=np.intp, count=int(sizes.sum()))]
        owner = np.repeat(np.arange(len(part)), sizes)
        del groups
        # bounding sphere of each triangle: skip the ones that can't be closer
        lower = np.linalg.norm(centers[candidates] - points[part[owner]], axis=1) - reach[candidates]
        keep = lower < best_dist[part[owner]]
        candidates, owner = candidates[keep], owner[keep]
        if len(candidates):
            found = trimesh.triangles.closest_point(triangles[candidates], points[part[owner]])
            d = np.linalg.norm(found - points[part[owner]], axis=1)
            # nearest per point (owner is sorted, so each point is one run)
            order = np.lexsort((d, owner))
            first = order[np.r_[0, np.nonzero(np.diff(owner[order]))[0] + 1]]
            who = part[owner[first]]
            better = d[first] < best_dist[who]
            who, first = who[better], first[better]
            best_point[who], best_dist[who], best_tri[who] = found[first], d[first], candidates[first]
        start = stop
