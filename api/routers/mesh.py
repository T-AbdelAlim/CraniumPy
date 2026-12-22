"""upload / templates / analyze / status / results / export / bundle endpoints.

just a thin wrapper around craniumpy_core.pipeline - no actual algorithm code
should live in here, just request/response stuff and the async job plumbing
(see api/sessions.py).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Literal

import numpy as np
import trimesh
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import Response
from trimesh.resolvers import ZipResolver

from api import repair_worker
from craniumpy_core import autolandmarks, clipping, cohort, pipeline, protrusions
from craniumpy_core.asymmetry import calculate_asymmetry
from craniumpy_core.craniometrics import frontal_bossing, hc_slice_polygon
from craniumpy_core.io import load_mesh, mesh_to_glb, read_plain_obj, strip_uninteresting_vertex_colors
from craniumpy_core.metopic import analyze_forehead
from craniumpy_core.registration.rigid import FACE_REFERENCE_TRIANGLE, REFERENCE_TRIANGLE, RigidTransform
from craniumpy_core.template_registry import SHIPPED_TEMPLATES, load_shipped_template
from api.results_bundle import (
    add_to_cohort,
    build_analysis_bundle,
    build_meshes_bundle,
    build_results_bundle,
    zip_download_name,
    write_analysis_to_folder,
    write_meshes_to_folder,
    write_results_to_folder,
)
from api.schemas import (
    AddProtrusionRequest,
    AlignRequest,
    AnalyzeRequest,
    AsymmetryResponse,
    AutoLandmarksResponse,
    ClipPreviewResponse,
    ClipRequest,
    ClipUndoResponse,
    CraniometricsResponse,
    FrontalBossingResponse,
    HarmonizeConfig,
    LandmarkPoint,
    MeasureAsRegisteredRequest,
    MetopicResponse,
    NicpConfig,
    OpenFromPathsRequest,
    Point2D,
    ProtrusionArea,
    ProtrusionsResponse,
    RegisteredTransformResponse,
    RemoveProtrusionsRequest,
    RemoveProtrusionsResponse,
    ResultsResponse,
    RunRequest,
    SaveRequest,
    SaveResultsResponse,
    ScanQualityResponse,
    StatusResponse,
    SwitchTargetRequest,
    SwitchTargetResponse,
    TemplateInfo,
    UploadResponse,
)
from api.sessions import Session, store

MESH_EXTENSIONS = {"ply", "obj", "stl"}
# from here on a .obj gets the quick reader (see io.read_plain_obj)
LARGE_OBJ_BYTES = 20_000_000

router = APIRouter(prefix="/api/sessions", tags=["sessions"])
templates_router = APIRouter(prefix="/api/templates", tags=["templates"])


def _get_session(session_id: str) -> Session:
    try:
        return store.get(session_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"no session {session_id!r}")


def _pure_align(
    mesh: trimesh.Trimesh,
    landmarks: np.ndarray,
    alt_frontal: np.ndarray | None,
    target: str,
    on_progress=None,
) -> pipeline.RegistrationResult:
    """the landmark-triangle-only registration shared by /align and /clip -
    no repair, no center-of-mass nudge. /align uses this directly as its
    whole job; /clip uses it too (on the raw, unrepaired mesh) purely to
    populate session.aligned_mesh, independently of whatever repaired +
    CoM-nudged registration it does for the actual clip - see
    Session.aligned_mesh."""
    if target == "cranium" and alt_frontal is not None:
        alt_landmarks = np.array([alt_frontal, landmarks[1], landmarks[2]])
        return pipeline.register(mesh, alt_landmarks, target="cranium", com_translation=False, on_progress=on_progress)
    return pipeline.register(mesh, landmarks, target=target, com_translation=False, on_progress=on_progress)


def _repair_key(
    repair_method: str, clip_mode: str | None, landmarks: np.ndarray, alt_frontal: np.ndarray | None, target: str
) -> tuple:
    """what a repaired mesh depends on - see Session.repair_cache. the
    target too: every hole on the kept side of its cutting plane is filled,
    so the same hole can be filled for one target and left open for the
    other."""
    return (
        repair_method,
        clip_mode,
        None if clip_mode == "manual" else target,
        tuple(np.asarray(landmarks).flatten().tolist()),
        tuple(np.asarray(alt_frontal).tolist()) if alt_frontal is not None else None,
    )


def _build_repair(
    mesh: trimesh.Trimesh,
    landmarks: np.ndarray,
    alt_frontal: np.ndarray | None,
    repair_method: str,
    clip_mode: str | None,
    target: str,
) -> trimesh.Trimesh:
    """the rough landmark-based crop (skipped for a manual clip, whose plane
    has nothing to do with the landmarks) followed by the repair itself -
    shared by /clip and the background prefetch /align starts. runs in a
    worker process, see api/repair_worker.py for why."""
    return repair_worker.repair(mesh, landmarks, alt_frontal, repair_method, clip_mode, target)


def _large_scan_repairs(
    session: Session,
    landmarks: np.ndarray,
    alt_frontal: np.ndarray | None,
    target: str,
    repair_method: str,
    sphere_center_offset=None,
    sphere_radius: float | None = None,
) -> dict[str, tuple]:
    """the two repairs a clip of a very large scan needs, as (key, build):
    the region that is kept, cut from the scan itself, and the whole head
    from the light copy (see pipeline.region_crop)."""
    offset = None if sphere_center_offset is None else tuple(sphere_center_offset)
    alt = alt_frontal if target == "cranium" else None
    base = _repair_key(repair_method, None, landmarks, alt, target)
    mesh = session.mesh

    def region() -> trimesh.Trimesh:
        crop = pipeline.region_crop(mesh, landmarks, target, alt, sphere_center_offset, sphere_radius)
        return repair_worker.repair(crop, landmarks, alt, repair_method, "cropped", target)

    return {
        "overview": (("overview", *base), lambda: _build_repair(session.view_mesh, landmarks, alt, repair_method, None, target)),
        "region": (("region", offset, sphere_radius, *base), region),
    }


def _resolve_nicp_config(nicp: NicpConfig | None) -> pipeline.NicpTemplateConfig | None:
    """loads whichever template NicpConfig points at (a shipped name or a
    real filesystem path - the same two options the template-overlay
    viewer feature resolves) and builds the alphas schedule from the
    three scalar knobs the request actually carries."""
    if nicp is None:
        return None
    if nicp.template is not None:
        template_mesh = load_shipped_template(nicp.template)
    elif nicp.custom_template_path is not None:
        template_mesh = load_mesh(Path(nicp.custom_template_path))
    else:
        raise HTTPException(status_code=400, detail="nicp needs either template or custom_template_path")
    return pipeline.NicpTemplateConfig(
        template=template_mesh,
        alphas=np.linspace(nicp.alpha_start, nicp.alpha_end, nicp.alpha_steps),
        gamma=nicp.gamma,
        dist_threshold=nicp.dist_threshold,
        inner_iters=nicp.inner_iters,
    )


def _load_primary_and_resolver(files: list[UploadFile]) -> tuple[str, dict[str, bytes]]:
    """returns (primary_filename, {filename: bytes}) for a multi-file upload.
    needs exactly one .ply/.obj/.stl in there somewhere."""
    contents_by_name: dict[str, bytes] = {}
    for f in files:
        contents_by_name[f.filename or ""] = f.file.read()

    primary_candidates = [
        name for name in contents_by_name if Path(name).suffix.lstrip(".").lower() in MESH_EXTENSIONS
    ]
    if len(primary_candidates) != 1:
        raise HTTPException(
            status_code=400,
            detail=f"expected exactly one .ply/.obj/.stl file among the upload, got {len(primary_candidates)}",
        )
    return primary_candidates[0], contents_by_name


def _load_primary_and_resolver_from_paths(paths: list[str]) -> tuple[str, dict[str, bytes]]:
    """same deal as _load_primary_and_resolver, but for real filesystem
    paths picked by the desktop app's native file dialog instead of an HTTP
    multipart upload - see open_mesh_from_paths."""
    contents_by_name: dict[str, bytes] = {}
    for raw_path in paths:
        p = Path(raw_path)
        if not p.is_file():
            raise HTTPException(status_code=400, detail=f"file not found: {raw_path}")
        contents_by_name[p.name] = p.read_bytes()

    primary_candidates = [
        name for name in contents_by_name if Path(name).suffix.lstrip(".").lower() in MESH_EXTENSIONS
    ]
    if len(primary_candidates) != 1:
        raise HTTPException(
            status_code=400,
            detail=f"expected exactly one .ply/.obj/.stl file among the selection, got {len(primary_candidates)}",
        )
    return primary_candidates[0], contents_by_name


def _load_mesh_from_upload(primary_name: str, contents_by_name: dict[str, bytes]) -> trimesh.Trimesh:
    suffix = Path(primary_name).suffix.lstrip(".").lower()
    auxiliary = {name: data for name, data in contents_by_name.items() if name != primary_name}
    resolver = ZipResolver(archive=auxiliary) if auxiliary else None
    if suffix == "obj" and len(contents_by_name[primary_name]) > LARGE_OBJ_BYTES:
        mesh = read_plain_obj(contents_by_name[primary_name], resolver)
        if mesh is not None:
            return strip_uninteresting_vertex_colors(mesh)
    try:
        mesh = trimesh.load(
            io.BytesIO(contents_by_name[primary_name]),
            file_type=suffix,
            process=False,
            force="mesh",
            resolver=resolver,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"could not read mesh: {exc}") from exc
    if not isinstance(mesh, trimesh.Trimesh):
        raise HTTPException(status_code=400, detail="file did not contain a single triangle mesh")
    return strip_uninteresting_vertex_colors(mesh)


@templates_router.get("", response_model=list[TemplateInfo])
def list_templates() -> list[TemplateInfo]:
    return [TemplateInfo(name=name, description=desc) for name, desc in SHIPPED_TEMPLATES.items()]


# these two have to come before "/{name}/mesh" below - otherwise that route's
# {name} would swallow "custom" and this code would never get reached.


@templates_router.get("/custom/mesh")
def get_custom_template_mesh(path: str):
    """GLB export of a template mesh loaded straight from a local filesystem
    path - backs the desktop app's "remember this template for next time"
    flow (see desktop/app.py's pick_file / frontend/app.js). reads the file
    fresh every call, nothing kept server-side - the "remembering" happens
    client-side, in the frontend's localStorage. served as-is, whatever's
    actually in the file - the "show template overlay" viewer feature is a
    reference comparison, not a copy of the patient's own clip.

    fine to trust a raw local path here since both the desktop app and the
    web-service launch bind to 127.0.0.1 - browser and server are always the
    same machine, same trust boundary as opening the file in Explorer."""
    mesh_path = Path(path)
    if not mesh_path.is_file():
        raise HTTPException(status_code=400, detail=f"file not found: {path}")
    try:
        mesh = trimesh.load(mesh_path, process=False, force="mesh")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"could not read mesh: {exc}") from exc
    if not isinstance(mesh, trimesh.Trimesh):
        raise HTTPException(status_code=400, detail="file did not contain a single triangle mesh")
    mesh = strip_uninteresting_vertex_colors(mesh)
    glb_bytes = mesh_to_glb(mesh)
    return Response(content=glb_bytes, media_type="model/gltf-binary")


@templates_router.post("/custom/upload")
async def upload_custom_template_mesh(files: list[UploadFile]):
    """GLB export of an uploaded template mesh - the plain-browser fallback
    for when there's no pywebview file dialog to remember a path with (see
    get_custom_template_mesh above). also stateless, nothing kept
    server-side beyond this one response - the browser can't remember a
    real filesystem path across restarts anyway, so there's nothing to
    persist here."""
    if not files:
        raise HTTPException(status_code=400, detail="no files uploaded")
    primary_name, contents_by_name = _load_primary_and_resolver(files)
    mesh = _load_mesh_from_upload(primary_name, contents_by_name)
    glb_bytes = mesh_to_glb(mesh)
    return Response(content=glb_bytes, media_type="model/gltf-binary")


@templates_router.get("/{name}/mesh")
def get_template_mesh(name: str):
    """GLB export of a shipped template, as-is - used for the "show
    template overlay" viewer feature, comparing a patient's result mesh
    against a reference."""
    if name not in SHIPPED_TEMPLATES:
        raise HTTPException(status_code=404, detail=f"unknown template {name!r}")
    mesh = load_shipped_template(name)
    glb_bytes = mesh_to_glb(mesh)
    return Response(content=glb_bytes, media_type="model/gltf-binary")


@router.post("", response_model=UploadResponse)
async def upload_mesh(files: list[UploadFile]) -> UploadResponse:
    """upload a mesh, and optionally its companion files too (.mtl + the
    texture image, for a textured .obj). obj/ply reference textures by
    filename in a separate file, not inline - so a lone .obj can't actually
    carry its texture, trimesh just quietly falls back to a blank placeholder
    image if it can't find what it's looking for. multi-select them together
    in the frontend's file picker and this sorts it out.

    this is the plain-browser path - no real filesystem path comes with an
    HTTP upload, so a session opened this way can't use /save (see
    open_mesh_from_paths for the desktop equivalent that can).
    """
    if not files:
        raise HTTPException(status_code=400, detail="no files uploaded")
    primary_name, contents_by_name = _load_primary_and_resolver(files)
    mesh = _load_mesh_from_upload(primary_name, contents_by_name)
    # the file contents aren't needed anymore - a big scan's few hundred MB
    # would otherwise stay around while the light copy is made below
    for f in files:
        f.file.close()
    del contents_by_name

    session = store.create(mesh, original_filename=primary_name)
    repair_worker.warm_up()
    return UploadResponse(
        session_id=session.id, vertex_count=len(mesh.vertices), face_count=len(mesh.faces),
        registered_frame=cohort.registered_frame(mesh),
        shown_vertex_count=len(session.view_mesh.vertices) if session.is_large else None,
    )


@router.post("/from-paths", response_model=UploadResponse)
def open_mesh_from_paths(request: OpenFromPathsRequest) -> UploadResponse:
    """same as upload_mesh, but reads straight from local filesystem paths
    instead of an HTTP upload - the desktop app's native (multi-select) file
    dialog hands back real paths, so there's no reason to round-trip the
    bytes through a browser upload. remembers the containing folder on the
    session too, so /save can write results back next to the original file
    without asking where."""
    primary_name, contents_by_name = _load_primary_and_resolver_from_paths(request.paths)
    mesh = _load_mesh_from_upload(primary_name, contents_by_name)
    del contents_by_name

    primary_path = next(p for p in request.paths if Path(p).name == primary_name)
    session = store.create(mesh, original_filename=primary_name, source_dir=Path(primary_path).parent)
    repair_worker.warm_up()
    return UploadResponse(
        session_id=session.id, vertex_count=len(mesh.vertices), face_count=len(mesh.faces),
        registered_frame=cohort.registered_frame(mesh),
        shown_vertex_count=len(session.view_mesh.vertices) if session.is_large else None,
    )


@router.delete("/{session_id}", status_code=204)
def close_session(session_id: str) -> Response:
    """releases a session's meshes (Session holds a full-resolution
    trimesh per align/clip/run stage, plus a snapshot copy per target
    switched to - real memory on a mesh-sized session). the frontend calls
    this whenever it's about to stop referencing a session_id - a fresh
    upload replacing the current one (App.jsx's handleUploaded), or
    "start over"/leaving the Patients workspace (handleRestoreClean) -
    otherwise nothing ever calls SessionStore.delete and every opened
    patient's meshes stay resident for the rest of the process's life.
    a missing/already-closed id is a no-op, not an error - the frontend
    doesn't need to track whether it already asked once."""
    store.delete(session_id)
    return Response(status_code=204)


@router.post("/{session_id}/auto-landmarks", response_model=AutoLandmarksResponse)
def auto_landmarks(session_id: str) -> AutoLandmarksResponse:
    """sellion, tragi and subnasale found on the uploaded scan, whatever its
    orientation - see craniumpy_core.autolandmarks. a few seconds, so a
    plain (threadpool) request rather than a background job. the points
    are only suggestions: the frontend places them as ordinary picks that
    can still be dragged, and nothing is aligned until "align"."""
    session = _get_session(session_id)
    try:
        found = autolandmarks.detect_landmarks(session.view_mesh)
    except Exception as exc:  # a scan with no recognisable head
        raise HTTPException(status_code=422, detail=f"automated landmarking failed: {exc}")

    def point(p):
        return LandmarkPoint(x=float(p[0]), y=float(p[1]), z=float(p[2]))

    return AutoLandmarksResponse(
        sellion=point(found.sellion),
        left_tragus=point(found.left_tragus),
        right_tragus=point(found.right_tragus),
        subnasale=point(found.subnasale),
        scores={k: float(v) for k, v in found.scores.items()},
        flags=found.flags,
    )


@router.post("/{session_id}/align", response_model=StatusResponse)
def start_align(session_id: str, request: AlignRequest) -> StatusResponse:
    """pure rigid registration - landmark-triangle alignment only. no
    center-of-mass nudge, no repair, no clip - just fast enough to
    preview instantly and to gate "run pipeline" behind a sane
    registration. repair/clip/resample/CoM-correction all happen
    together later, as one committed step, when /clip then /run are
    triggered ("run pipeline" - see start_clip/start_run).

    also stores the rigid transform that produced the displayed frame
    (session.registered_transform), so the frontend can convert a
    landmark position between raw and aligned coordinates for "adjust
    picks" without re-deriving the fit itself - see
    RegisteredTransformResponse."""
    session = _get_session(session_id)
    landmarks = np.array([[p.x, p.y, p.z] for p in request.landmarks])
    alt_frontal = None
    if request.alt_frontal_landmark is not None:
        p = request.alt_frontal_landmark
        alt_frontal = np.array([p.x, p.y, p.z])

    landmarks = session.on_the_scan(landmarks)
    if alt_frontal is not None:
        alt_frontal = session.on_the_scan(alt_frontal[None])[0]

    def _run() -> None:
        session.clear_clip_result()

        sellion_reg = pipeline.register(
            session.view_mesh, landmarks, target=request.target, com_translation=False, on_progress=session.report_progress
        )
        session.sellion_registered_mesh = sellion_reg.mesh
        session.sellion_registered_landmarks = sellion_reg.landmarks

        if request.target == "cranium" and alt_frontal is not None:
            alt_reg = _pure_align(session.view_mesh, landmarks, alt_frontal, request.target, session.report_progress)
            session.registered_mesh = alt_reg.mesh
            session.registered_landmarks = alt_reg.landmarks
            session.registered_transform = alt_reg.transform
        else:
            session.registered_mesh = sellion_reg.mesh
            session.registered_landmarks = sellion_reg.landmarks
            transform = sellion_reg.transform
            if sellion_reg.sellion_offset is not None:
                # the face is also moved to have the sellion at the origin
                transform = RigidTransform(transform.rotation, transform.translation - sellion_reg.sellion_offset)
            session.registered_transform = transform

        # kept separately from registered_mesh, which /clip below is about
        # to overwrite with a repaired + CoM-nudged version - this is what
        # gets saved as _rg.ply, so it has to survive that overwrite.
        session.aligned_mesh = session.registered_mesh
        if session.is_large:
            session.aligned_mesh = _pure_align(session.mesh, landmarks, alt_frontal, request.target).mesh
        # same meaning /clip's own used_alt_frontal already has ("did the
        # currently active registered state use an alt frontal landmark") -
        # set here too so a /save/meshes called right after /align (before
        # any /clip has run) still gets the right landmark-count folder
        # suffix instead of always looking like it didn't use one. /clip
        # overwrites this the same way it overwrites registered_mesh, so
        # nothing here can go stale once a real clip happens.
        session.used_alt_frontal = request.target == "cranium" and alt_frontal is not None
        # the picks in the raw scan's own frame - see Session.source_landmarks
        session.source_landmarks = landmarks
        session.source_alt_frontal_landmark = alt_frontal

        session.active_target = request.target
        session.drop_target_snapshots_from_other_landmarks(landmarks)
        # the repair "preprocess mesh" will need is already fully determined
        # by these picks - get it going while the user checks the preview.
        # same defaults the frontend's /clip always sends (see ClipRequest).
        prefetch_alt = alt_frontal if request.target == "cranium" else None
        if session.is_large:
            for key, build in _large_scan_repairs(session, landmarks, alt_frontal, request.target, "pymeshfix").values():
                session.prefetch_repair(key, build)
        else:
            session.prefetch_repair(
                _repair_key("pymeshfix", None, landmarks, prefetch_alt, request.target),
                lambda: _build_repair(session.mesh, landmarks, prefetch_alt, "pymeshfix", None, request.target),
            )
        session.report_progress("done", "")
        return None

    try:
        store.run_job(session, _run)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return StatusResponse(status="running", progress=None)


def _protrusion_area(session: Session, area: protrusions.ProtrusionArea) -> ProtrusionArea:
    mesh = session.scan_as_uploaded
    inside = np.zeros(len(mesh.vertices), bool)
    inside[area.vertices] = True
    faces = np.asarray(mesh.faces)
    corners = np.asarray(mesh.vertices)[faces[inside[faces].any(axis=1)]].reshape(-1, 3)
    return ProtrusionArea(
        id=area.id, kind=area.kind, area_cm2=round(area.area_cm2, 2), height_mm=round(area.height_mm, 1),
        location=area.location,
        triangles=session.registered_transform.apply(corners).round(2).ravel().tolist(),
    )


def _require_no_job(session: Session) -> None:
    if session.job_status == "running":
        raise HTTPException(status_code=409, detail="a job is already running for this session")


@router.post("/{session_id}/protrusions", response_model=ProtrusionsResponse)
def find_protrusions(session_id: str) -> ProtrusionsResponse:
    """what sticks out of the cranial vault (cap tips, folds, hair), for the
    user to check before any of it is removed - see
    craniumpy_core.protrusions. always looks at the scan as uploaded."""
    session = _get_session(session_id)
    _require_no_job(session)
    if session.source_landmarks is None or session.registered_transform is None:
        raise HTTPException(status_code=409, detail="no registration yet -- run /align first")
    if session.protrusion_scan is None or not np.array_equal(session.protrusion_landmarks, session.source_landmarks):
        landmarks = session.source_landmarks
        try:
            scan = protrusions.find_protrusions(session.scan_as_uploaded, landmarks)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        session.protrusion_scan, session.protrusion_landmarks = scan, landmarks
    scan = session.protrusion_scan
    return ProtrusionsResponse(
        areas=[_protrusion_area(session, a) for a in scan.areas],
        missing_percent=round(scan.missing * 100, 1) if scan.missing > protrusions.MAX_MISSING else None,
    )


@router.post("/{session_id}/protrusions/add", response_model=ProtrusionArea)
def add_protrusion(session_id: str, request: AddProtrusionRequest) -> ProtrusionArea:
    """an area the search missed, pointed out by the user."""
    session = _get_session(session_id)
    if session.protrusion_scan is None or session.registered_transform is None:
        raise HTTPException(status_code=409, detail="no protrusions searched yet")
    p = request.point
    point = session.registered_transform.inverse_apply(np.array([[p.x, p.y, p.z]]))[0]
    try:
        area = protrusions.add_area(session.protrusion_scan, point, request.radius)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _protrusion_area(session, area)


@router.post("/{session_id}/protrusions/remove", response_model=RemoveProtrusionsResponse)
def remove_protrusions(session_id: str, request: RemoveProtrusionsRequest) -> RemoveProtrusionsResponse:
    """pulls the chosen areas back onto the head, or puts the uploaded scan
    back when none are given. the caller has to /align again after this."""
    session = _get_session(session_id)
    _require_no_job(session)
    if not request.ids:
        if session.uploaded_mesh is not None:
            session.use_mesh_without_protrusions(None, [])
        return RemoveProtrusionsResponse(removed=0)
    scan = session.protrusion_scan
    if scan is None:
        raise HTTPException(status_code=409, detail="no protrusions searched yet")
    chosen = [a for a in scan.areas if a.id in set(request.ids)]
    if len(chosen) != len(set(request.ids)):
        raise HTTPException(status_code=400, detail="unknown protrusion id")
    mesh = protrusions.remove_protrusions(session.scan_as_uploaded, scan, request.ids)
    session.use_mesh_without_protrusions(
        mesh,
        [
            {"kind": a.kind, "location": a.location, "area_cm2": round(a.area_cm2, 2), "height_mm": round(a.height_mm, 1)}
            for a in chosen
        ],
    )
    return RemoveProtrusionsResponse(removed=len(chosen))


@router.get("/{session_id}/registered-transform", response_model=RegisteredTransformResponse)
def get_registered_transform(session_id: str) -> RegisteredTransformResponse:
    session = _get_session(session_id)
    if session.registered_transform is None:
        raise HTTPException(status_code=409, detail="no registration yet -- run /align first")
    transform = session.registered_transform
    return RegisteredTransformResponse(
        rotation=np.asarray(transform.rotation).tolist(), translation=np.asarray(transform.translation).tolist()
    )


@router.get("/{session_id}/clip-preview", response_model=ClipPreviewResponse)
def get_clip_preview(session_id: str, target: Literal["cranium", "face"] = "cranium") -> ClipPreviewResponse:
    """the planes/spheres a /clip for `target` would cut this session's
    registered mesh with - for drawing the clip in the viewer before the
    user commits to it. takes `target` as a query param rather than reading
    session.active_target, because the Per-patient workspace draws BOTH
    regions at once (the selected one prominently, the other faintly) so
    the user can see and pick between them.

    the frame the registered mesh is actually sitting in is
    session.active_target's, not necessarily the requested target's - the
    two registrations differ by a translation (see
    clipping.preview_frame_offset), so asking for the face region while
    the cranial registration is on screen has to be corrected or the
    facial plane lands in thin air. that correction is what `frame` does.

    409 before /align for the same reason /registered-transform does:
    there's no registered frame to express the geometry in yet."""
    session = _get_session(session_id)
    if session.registered_landmarks is None:
        raise HTTPException(status_code=409, detail="no registration yet -- run /align first")
    geometry = clipping.clip_preview_geometry(
        session.registered_landmarks,
        target,
        frame=session.active_target or target,
    )
    return ClipPreviewResponse(**geometry)


@router.post("/{session_id}/clip", response_model=StatusResponse)
def start_clip(session_id: str, request: ClipRequest) -> StatusResponse:
    """register + repair + clip + boundary cleanup, no resample, no
    measurement - the fast-ish, re-runnable half of what used to be one
    monolithic /analyze. repeated calls (different plane, different clip
    mode, toggling alt-frontal, switching target) reuse a cached repair instead
    of re-running pymeshfix every time - see Session.repair_cache and
    pipeline.register_and_clip_cranial's docstring. always invalidates
    whatever a previous /clip or /run produced (see
    Session.clear_clip_result), so /run must be called again afterward.

    for cranial/facial clip modes (not manual, whose plane is arbitrary and
    unrelated to the landmarks), repair runs on a rough landmark-based
    pre-clip of the raw mesh rather than the whole thing - see
    pipeline.rough_bounding_clip. cuts repair's runtime on a large scan a
    lot, since it's the slow part and now has far less to chew on."""
    session = _get_session(session_id)
    landmarks = np.array([[p.x, p.y, p.z] for p in request.landmarks])
    alt_frontal = None
    if request.alt_frontal_landmark is not None:
        p = request.alt_frontal_landmark
        alt_frontal = np.array([p.x, p.y, p.z])

    landmarks = session.on_the_scan(landmarks)
    if alt_frontal is not None:
        alt_frontal = session.on_the_scan(alt_frontal[None])[0]

    clip_cfg = request.clipping
    manual_normal = list(clip_cfg.manual_plane_normal) if clip_cfg.manual_plane_normal else None
    manual_origin = list(clip_cfg.manual_plane_origin) if clip_cfg.manual_plane_origin else None
    if clip_cfg.mode == "manual" and (manual_normal is None or manual_origin is None):
        raise HTTPException(status_code=400, detail="clipping.mode='manual' needs manual_plane_normal and manual_plane_origin")

    def _run() -> dict:
        session.clear_clip_result()

        # always (re)computed here, from the raw mesh, independently of
        # whatever repaired + CoM-nudged registration this same call does
        # below for the actual clip - this is what gets saved as _rg.ply.
        # recomputed rather than trusting a prior /align call so it can't
        # go stale against this request's landmarks (also means /clip
        # works standalone, without /align ever having been called).
        session.aligned_mesh = _pure_align(session.mesh, landmarks, alt_frontal, request.target, session.report_progress).mesh
        # same reasoning as the aligned_mesh recompute above: /clip works
        # standalone, so it can't rely on /align having recorded these.
        session.source_landmarks = landmarks
        session.source_alt_frontal_landmark = alt_frontal

        # a very large scan: only the region that is kept, at full
        # resolution, with a light copy of the whole head next to it for
        # everything that needs more than that region
        overview = None
        if session.is_large and clip_cfg.mode != "manual":
            sphere = (request.sphere_center_offset, request.sphere_radius)
            if request.repair:
                session.report_progress("repair", f"repairing mesh ({request.repair_method})")
                builds = _large_scan_repairs(
                    session, landmarks, alt_frontal, request.target, request.repair_method, *sphere
                )
                overview = session.cached_repair(*builds["overview"])
                repaired = session.cached_repair(*builds["region"])
            else:
                overview = session.view_mesh
                repaired = pipeline.region_crop(session.mesh, landmarks, request.target, alt_frontal, *sphere)
        elif request.repair:
            key = _repair_key(request.repair_method, clip_cfg.mode, landmarks, alt_frontal, request.target)
            session.report_progress("repair", f"repairing mesh ({request.repair_method})")
            repaired = session.cached_repair(
                key,
                lambda: _build_repair(
                    session.mesh, landmarks, alt_frontal, request.repair_method, clip_cfg.mode, request.target
                ),
            )
        else:
            repaired = session.mesh
        session.scan_quality = repaired.metadata.get("scan_quality") if request.repair else None

        if request.target == "cranium":
            # sellion (mandatory, above) always drives the actual
            # measurements - alt_frontal (if given) only takes over the
            # displayed/saved mesh's registration+clip frame. see
            # pipeline.register_and_clip_cranial's docstring for why
            # these can't be the same knob.
            clip_result = pipeline.register_and_clip_cranial(
                repaired,
                landmarks,
                alt_frontal_landmark=alt_frontal,
                com_translation=request.com_translation,
                clip_mode=clip_cfg.mode,
                manual_plane_normal=manual_normal,
                manual_plane_origin=manual_origin,
                sphere_center_offset=request.sphere_center_offset,
                sphere_radius=request.sphere_radius,
                on_progress=session.report_progress,
                overview=overview,
            )
            session.sellion_registered_mesh = clip_result.sellion_registered_mesh
            session.sellion_registered_landmarks = clip_result.sellion_registered_landmarks
            session.registered_mesh = clip_result.display_registered_mesh
            session.registered_landmarks = clip_result.display_registered_landmarks
            session.sellion_clipped_mesh = clip_result.sellion_clipped_mesh
            session.clipped_mesh = clip_result.display_clipped_mesh
            session.used_alt_frontal = clip_result.used_alt_frontal
        else:
            # facial: unaffected by alt_frontal_landmark (cranium-only,
            # see ClipRequest) - single registration, same as always.
            reg = pipeline.register(
                repaired,
                landmarks,
                target=request.target,
                com_translation=request.com_translation,
                on_progress=session.report_progress,
                overview=overview,
            )
            whole = reg
            if overview is not None:
                whole = pipeline.register(
                    overview, landmarks, target=request.target, com_translation=request.com_translation
                )
            session.sellion_registered_mesh = None
            session.sellion_registered_landmarks = None
            session.registered_mesh = whole.mesh
            session.registered_landmarks = reg.landmarks
            session.used_alt_frontal = False
            # the same HC-slice-height search a cranial run would do,
            # reconstructed in this facial registration's own frame - see
            # pipeline.hc_slice_height_facial_frame and Session.hc_slice_height.
            # cheap (no repair/clip/second registration), so it always runs
            # for a facial target rather than being a separate opt-in step.
            session.hc_slice_height = pipeline.hc_slice_height_facial_frame(whole)

            clipped = pipeline.harmonize(
                reg.mesh,
                target=request.target,
                landmarks=reg.landmarks,
                clip_mode=clip_cfg.mode,
                manual_plane_normal=manual_normal,
                manual_plane_origin=manual_origin,
                n_vertices=None,
                repair=False,
                com_translation=request.com_translation,
                sphere_center_offset=request.sphere_center_offset,
                sphere_radius=request.sphere_radius,
                on_progress=session.report_progress,
            )
            session.sellion_clipped_mesh = None
            session.clipped_mesh = clipped

        session.last_clip_config = request
        session.active_target = request.target
        session.report_progress("done", "")
        return None

    try:
        store.run_job(session, _run)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return StatusResponse(status="running", progress=None)


@router.post("/{session_id}/clip/undo", response_model=ClipUndoResponse)
def undo_clip(session_id: str) -> ClipUndoResponse:
    """synchronous, no job - reverts to whatever /clip's last registered
    (pre-clip) mesh was, discarding the clip attempt so a different plane
    can be tried. single-level revert, no history - a second undo in a
    row is just a no-op (reverted=False)."""
    session = _get_session(session_id)
    if session.job_status == "running":
        raise HTTPException(status_code=409, detail="a job is already running for this session")
    had_clip = session.clipped_mesh is not None
    session.clear_clip_result()
    return ClipUndoResponse(reverted=had_clip)


@router.post("/{session_id}/switch-target", response_model=SwitchTargetResponse)
def switch_target(session_id: str, request: SwitchTargetRequest) -> SwitchTargetResponse:
    """swaps which target (cranium/face) the session's align/clip/run fields
    currently describe - snapshotting whatever the OLD target's fields held
    first, then either restoring a snapshot already taken for `target`
    earlier this session or resetting to blank ("never run") state, either
    way with zero recomputation. see Session.switch_active_target.

    the frontend calls this every time the target radio changes, so
    returning to cranial after visiting facial shows exactly the clip/
    template/result scene left behind instead of the raw upload."""
    session = _get_session(session_id)
    if session.job_status == "running":
        raise HTTPException(status_code=409, detail="a job is already running for this session")
    restored = session.switch_active_target(request.target)
    return SwitchTargetResponse(
        restored=restored,
        align_succeeded=session.registered_mesh is not None,
        pipeline_ran=session.result_mesh is not None,
        has_nicp_result=session.nicp_result_mesh is not None,
        used_alt_frontal=session.used_alt_frontal,
    )


@router.post("/{session_id}/run", response_model=StatusResponse)
def start_run(session_id: str, request: RunRequest) -> StatusResponse:
    """resample + measure, on whatever /clip already produced - the part
    of the old monolithic /analyze that's actually cheap to redo, now
    decoupled from repair+clip so tweaking n_vertices doesn't have to
    repeat those either."""
    session = _get_session(session_id)
    if session.clipped_mesh is None or session.last_clip_config is None:
        raise HTTPException(status_code=409, detail="no clipped mesh yet -- run /clip first")

    clip_request: ClipRequest = session.last_clip_config
    # store.run_job resets session.result to None the moment the job
    # starts (before _run below ever executes) - a NICP fit needs to hand
    # back whatever it was before that reset, not the wiped value, since
    # it deliberately doesn't recompute it. captured here, outside _run,
    # specifically to read it before that reset happens.
    previous_result = session.result

    def _run() -> dict:
        nicp_config = _resolve_nicp_config(request.nicp)

        def _on_nicp_progress(step: int, total: int) -> None:
            session.report_progress("nicp", f"stiffness step {step}/{total}", current=step, total=total)

        def _on_nicp_preview(vertices: np.ndarray) -> None:
            session.nicp_preview_mesh = trimesh.Trimesh(vertices=vertices, faces=nicp_config.template.faces, process=False)

        analyze_request = AnalyzeRequest(
            target=clip_request.target,
            landmarks=clip_request.landmarks,
            alt_frontal_landmark=clip_request.alt_frontal_landmark,
            com_translation=clip_request.com_translation,
            clipping=clip_request.clipping,
            harmonize=HarmonizeConfig(
                n_vertices=request.n_vertices,
                repair=clip_request.repair,
                repair_method=clip_request.repair_method,
            ),
        )

        if nicp_config is not None:
            # "fit template" only ever produces an additional artifact mesh
            # (the third _rg_{C|F}N.ply, see Session.nicp_result_mesh) - it
            # deliberately doesn't touch result_mesh, craniometrics, or
            # asymmetry, since a template-deformed mesh describes the
            # template's shape approximating this patient, not the
            # patient's own actual anatomy those numbers are about. session
            # .result stays exactly what the last plain run left it as -
            # returning it unchanged here is a no-op assignment, not a
            # recompute.
            session.report_progress("nicp", "fitting template (non-rigid)")
            session.nicp_result_mesh = pipeline.register_template(
                nicp_config.template,
                session.clipped_mesh,
                alphas=nicp_config.alphas,
                gamma=nicp_config.gamma,
                dist_threshold=nicp_config.dist_threshold,
                inner_iters=nicp_config.inner_iters,
                on_progress=_on_nicp_progress,
                on_preview=_on_nicp_preview,
            )
            session.last_nicp_config = request.nicp
            session.report_progress("done", "")
            return previous_result

        if clip_request.target == "cranium":
            clip_result = pipeline.CranialClipResult(
                sellion_registered_mesh=session.sellion_registered_mesh,
                sellion_registered_landmarks=session.sellion_registered_landmarks,
                display_registered_mesh=session.registered_mesh,
                display_registered_landmarks=session.registered_landmarks,
                sellion_clipped_mesh=session.sellion_clipped_mesh,
                display_clipped_mesh=session.clipped_mesh,
                used_alt_frontal=session.used_alt_frontal,
            )
            result = pipeline.measure_cranial(
                clip_result,
                com_translation=clip_request.com_translation,
                n_vertices=request.n_vertices,
                resample_method=request.resample_method,
                on_progress=session.report_progress,
            )
            session.result_mesh = result.display_mesh
            session.sellion_result_mesh = result.sellion_mesh
            session.nicp_result_mesh = None
            session.last_nicp_config = None
            session.report_progress("done", "")
            return {
                "landmarks": result.display_landmarks,
                "craniometrics": result.craniometrics,
                "asymmetry": result.asymmetry,
                "display_asymmetry": result.display_asymmetry,
                "metopic": None,
                "frontal_bossing": result.frontal_bossing,
                "display_frontal_bossing": result.display_frontal_bossing,
                "request": analyze_request,
                "sellion_landmarks": result.sellion_landmarks if result.used_alt_frontal else None,
                "display_hc_polygon": result.display_hc_polygon,
                "display_bpd_ofd_points": result.display_bpd_ofd_points,
                "used_alt_frontal": result.used_alt_frontal,
            }

        # facial: no alt-frontal, no CoM recenter tail (harmonize()'s
        # recenter step is cranium-only) - plain resample, then measure.
        session.sellion_result_mesh = None
        if request.n_vertices is not None:
            session.report_progress("resample", f"resampling to {request.n_vertices} vertices ({request.resample_method})")
            result_mesh = pipeline.resample_mesh(
                session.clipped_mesh, n_vertices=request.n_vertices, method=request.resample_method
            )
        else:
            result_mesh = session.clipped_mesh
        session.result_mesh = result_mesh
        session.nicp_result_mesh = None

        session.report_progress("analyze", "computing measurements")
        asymmetry = calculate_asymmetry(result_mesh)
        # metopic/frontal-angle analysis, at the exact same HC slice height a
        # cranial run on this patient would use (see Session.hc_slice_height,
        # set by /clip) - None if /clip predates this feature, or the slice
        # plane just doesn't hit a genuine forehead-spanning arc on this
        # patient's facial clip (see metopic.forehead_contour).
        metopic = analyze_forehead(result_mesh, session.hc_slice_height) if session.hc_slice_height is not None else None
        # same measurement as the cranial branch, just against this
        # target's own registered frame - sellion sits at the origin here
        # (see pipeline.register()'s target="face" branch), so this is
        # always frontal_bossing(result_mesh, [0, 0, 0], ...) in practice,
        # but reads straight from the actual landmark rather than assuming
        # that. anchored to the same HC-equivalent slice height metopic
        # uses just above - None (unavailable, same legacy-session case
        # metopic guards against) skips it rather than guessing a height.
        bossing = (
            frontal_bossing(result_mesh, session.registered_landmarks[0], session.hc_slice_height)
            if session.hc_slice_height is not None
            else None
        )
        session.report_progress("done", "")

        return {
            "landmarks": session.registered_landmarks,
            "craniometrics": None,
            "asymmetry": asymmetry,
            "metopic": metopic,
            "frontal_bossing": bossing,
            "request": analyze_request,
            "sellion_landmarks": None,
            "display_hc_polygon": None,
            "display_bpd_ofd_points": None,
            "used_alt_frontal": False,
        }

    try:
        store.run_job(session, _run)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return StatusResponse(status="running", progress=None)


@router.get("/{session_id}/status", response_model=StatusResponse)
def get_status(session_id: str) -> StatusResponse:
    session = _get_session(session_id)
    from api.schemas import ProgressInfo

    progress = ProgressInfo(
        stage=session.progress["stage"],
        detail=session.progress["detail"],
        current=session.progress.get("current"),
        total=session.progress.get("total"),
    )
    return StatusResponse(status=session.job_status, error=session.job_error, progress=progress)


@router.post("/{session_id}/measure-registered", response_model=ResultsResponse)
def measure_registered(session_id: str, request: MeasureAsRegisteredRequest) -> ResultsResponse:
    """"skip preprocessing" - treats the uploaded mesh itself as already
    fully registered/clipped/NICP'd (no landmark picking, no /align+/clip+
    /run), the same "already in this app's canonical registered frame"
    shortcut the Longitudinal workspace's own /api/longitudinal/measure
    already relies on (see craniumpy_core.cohort.measure_mean_shape) -
    reused here instead of reimplemented, since building the *general*
    single-patient measurement (pipeline.measure_cranial/measure_facial)
    needs a full CranialClipResult with separate sellion-frame and
    display-frame meshes/landmarks that a bare mesh with no clip history
    simply doesn't have.

    populates session.result in exactly the shape get_results already
    expects, synchronously (measure_mean_shape is the same fast,
    non-job call /api/longitudinal/measure already treats as
    synchronous) - so every downstream endpoint (get_results,
    /save/meshes, /save/analysis, /bundle/analysis) works completely
    unmodified from here on, as if a normal /clip+/run had produced this
    same session state."""
    session = _get_session(session_id)
    mesh = session.mesh
    target = request.target
    landmarks = REFERENCE_TRIANGLE if target == "cranium" else FACE_REFERENCE_TRIANGLE

    gm = cohort.measure_mean_shape(mesh, target)

    display_hc_polygon = None
    display_bpd_ofd_points = None
    if gm.craniometrics is not None:
        display_hc_polygon = hc_slice_polygon(mesh, gm.craniometrics.slice_height)
        display_bpd_ofd_points = (
            gm.craniometrics.front_opt, gm.craniometrics.occ_opt, gm.craniometrics.lh_opt, gm.craniometrics.rh_opt,
        )

    analyze_request = AnalyzeRequest(
        target=target,
        landmarks=[LandmarkPoint(x=p[0], y=p[1], z=p[2]) for p in landmarks],
        com_translation=False,
    )

    # no real clip/align history for a mesh that skipped preprocessing - no
    # alt_frontal_landmark, no CoM recenter, so results_folder_name derives
    # the plain CP_C_{stem}/CP_F_{stem} folder (correct: there's no
    # landmark-derived config to reflect in the name).
    session.aligned_mesh = mesh
    session.result_mesh = mesh
    session.sellion_result_mesh = None
    session.nicp_result_mesh = None
    session.last_nicp_config = None
    session.last_clip_config = ClipRequest(target=target, landmarks=analyze_request.landmarks, com_translation=False)
    session.active_target = target
    session.hc_slice_height = gm.slice_height
    session.result = {
        "landmarks": landmarks,
        "craniometrics": gm.craniometrics,
        "asymmetry": gm.asymmetry,
        "display_asymmetry": gm.asymmetry,
        "metopic": gm.metopic,
        "frontal_bossing": gm.frontal_bossing,
        "display_frontal_bossing": gm.frontal_bossing,
        "request": analyze_request,
        "sellion_landmarks": None,
        "display_hc_polygon": display_hc_polygon,
        "display_bpd_ofd_points": display_bpd_ofd_points,
        "used_alt_frontal": False,
    }
    session.job_status = "done"
    session.job_error = None
    session.report_progress("done", "")
    return get_results(session_id)


@router.get("/{session_id}/results", response_model=ResultsResponse)
def get_results(session_id: str) -> ResultsResponse:
    session = _get_session(session_id)
    if session.job_status != "done" or session.result is None:
        raise HTTPException(status_code=409, detail=f"no completed analysis yet (status: {session.job_status})")

    r = session.result
    craniometrics = None
    if r["craniometrics"] is not None:
        m = r["craniometrics"]
        # precomputed at analyze time, already in whatever frame
        # session.result_mesh is actually in (see pipeline.analyze_cranial) -
        # recomputing it live here would slice the wrong mesh at a Y that
        # only means anything in the sellion frame, once an alt_frontal_landmark
        # is in play.
        polygon = r["display_hc_polygon"]
        front_opt, occ_opt, lh_opt, rh_opt = r["display_bpd_ofd_points"]
        craniometrics = CraniometricsResponse(
            slice_height=m.slice_height,
            depth_mm=m.depth_mm,
            breadth_mm=m.breadth_mm,
            cephalic_index=m.cephalic_index,
            circumference_cm=m.circumference_cm,
            mesh_volume_cc=float(m.mesh_volume_cc),
            hc_slice_polygon=[LandmarkPoint(x=p[0], y=p[1], z=p[2]) for p in (polygon if polygon is not None else [])],
            front_opt=LandmarkPoint(x=front_opt[0], y=front_opt[1], z=front_opt[2]),
            occ_opt=LandmarkPoint(x=occ_opt[0], y=occ_opt[1], z=occ_opt[2]),
            lh_opt=LandmarkPoint(x=lh_opt[0], y=lh_opt[1], z=lh_opt[2]),
            rh_opt=LandmarkPoint(x=rh_opt[0], y=rh_opt[1], z=rh_opt[2]),
        )

    asymmetry = None
    # cranial sessions set both keys - display_asymmetry is the one
    # positioned for whichever frame result_mesh is currently in (see
    # pipeline.measure_cranial), same reasoning as display_frontal_bossing
    # above. facial sessions never set it (only one frame ever exists
    # there), so this falls back to the plain "asymmetry" key for them.
    asym = r["display_asymmetry"] if "display_asymmetry" in r else r.get("asymmetry")
    if asym is not None:
        asymmetry = AsymmetryResponse(
            mean_asymmetry_index=asym.mean_asymmetry_index,
            heatmap=asym.heatmap.tolist(),
        )

    metopic = None
    if r.get("metopic") is not None:
        mp = r["metopic"]
        metopic = MetopicResponse(
            slice_height=session.hc_slice_height,
            contour=[Point2D(x=p[0], z=p[1]) for p in mp.contour],
            arc_length=mp.arc_length.tolist(),
            normalized_arc_length=mp.normalized_arc_length.tolist(),
            midline_u=mp.midline_u,
            parabola_a=mp.parabola_a,
            parabola_c=mp.parabola_c,
            deviation_profile=mp.deviation_profile.tolist(),
            gradient_profile=mp.gradient_profile.tolist(),
            curvature_profile=mp.curvature_profile.tolist(),
            frontal_angle_deg=mp.frontal_angle_deg,
            frontal_angle_points=[Point2D(x=p[0], z=p[1]) for p in mp.frontal_angle_points],
            forehead_width_mm=mp.forehead_width_mm,
            midline_curvature_concentration=mp.midline_curvature_concentration,
            midline_max_curvature=mp.midline_max_curvature,
            midline_max_curvature_position=mp.midline_max_curvature_position,
            ridge_protrusion_mm=mp.ridge_protrusion_mm,
            ridge_protrusion_position=mp.ridge_protrusion_position,
            ridge_area_mm2=mp.ridge_area_mm2,
            ridge_area_normalized=mp.ridge_area_normalized,
            left_temporal_hollowing=mp.left_temporal_hollowing,
            right_temporal_hollowing=mp.right_temporal_hollowing,
            mean_temporal_hollowing=mp.mean_temporal_hollowing,
            left_max_temporal_depth_mm=mp.left_max_temporal_depth_mm,
            right_max_temporal_depth_mm=mp.right_max_temporal_depth_mm,
            parabolic_deviation_index=mp.parabolic_deviation_index,
            central_window=mp.central_window,
            left_temporal_window=mp.left_temporal_window,
            right_temporal_window=mp.right_temporal_window,
        )

    frontal_bossing = None
    # cranial sessions always set BOTH keys - display_frontal_bossing is the
    # one actually positioned/angled for whichever frame result_mesh is
    # currently in (see pipeline.measure_cranial), which is what the live
    # viewer overlay and this numeric readout should both reflect. facial
    # sessions never set it at all (only one frame ever exists there), so
    # this falls back to the plain "frontal_bossing" key for them.
    fb = r["display_frontal_bossing"] if "display_frontal_bossing" in r else r.get("frontal_bossing")
    if fb is not None:
        frontal_bossing = FrontalBossingResponse(
            angle_deg=fb.angle_deg,
            sellion=LandmarkPoint(x=fb.sellion[0], y=fb.sellion[1], z=fb.sellion[2]),
            frontal_point=LandmarkPoint(x=fb.frontal_point[0], y=fb.frontal_point[1], z=fb.frontal_point[2]),
            profile=[LandmarkPoint(x=p[0], y=p[1], z=p[2]) for p in fb.profile],
            horizontal=LandmarkPoint(x=fb.horizontal[0], y=fb.horizontal[1], z=fb.horizontal[2]),
        )

    return ResultsResponse(
        landmarks=[LandmarkPoint(x=p[0], y=p[1], z=p[2]) for p in r["landmarks"]],
        vertex_count=len(session.result_mesh.vertices),
        craniometrics=craniometrics,
        asymmetry=asymmetry,
        metopic=metopic,
        frontal_bossing=frontal_bossing,
        used_alt_frontal=r["used_alt_frontal"],
        scan_quality=ScanQualityResponse(**session.scan_quality) if session.scan_quality else None,
    )


@router.get("/{session_id}/mesh/nicp-preview")
def get_nicp_preview_mesh(session_id: str):
    """the current in-progress NICP fit's deformed template, as GLB - polled
    by the frontend while a "fit template" job is running, for a live view
    of the template converging onto the mesh. has to come before
    /{session_id}/mesh/{stage} below, or that route's {stage} would swallow
    "nicp-preview" first."""
    session = _get_session(session_id)
    if session.nicp_preview_mesh is None:
        raise HTTPException(status_code=409, detail="no nicp fit in progress")
    glb_bytes = mesh_to_glb(session.nicp_preview_mesh)
    return Response(content=glb_bytes, media_type="model/gltf-binary")


@router.get("/{session_id}/mesh/nicp-result")
def get_nicp_result_mesh(session_id: str):
    """the finished template-topology mesh from the last completed "fit
    template" - the same thing that becomes the third _rg_{C|F}N.ply file
    on save (see Session.nicp_result_mesh). doesn't touch result_mesh/
    craniometrics, so this is the only way to fetch the fitted mesh
    directly without a full save/export. has to come before
    /{session_id}/mesh/{stage} below, same reasoning as nicp-preview."""
    session = _get_session(session_id)
    if session.nicp_result_mesh is None:
        raise HTTPException(status_code=409, detail="no completed template fit yet -- run /run with nicp first")
    glb_bytes = mesh_to_glb(session.nicp_result_mesh)
    return Response(content=glb_bytes, media_type="model/gltf-binary")


@router.post("/{session_id}/freeze-nicp", response_model=UploadResponse)
def freeze_nicp_result(session_id: str) -> UploadResponse:
    """copies the finished template fit into a session of its own, for the
    Longitudinal workspace to hold on to. a staged timepoint used to point
    straight at the patient session's live nicp_result_mesh, so anything
    done to that session afterwards - re-running the pipeline (which clears
    the fit), fitting again, switching it to the other target, closing it
    for the next upload - silently changed or emptied the timepoint. the
    copy is template-sized, so holding it costs very little."""
    session = _get_session(session_id)
    if session.nicp_result_mesh is None:
        raise HTTPException(status_code=409, detail="no completed template fit yet -- run /run with nicp first")
    fitted = session.nicp_result_mesh.copy()
    frozen = store.create(fitted, original_filename=session.original_filename, source_dir=session.source_dir)
    frozen.result_mesh = fitted
    frozen.nicp_result_mesh = fitted
    frozen.last_nicp_config = session.last_nicp_config
    frozen.active_target = session.active_target
    return UploadResponse(session_id=frozen.id, vertex_count=len(fitted.vertices), face_count=len(fitted.faces))


@router.get("/{session_id}/mesh/{stage}")
def export_mesh(session_id: str, stage: str):
    session = _get_session(session_id)
    if stage == "original":
        mesh = session.view_mesh
    elif stage == "registered":
        if session.registered_mesh is None:
            raise HTTPException(status_code=409, detail="no registered mesh yet -- run /align first")
        mesh = session.registered_mesh
    elif stage == "clipped":
        if session.clipped_mesh is None:
            raise HTTPException(status_code=409, detail="no clipped mesh yet -- run /clip first")
        mesh = session.clipped_mesh
    elif stage == "result":
        if session.result_mesh is None:
            raise HTTPException(status_code=409, detail="no result mesh yet -- run /run first")
        mesh = session.result_mesh
    else:
        raise HTTPException(status_code=400, detail="stage must be 'original', 'registered', 'clipped', or 'result'")

    glb_bytes = mesh_to_glb(mesh)
    return Response(content=glb_bytes, media_type="model/gltf-binary")


def _config_with_nicp(config: dict, session: Session) -> dict:
    """adds an explicit "nicp" entry to a config dict on its way into a JSON
    report's settings block / an Excel row's settings columns (see
    api/results_bundle.py's _metrics_row) - None when no template fit ran
    for the currently saved/exported result, otherwise the NicpConfig that
    produced session.nicp_result_mesh (see Session.last_nicp_config).
    request.model_dump()/clip_request.model_dump() never carry this on
    their own since NICP is a /run-stage option (api.schemas.RunRequest),
    not part of the /align or /clip request those dumps come from."""
    config = dict(config)
    config["nicp"] = session.last_nicp_config.model_dump() if session.last_nicp_config is not None else None
    config["protrusions_removed"] = session.protrusions_removed
    return config


def _apply_export_selection(
    craniometrics, asymmetry, metopic, frontal_bossing,
    *, include_measurements: bool, include_asymmetry: bool,
):
    """None-outs whichever groups the "export analysis" checkboxes (see
    App.jsx's AnalysisPanel - "measurements"/"asymmetry"/"meshes", default
    all ticked) left unticked. _build_analysis_files/_report_pdf/
    _metrics_row already treat a None group as "doesn't apply to this
    session" and skip it everywhere (that's how a cranial session already
    omits metopic, a session with no NICP fit omits that, etc) - this is
    the only place that needs to know about the checkboxes at all, by
    reusing that exact same mechanism. "measurements" covers craniometrics,
    metopic, and frontal_bossing together - the panel doesn't expose those
    as 3 separate checkboxes, just one "measurements" bucket alongside the
    separate "asymmetry" one. "meshes" isn't handled here since it's not a
    result group at all - see include_meshes on write_analysis_to_folder/
    build_analysis_bundle instead."""
    if not include_measurements:
        craniometrics, metopic, frontal_bossing = None, None, None
    if not include_asymmetry:
        asymmetry = None
    return craniometrics, asymmetry, metopic, frontal_bossing


def _export_selection_query_params(
    include_measurements: bool = Query(default=True),
    include_asymmetry: bool = Query(default=True),
    include_meshes: bool = Query(default=True),
) -> dict[str, bool]:
    """the SaveRequest include_measurements/include_asymmetry/include_meshes
    fields as GET query params - same reasoning as _metadata_query_params
    just above, for the same reason (bundle/analysis is a GET, can't carry
    a JSON body)."""
    return {
        "include_measurements": include_measurements,
        "include_asymmetry": include_asymmetry,
        "include_meshes": include_meshes,
    }


def _metadata_query_params(
    file_name: str = Query(default=""),
    file_path: str = Query(default=""),
    patient_id: str = Query(default=""),
    date_of_birth: str = Query(default=""),
    diagnosis: str = Query(default=""),
    sex: str = Query(default=""),
    date_imaging: str = Query(default=""),
    age_imaging: str = Query(default=""),
    image_timing: str = Query(default=""),
    surgical_status: str = Query(default=""),
    treatment: str = Query(default=""),
    date_of_intervention: str = Query(default=""),
    age_intervention_months: str = Query(default=""),
    free_variable: str = Query(default=""),
) -> dict[str, str]:
    """the PatientMetadata fields as GET query params - used by the
    bundle/bundle/analysis (zip download) endpoints below, which can't
    carry a JSON body the way the save/save-analysis (POST) endpoints do.
    the frontend's sidebar metadata form sends these on the browser-
    download fallback path (see App.jsx's handleExportAnalysis)."""
    return {
        "file_name": file_name,
        "file_path": file_path,
        "patient_id": patient_id,
        "date_of_birth": date_of_birth,
        "diagnosis": diagnosis,
        "sex": sex,
        "date_imaging": date_imaging,
        "age_imaging": age_imaging,
        "image_timing": image_timing,
        "surgical_status": surgical_status,
        "treatment": treatment,
        "date_of_intervention": date_of_intervention,
        "age_intervention_months": age_intervention_months,
        "free_variable": free_variable,
    }


@router.get("/{session_id}/bundle")
def download_results_bundle(session_id: str, metadata: dict[str, str] = Depends(_metadata_query_params)):
    session = _get_session(session_id)
    if session.job_status != "done" or session.result is None or session.aligned_mesh is None:
        raise HTTPException(status_code=409, detail=f"no completed analysis yet (status: {session.job_status})")

    r = session.result
    request: AnalyzeRequest = r["request"]
    config = _config_with_nicp(request.model_dump(), session)
    folder_name = zip_download_name(session.original_filename, request.target, config)

    zip_bytes = build_results_bundle(
        original_filename=session.original_filename,
        registered_mesh=session.aligned_mesh,
        final_mesh=session.result_mesh,
        landmarks=r["landmarks"],
        target=request.target,
        craniometrics=r["craniometrics"],
        asymmetry=r["asymmetry"],
        config=config,
        sellion_mesh=session.sellion_result_mesh,
        sellion_landmarks=r["sellion_landmarks"],
        nicp_mesh=session.nicp_result_mesh,
        metopic=r.get("metopic"),
        frontal_bossing=r.get("frontal_bossing"),
        metadata=metadata,
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{folder_name}.zip"'},
    )


def _resolve_dest_dir(session: Session, save_request: SaveRequest) -> Path:
    """picks the real folder a /save* endpoint writes into: the explicit
    override from a native folder-picker dialog (see desktop/app.py's
    pick_folder) if the caller gave one, else the folder the session's
    mesh was originally opened from. 400s if neither is available - only a
    session opened via open_mesh_from_paths (desktop app, native file
    picker) has a real source folder, since that's the only case where we
    actually know a real filesystem path at all. the frontend falls back
    to the zip download (/bundle*) when this happens."""
    dest_dir = Path(save_request.dest_dir) if save_request.dest_dir else session.source_dir
    if dest_dir is None:
        raise HTTPException(
            status_code=400,
            detail="this session wasn't opened from a real file path, nowhere to save to - use the bundle download instead",
        )
    if not dest_dir.is_dir():
        raise HTTPException(status_code=400, detail=f"not a real folder: {dest_dir}")
    return dest_dir


@router.post("/{session_id}/save", response_model=SaveResultsResponse)
def save_results_to_source_folder(session_id: str, save_request: SaveRequest = SaveRequest()) -> SaveResultsResponse:
    """writes results straight into a CP_{stem}_{C|F}_{3|4}[_CoM]/ folder
    inside the destination folder (see results_bundle.results_folder_name
    and _resolve_dest_dir above)."""
    session = _get_session(session_id)
    dest_dir = _resolve_dest_dir(session, save_request)
    if session.job_status != "done" or session.result is None or session.aligned_mesh is None:
        raise HTTPException(status_code=409, detail=f"no completed analysis yet (status: {session.job_status})")

    r = session.result
    request: AnalyzeRequest = r["request"]

    results_dir = write_results_to_folder(
        dest_dir=dest_dir,
        original_filename=session.original_filename,
        registered_mesh=session.aligned_mesh,
        final_mesh=session.result_mesh,
        landmarks=r["landmarks"],
        target=request.target,
        craniometrics=r["craniometrics"],
        asymmetry=r["asymmetry"],
        config=_config_with_nicp(request.model_dump(), session),
        sellion_mesh=session.sellion_result_mesh,
        sellion_landmarks=r["sellion_landmarks"],
        nicp_mesh=session.nicp_result_mesh,
        metopic=r.get("metopic"),
        frontal_bossing=r.get("frontal_bossing"),
        metadata=save_request.metadata.model_dump(),
        cohort_xlsx_path=Path(save_request.cohort_xlsx_path) if save_request.cohort_xlsx_path else None,
    )
    return SaveResultsResponse(saved_to=str(results_dir))


def _require_completed_run(session: Session) -> ClipRequest:
    """the "meshes" endpoints (save/bundle) only need a completed /run, not
    a full analyze - see Session.result_mesh/aligned_mesh/last_clip_config
    (all three are set together, by /clip then /run, well before
    session.result's craniometrics/asymmetry exist for a target that
    doesn't compute one of them). returns the ClipRequest that produced the
    current result, since it already carries target/alt_frontal_landmark/
    com_translation - everything results_folder_name and the mesh writer
    need, without touching session.result at all."""
    if session.result_mesh is None or session.aligned_mesh is None or session.last_clip_config is None:
        raise HTTPException(status_code=409, detail="no completed run yet -- run /run first")
    return session.last_clip_config


def _resolve_meshes_save_config(session: Session, com_translation: bool | None = None) -> tuple[str, dict]:
    """target + a results_folder_name-shaped config for /save/meshes -
    from the real ClipRequest a completed /clip (then /run) produced when
    one exists (unchanged from before), else built from what /align alone
    already knows (session.active_target, session.used_alt_frontal - see
    start_align, which now sets both), for a save triggered right after
    /align with no /clip/run yet. com_translation hasn't been ACTED on at
    that point - it's a /clip-time option, chosen further down the
    Preprocessing panel than the Align button - but the caller has it on
    screen and passes it (SaveRequest.com_translation), so the pre-clip
    save still names the same folder the later /clip+/run save will use
    and the two add to one folder rather than ending up as siblings. a
    caller that doesn't say falls back to True, the default this app's
    frontend state and ClipRequest itself both already start on."""
    removed = session.protrusions_removed
    if session.last_clip_config is not None:
        return session.last_clip_config.target, session.last_clip_config.model_dump() | {
            "protrusions_removed": removed,
            "scan_quality": session.scan_quality,
        }
    return session.active_target, {
        "protrusions_removed": removed,
        "alt_frontal_landmark": session.used_alt_frontal,
        "com_translation": True if com_translation is None else com_translation,
    }


@router.get("/{session_id}/bundle/meshes")
def download_meshes_bundle(session_id: str):
    session = _get_session(session_id)
    clip_request = _require_completed_run(session)
    config = clip_request.model_dump()
    folder_name = zip_download_name(session.original_filename, clip_request.target, config)

    zip_bytes = build_meshes_bundle(
        original_filename=session.original_filename,
        registered_mesh=session.aligned_mesh,
        final_mesh=session.result_mesh,
        target=clip_request.target,
        config=config,
        nicp_mesh=session.nicp_result_mesh,
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{folder_name}.zip"'},
    )


@router.post("/{session_id}/save/meshes", response_model=SaveResultsResponse)
def save_meshes_to_source_folder(session_id: str, save_request: SaveRequest = SaveRequest()) -> SaveResultsResponse:
    """writes whatever mesh files are ready into a CP_{stem}[_4][_CoM]/
    folder inside the destination folder - just _rg.ply and its landmark
    record right after /align alone, then the region's own subfolder with
    _rg_{C|F}.ply (and _rg_{C|F}N.ply once a NICP fit exists too) once
    /clip+/run have also completed, into that same patient folder (see
    _resolve_meshes_save_config/write_meshes_to_folder).
    the lighter-weight save that doesn't need a full craniometrics/asymmetry
    pass (see /save for "everything, including the analysis report").
    desktop-only, same as /save - the frontend's own caller (App.jsx's
    autoSaveMeshes) just no-ops on a 400 rather than falling back to
    /bundle/meshes, since it's auto-triggered after every Align/Run/NICP fit
    and a forced browser download on every one would be a surprising side
    effect; /bundle/meshes stays available as a plain zip download (still
    needing a completed /run - see _require_completed_run) for any caller
    that does want just the mesh files in browser mode."""
    session = _get_session(session_id)
    dest_dir = _resolve_dest_dir(session, save_request)
    if session.aligned_mesh is None:
        raise HTTPException(status_code=409, detail="align the mesh first")
    target, config = _resolve_meshes_save_config(session, save_request.com_translation)

    results_dir = write_meshes_to_folder(
        dest_dir=dest_dir,
        original_filename=session.original_filename,
        registered_mesh=session.aligned_mesh,
        final_mesh=session.result_mesh,
        target=target,
        config=config,
        nicp_mesh=session.nicp_result_mesh,
        source_landmarks=session.source_landmarks,
        # the DISPLAY-frame landmarks, matching the frame aligned_mesh (the
        # _rg.ply written beside them) is posed in - see _pure_align.
        registered_landmarks=session.registered_landmarks,
        source_alt_frontal_landmark=session.source_alt_frontal_landmark,
        used_alt_frontal=session.used_alt_frontal,
        # the real setting when a clip has actually run, false otherwise -
        # never the folder-naming guess above.
        com_translation=bool(getattr(session.last_clip_config, "com_translation", False))
        if session.last_clip_config is not None
        else False,
    )
    return SaveResultsResponse(saved_to=str(results_dir))


@router.get("/{session_id}/bundle/analysis")
def download_analysis_bundle(
    session_id: str,
    metadata: dict[str, str] = Depends(_metadata_query_params),
    export_selection: dict[str, bool] = Depends(_export_selection_query_params),
):
    session = _get_session(session_id)
    if session.job_status != "done" or session.result is None or session.aligned_mesh is None:
        raise HTTPException(status_code=409, detail=f"no completed analysis yet (status: {session.job_status})")

    r = session.result
    request: AnalyzeRequest = r["request"]
    config = _config_with_nicp(request.model_dump(), session)
    folder_name = zip_download_name(session.original_filename, request.target, config)
    craniometrics, asymmetry, metopic, frontal_bossing = _apply_export_selection(
        r["craniometrics"], r["asymmetry"], r.get("metopic"), r.get("frontal_bossing"),
        include_measurements=export_selection["include_measurements"],
        include_asymmetry=export_selection["include_asymmetry"],
    )

    zip_bytes = build_analysis_bundle(
        original_filename=session.original_filename,
        registered_mesh=session.aligned_mesh,
        final_mesh=session.result_mesh,
        landmarks=r["landmarks"],
        target=request.target,
        craniometrics=craniometrics,
        asymmetry=asymmetry,
        config=config,
        sellion_mesh=session.sellion_result_mesh,
        sellion_landmarks=r["sellion_landmarks"],
        nicp_mesh=session.nicp_result_mesh,
        metopic=metopic,
        frontal_bossing=frontal_bossing,
        metadata=metadata,
        include_meshes=export_selection["include_meshes"],
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{folder_name}.zip"'},
    )


@router.post("/{session_id}/save/cohort", response_model=SaveResultsResponse)
def save_to_cohort(session_id: str, save_request: SaveRequest) -> SaveResultsResponse:
    """just the cohort row (and the template fit, into the cohort's meshes
    folder) - what the browser version does next to its zip download. see
    results_bundle.add_to_cohort"""
    session = _get_session(session_id)
    if not save_request.cohort_xlsx_path:
        raise HTTPException(status_code=400, detail="no cohort file given")
    if session.job_status != "done" or session.result is None:
        raise HTTPException(status_code=409, detail=f"no completed analysis yet (status: {session.job_status})")

    r = session.result
    request: AnalyzeRequest = r["request"]
    craniometrics, asymmetry, metopic, frontal_bossing = _apply_export_selection(
        r["craniometrics"], r["asymmetry"], r.get("metopic"), r.get("frontal_bossing"),
        include_measurements=save_request.include_measurements,
        include_asymmetry=save_request.include_asymmetry,
    )
    cohort_path = Path(save_request.cohort_xlsx_path)
    add_to_cohort(
        cohort_path,
        original_filename=session.original_filename,
        target=request.target,
        craniometrics=craniometrics,
        asymmetry=asymmetry,
        config=_config_with_nicp(request.model_dump(), session),
        nicp_mesh=session.nicp_result_mesh,
        metopic=metopic,
        frontal_bossing=frontal_bossing,
        metadata=save_request.metadata.model_dump(),
    )
    return SaveResultsResponse(saved_to=str(cohort_path))


@router.post("/{session_id}/save/analysis", response_model=SaveResultsResponse)
def save_analysis_to_source_folder(session_id: str, save_request: SaveRequest = SaveRequest()) -> SaveResultsResponse:
    """writes the report/figures into a
    CP_{stem}_{C|F}_{3|4}[_CoM]/analysis/ subfolder inside the destination
    folder, creating the mesh folder (and its mesh files) first if it
    doesn't exist yet - see results_bundle.write_analysis_to_folder, and
    the behavior it implements: exporting analysis before ever separately
    saving meshes should still produce the meshes, not just the report. desktop-only, same as /save - the frontend falls back
    to /bundle/analysis when this 400s."""
    session = _get_session(session_id)
    dest_dir = _resolve_dest_dir(session, save_request)
    if session.job_status != "done" or session.result is None or session.aligned_mesh is None:
        raise HTTPException(status_code=409, detail=f"no completed analysis yet (status: {session.job_status})")

    r = session.result
    request: AnalyzeRequest = r["request"]
    craniometrics, asymmetry, metopic, frontal_bossing = _apply_export_selection(
        r["craniometrics"], r["asymmetry"], r.get("metopic"), r.get("frontal_bossing"),
        include_measurements=save_request.include_measurements,
        include_asymmetry=save_request.include_asymmetry,
    )

    analysis_dir = write_analysis_to_folder(
        dest_dir=dest_dir,
        original_filename=session.original_filename,
        registered_mesh=session.aligned_mesh,
        final_mesh=session.result_mesh,
        landmarks=r["landmarks"],
        target=request.target,
        craniometrics=craniometrics,
        asymmetry=asymmetry,
        config=_config_with_nicp(request.model_dump(), session),
        sellion_mesh=session.sellion_result_mesh,
        sellion_landmarks=r["sellion_landmarks"],
        nicp_mesh=session.nicp_result_mesh,
        metopic=metopic,
        frontal_bossing=frontal_bossing,
        metadata=save_request.metadata.model_dump(),
        cohort_xlsx_path=Path(save_request.cohort_xlsx_path) if save_request.cohort_xlsx_path else None,
        include_meshes=save_request.include_meshes,
    )
    return SaveResultsResponse(saved_to=str(analysis_dir))
