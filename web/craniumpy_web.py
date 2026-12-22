"""the FastAPI backend, run inside the browser (Pyodide) instead of uvicorn.

the frontend's /api/* requests never leave the page: the service worker
(web/sw.js) hands them to the Pyodide worker, which calls the ASGI app
below directly. same routers as api/main.py, minus the static files.

Pyodide has no threads and no subprocesses, so the few places that use
them are swapped for in-place versions before the api is imported.
"""

from __future__ import annotations

import gc
import sys
import types
from concurrent.futures import Future
from urllib.parse import unquote

import numpy as np


def _no_threads() -> None:
    import anyio.to_thread
    import starlette.concurrency

    async def run_sync(func, *args, abandon_on_cancel=False, cancellable=None, limiter=None):
        return func(*args)

    async def run_in_threadpool(func, *args, **kwargs):
        return func(*args, **kwargs)

    anyio.to_thread.run_sync = run_sync
    starlette.concurrency.run_in_threadpool = run_in_threadpool


class _Now:
    """runs a job right away, in the request that starts it"""

    def submit(self, fn, *args, **kwargs) -> Future:
        future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as exc:  # noqa: BLE001 - same as a thread pool: the error lives in the future
            future.set_exception(exc)
        return future


class _Never:
    """a background prefetch can't run in the background here: hand back a
    future that's never started, so the clip cancels it and builds the
    repair itself (see Session.cached_repair)"""

    def submit(self, fn, *args, **kwargs) -> Future:
        return Future()


class _Boxes:
    """rtree.index.Index for trimesh's ray queries, a plain scan over the boxes"""

    def __init__(self, stream=None, properties=None, **kwargs):
        boxes = [box for _, box, _ in stream] if stream is not None else []
        self.boxes = np.asarray(boxes, dtype=float).reshape(-1, 6)
        lo, hi = self.boxes[:, :3], self.boxes[:, 3:]
        self.bounds = np.r_[lo.min(axis=0), hi.max(axis=0)].tolist() if len(self.boxes) else [0.0] * 6

    def intersection(self, box, objects=False):
        box = np.asarray(box, dtype=float)
        lo, hi = self.boxes[:, :3], self.boxes[:, 3:]
        return np.nonzero(np.all(lo <= box[3:], axis=1) & np.all(hi >= box[:3], axis=1))[0].tolist()


def _rtree() -> None:
    module = types.ModuleType("rtree")
    module.index = types.SimpleNamespace(Index=_Boxes, Property=lambda **kwargs: types.SimpleNamespace(**kwargs))
    sys.modules["rtree"] = module
    sys.modules["rtree.index"] = module.index


def _proximity() -> None:
    """anything inside trimesh that still asks for a closest point gets the
    rtree-free one craniumpy_core uses itself"""
    import trimesh

    from craniumpy_core.proximity import closest_point

    trimesh.proximity.closest_point = closest_point


def _log_errors() -> None:
    """the routers turn errors into a short message for the page - print
    the whole traceback to the browser console as well"""
    import traceback

    from fastapi import HTTPException

    original = HTTPException.__init__

    def __init__(self, *args, **kwargs):
        if sys.exc_info()[0] is not None:
            traceback.print_exc()
        original(self, *args, **kwargs)

    HTTPException.__init__ = __init__


def _memory_mb() -> int:
    """size of the WebAssembly memory - it only grows, so this is the peak"""
    try:
        import pyodide_js

        return pyodide_js._module.HEAP8.length // 2**20
    except Exception:  # noqa: BLE001 - only informative
        return -1


def _trace() -> None:
    """with ?trace in the address: the memory after every pipeline step, in
    the browser console - for finding what a large scan runs out of memory on"""
    import time

    from api import repair_worker
    from craniumpy_core import asymmetry, clipping, io, pipeline, remesh

    def wrap(module, name):
        function = getattr(module, name)

        def traced(*args, **kwargs):
            start = time.time()
            try:
                return function(*args, **kwargs)
            finally:
                print(f"trace {module.__name__.split('.')[-1]}.{name}: {time.time() - start:.1f} s, {_memory_mb()} MB")

        setattr(module, name, traced)

    for module, names in (
        (pipeline, ["register", "region_crop", "rough_bounding_clip", "harmonize", "scan_quality", "clip_region"]),
        (remesh, ["light_copy", "repair_scan", "keep_largest_component", "keep_component_at", "clean_boundary"]),
        (clipping, ["facial_clip", "cranial_clip", "clean_boundary", "keep_component_at"]),
        (repair_worker, ["repair", "_repair_arrays"]),
        (asymmetry, ["calculate_asymmetry"]),
        (io, ["read_plain_obj"]),
    ):
        for name in names:
            if hasattr(module, name):
                wrap(module, name)


_uploaded: list[tuple[str, bytearray]] = []


def room(size: int, name: str | None = None) -> bytearray:
    """an empty buffer the page writes request bytes into (see pyWorker.js).
    with a name it's an uploaded file, kept for open_files"""
    data = bytearray(size)
    if name is not None:
        _uploaded.append((str(name), data))
    return data


class _ReadOnce:
    """an uploaded file for UploadFile: hands its bytes over on the first
    read and lets go of them, so a big scan isn't held twice"""

    def __init__(self, data: bytearray):
        self.data = data

    def read(self, size: int = -1) -> bytes:
        data, self.data = self.data, bytearray()
        return bytes(data)

    def close(self) -> None:
        self.data = bytearray()


