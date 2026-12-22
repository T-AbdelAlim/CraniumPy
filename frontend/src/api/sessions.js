// centralizes session-related fetch calls so components extend this module
// instead of scattering fetch() through them.

export async function uploadSession(files) {
  const formData = new FormData();
  for (const f of files) formData.append("files", f);
  const response = await fetch("/api/sessions", { method: "POST", body: formData });
  if (!response.ok) throw new Error(await response.text());
  const data = await response.json();
  return {
    sessionId: data.session_id,
    vertexCount: data.vertex_count,
    faceCount: data.face_count,
    registeredFrame: data.registered_frame ?? null,
    shownVertexCount: data.shown_vertex_count ?? null,
  };
}

// desktop: opens straight from real local paths (picked via lib/desktop.js's
// pickFileNative) instead of round-tripping bytes through a browser upload -
// remembers the containing folder on the session, so /save can write
// results back there without asking where (see api/routers/mesh.py's
// open_mesh_from_paths).
export async function openFromPaths(paths) {
  const response = await fetch("/api/sessions/from-paths", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths }),
  });
  if (!response.ok) throw new Error(await response.text());
  const data = await response.json();
  return {
    sessionId: data.session_id,
    vertexCount: data.vertex_count,
    faceCount: data.face_count,
    registeredFrame: data.registered_frame ?? null,
    shownVertexCount: data.shown_vertex_count ?? null,
  };
}

export function meshUrl(sessionId, stage = "original") {
  return `/api/sessions/${sessionId}/mesh/${stage}`;
}

// releases a session's server-side meshes once the frontend is done
// referencing it (a fresh upload replacing the current one, or leaving the
// Patients workspace) - see api/routers/mesh.py's close_session for why
// this matters (otherwise every opened patient's meshes stay resident for
// the rest of the process's life). fire-and-forget by design: the session
// is already gone from frontend state by the time this is called, so
// there's nothing useful to do with a failure here beyond not letting it
// surface as an unrelated-looking error.
export function closeSession(sessionId) {
  if (!sessionId) return;
  fetch(`/api/sessions/${sessionId}`, { method: "DELETE" }).catch(() => {});
}

export async function fetchShippedTemplates() {
  const response = await fetch("/api/templates");
  if (!response.ok) throw new Error(await response.text());
  return response.json(); // [{name, description}]
}

export function templateMeshUrl(name) {
  return `/api/templates/${name}/mesh`;
}

export function customTemplateMeshUrl(path) {
  return `/api/templates/custom/mesh?path=${encodeURIComponent(path)}`;
}

// browser-mode custom template - no real filesystem path to hand the
// server, so the file's bytes go up instead and come back as a GLB blob
// URL the viewer can load directly (see PreprocessingPanel's file input).
export async function uploadCustomTemplate(file) {
  const formData = new FormData();
  formData.append("files", file);
  const response = await fetch("/api/templates/custom/upload", { method: "POST", body: formData });
  if (!response.ok) throw new Error(await response.text());
  const blob = await response.blob();
  return URL.createObjectURL(blob);
}

// automated landmarking on the uploaded scan - points come back in the
// scan's own (raw) coordinates, the same frame manual picks are stored in.
// {sellion, left_tragus, right_tragus, subnasale, scores, flags}
export async function detectLandmarks(sessionId) {
  const response = await fetch(`/api/sessions/${sessionId}/auto-landmarks`, { method: "POST" });
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}

// what sticks out of the cranial vault of the aligned scan, for the user to
// check. {areas: [{id, kind, area_cm2, height_mm, location, triangles}],
// missing_percent}, triangles in the frame of the mesh on screen.
export async function findProtrusions(sessionId) {
  return postProtrusions(sessionId, "");
}

export async function addProtrusion(sessionId, point, radius) {
  return postProtrusions(sessionId, "/add", { point, radius });
}

// no ids puts the scan back as it was uploaded. either way the mesh has to
// be aligned again afterwards.
export async function removeProtrusions(sessionId, ids) {
  return postProtrusions(sessionId, "/remove", { ids });
}

