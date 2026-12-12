"""Facial Anthropometrics workspace endpoints: template load/pick/measurement-
preview (the definition phase, against the template mesh only), batch
extraction across many already-NICP-registered patient meshes, per-mesh
landmark correction, and the batch's own Excel export. See
craniumpy_core.facial_measurements for the actual geometry - this is just
the request/response plumbing and the caching, the same split every other
router in this app already uses (compare api/routers/cohort.py against
craniumpy_core.cohort).

caching here mirrors api/routers/cohort.py's own _mean_shape_cache exactly:
plain dicts, FIFO-evicted at a small cap, populated synchronously - no
job-queue/session machinery, since even a large (~200 file) batch is fast
enough to process inline (see facial_measurements.py's own module docstring
for why: geodesic distance and enclosed-area topology are computed ONCE per
template and reused unchanged for every batch mesh, so per-mesh work is
just cheap vectorized numeric recomputation).

BATCH MESHES ARE NEVER HELD IN MEMORY beyond the single request that needs
them - _process_one_mesh loads, measures, and lets its `trimesh.Trimesh` go
out of scope; only the resulting FacialBatchFileResult (landmark points +
scalar values, no mesh data) is cached under batch_id. the review panel's
own GET .../mesh/{filename} reloads a mesh fresh from disk every time it's
opened, on the same reasoning - a 50-200 file batch never needs more than
one full mesh in memory at once.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from scipy.spatial import cKDTree

from craniumpy_core import __version__
from craniumpy_core.asymmetry import mirror_analysis, mirror_point_distances
from craniumpy_core.batch_statistics import ALPHA, REFERENCES, ROBUST_THRESHOLD, ColumnTest, homogeneity_tests
from craniumpy_core.cohort import _validate_same_topology
from craniumpy_core.facial_measurements import (
    BoundaryTopology,
    build_smooth_boundary,
    build_topology,
    compute_measurement,
    geodesic_path_vertices,
    nearest_vertex_index,
    OutlineTrace,
    RegionAsymmetry,
    half_face_region,
    region_asymmetry_summary,
    smooth_region,
    smooth_region_area,
    smooth_region_asymmetry,
    trace_outline,
)
from craniumpy_core.io import load_mesh, mesh_to_glb
from craniumpy_core.template_registry import load_shipped_template
from api.facial_figures import asymmetry_figures, face_figure_png, overview_pngs
from api.results_bundle import freeze_header, heatmap_range, stem_from_filename
from api.routers.cohort import _EXPORT_HEADER_FILL, _EXPORT_HEADER_FONT, _sanitize_filename, _sheet_name, _write_generic_sheet
from api.schemas import (
    CohortExportSheet,
    FacialBatchFileResult,
    FacialBatchResponse,
    FacialBatchStartRequest,
    FacialCorrectionRequest,
    FacialCorrectionResponse,
    FacialExportFolderRequest,
    FacialExportFolderResponse,
    FacialHeatmapRangeResponse,
    FacialListMeshesRequest,
    FacialListMeshesResponse,
    FacialMeasurementDef,
    FacialMeasurementPreviewRequest,
    FacialMeasurementPreviewResponse,
    FacialPickRequest,
    FacialPickResponse,
    FacialTemplateLoadRequest,
    FacialTemplateResponse,
    LandmarkPoint,
)

_MESH_EXTENSIONS = {".ply", ".obj", ".stl"}

router = APIRouter(prefix="/api/facial", tags=["facial"])

_UNIT_BY_TYPE = {"linear": "mm", "angular": "deg", "area": "mm2", "asymmetry": "mm"}
# measurement types whose value comes from an enclosed region of the mesh
_REGION_TYPES = ("area", "asymmetry")

# loaded templates - small (a handful at most, one per template the user's
# actually opened this session), FIFO-evicted, same shape as cohort.py's
# own _mean_shape_cache. holds the one genuinely reusable-across-a-whole-
# batch object set: the mesh itself, its cKDTree (for landmark picking/
# snapping), and its MeshTopology (edge graph - see facial_measurements.py).
_template_cache: dict[str, dict] = {}
_TEMPLATE_CACHE_MAX = 5

# BoundaryTopology per (template_id, point_ids tuple, vertex_indices tuple) -
# keying on the RESOLVED vertex indices (not just which points) means a
# landmark move naturally invalidates the old entry (different indices ->
# different key -> cache miss -> fresh boundary) with no explicit
# invalidation logic needed at all.
_boundary_cache: dict[tuple, BoundaryTopology] = {}
_BOUNDARY_CACHE_MAX = 50

# batches - small (landmark points + scalar values per file, never mesh
# data), FIFO-evicted.
_batch_cache: dict[str, dict] = {}
_BATCH_CACHE_MAX = 10


def _evict(cache: dict, max_size: int) -> None:
    while len(cache) > max_size:
        cache.pop(next(iter(cache)))


def _get_template(template_id: str) -> dict:
    entry = _template_cache.get(template_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"no template {template_id!r} (or it's since been evicted - reload it)")
    return entry


def _get_batch(batch_id: str) -> dict:
    batch = _batch_cache.get(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail=f"no batch {batch_id!r} (or it's since been evicted - re-run it)")
    return batch


def _resolve_vertex_index(entry: dict, points: dict[str, LandmarkPoint], point_id: str) -> int:
    point = points.get(point_id)
    if point is None:
        raise ValueError(f"unknown point id {point_id!r}")
    return nearest_vertex_index(entry["mesh"], [point.x, point.y, point.z], kdtree=entry["kdtree"])


def _build_boundary(m_type: str, mesh, topology, vertex_indices: list[int], kdtree=None) -> BoundaryTopology:
    """both region types follow the smooth curve through the landmarks (see
    facial_measurements.build_smooth_boundary) - this snapped loop only
    says roughly where the region is; the value and the drawn outline come
    from the curve itself (facial_measurements.smooth_region)."""
    return build_smooth_boundary(mesh, topology, vertex_indices, kdtree=kdtree)


def _get_or_build_boundary(
    template_id: str, entry: dict, point_ids: list[str], vertex_indices: list[int], m_type: str = "area"
) -> BoundaryTopology:
    key = (template_id, m_type, tuple(point_ids), tuple(vertex_indices))
    cached = _boundary_cache.get(key)
    if cached is not None:
        return cached
    boundary = _build_boundary(m_type, entry["mesh"], entry["topology"], vertex_indices, kdtree=entry["kdtree"])
    _boundary_cache[key] = boundary
    _evict(_boundary_cache, _BOUNDARY_CACHE_MAX)
    return boundary


@router.post("/list-meshes", response_model=FacialListMeshesResponse)
def list_meshes(request: FacialListMeshesRequest) -> FacialListMeshesResponse:
    folder = Path(request.folder)
    if not folder.is_dir():
        raise HTTPException(status_code=400, detail=f"folder not found: {request.folder}")
    paths = sorted(
        str(p) for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _MESH_EXTENSIONS
    )
    return FacialListMeshesResponse(mesh_paths=paths)


@router.post("/template/load", response_model=FacialTemplateResponse)
def load_template(request: FacialTemplateLoadRequest) -> FacialTemplateResponse:
    if request.path:
        path = Path(request.path)
        if not path.is_file():
            raise HTTPException(status_code=400, detail=f"file not found: {request.path}")
        try:
            mesh = load_mesh(path)
        except Exception as exc:  # noqa: BLE001 - want the real reason surfaced
            raise HTTPException(status_code=400, detail=f"could not read template mesh: {exc}") from exc
    else:
        shipped_name = request.shipped_name or "template_face"
        try:
            mesh = load_shipped_template(shipped_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    template_id = str(uuid.uuid4())
    _template_cache[template_id] = {
        "source": "custom" if request.path else (request.shipped_name or "template_face"),
        "mesh": mesh,
        "kdtree": cKDTree(mesh.vertices),
        "topology": build_topology(mesh),
    }
    _evict(_template_cache, _TEMPLATE_CACHE_MAX)
    return FacialTemplateResponse(template_id=template_id, vertex_count=len(mesh.vertices), face_count=len(mesh.faces))


@router.get("/template/{template_id}/mesh")
def get_template_mesh(template_id: str):
    entry = _get_template(template_id)
    return Response(content=mesh_to_glb(entry["mesh"]), media_type="model/gltf-binary")


@router.post("/template/{template_id}/pick", response_model=FacialPickResponse)
def pick_point(template_id: str, request: FacialPickRequest) -> FacialPickResponse:
    entry = _get_template(template_id)
    idx = nearest_vertex_index(entry["mesh"], [request.point.x, request.point.y, request.point.z], kdtree=entry["kdtree"])
    snapped = entry["mesh"].vertices[idx]
    return FacialPickResponse(vertex_index=idx, point=LandmarkPoint(x=float(snapped[0]), y=float(snapped[1]), z=float(snapped[2])))


def _template_mirror_distances(entry: dict):
    """the template's own per-vertex mirror distances, for asymmetry
    measurements while defining them - computed (mirror + ICP) once per
    loaded template, on first use."""
    if "mirror_distances" not in entry:
        entry["mirror_distances"] = mirror_point_distances(entry["mesh"])
    return entry["mirror_distances"]


def _measure_one(
    mesh,
    topology,
    m: FacialMeasurementDef,
    vertex_index_by_point: dict[str, int],
    boundary: BoundaryTopology | None,
    mirror_distances=None,
) -> float:
    vertex_indices = [vertex_index_by_point[pid] for pid in m.point_ids]
    return compute_measurement(
        mesh, topology, m.type, vertex_indices, geodesic=m.geodesic, boundary=boundary, side=m.side,
        mirror_distances=mirror_distances,
    )


def _points_from_indices(mesh, indices) -> list[LandmarkPoint]:
    verts = mesh.vertices[indices]
    return [LandmarkPoint(x=float(p[0]), y=float(p[1]), z=float(p[2])) for p in verts]


def _points_from_array(arr) -> list[LandmarkPoint]:
    return [LandmarkPoint(x=float(p[0]), y=float(p[1]), z=float(p[2])) for p in arr]


def _flat_triangles(triangles) -> list[float]:
    """(T, 3, 3) triangles as one flat list - x, y, z of each corner in
    turn - far lighter to send than a point object per corner."""
    return np.round(np.asarray(triangles, dtype=float), 4).ravel().tolist()


def _render_geometry(
    mesh, topology, m: FacialMeasurementDef, vertex_index_by_point: dict[str, int], boundary: BoundaryTopology | None
) -> tuple[list[LandmarkPoint] | None, list[LandmarkPoint] | None]:
    """the VISUAL overlay geometry for one measurement, matching what its
    own computed VALUE actually is: a straight Linear measurement (or an
    Angular one - always straight, no surface-path toggle exists for it)
    gets no render_path at all here, so the frontend draws its usual plain
    straight connector between the raw landmark points - that line has to
    stay straight-through-space, since that's the literal thing being
    measured. only a Linear measurement with geodesic=True traces the mesh
    surface here, for the same reason: the drawn line should show what's
    actually being measured, not something else entirely. Area's boundary
    is always geodesic-traced regardless (enclosed surface area has no
    straight-line equivalent to begin with).

    regions (Area, Asymmetry) are drawn from their outline in _evaluate,
    not here. returns (path_points, None) for a geodesic Linear. (None, None) -
    never raised - if a path can't be traced (a disconnected mesh): the
    frontend falls back to a plain straight connector between the raw
    landmark points in that case, same as it already does before this
    round trip returns."""
    try:
        if m.type == "linear" and m.geodesic:
            a, b = (vertex_index_by_point[pid] for pid in m.point_ids)
            return _points_from_indices(mesh, geodesic_path_vertices(mesh, topology, a, b)), None
    except ValueError:
        pass
    return None, None


def _evaluate(
    mesh,
    topology,
    m: FacialMeasurementDef,
    vertex_index_by_point: dict[str, int],
    boundary: BoundaryTopology | None,
    mirror_distances=None,
    with_value: bool = True,
    outline: OutlineTrace | None = None,
    region_out: dict | None = None,
) -> tuple[float | None, list[LandmarkPoint] | None, list[LandmarkPoint] | None]:
    """(value, render path, render faces) of one measurement. a region's
    outline is worked out once and used for both its value and its
    drawing - on a batch mesh, carried over from the template (outline, see
    _template_outlines). with_value=False skips the value (None) - the
    batch leaves asymmetry values for export, see export_batch. raises
    ValueError when the measurement can't be taken. region_out, when given,
    receives an asymmetry measurement's "region" (the SmoothRegion) and
    "summary" (its RegionAsymmetry against the half of the face)."""
    if m.type not in _REGION_TYPES:
        value = _measure_one(mesh, topology, m, vertex_index_by_point, boundary, mirror_distances) if with_value else None
        path, faces = _render_geometry(mesh, topology, m, vertex_index_by_point, boundary)
        return value, path, faces
    vertex_indices = [vertex_index_by_point[pid] for pid in m.point_ids]
    if len(vertex_indices) < 3:
        raise ValueError("an outlined region needs at least 3 points")
    if boundary is None:
        raise ValueError("this region's outline could not be traced")
    if m.type == "asymmetry" and m.side not in ("left", "right"):
        raise ValueError("an asymmetry measurement needs a side (the patient's left or right)")
    region = smooth_region(mesh, boundary, vertex_indices, m.side if m.type == "asymmetry" else None, reference=outline)
    value = None
    if with_value:
        if m.type == "area":
            value = smooth_region_area(mesh, region)
        else:
            if mirror_distances is None:
                raise ValueError("an asymmetry measurement needs the mesh's mirror distances")
            if region_out is None:
                value = smooth_region_asymmetry(mesh, region, mirror_distances, m.side)
            else:
                summary = region_asymmetry_summary(mesh, region, mirror_distances, m.side)
                region_out.update(region=region, summary=summary)
                value = summary.mean
    return value, _points_from_array(region.curve), _flat_triangles(region.triangles(mesh))


@router.post("/template/{template_id}/measurement/preview", response_model=FacialMeasurementPreviewResponse)
def preview_measurements(template_id: str, request: FacialMeasurementPreviewRequest) -> FacialMeasurementPreviewResponse:
    """live values while still defining measurements - computed directly on
    the template mesh itself (no batch involved yet)."""
    entry = _get_template(template_id)
    mesh, topology = entry["mesh"], entry["topology"]
    values: dict[str, float | None] = {}
    errors: dict[str, str] = {}
    render_paths: dict[str, list[LandmarkPoint]] = {}
    render_faces: dict[str, list[LandmarkPoint]] = {}

    for m in request.measurements:
        try:
            vertex_index_by_point = {pid: _resolve_vertex_index(entry, request.points, pid) for pid in m.point_ids}
            boundary = None
            if m.type in _REGION_TYPES:
                vertex_indices = [vertex_index_by_point[pid] for pid in m.point_ids]
                boundary = _get_or_build_boundary(template_id, entry, m.point_ids, vertex_indices, m.type)
            distances = _template_mirror_distances(entry) if m.type == "asymmetry" and m.side else None
            values[m.id], path, faces = _evaluate(mesh, topology, m, vertex_index_by_point, boundary, distances)
        except ValueError as exc:
            values[m.id] = None
            errors[m.id] = str(exc)
            continue
        if path is not None:
            render_paths[m.id] = path
        if faces is not None:
            render_faces[m.id] = faces

    return FacialMeasurementPreviewResponse(values=values, value_errors=errors, render_paths=render_paths, render_faces=render_faces)


def _process_one_mesh(
    path: Path,
    entry: dict,
    vertex_index_by_point: dict[str, int],
    boundary_by_measurement: dict[str, BoundaryTopology],
    boundary_errors: dict[str, str],
    measurements: list[FacialMeasurementDef],
    point_overrides: dict[str, LandmarkPoint] | None = None,
    overrides_out: dict[str, int] | None = None,
    outlines: dict[str, OutlineTrace] | None = None,
) -> FacialBatchFileResult:
    """load, validate, measure, and let the mesh go - never kept around
    past this one function call. every failure (bad file, wrong topology,
    a single bad measurement) is caught and recorded per-file/per-
    measurement, never raised past this function - a batch never aborts on
    one bad file."""
    filename = path.name
    try:
        mesh = load_mesh(path)
    except Exception as exc:  # noqa: BLE001
        return FacialBatchFileResult(filename=filename, status="error", error=f"could not load mesh: {exc}")

    try:
        _validate_same_topology(mesh, entry["mesh"], filename, "the selected template")
    except ValueError as exc:
        return FacialBatchFileResult(filename=filename, status="error", error=str(exc))

    topology = entry["topology"]
    # points corrected in an earlier session (see FacialBatchStartRequest):
    # snapped onto this mesh, and the outlines that use them traced on it
    if point_overrides:
        tree = cKDTree(mesh.vertices)
        snapped = {
            pid: int(tree.query([p.x, p.y, p.z])[1]) for pid, p in point_overrides.items() if pid in vertex_index_by_point
        }
        if snapped:
            vertex_index_by_point = {**vertex_index_by_point, **snapped}
            if overrides_out is not None:
                overrides_out.update(snapped)
            boundary_by_measurement = dict(boundary_by_measurement)
            for m in measurements:
                if m.type in _REGION_TYPES and m.id not in boundary_errors and any(pid in snapped for pid in m.point_ids):
                    try:
                        indices = [vertex_index_by_point[pid] for pid in m.point_ids]
                        boundary_by_measurement[m.id] = _build_boundary(m.type, mesh, topology, indices)
                    except (KeyError, ValueError) as exc:
                        boundary_errors = {**boundary_errors, m.id: str(exc)}
    landmark_points = {}
    for pid, vidx in vertex_index_by_point.items():
        p = mesh.vertices[vidx]
        landmark_points[pid] = LandmarkPoint(x=float(p[0]), y=float(p[1]), z=float(p[2]))

    values: dict[str, float | None] = {}
    value_errors: dict[str, str] = {}
    render_paths: dict[str, list[LandmarkPoint]] = {}
    render_faces: dict[str, list[LandmarkPoint]] = {}
    for m in measurements:
        if m.id in boundary_errors:
            values[m.id] = None
            value_errors[m.id] = boundary_errors[m.id]
            continue
        try:
            boundary = boundary_by_measurement.get(m.id)
            # asymmetry values wait for the export (a mirror + ICP per mesh,
            # see export_batch) - review only needs the outline
            values[m.id], path, faces = _evaluate(
                mesh, topology, m, vertex_index_by_point, boundary, with_value=m.type != "asymmetry",
                outline=(outlines or {}).get(m.id),
            )
        except (KeyError, ValueError) as exc:
            values[m.id] = None
            value_errors[m.id] = str(exc)
            continue
        if path is not None:
            render_paths[m.id] = path
        if faces is not None:
            render_faces[m.id] = faces

    return FacialBatchFileResult(
        filename=filename,
        status="ok",
        landmark_points=landmark_points,
        values=values,
        value_errors=value_errors,
        render_paths=render_paths,
        render_faces=render_faces,
    )


def _template_outlines(
    template_mesh, measurements: list[FacialMeasurementDef], vertex_index_by_point: dict[str, int], boundaries: dict[str, BoundaryTopology]
) -> dict[str, OutlineTrace]:
    """each region's outline traced once on the template - every batch mesh
    gets it at the same anatomical place (see OutlineTrace)."""
    out = {}
    for m in measurements:
        if m.type in _REGION_TYPES and m.id in boundaries:
            try:
                out[m.id] = trace_outline(template_mesh, boundaries[m.id], [vertex_index_by_point[pid] for pid in m.point_ids])
            except (KeyError, ValueError):
                continue  # the mesh's own closest-surface outline is used instead
    return out


@router.post("/batch/start", response_model=FacialBatchResponse)
def start_batch(request: FacialBatchStartRequest) -> FacialBatchResponse:
    entry = _get_template(request.template_id)
    mesh, topology = entry["mesh"], entry["topology"]

    missing = [p for p in request.mesh_paths if not Path(p).is_file()]
    if missing:
        raise HTTPException(status_code=400, detail=f"mesh file(s) not found: {', '.join(missing)}")

    # every point resolved to a TEMPLATE vertex index exactly once - this is
    # what every batch mesh's own vertices[vertex_index] transfers via, no
    # per-mesh re-snapping (see this module's own docstring).
    vertex_index_by_point: dict[str, int] = {}
    for pid, point in request.points.items():
        vertex_index_by_point[pid] = nearest_vertex_index(mesh, [point.x, point.y, point.z], kdtree=entry["kdtree"])

    boundary_by_measurement: dict[str, BoundaryTopology] = {}
    boundary_errors: dict[str, str] = {}
    for m in request.measurements:
        if m.type not in _REGION_TYPES:
            continue
        try:
            vertex_indices = [vertex_index_by_point[pid] for pid in m.point_ids]
            boundary_by_measurement[m.id] = _get_or_build_boundary(request.template_id, entry, m.point_ids, vertex_indices, m.type)
        except (KeyError, ValueError) as exc:
            boundary_errors[m.id] = str(exc)
    outlines = _template_outlines(mesh, request.measurements, vertex_index_by_point, boundary_by_measurement)

    vertex_overrides: dict[str, dict[str, int]] = {}
    results = []
    for p in request.mesh_paths:
        name = Path(p).name
        snapped: dict[str, int] = {}
        results.append(
            _process_one_mesh(
                Path(p), entry, vertex_index_by_point, boundary_by_measurement, boundary_errors, request.measurements,
                point_overrides=request.point_overrides.get(name), overrides_out=snapped, outlines=outlines,
            )
        )
        if snapped:
            vertex_overrides[name] = snapped

    measurements_by_point: dict[str, list[str]] = {}
    for m in request.measurements:
        for pid in m.point_ids:
            measurements_by_point.setdefault(pid, []).append(m.id)

    batch_id = str(uuid.uuid4())
    _batch_cache[batch_id] = {
        "template_id": request.template_id,
        "mesh_paths_by_filename": {Path(p).name: p for p in request.mesh_paths},
        "vertex_index_by_point": vertex_index_by_point,
        "measurements": {m.id: m for m in request.measurements},
        "measurements_by_point": measurements_by_point,
        "vertex_overrides": vertex_overrides,  # {filename: {point_id: vertex_index}} - per-mesh corrections
        "outlines": outlines,  # {measurement id: OutlineTrace} - each region's outline on the template
        "mirror": {},  # {filename: (signed deviation, mirror distance) per vertex} - filled on export
        "results": results,
    }
    _evict(_batch_cache, _BATCH_CACHE_MAX)
    return FacialBatchResponse(batch_id=batch_id, results=results)


@router.get("/batch/{batch_id}/mesh/{filename}")
def get_batch_mesh(batch_id: str, filename: str):
    batch = _get_batch(batch_id)
    path_str = batch["mesh_paths_by_filename"].get(filename)
    if path_str is None:
        raise HTTPException(status_code=404, detail=f"no file {filename!r} in this batch")
    try:
        mesh = load_mesh(Path(path_str))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=404, detail=f"could not load {filename!r}: {exc}") from exc
    return Response(content=mesh_to_glb(mesh), media_type="model/gltf-binary")


@router.post("/batch/{batch_id}/correct", response_model=FacialCorrectionResponse)
def correct_landmark(batch_id: str, request: FacialCorrectionRequest) -> FacialCorrectionResponse:
    batch = _get_batch(batch_id)
    path_str = batch["mesh_paths_by_filename"].get(request.filename)
    if path_str is None:
        raise HTTPException(status_code=404, detail=f"no file {request.filename!r} in this batch")
    if request.point_id not in batch["vertex_index_by_point"]:
        raise HTTPException(status_code=400, detail=f"unknown point id {request.point_id!r}")

    result = next((r for r in batch["results"] if r.filename == request.filename), None)
    if result is None:
        raise HTTPException(status_code=404, detail=f"no result for {request.filename!r}")

    try:
        mesh = load_mesh(Path(path_str))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=404, detail=f"could not load {request.filename!r}: {exc}") from exc

    corrected_index = nearest_vertex_index(mesh, [request.point.x, request.point.y, request.point.z])
    snapped = mesh.vertices[corrected_index]
    snapped_point = LandmarkPoint(x=float(snapped[0]), y=float(snapped[1]), z=float(snapped[2]))

    # a per-mesh override, independent of every other file and of the
    # template's own vertex_index_by_point - "corrections are preserved
    # independently per mesh."
    # a point put back on its template vertex (undo, reset) isn't a
    # correction any more
    overrides = batch["vertex_overrides"].setdefault(request.filename, {})
    if corrected_index == batch["vertex_index_by_point"][request.point_id]:
        overrides.pop(request.point_id, None)
    else:
        overrides[request.point_id] = corrected_index
    result.landmark_points[request.point_id] = snapped_point

    topology = _template_cache[batch["template_id"]]["topology"]
    affected_ids = batch["measurements_by_point"].get(request.point_id, [])
    values: dict[str, float | None] = {}
    value_errors: dict[str, str] = {}
    render_paths: dict[str, list[LandmarkPoint]] = {}
    render_faces: dict[str, list[LandmarkPoint]] = {}
    for mid in affected_ids:
        m = batch["measurements"][mid]
        try:
            vertex_indices = [overrides.get(pid, batch["vertex_index_by_point"][pid]) for pid in m.point_ids]
            vertex_index_by_point = dict(zip(m.point_ids, vertex_indices))
            boundary = None
            if m.type in _REGION_TYPES:
                # never the shared template-derived cache - this ONE mesh's
                # own boundary, since its geometry (and possibly this very
                # correction) is specific to it alone.
                boundary = _build_boundary(m.type, mesh, topology, vertex_indices)
            # an asymmetry value is (re)computed at export, see export_batch
            value, path, faces = _evaluate(
                mesh, topology, m, vertex_index_by_point, boundary, with_value=m.type != "asymmetry",
                outline=batch.get("outlines", {}).get(mid),
            )
            values[mid] = value
            result.values[mid] = value
            result.value_errors.pop(mid, None)
            if m.type == "asymmetry":  # its region moved
                batch.get("asymmetry_regions", {}).pop((request.filename, mid), None)
            if path is not None:
                render_paths[mid] = path
                result.render_paths[mid] = path
            else:
                result.render_paths.pop(mid, None)
            if faces is not None:
                render_faces[mid] = faces
                result.render_faces[mid] = faces
            else:
                result.render_faces.pop(mid, None)
        except ValueError as exc:
            values[mid] = None
            value_errors[mid] = str(exc)
            result.values[mid] = None
            result.value_errors[mid] = str(exc)
            result.render_paths.pop(mid, None)
            result.render_faces.pop(mid, None)

    return FacialCorrectionResponse(
        landmark_point=snapped_point, values=values, value_errors=value_errors, render_paths=render_paths, render_faces=render_faces
    )


def _mirror_of(batch: dict, filename: str, mesh) -> tuple:
    """(signed deviation, mirror distance) per vertex of one batch mesh -
    one mirror fit, kept for the rest of the batch (landmark corrections
    don't change it)."""
    cache = batch.setdefault("mirror", {})
    if filename not in cache:
        result, distances = mirror_analysis(mesh)
        cache[filename] = (result.deviation, distances)
    return cache[filename]


def _compute_deferred_asymmetry(batch: dict, measurements: list[FacialMeasurementDef], results: list[FacialBatchFileResult]) -> None:
    """the asymmetry values the batch left open (see _process_one_mesh and
    correct_landmark), computed now on each mesh's reviewed landmarks and
    kept on the result - an export after a further correction only redoes
    what that correction reset. each value's region and its summary
    against the half of the face (RegionAsymmetry) are kept in
    batch["asymmetry_regions"][(filename, measurement id)], for the
    workbook and the region figures."""
    asym = [m for m in measurements if m.type == "asymmetry"]
    if not asym:
        return
    entry = _template_cache.get(batch["template_id"])
    if entry is None:
        raise HTTPException(status_code=404, detail="the template of this batch is no longer loaded - load it and run the batch again")
    topology = entry["topology"]
    overrides_by_file = batch["vertex_overrides"]
    regions = batch.setdefault("asymmetry_regions", {})

    def one_file(r: FacialBatchFileResult) -> None:
        todo = [m for m in asym if r.values.get(m.id) is None and m.id not in r.value_errors]
        if r.status != "ok" or not todo:
            return
        try:
            mesh = load_mesh(Path(batch["mesh_paths_by_filename"][r.filename]))
            _, distances = _mirror_of(batch, r.filename, mesh)
        except Exception as exc:  # noqa: BLE001 - recorded per measurement
            for m in todo:
                r.value_errors[m.id] = f"could not mirror this mesh: {exc}"
            return
        overrides = overrides_by_file.get(r.filename, {})
        for m in todo:
            try:
                vertex_indices = [overrides.get(pid, batch["vertex_index_by_point"][pid]) for pid in m.point_ids]
                if any(pid in overrides for pid in m.point_ids):
                    boundary = _build_boundary(m.type, mesh, topology, vertex_indices)
                else:
                    boundary = _get_or_build_boundary(batch["template_id"], entry, m.point_ids, vertex_indices, m.type)
                found: dict = {}
                value, _, _ = _evaluate(
                    mesh, topology, m, dict(zip(m.point_ids, vertex_indices)), boundary, distances,
                    outline=batch.get("outlines", {}).get(m.id), region_out=found,
                )
                r.values[m.id] = value
                regions[(r.filename, m.id)] = (found["region"], found["summary"])
            except (KeyError, ValueError) as exc:
                r.value_errors[m.id] = str(exc)

    # one mesh at a time: the mirror fit keeps the interpreter busy, so
    # threads only got in each other's way
    for r in results:
        one_file(r)


_SIGNIFICANT_HEADER_FILL = PatternFill(start_color="E3C35A", end_color="E3C35A", fill_type="solid")
_DIFFERING_FILL = PatternFill(start_color="F4C7C3", end_color="F4C7C3", fill_type="solid")
_SIGNIFICANT_ROW_FILL = PatternFill(start_color="FBF0CF", end_color="FBF0CF", fill_type="solid")
_ROBUST_FILL = PatternFill(start_color="CFE3F1", end_color="CFE3F1", fill_type="solid")

# the asymmetry sheet's columns, per asymmetry measurement and then per half
# of the face that was measured on: (column name after the abbreviation or
# the half, unit, RegionAsymmetry field, what the methods sheet says)
_REGION_COLUMNS = (
    ("size-norm.", "%", "size_norm_pct", "mean asymmetry / face size (square root of the half's surface area)"),
    ("area", "%", "surface_pct", "selected region, as a part of the surface of its half of the face"),
    ("share", "%", "share_pct", "part of that half's total asymmetry that lies in the region"),
    ("index", "", "index", "region's mean asymmetry / the half's: 1 = as asymmetric as the half, 2 = twice as much"),
)
_HALF_COLUMNS = (
    ("half", "mm", "half_mean", "mean asymmetry over the whole half of the face"),
    ("half size-norm.", "%", "half_size_norm_pct", "the same / face size"),
)


def _asymmetry_column_lines() -> list[str]:
    """what each column of the asymmetry sheet is, for the methods sheet."""
    lines = ["{abbreviation} [mm]: mean asymmetry over the region, the value on the measurements sheet"]
    for prefix, columns in (("{abbreviation}", _REGION_COLUMNS), ("right / left", _HALF_COLUMNS)):
        lines += [f"{prefix} {column}{f' [{unit}]' if unit else ''}: {text}" for column, unit, _, text in columns]
    return lines


_METHODS_TEXT = (
    "Does any mesh differ from the rest of the batch, per measurement?",
    "",
    "A batch has one value per mesh and measurement, so the meshes are compared with the spread of the batch "
    "itself: a value is called different when it lies further from the others than their own spread allows.",
    "",
    "Omnibus test, per measurement: Grubbs' test on the most extreme value (two-sided). A p-value below "
    f"{ALPHA} means the batch is not homogeneous for that measurement - at least one mesh differs from the rest "
    "(Grubbs 1969).",
    "Post-hoc, only for the measurements where the omnibus test is significant: the generalized ESD procedure, "
    "Grubbs' test repeated on the remaining values after removing the most extreme one, up to (n - 1) // 2 times. "
    "It names every mesh that differs, also when several do (Rosner 1983). These cells are highlighted on the "
    "measurements sheet, with the step and p-value in their comment.",
    "Assumption: both tests assume the other values are roughly normal. Shapiro-Wilk on the values without the "
    "differing meshes checks this; a p-value below 0.05 there is noted (Shapiro & Wilk 1965).",
    "Multiple measurements: the omnibus p-values are also given Holm-adjusted over all measurements of the "
    "batch, for reading them as one family of tests (Holm 1979). The highlighting uses the unadjusted p-value.",
    "Robust check, next to the test: the modified z-score, 0.6745 x (value - median) / MAD, flagged when it is "
    f"above {ROBUST_THRESHOLD} in absolute value (Iglewicz & Hoaglin 1993). It doesn't assume normality, and the "
    "median and MAD aren't pulled along by the values that differ, so it also names a group of meshes that "
    "differ together - where Grubbs' test, with each of them inflating the SD, may find none. It is descriptive: "
    "no p-value. When half or more of the values are equal (MAD = 0), the mean absolute deviation, scaled by "
    "sqrt(pi / 2), takes the MAD's place.",
    "Asymmetry sheet: an asymmetry measurement is the area-weighted mean distance (mm) between the face and its "
    "aligned mirror image over the outlined region, on the chosen half of the face. The sheet sets each region "
    "against that whole half (100%). Share is of the distance integrated over the surface. The index says where the "
    "asymmetry sits, not how asymmetric the face is - that is the value of the half. The size-normalised values make "
    "up for the size of the face: in mm the same shape scores higher on a larger face, here it scores the same, for "
    "following a child during growth or comparing ages. They need meshes that cover the same part of the face, and "
    "scan noise doesn't scale with the face, so it weighs a little more on small ones. Each column is tested like the "
    "measurements; they are related, so not independent findings.",
    "Asymmetry figures: the colours are signed - red where the face lies further out than its mirror image, blue "
    "where it lies further in. The values in the workbook are unsigned distances, so that outward and inward "
    "asymmetry add up instead of cancelling out.",
    "Not used: ANOVA or Kruskal-Wallis between meshes - they need several independent values per mesh. The "
    "vertex deviations inside an asymmetry region are not independent (neighbouring vertices move together), "
    "so they can't serve as replicates.",
    "",
    "Columns of the asymmetry sheet",
    *_asymmetry_column_lines(),
    "",
    "Highlighting on the measurements and asymmetry sheets",
    "significant (Grubbs / generalized ESD): the measurement's header, and the values that differ",
    "flagged by the robust check only",
    "",
    "References",
    *REFERENCES,
)
# the methods lines drawn in a highlight colour, as the key to them
_METHODS_KEY = {
    "significant (Grubbs / generalized ESD): the measurement's header, and the values that differ": _DIFFERING_FILL,
    "flagged by the robust check only": _ROBUST_FILL,
}


def _p_cell(cell, p: float | None) -> None:
    if p is None:
        return
    cell.value = p
    cell.number_format = "0.00E+00" if p < 1e-4 else "0.0000"


def _write_statistics_sheet(ws, columns_out: list["_ExportColumn"], tests: dict[str, ColumnTest], identifiers: dict[str, list[str]]) -> None:
    """one row per measurement: descriptives, the omnibus test, the meshes
    the post-hoc step names, the robust check's flags - see
    craniumpy_core.batch_statistics."""
    differs = f"differs (p < {ALPHA})"
    robust = f"robust check: flagged, |z| > {ROBUST_THRESHOLD} (value, z)"
    columns = [
        ("measurement", 28), ("unit", 6), ("n", 5), ("mean", 9), ("SD", 9), ("median", 9), ("min", 9), ("max", 9),
        ("Grubbs G", 9), ("p", 9), ("p (Holm, all measurements)", 12), (differs, 10),
        ("meshes that differ (value, p)", 44), (robust, 44), ("Shapiro-Wilk p (other values)", 14), ("note", 40),
    ]
    header = [name for name, _ in columns]
    col = {name: i + 1 for i, name in enumerate(header)}
    ws.append(header)
    for cell in ws[1]:
        cell.font = _EXPORT_HEADER_FONT
        cell.fill = _EXPORT_HEADER_FILL
    for row, c in enumerate(columns_out, start=2):
        t = tests[c.key]
        names = identifiers[c.key]
        ws.cell(row=row, column=col["measurement"], value=c.label)
        ws.cell(row=row, column=col["unit"], value=c.unit)
        ws.cell(row=row, column=col["n"], value=t.n)
        for name, value in zip(
            ("mean", "SD", "median", "min", "max", "Grubbs G"), (t.mean, t.sd, t.median, t.minimum, t.maximum, t.statistic)
        ):
            if value is not None:
                ws.cell(row=row, column=col[name], value=round(value, 4)).number_format = "0.000"
        _p_cell(ws.cell(row=row, column=col["p"]), t.p_value)
        _p_cell(ws.cell(row=row, column=col["p (Holm, all measurements)"]), t.p_holm)
        ws.cell(row=row, column=col[differs], value="" if t.p_value is None else ("yes" if t.significant else "no"))
        ws.cell(
            row=row, column=col["meshes that differ (value, p)"],
            value="; ".join(f"{names[d.index]} ({d.value:.3f}, p={d.p_value:.2g})" for d in t.differing),
        )
        ws.cell(row=row, column=col[robust], value="; ".join(f"{names[f.index]} ({f.value:.3f}, z={f.z:.1f})" for f in t.robust))
        _p_cell(ws.cell(row=row, column=col["Shapiro-Wilk p (other values)"]), t.normality_p)
        ws.cell(row=row, column=col["note"], value=t.note)
        if t.significant:
            for c in range(1, len(header) + 1):
                ws.cell(row=row, column=c).fill = _SIGNIFICANT_ROW_FILL
            ws.cell(row=row, column=col[differs]).font = Font(bold=True)
        if t.robust:
            ws.cell(row=row, column=col[robust]).fill = _ROBUST_FILL
    freeze_header(ws, "B1")  # the measurement names only
    for i, (_, width) in enumerate(columns):
        ws.column_dimensions[get_column_letter(i + 1)].width = width


@dataclass
class _ExportColumn:
    """one value column of the measurements or the asymmetry sheet."""

    key: str
    label: str  # "Name (ABBR)", "ABBR area" or "right half" - see _REGION_COLUMNS
    unit: str  # "" for a number without one
    values: dict[int, float]  # by row of results, measured meshes only

    @property
    def header(self) -> str:
        return f"{self.label} [{self.unit}]" if self.unit else self.label


def _measurement_label(m: FacialMeasurementDef) -> str:
    """"Name (ABBR)", or just the name when the two are the same."""
    return m.name if m.name == m.abbreviation or not m.abbreviation else f"{m.name} ({m.abbreviation})"


def _export_columns(measurements: list[FacialMeasurementDef], results: list[FacialBatchFileResult]) -> list[_ExportColumn]:
    """the measurements sheet's value columns, one per measurement."""
    return [
        _ExportColumn(
            m.id, _measurement_label(m), _UNIT_BY_TYPE[m.type],
            {i: float(r.values[m.id]) for i, r in enumerate(results) if r.status == "ok" and r.values.get(m.id) is not None},
        )
        for m in measurements
    ]


def _asymmetry_columns(batch: dict, measurements: list[FacialMeasurementDef], measured: list[_ExportColumn]) -> list[_ExportColumn]:
    """the asymmetry sheet's value columns: each asymmetry measurement's own
    value (the same key as on the measurements sheet) with its numbers
    against its half of the face, then the values of the halves themselves,
    once per half."""
    regions = batch.get("asymmetry_regions", {})
    results = batch["results"]
    by_key = {c.key: c for c in measured}

    def column(key: str, label: str, unit: str, attr: str, summaries: dict) -> _ExportColumn:
        return _ExportColumn(
            key, label, unit, {i: float(getattr(s, attr)) for i, s in summaries.items() if np.isfinite(getattr(s, attr))}
        )

    out = []
    halves: dict[str, dict] = {}  # side -> row -> any region's summary on that half
    for m in measurements:
        if m.type != "asymmetry":
            continue
        own = by_key[m.id]
        name = m.abbreviation or m.name
        summaries = {i: regions[(results[i].filename, m.id)][1] for i in own.values if (results[i].filename, m.id) in regions}
        halves.setdefault(m.side, {}).update(summaries)
        out.append(_ExportColumn(m.id, name, own.unit, own.values))
        out += [column(f"{m.id}:{c}", f"{name} {c}", unit, attr, summaries) for c, unit, attr, _ in _REGION_COLUMNS]
    for side, summaries in halves.items():
        out += [column(f"{side}:{c}", f"{side} {c}", unit, attr, summaries) for c, unit, attr, _ in _HALF_COLUMNS]
    return out


def _write_values_sheet(
    ws, columns_out: list[_ExportColumn], results: list[FacialBatchFileResult], tests: dict[str, ColumnTest], table_name: str
) -> None:
    """one row per mesh, one column per value, with the values the tests
    single out highlighted (the reason in the cell's comment). no frozen
    header: Excel sometimes draws a frozen row a second time below itself."""
    rows = []
    for i, r in enumerate(results):
        row = {"identifier": r.filename}
        for c in columns_out:
            value = c.values.get(i)
            row[c.header] = "" if value is None else str(round(value, 4))
        rows.append(row)
    columns = ["identifier"] + [c.header for c in columns_out]
    _write_generic_sheet(ws, CohortExportSheet(title=ws.title, columns=columns, rows=rows), table_name, freeze=False)
    for j, c in enumerate(columns_out, start=2):
        t = tests[c.key]
        tested_rows = sorted(c.values)  # the tested values' rows, in the order they were tested
        if t.significant:
            ws.cell(row=1, column=j).fill = _SIGNIFICANT_HEADER_FILL
            ws.cell(row=1, column=j).font = Font(bold=True)
        elif t.robust:
            ws.cell(row=1, column=j).fill = _ROBUST_FILL
            ws.cell(row=1, column=j).font = Font(bold=True)
        notes: dict[int, list[str]] = {}
        for d in t.differing:
            notes.setdefault(d.index, []).append(
                f"differs from the rest of the batch: generalized ESD step {d.step}, G={d.statistic:.2f}, p={d.p_value:.2g}"
            )
        for f in t.robust:
            notes.setdefault(f.index, []).append(f"flagged by the robust check: modified z = {f.z:.1f}")
        esd = {d.index for d in t.differing}
        for index, lines in notes.items():
            cell = ws.cell(row=tested_rows[index] + 2, column=j)
            cell.fill = _DIFFERING_FILL if index in esd else _ROBUST_FILL
            cell.comment = Comment("\n".join(lines), "CraniumPy")


def _export_workbook(batch: dict) -> bytes:
    """the measurements workbook: values per file, the asymmetry
    measurements' numbers against their half of the face on a sheet of
    their own, the per-column test of whether any mesh differs from the rest (statistics
    and methods sheets; the differing values highlighted on the
    measurements sheet), a legend with each measurement's colour and side,
    and the files that failed."""
    measurements: list[FacialMeasurementDef] = list(batch["measurements"].values())
    results: list[FacialBatchFileResult] = batch["results"]
    _compute_deferred_asymmetry(batch, measurements, results)
    columns_out = _export_columns(measurements, results)
    asymmetry_out = _asymmetry_columns(batch, measurements, columns_out)
    # each value tested once: the asymmetry sheet repeats the measurements' own
    tested = list({c.key: c for c in asymmetry_out + columns_out}.values())
    order = {c.key: i for i, c in enumerate(columns_out)}
    tested.sort(key=lambda c: order.get(c.key, len(order)))
    tests = homogeneity_tests({c.key: [c.values[i] for i in sorted(c.values)] for c in tested})

    wb = Workbook()
    wb.remove(wb.active)
    used_names: set[str] = set()

    _write_values_sheet(
        wb.create_sheet(_sheet_name("measurements", 0, used_names)), columns_out, results, tests, "facial_measurements_table"
    )
    if asymmetry_out:
        _write_values_sheet(
            wb.create_sheet(_sheet_name("asymmetry", 0, used_names)), asymmetry_out, results, tests, "facial_asymmetry_table"
        )

    stats_ws = wb.create_sheet(_sheet_name("statistics", 1, used_names))
    _write_statistics_sheet(stats_ws, tested, tests, {c.key: [results[i].filename for i in sorted(c.values)] for c in tested})

    legend_ws = wb.create_sheet(_sheet_name("legend", 2, used_names))
    legend_ws.append(["name", "abbreviation", "type", "unit", "geodesic", "color", "side"])
    for cell in legend_ws[1]:
        cell.font = _EXPORT_HEADER_FONT
        cell.fill = _EXPORT_HEADER_FILL
    for i, m in enumerate(measurements):
        color_hex = m.color.lstrip("#").upper() or "4ADE80"
        legend_ws.append(
            [m.name, m.abbreviation, m.type, _UNIT_BY_TYPE[m.type], "yes" if m.geodesic else "no", "",
             f"patient's {m.side}" if m.side else ""]
        )
        swatch_cell = legend_ws.cell(row=i + 2, column=6)
        swatch_cell.fill = PatternFill(start_color=color_hex, end_color=color_hex, fill_type="solid")
    for col, width in zip("ABCDEFG", (24, 12, 10, 8, 10, 10, 14)):
        legend_ws.column_dimensions[col].width = width

    methods_ws = wb.create_sheet(_sheet_name("methods", 3, used_names))
    methods_ws.column_dimensions["A"].width = 120
    for i, line in enumerate(_METHODS_TEXT, start=1):
        cell = methods_ws.cell(row=i, column=1, value=line)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        if i == 1 or line in ("References", "Columns of the asymmetry sheet", "Highlighting on the measurements and asymmetry sheets"):
            cell.font = Font(bold=True)
        if line in _METHODS_KEY:
            cell.fill = _METHODS_KEY[line]

    failed = [r for r in results if r.status == "error"]
    if failed:
        failed_sheet = CohortExportSheet(
            title="failed", columns=["filename", "error"], rows=[{"filename": r.filename, "error": r.error or ""} for r in failed]
        )
        failed_ws = wb.create_sheet(_sheet_name("failed", 4, used_names))
        _write_generic_sheet(failed_ws, failed_sheet, "facial_failed_table")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@router.post("/batch/{batch_id}/export")
def export_batch(batch_id: str):
    return Response(
        content=_export_workbook(_get_batch(batch_id)),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="facial_measurements.xlsx"'},
    )


def export_id(batch_id: str) -> str:
    """the short id an export is named by: the first 8 characters of the
    batch id - the same batch always exports under the same id (a later
    export, after more corrections, replaces the earlier files)."""
    return batch_id.replace("-", "")[:8]


def _landmarks_file(batch: dict, eid: str) -> dict:
    """the landmarks file: the measurement list (the same shape the Define
    tab's "save list..." writes, so "load list..." reads either) plus every
    file's reviewed points and which of them were corrected by hand - see
    FacialBatchStartRequest.point_overrides for how they come back."""
    entry = _template_cache.get(batch["template_id"])
    template_vertices = entry["mesh"].vertices if entry is not None else None
    measurements: list[FacialMeasurementDef] = list(batch["measurements"].values())
    used = {pid for m in measurements for pid in m.point_ids}
    points = {}
    if template_vertices is not None:
        for pid, vidx in batch["vertex_index_by_point"].items():
            if pid in used:
                p = template_vertices[vidx]
                points[pid] = {"x": float(p[0]), "y": float(p[1]), "z": float(p[2])}
    files = {}
    for r in batch["results"]:
        if r.status != "ok":
            continue
        corrected = sorted(batch["vertex_overrides"].get(r.filename, {}))
        files[r.filename] = {
            "points": {pid: {"x": p.x, "y": p.y, "z": p.z} for pid, p in r.landmark_points.items()},
            "corrected": corrected,
        }
    return {
        "format": "craniumpy-facial-landmarks",
        "version": 1,
        "app_version": __version__,
        "export_id": eid,
        "saved": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "template": "custom" if entry is not None and entry.get("source") == "custom" else "template_face",
        "points": points,
        "measurements": [
            {
                "name": m.name,
                "abbreviation": m.abbreviation,
                "type": m.type,
                "point_ids": m.point_ids,
                "geodesic": m.geodesic,
                "color": m.color,
                **({"side": m.side} if m.type == "asymmetry" else {}),
            }
            for m in measurements
        ],
        "files": files,
    }


@router.post("/batch/{batch_id}/export-folder", response_model=FacialExportFolderResponse)
def export_batch_folder(batch_id: str, request: FacialExportFolderRequest) -> FacialExportFolderResponse:
    """the batch export written to disk (see FacialExportFolderRequest),
    every name carrying the export id:

        {folder}/
            facial_measurements_{id}.xlsx
            landmarks_{id}.json
            figures_{id}/                       only with figure kinds
                measurements/                   only the kinds asked for
                    {stem}_measurements_{id}.png
                    overview/overview_measurements_{id}_{n}.png
                clean/                          the same layout
                asymmetry/
                    full/                       the whole heatmap
                        {stem}_asymmetry_full_{id}.png
                        overview/overview_asymmetry_full_{id}_{n}.png
                    {abbreviation}/             its region alone, per asymmetry measurement
    """
    batch = _get_batch(batch_id)
    eid = export_id(batch_id)
    if request.dest_dir:
        dest_dir = Path(request.dest_dir)
    else:
        first = next(iter(batch["mesh_paths_by_filename"].values()), None)
        dest_dir = Path(first).parent if first else Path.home()
    if not dest_dir.is_dir():
        raise HTTPException(status_code=400, detail=f"not a folder: {dest_dir}")
    folder = _sanitize_filename(request.folder_name.strip(), extension="", default=eid) if request.folder_name and request.folder_name.strip() else eid
    kinds = [k for k in ("measurements", "asymmetry", "clean") if k in request.figure_kinds]
    has_asymmetry = any(m.type == "asymmetry" for m in batch["measurements"].values())
    if "asymmetry" in kinds and not has_asymmetry:
        raise HTTPException(status_code=400, detail="asymmetry figures need an asymmetry measurement in the batch")
    vrange = None
    if "asymmetry" in kinds and (request.heatmap_min is not None or request.heatmap_max is not None):
        if request.heatmap_min is None or request.heatmap_max is None:
            low, high = batch_heatmap_range(batch)
        vrange = (
            request.heatmap_min if request.heatmap_min is not None else low,
            request.heatmap_max if request.heatmap_max is not None else high,
        )
        if not vrange[1] > vrange[0]:
            raise HTTPException(status_code=400, detail="the heatmap range's maximum has to be above its minimum")
    out_dir = dest_dir / folder
    written: list[str] = []
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        workbook = out_dir / f"facial_measurements_{eid}.xlsx"
        workbook_bytes = _export_workbook(batch)
        workbook.write_bytes(workbook_bytes)
        written.append(workbook.name)
        landmarks = out_dir / f"landmarks_{eid}.json"
        landmarks.write_text(json.dumps(_landmarks_file(batch, eid), indent=2), encoding="utf-8")
        written.append(landmarks.name)
        fig_dir = out_dir / f"figures_{eid}"
        for kind in kinds:
            if kind == "asymmetry":
                written += _write_asymmetry_figures(batch, fig_dir, eid, vrange)
            else:
                written += _write_figures(batch, fig_dir, eid, kind)
    except PermissionError as exc:
        # on Windows a file open elsewhere (the workbook in Excel, a figure
        # in a viewer) can't be overwritten
        name = Path(exc.filename).name if exc.filename else out_dir.name
        raise HTTPException(
            status_code=409,
            detail=f"couldn't write {name} - close the files of this export (e.g. the Excel file) and try again",
        ) from exc

    return FacialExportFolderResponse(saved_to=str(out_dir), export_id=eid, files=written)


def _symmetric(max_abs: float) -> tuple[float, float]:
    return (-max_abs, max_abs)


def _asymmetry_sides(batch: dict) -> list[str]:
    """the halves of the face the batch's asymmetry measurements lie on -
    the ones its heatmaps show."""
    return sorted({m.side for m in batch["measurements"].values() if m.type == "asymmetry" and m.side})


def batch_heatmap_range(batch: dict) -> tuple[float, float]:
    """the colour range every asymmetry figure of this batch is drawn with
    unless the export sets its own: +/- heatmap_range of the signed
    deviation over the shown halves of all its measured meshes together.
    needs each mesh's mirror fit (kept for the export and its asymmetry
    values, see _mirror_of); the range itself is kept too."""
    sides = _asymmetry_sides(batch)
    if not sides:
        raise HTTPException(status_code=400, detail="this batch has no asymmetry measurement")
    if "heatmap_range" not in batch:
        shown = []
        for r in batch["results"]:
            if r.status != "ok":
                continue
            try:
                mesh = load_mesh(Path(batch["mesh_paths_by_filename"][r.filename]))
                deviation = _mirror_of(batch, r.filename, mesh)[0]
            except Exception:  # noqa: BLE001 - a mesh that can't be mirrored has no heatmap to range over
                continue
            x = np.asarray(mesh.vertices)[:, 0]
            shown += [deviation[x <= 0 if side == "right" else x >= 0] for side in sides]
        if not shown:
            raise HTTPException(status_code=400, detail="no mesh of this batch could be mirrored")
        batch["heatmap_range"] = _symmetric(heatmap_range(*shown))
    return batch["heatmap_range"]


@router.get("/batch/{batch_id}/heatmap-range", response_model=FacialHeatmapRangeResponse)
def get_batch_heatmap_range(batch_id: str) -> FacialHeatmapRangeResponse:
    low, high = batch_heatmap_range(_get_batch(batch_id))
    return FacialHeatmapRangeResponse(min=low, max=high)


def _write_overviews(out: Path, rel: str, name: str, eid: str, labelled: list[tuple[str, bytes]], vrange=None) -> list[str]:
    written = []
    for i, sheet in enumerate(overview_pngs(labelled, vrange), start=1):
        (out / "overview").mkdir(parents=True, exist_ok=True)
        filename = f"overview_{name}_{eid}_{i:02d}.png"
        (out / "overview" / filename).write_bytes(sheet)
        written.append(f"{rel}/overview/{filename}")
    return written


def _write_asymmetry_figures(batch: dict, fig_dir: Path, eid: str, vrange: tuple[float, float] | None = None) -> list[str]:
    """fig_dir/asymmetry/: full/ with each measured mesh's whole heatmap (the
    halves of the face the measurements lie on), and a folder per asymmetry
    measurement, named by its abbreviation, with only its region coloured -
    the same colours at the same place as in the full one. everything on
    one range: vrange when given, otherwise the batch's own
    (batch_heatmap_range). needs the regions _compute_deferred_asymmetry
    leaves, i.e. the workbook first."""
    asym = [m for m in batch["measurements"].values() if m.type == "asymmetry"]
    sides = _asymmetry_sides(batch)
    vrange = vrange or batch_heatmap_range(batch)
    regions = batch.get("asymmetry_regions", {})

    # a folder each; told apart without upper/lower case, as Windows does
    tags, used = {}, {"full"}
    for m in asym:
        base = tag = _sanitize_filename(m.abbreviation or m.name, extension="", default=m.id)
        n = 2
        while tag.casefold() in used:
            tag, n = f"{base}_{n}", n + 1
        used.add(tag.casefold())
        tags[m.id] = tag

    written: list[str] = []
    labelled: dict[str, list[tuple[str, bytes]]] = {tag: [] for tag in ("full", *tags.values())}
    for r in batch["results"]:
        if r.status != "ok":
            continue
        try:
            mesh = load_mesh(Path(batch["mesh_paths_by_filename"][r.filename]))
            deviation = _mirror_of(batch, r.filename, mesh)[0]
        except Exception:  # noqa: BLE001 - a file gone since, or one that can't be mirrored, has no heatmap
            continue
        stem = stem_from_filename(r.filename)
        drawn = [("full", [half_face_region(mesh, side) for side in sides], None)]
        drawn += [
            (tags[m.id], [regions[(r.filename, m.id)][0]], m.color or None)
            for m in asym
            if (r.filename, m.id) in regions and r.values.get(m.id) is not None
        ]
        figures = asymmetry_figures(mesh, [(shown, outline) for _, shown, outline in drawn], deviation, vrange)
        for (tag, _, _), (png, tile) in zip(drawn, figures):
            out = fig_dir / "asymmetry" / tag
            out.mkdir(parents=True, exist_ok=True)
            name = f"{stem}_asymmetry_{tag}_{eid}.png"
            (out / name).write_bytes(png)
            written.append(f"{fig_dir.name}/asymmetry/{tag}/{name}")
            labelled[tag].append((stem, tile))
    for tag, tiles in labelled.items():
        written += _write_overviews(fig_dir / "asymmetry" / tag, f"{fig_dir.name}/asymmetry/{tag}", f"asymmetry_{tag}", eid, tiles, vrange)
    return written


def _write_figures(batch: dict, fig_dir: Path, eid: str, kind: str) -> list[str]:
    """fig_dir/{kind}/: one figure per measured mesh, "measurements" (drawn
    on) or "clean", and the overview sheets."""
    measurements: list[FacialMeasurementDef] = list(batch["measurements"].values())
    out = fig_dir / kind
    rel = f"{fig_dir.name}/{kind}"
    written, labelled = [], []
    for r in batch["results"]:
        if r.status != "ok":
            continue
        try:
            mesh = load_mesh(Path(batch["mesh_paths_by_filename"][r.filename]))
        except Exception:  # noqa: BLE001 - a file gone since the batch ran is left out
            continue
        png = face_figure_png(mesh, measurements=measurements, result=r if kind == "measurements" else None)
        out.mkdir(parents=True, exist_ok=True)
        name = f"{stem_from_filename(r.filename)}_{kind}_{eid}.png"
        (out / name).write_bytes(png)
        written.append(f"{rel}/{name}")
        labelled.append((stem_from_filename(r.filename), png))
    return written + _write_overviews(out, rel, kind, eid, labelled)
