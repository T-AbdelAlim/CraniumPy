"""longitudinal/follow-up comparison endpoints: a per-vertex diff/heatmap
between two already-correspondent meshes, the same measurement suite the
Patients workspace's Analysis tab shows (run directly on an arbitrary
already-registered mesh, no session /run needed), and a two-timepoint PDF
report.

deliberately doesn't touch api.sessions.Session's own pipeline at all -
every endpoint here just reads a live session's own in-memory mesh (via
_resolve_mesh_ref), or a shipped template, and computes something. point
correspondence itself is never established here: every mesh the Longitudinal
workspace works with already got NICP-fit to a shared template in the
Patients workspace (POST /{session_id}/run with a NicpConfig.template - see
api/routers/mesh.py's start_run) before it ever reaches this workspace, so
there's nothing left to fit here."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import trimesh
from fastapi import APIRouter, Form, HTTPException, UploadFile
from fastapi.responses import Response

from craniumpy_core import cohort
from craniumpy_core.template_registry import load_shipped_template
from api.results_bundle import (
    distance_heatmap_figure_png,
    heatmap_range,
    longitudinal_comparison_report_pdf,
    trends_chart_png,
)
from api.routers._group_measurements import group_measurements_response
from api.routers.cohort import _build_export_xlsx, _sanitize_filename
from api.schemas import (
    CohortExportSheet,
    CohortMeanShapeMeasurementsResponse,
    HeatmapFiguresRequest,
    HeatmapFiguresResponse,
    LongitudinalDiffRequest,
    LongitudinalDiffResponse,
    LongitudinalMeasureRequest,
    LongitudinalMeshRef,
    LongitudinalReportRequest,
    SaveResultsResponse,
    TrendsExportRequest,
)
from api.sessions import store

router = APIRouter(prefix="/api/longitudinal", tags=["longitudinal"])


def _resolve_mesh_ref(ref: LongitudinalMeshRef) -> trimesh.Trimesh:
    """the one shared lookup every endpoint below uses - a live session's
    own pipeline stage, or a shipped template (for the "distance heatmap"
    overlay's custom-reference mode - see CompareTab.jsx). 404s when the
    thing named doesn't exist at all, 409s when it exists but isn't
    ready/applicable yet - same status-code convention api/routers/mesh.py's
    own stage lookups (export_mesh) already use."""
    if ref.template is not None:
        try:
            return load_shipped_template(ref.template)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    if ref.session_id is None:
        raise HTTPException(status_code=400, detail="mesh ref needs either session_id or template")

    try:
        session = store.get(ref.session_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"no session {ref.session_id!r}")

    mesh = {
        "original": session.mesh,
        "clipped": session.clipped_mesh,
        "result": session.result_mesh,
        "nicp_result": session.nicp_result_mesh,
    }[ref.stage]
    if mesh is None:
        stage_hint = {"clipped": "/clip", "result": "/run", "nicp_result": "/run with nicp"}[ref.stage]
        raise HTTPException(
            status_code=409, detail=f"session {ref.session_id!r} has no {ref.stage!r} mesh yet -- run {stage_hint} first"
        )
    return mesh


@router.post("/measure", response_model=CohortMeanShapeMeasurementsResponse)
def measure_mesh(request: LongitudinalMeasureRequest) -> CohortMeanShapeMeasurementsResponse:
    """the "already registered" fast path's numbers - no landmark picking,
    no session /run, works on ANY mesh already sitting in this app's
    canonical registered frame (see craniumpy_core.cohort.measure_mean_shape)."""
    mesh = _resolve_mesh_ref(request.ref)
    gm = cohort.measure_mean_shape(mesh, request.target)
    return group_measurements_response(mesh, gm)


def _corrected(mesh, reference, size_correction: bool, realign: bool):
    """mesh scaled to reference's size and/or turned onto it before a diff
    (see craniumpy_core.cohort.match_size); unchanged with both off."""
    if size_correction:
        return cohort.match_size(mesh, reference, realign=realign)
    if realign:
        v = np.asarray(mesh.vertices, dtype=np.float64)
        r = np.asarray(reference.vertices, dtype=np.float64)
        turned = mesh.copy()
        turned.vertices = (v - v.mean(axis=0)) @ cohort.best_rotation(v - v.mean(axis=0), r - r.mean(axis=0)) + r.mean(axis=0)
        return turned
    return mesh


@router.post("/diff", response_model=LongitudinalDiffResponse)
def compute_diff(request: LongitudinalDiffRequest) -> LongitudinalDiffResponse:
    mesh_a = _resolve_mesh_ref(request.mesh_a)
    mesh_b = _resolve_mesh_ref(request.mesh_b)
    try:
        mesh_b = _corrected(mesh_b, mesh_a, request.size_correction, request.realign)
        heatmap = cohort.reference_diff(mesh_b, mesh_a)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return LongitudinalDiffResponse(heatmap=heatmap.tolist(), vertex_count=len(mesh_b.vertices))


@router.post("/report")
def generate_report(request: LongitudinalReportRequest):
    mesh_a = _resolve_mesh_ref(request.mesh_a)
    mesh_b = _resolve_mesh_ref(request.mesh_b)

    measurements_a = cohort.measure_mean_shape(mesh_a, request.target)
    measurements_b = cohort.measure_mean_shape(mesh_b, request.target)

    diff_heatmap = None
    if request.include_diff:
        try:
            diff_heatmap = cohort.reference_diff(mesh_b, mesh_a)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    pdf_bytes = longitudinal_comparison_report_pdf(
        mesh_a, mesh_b, request.target, request.label_a, request.label_b,
        measurements_a, measurements_b, diff_heatmap=diff_heatmap,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="longitudinal_comparison_report.pdf"'},
    )


def _resolve_export_folder(dest_dir_str: str, folder_name: str, default: str) -> Path:
    """dest_dir/sanitize(folder_name)/, created if needed - shared by
    trends_export and save_video below, the two Longitudinal exports that
    write straight to a user-picked folder rather than triggering a
    browser download (see TrendsTab.jsx/MorphControl.jsx). unlike
    api/routers/mesh.py's own _resolve_dest_dir, there's no session to fall
    back to for a default location - a Trends chart or a morph video spans
    several sessions/timepoints, so the frontend always sends a real,
    user-picked dest_dir here (that picker is desktop-only - see
    lib/desktop.js's pickFolderNative - so a mistaken/missing dest_dir
    reaching here at all is itself a real error, not a fallback case)."""
    dest_dir = Path(dest_dir_str)
    if not dest_dir.is_dir():
        raise HTTPException(status_code=400, detail=f"not a real folder: {dest_dir}")
    safe_folder = _sanitize_filename(folder_name, extension="", default=default)
    out_dir = dest_dir / safe_folder
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


@router.post("/trends-export", response_model=SaveResultsResponse)
def trends_export(request: TrendsExportRequest) -> SaveResultsResponse:
    """the Trends tab's one "export results" button - writes both the
    300dpi figure (trends_chart_png) and an xlsx of the same values (the
    same CohortExportSheet-shaped table the tab used to build for its own
    now-removed xlsx button, run through cohort.py's own generic sheet
    writer rather than a second copy of that formatting) into
    dest_dir/folder_name/ - desktop only, no mesh/session lookup needed,
    unlike every other endpoint in this file, since the values are already
    computed. folder_name comes pre-built from the frontend (patient id +
    timepoint range - see TrendsTab.jsx)."""
    out_dir = _resolve_export_folder(request.dest_dir, request.folder_name, default="trend_export")

    png_bytes = trends_chart_png(request.x_labels, request.series)
    (out_dir / "measurements_over_time.png").write_bytes(png_bytes)

    columns = ["Timepoint"] + [f"{s.label} ({s.unit})" if s.unit else s.label for s in request.series]
    rows = [
        {
            "Timepoint": label,
            **{
                (f"{s.label} ({s.unit})" if s.unit else s.label): ("" if s.values[i] is None else f"{s.values[i]:.2f}")
                for s in request.series
            },
        }
        for i, label in enumerate(request.x_labels)
    ]
    xlsx_bytes = _build_export_xlsx([CohortExportSheet(title="measurements_over_time", columns=columns, rows=rows)])
    (out_dir / "measurements_over_time.xlsx").write_bytes(xlsx_bytes)

    return SaveResultsResponse(saved_to=str(out_dir))


@router.post("/heatmap-figures", response_model=HeatmapFiguresResponse)
def heatmap_figures(request: HeatmapFiguresRequest) -> HeatmapFiguresResponse:
    """one 300dpi front-view figure per consecutive pair of stages (see
    HeatmapFiguresRequest), each stage's own surface coloured by its
    distance to the NEXT stage - the same comparison the 3D Morphing tab's
    "longitudinal timing" distance heatmap shows. every figure shares one
    colour range (the largest |distance| across all pairs), so they read
    consistently when set next to each other. overwrites same-named files
    from an earlier run; the last stage has no successor and gets no
    figure."""
    if len(request.stages) < 2:
        raise HTTPException(status_code=400, detail="need at least two stages to compare")

    out_dir = _resolve_export_folder(request.dest_dir, request.folder_name, default="morph_export") / "heatmaps"
    meshes = [_resolve_mesh_ref(stage.ref) for stage in request.stages]

    diffs = []
    for mesh, next_mesh in zip(meshes[:-1], meshes[1:]):
        try:
            moved = _corrected(mesh, next_mesh, request.size_correction, request.realign)
            diffs.append(cohort.reference_diff(moved, next_mesh))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    max_abs = heatmap_range(*diffs)

    out_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for i, diff in enumerate(diffs):
        stage, next_stage = request.stages[i], request.stages[i + 1]
        png = distance_heatmap_figure_png(
            meshes[i], diff, label_a=stage.label, label_b=next_stage.label, max_abs=max_abs
        )
        name = f"heatmap_t{stage.index}_to_t{next_stage.index}.png"
        (out_dir / name).write_bytes(png)
        files.append(name)
    return HeatmapFiguresResponse(saved_to=str(out_dir), files=files)


@router.post("/save-video", response_model=SaveResultsResponse)
async def save_video(
    video: UploadFile,
    dest_dir: str = Form(...),
    folder_name: str = Form(...),
    extension: str = Form("webm"),
    suffix: str = Form(""),
    on_conflict: str = Form("ask"),
) -> SaveResultsResponse:
    """3D Morphing's "export video" button, desktop variant - the recording
    itself only ever exists as an in-browser MediaRecorder Blob (see
    MorphControl.jsx's handleExportVideo), so unlike every mesh/figure this
    app saves, there's nothing server-side to (re)compute here at all: this
    just writes the bytes the frontend already produced into
    dest_dir/folder_name/, the same folder-naming convention trends_export
    above uses (patient id + timepoint range). extension matches whichever
    codec the browser's own MediaRecorder actually used (see
    extensionForMimeType in MorphControl.jsx) - MediaRecorder tries several
    mime types in turn, so this can't be hardcoded to one.

    suffix (the overlay mode the clip was recorded with - measurements,
    asymmetry, distance, none) is tacked onto the file name so clips of
    the same timepoints with different overlays don't collide. when the
    file already exists, on_conflict decides: "ask" (the default) answers
    409 with {"exists": true, "filename": ...} and writes nothing, so the
    frontend can ask the user; "overwrite" replaces it; "rename" keeps the
    existing file and writes to the next free name (_2, _3, ...)."""
    if on_conflict not in ("ask", "overwrite", "rename"):
        raise HTTPException(status_code=400, detail=f"unknown on_conflict: {on_conflict}")
    out_dir = _resolve_export_folder(dest_dir, folder_name, default="morph_export")
    safe_extension = "".join(c for c in extension if c.isalnum()) or "webm"
    safe_suffix = "".join(c for c in suffix if c.isalnum() or c in "-_")
    stem = f"morph_animation_{safe_suffix}" if safe_suffix else "morph_animation"

    target = out_dir / f"{stem}.{safe_extension}"
    if target.exists():
        if on_conflict == "ask":
            raise HTTPException(status_code=409, detail={"exists": True, "filename": target.name})
        if on_conflict == "rename":
            n = 2
            while (out_dir / f"{stem}_{n}.{safe_extension}").exists():
                n += 1
            target = out_dir / f"{stem}_{n}.{safe_extension}"

    target.write_bytes(await video.read())
    return SaveResultsResponse(saved_to=str(out_dir), filename=target.name)