async function postProtrusions(sessionId, path, body) {
  const response = await fetch(`/api/sessions/${sessionId}/protrusions${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) {
    const text = await response.text();
    let detail;
    try {
      detail = JSON.parse(text).detail;
    } catch {
      detail = null;
    }
    throw new Error(typeof detail === "string" ? detail : text);
  }
  return response.json();
}

// landmarks here is the fixed-order array the API expects ([sellion,
// left_tragus, right_tragus] as {x,y,z} objects), not the name-keyed dict
// components work with - callers convert via activeLandmarkNames().map(...).
export async function startAlign(sessionId, { target, landmarks, altFrontalLandmark }) {
  const body = { target, landmarks };
  if (altFrontalLandmark) body.alt_frontal_landmark = altFrontalLandmark;
  const response = await fetch(`/api/sessions/${sessionId}/align`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(await response.text());
}

// swaps which target (cranium/face) the session's align/clip/run state
// describes - see api/sessions.py's Session.switch_active_target. restored
// tells the caller whether the backend actually had a snapshot for `target`
// (i.e. whether to reapply the matching frontend UI snapshot, or reset to
// blank) - the other three fields describe exactly what's now loaded on the
// backend, for picking the right mesh stage/URL to display without a
// separate /results round trip.
export async function switchTarget(sessionId, target) {
  const response = await fetch(`/api/sessions/${sessionId}/switch-target`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target }),
  });
  if (!response.ok) throw new Error(await response.text());
  const data = await response.json();
  return {
    restored: data.restored,
    alignSucceeded: data.align_succeeded,
    pipelineRan: data.pipeline_ran,
    hasNicpResult: data.has_nicp_result,
    usedAltFrontal: data.used_alt_frontal,
  };
}

export async function getRegisteredTransform(sessionId) {
  const response = await fetch(`/api/sessions/${sessionId}/registered-transform`);
  if (!response.ok) throw new Error(await response.text());
  return response.json(); // {rotation: 3x3 row-major, translation: [x,y,z]}
}

// the planes and spheres the clip would use for `target`, in the registered
// frame - computed by the same module the real clip uses, so the preview
// can't disagree with it. 409 until /align has run.
export async function getClipPreview(sessionId, target) {
  const response = await fetch(`/api/sessions/${sessionId}/clip-preview?target=${encodeURIComponent(target)}`);
  if (!response.ok) throw new Error(await response.text());
  return response.json(); // {target, planes: [...], spheres: [...]}
}

// register + repair + clip + boundary cleanup - the first of run-pipeline's
// two chained calls (see startRun below).
export async function startClip(
  sessionId,
  { target, landmarks, altFrontalLandmark, comTranslation, sphereCenterOffset, sphereRadius },
) {
  const body = { target, landmarks, com_translation: comTranslation, repair: true };
  if (altFrontalLandmark) body.alt_frontal_landmark = altFrontalLandmark;
  // omitted entirely when untouched, so the backend keeps its own tuned
  // trim sphere rather than being handed a round-tripped copy of it
  if (sphereCenterOffset) body.sphere_center_offset = sphereCenterOffset;
  if (sphereRadius) body.sphere_radius = sphereRadius;
  const response = await fetch(`/api/sessions/${sessionId}/clip`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(await response.text());
}

// resample (or nicp-fit, see nicp below) + measure, on whatever /clip
// already produced. nicp, when given, replaces the plain resample
// entirely - see api/schemas.py's NicpConfig for what each field means.
export async function startRun(sessionId, { nVertices, nicp }) {
  const body = { n_vertices: nVertices };
  if (nicp) {
    body.nicp = {
      template: nicp.template,
      custom_template_path: nicp.customTemplatePath,
      alpha_start: nicp.alphaStart,
      alpha_end: nicp.alphaEnd,
      alpha_steps: nicp.alphaSteps,
      gamma: nicp.gamma,
      dist_threshold: nicp.distThreshold,
      inner_iters: nicp.innerIters,
    };
  }
  const response = await fetch(`/api/sessions/${sessionId}/run`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(await response.text());
}

// desktop: writes just the two mesh files (_rg.ply / _rg_{C|F}.ply) next
// to the original mesh file, or into destDir if given (the "change save
// folder..." override - see api/schemas.py's SaveRequest). thrown errors
// carry a .status so a caller can tell "no real source path" (400, e.g. a
// plain browser session with nothing to write next to) apart from a real
// failure worth surfacing - see autoSaveMeshes in App.jsx, its only caller.
// comTranslation only matters for a save triggered before any clip has
// run: it's part of the patient folder's name, so telling the backend what
// the checkbox currently says keeps that early save and the later, fuller
// one in the same folder instead of two siblings.
export async function saveMeshes(sessionId, destDir, comTranslation) {
  const response = await fetch(`/api/sessions/${sessionId}/save/meshes`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ dest_dir: destDir || null, com_translation: comTranslation ?? null }),
  });
  if (!response.ok) {
    const error = new Error(await response.text());
    error.status = response.status;
    throw error;
  }
  return response.json(); // {saved_to}
}

// browser: zip-download url for just the two mesh files.
export function meshesBundleUrl(sessionId) {
  return `/api/sessions/${sessionId}/bundle/meshes`;
}

// craniometrics/asymmetry for the Analysis workspace - see
// api/schemas.py's ResultsResponse.
export async function getResults(sessionId) {
  const response = await fetch(`/api/sessions/${sessionId}/results`);
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}

// "skip preprocessing" - treats the uploaded mesh as already fully
// registered/clipped/NICP'd, no landmark picking or /align+/clip+/run
// needed (see api/routers/mesh.py's measure_registered). returns the exact
// same shape getResults does - every downstream analysis/export flow works
// unmodified from here on.
export async function measureRegistered(sessionId, target) {
  const response = await fetch(`/api/sessions/${sessionId}/measure-registered`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target }),
  });
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}

// desktop: writes the report/figures (including the summary spreadsheet
// and PDF report - see api/results_bundle._build_analysis_files) into the
// mesh folder's analysis/ subfolder, creating the mesh folder (and its
// mesh files) first if it doesn't exist yet - see
// api/results_bundle.write_analysis_to_folder. destDir/error-shape same as
// saveMeshes above. metadata is the sidebar form's patient/visit fields
// (see api/schemas.py's PatientMetadata); cohortXlsxPath, when set, also
// upserts this session's row into that external cohort file (see
// api/results_bundle._upsert_cohort_xlsx) - desktop-only, there's no
// browser equivalent (see analysisBundleUrl below).
// exportSelection is the "measurements"/"asymmetry"/"meshes" export
// checkboxes (see AnalysisPanel.jsx) - {measurements, asymmetry, meshes},
// each defaulting true when omitted so existing callers that don't pass one
// still get everything, same as before those checkboxes existed.
function exportSelectionFields(exportSelection) {
  const sel = exportSelection || {};
  return {
    include_measurements: sel.measurements ?? true,
    include_asymmetry: sel.asymmetry ?? true,
    include_meshes: sel.meshes ?? true,
  };
}

export async function saveAnalysis(sessionId, destDir, metadata, cohortXlsxPath, exportSelection) {
  const response = await fetch(`/api/sessions/${sessionId}/save/analysis`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      dest_dir: destDir || null,
      metadata: metadata || {},
      cohort_xlsx_path: cohortXlsxPath || null,
      ...exportSelectionFields(exportSelection),
    }),
  });
  if (!response.ok) {
    const error = new Error(await response.text());
    error.status = response.status;
    throw error;
  }
  return response.json(); // {saved_to}
}

// browser: this session's row into a cohort folder picked on this
// computer (the template fit goes into its meshes folder) - the zip
// download has nowhere to keep it. see lib/localFolder.js
export async function saveToCohort(sessionId, metadata, cohortXlsxPath, exportSelection) {
  const response = await fetch(`/api/sessions/${sessionId}/save/cohort`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      metadata: metadata || {},
      cohort_xlsx_path: cohortXlsxPath,
      ...exportSelectionFields(exportSelection),
    }),
  });
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}

// browser: zip-download url for the meshes plus a nested analysis/
// (summary spreadsheet + PDF report included, same as the desktop save
// above) - metadata rides along as query params since a GET download
// can't carry a JSON body. no cohort param here - a one-shot zip download
// has no persistent file to append a cohort row into.
export function analysisBundleUrl(sessionId, metadata, exportSelection) {
  const params = new URLSearchParams(metadata || {});
  for (const [key, value] of Object.entries(exportSelectionFields(exportSelection))) {
    params.set(key, String(value));
  }
  return `/api/sessions/${sessionId}/bundle/analysis?${params.toString()}`;
}

// polls /status until the job is done or errored, returning the final
// payload - written generically since /align, /clip, and /run all need the
// identical loop. onProgress(stage, detail, progress) fires on every tick,
// including the terminal one ("done" with an empty detail, or "error" with
// the error message as detail), so a caller can drive a live status line or
// progress bar from it. the 3rd arg is the raw {stage, detail, current,
// total} progress object (or null) - only "nicp" ticks populate
// current/total, for callers driving a numeric stiffness-step progress bar.
export async function pollStatus(sessionId, onProgress) {
  while (true) {
    const response = await fetch(`/api/sessions/${sessionId}/status`);
    const data = await response.json();
    if (data.status === "done") {
      onProgress?.("done", "", data.progress ?? null);
      return data;
    }
    if (data.status === "error") {
      onProgress?.("error", data.error, data.progress ?? null);
      return data;
    }
    if (data.progress) onProgress?.(data.progress.stage, data.progress.detail, data.progress);
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
}

// polled while a "fit template" job is running, for a live view of the
// template converging onto the mesh - 409s until the fit's done its first
// stiffness step.
export function nicpPreviewMeshUrl(sessionId) {
  return `/api/sessions/${sessionId}/mesh/nicp-preview`;
}

// the finished template-topology mesh from the last completed "fit
// template" - what the viewer switches to once a fit finishes, see
// App.jsx's handleFitTemplate.
// copies the finished template fit into a session of its own, for staging
// into Longitudinal - see api/routers/mesh.py's freeze_nicp_result for why
// a staged timepoint can't just point at the live patient session.
export async function freezeNicpResult(sessionId) {
  const response = await fetch(`/api/sessions/${sessionId}/freeze-nicp`, { method: "POST" });
  if (!response.ok) throw new Error(await response.text());
  const data = await response.json();
  return { sessionId: data.session_id };
}

export function nicpResultMeshUrl(sessionId) {
  return `/api/sessions/${sessionId}/mesh/nicp-result`;
}