# the page's side of a running job. a job runs inside the request that
# starts it, so nothing else gets through to python until it's done - the
# status and the live template fit are sent out as they change instead, and
# the page answers those polls itself (see engine.js)
_live = None


def set_live(fn) -> None:
    global _live
    _live = fn


def _publish(path: str, status: int, media: str, body: bytes) -> None:
    if _live is not None:
        _live("put", path, status, media, body)


def _live_session(sessions) -> None:
    from api.routers.mesh import get_status
    from craniumpy_core.io import mesh_to_glb

    def status(session):
        if session.job_status == "running":
            body = get_status(session.id).model_dump_json().encode()
            _publish(f"/api/sessions/{session.id}/status", 200, "application/json", body)

    report_progress = sessions.Session.report_progress

    def report_progress_live(self, *args, **kwargs):
        report_progress(self, *args, **kwargs)
        status(self)

    setattr_plain = sessions.Session.__setattr__

    def setattr_live(self, name, value):
        setattr_plain(self, name, value)
        if name != "nicp_preview_mesh" or getattr(self, "job_status", None) != "running":
            return
        path = f"/api/sessions/{self.id}/mesh/nicp-preview"
        if value is None:
            _publish(path, 409, "application/json", b'{"detail": "no nicp fit in progress"}')
        else:
            _publish(path, 200, "model/gltf-binary", mesh_to_glb(value))

    sessions.Session.report_progress = report_progress_live
    sessions.Session.__setattr__ = setattr_live


def make_app():
    _no_threads()
    _rtree()
    _proximity()
    _log_errors()
    import os

    if os.environ.get("CRANIUMPY_TRACE"):
        _trace()

    from fastapi import FastAPI

    from api import repair_worker, sessions
    from api.routers.cohort import router as cohort_router
    from api.routers.facial import router as facial_router
    from api.routers.longitudinal import router as longitudinal_router
    from api.routers.mesh import router as mesh_router
    from api.routers.mesh import templates_router
    from craniumpy_core import __version__

    run_job = sessions.SessionStore.run_job

    def run_job_logged(self, session, fn):
        def logged():
            try:
                return fn()
            except Exception:
                import traceback

                traceback.print_exc()
                raise
            finally:
                if _live is not None:
                    _live("end")

        return run_job(self, session, logged)

    sessions.SessionStore.run_job = run_job_logged

    # trimesh meshes hold reference cycles, which python only frees when its
    # cycle collector runs - rarely, by its own count of objects, never by
    # size. a few full-resolution meshes waiting for it are enough to run a
    # tab out of memory, so collect between the steps of a job
    report_progress = sessions.Session.report_progress

    def report_progress_collected(self, stage, *args, **kwargs):
        if stage != (getattr(self, "progress", None) or {}).get("stage"):
            gc.collect()
        return report_progress(self, stage, *args, **kwargs)

    sessions.Session.report_progress = report_progress_collected
    _live_session(sessions)
    sessions._executor = _Now()
    sessions._repair_executor = _Never()
    repair_worker._get_pool = lambda: None

    app = FastAPI(title=f"CraniumPy v{__version__}")

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "mode": "browser", "memory_mb": str(_memory_mb())}

    for router in (mesh_router, templates_router, cohort_router, longitudinal_router, facial_router):
        app.include_router(router)
    return app


app = None


async def open_files() -> tuple[int, list, bytes]:
    """POST /api/sessions, with the files already taken out of the form by
    the worker - a scan of a few hundred MB then lands in memory once,
    instead of once as the request, once in the form parser's temporary
    file and once more as it's read back"""
    global app
    if app is None:
        app = make_app()
    import json

    from fastapi import HTTPException
    from starlette.datastructures import UploadFile

    from api.routers.mesh import upload_mesh

    uploads = [UploadFile(_ReadOnce(data), filename=name) for name, data in _uploaded]
    _uploaded.clear()
    headers = [("content-type", "application/json")]
    try:
        response = await upload_mesh(uploads)
    except HTTPException as exc:
        return exc.status_code, headers, json.dumps({"detail": exc.detail}).encode()
    finally:
        uploads.clear()
        gc.collect()
    return 200, headers, response.model_dump_json().encode()


async def handle(method: str, path: str, query: str, headers: list, body) -> tuple[int, list, bytes]:
    """one request through the ASGI app, as (status, headers, body)"""
    global app
    if app is None:
        app = make_app()
    data = bytes(body) if isinstance(body, bytearray) else b""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": unquote(path),
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": [(str(k).lower().encode("latin-1"), str(v).encode("latin-1")) for k, v in headers],
        "client": ("127.0.0.1", 0),
        "server": ("localhost", 80),
    }
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": data, "more_body": False}

    response = {"status": 500, "headers": [], "body": []}

    async def send(message):
        if message["type"] == "http.response.start":
            response["status"] = message["status"]
            response["headers"] = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in message.get("headers", [])]
        elif message["type"] == "http.response.body":
            response["body"].append(message.get("body", b""))

    await app(scope, receive, send)
    gc.collect()
    return response["status"], response["headers"], b"".join(response["body"])
