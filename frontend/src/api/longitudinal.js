// fetch wrappers for the /api/longitudinal/* endpoints - same shape/
// conventions as api/sessions.js and api/cohort.js. everything else the
// Longitudinal workspace needs (per-timepoint upload/align/clip/run, and
// NICP-fitting a mesh to a shared template) is already covered by
// api/sessions.js - every mesh this workspace works with already got
// NICP-fit to a shared template in the Patients workspace before it ever
// reaches here, so there's no fitting left to do in this module. these are
// only the genuinely new operations: the measurement suite run on an
// arbitrary already-registered mesh, a per-vertex diff between two
// same-topology meshes, the two-timepoint PDF report, and the Trends tab's/
// 3D Morphing's save-to-folder exports.

// a mesh ref is either {sessionId, stage} (a live per-timepoint session's
// own pipeline stage - "original"/"clipped"/"result"/"nicp_result") or
// {template} (a shipped template, for the "distance heatmap" overlay's
// custom-reference mode).
function meshRefBody({ sessionId, stage, template }) {
  if (template) return { template };
  return { session_id: sessionId, stage: stage || "nicp_result" };
}

// the same measurement suite the Patients workspace's Analysis tab shows
// (craniometrics/asymmetry/metopic/frontal_bossing - see
// api/schemas.py's CohortMeanShapeMeasurementsResponse), run directly on an
// already-registered mesh ref with no landmark picking or session /run
// needed. this is what backs the "load pre-registered (NICP) file" fast
// path's numbers.
export async function measureMesh(ref, target) {
  const response = await fetch("/api/longitudinal/measure", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ref: meshRefBody(ref), target }),
  });
  if (!response.ok) throw new Error(await response.text());
  return response.json(); // {craniometrics, asymmetry, metopic, frontal_bossing}
}

// signed per-vertex displacement (mm) of meshRefB from meshRefA, along
// meshRefA's own normals - both refs must resolve to the same template
// topology (same vertex count/face connectivity), or this comes back as a
// real error message rather than a silently meaningless comparison. see
// craniumpy_core.cohort.reference_diff.
// sizeCorrection: meshRefB scaled to meshRefA's centroid size first, so the
// heatmap shows the change in shape rather than the growth between two
// visits (orientation kept from the landmark registration); realign adds a
// best-fit rotation on top - see craniumpy_core.cohort.match_size.
export async function computeLongitudinalDiff(meshRefA, meshRefB, { sizeCorrection = false, realign = false } = {}) {
  const response = await fetch("/api/longitudinal/diff", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      mesh_a: meshRefBody(meshRefA),
      mesh_b: meshRefBody(meshRefB),
      size_correction: sizeCorrection,
      realign,
    }),
  });
  if (!response.ok) throw new Error(await response.text());
  return response.json(); // {heatmap, vertex_count}
}

// the two-timepoint comparison PDF (see
// api/results_bundle.longitudinal_comparison_report_pdf) - returns a blob
// URL the caller can open/download, same pattern the cohort report button
// uses for its own PDF download.
export async function downloadLongitudinalReport(meshRefA, meshRefB, target, labelA, labelB, includeDiff) {
  const response = await fetch("/api/longitudinal/report", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      mesh_a: meshRefBody(meshRefA),
      mesh_b: meshRefBody(meshRefB),
      target,
      label_a: labelA,
      label_b: labelB,
      include_diff: includeDiff,
    }),
  });
  if (!response.ok) throw new Error(await response.text());
  const blob = await response.blob();
  return URL.createObjectURL(blob);
}

// the Trends tab's one "export results" button - writes a 300dpi figure
// (built server-side via matplotlib, so it comes out crisp at print
// resolution rather than an upscaled screenshot of the on-screen SVG chart)
// AND an xlsx of the same values into destDir/folderName/ - a real desktop
// save (returns where it landed), not a browser download, since there's a
// real folder to write into (see TrendsTab.jsx's own destination-folder
// control, desktop-only same as every other save-to-folder action in this
// app). series is [{label, unit, color, values}] - values already resolved
// client-side (null where a slot has no value for that metric).
export async function saveTrendsExport(xLabels, series, destDir, folderName) {
  const response = await fetch("/api/longitudinal/trends-export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ x_labels: xLabels, series, dest_dir: destDir, folder_name: folderName }),
  });
  if (!response.ok) throw new Error(await response.text());
  return response.json(); // {saved_to}
}

// 3D Morphing's "export heatmap figures" button (desktop-only) - stages are
// [{ref, label, index}] in sequence order, ref in the {sessionId, stage}
// shape slotStageRef builds. the backend writes one 300dpi front-view PNG per
// consecutive pair (n stages -> n-1 figures) into
// destDir/folderName/heatmaps/ - see api/routers/longitudinal.py's
// heatmap_figures.
export async function saveHeatmapFigures(stages, destDir, folderName, { sizeCorrection = false, realign = false } = {}) {
  const response = await fetch("/api/longitudinal/heatmap-figures", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      stages: stages.map((s) => ({ ref: meshRefBody(s.ref), label: s.label, index: s.index })),
      dest_dir: destDir,
      folder_name: folderName,
      size_correction: sizeCorrection,
      realign,
    }),
  });
  if (!response.ok) throw new Error(await response.text());
  return response.json(); // {saved_to, files}
}

// 3D Morphing's "export video" button, desktop variant - the recording
// itself only exists as an in-browser MediaRecorder Blob (see
// MorphControl.jsx's handleExportVideo), so this just uploads those bytes
// for the backend to write into destDir/folderName/ (same folder-naming
// convention saveTrendsExport uses) instead of triggering a browser
// download - see api/routers/longitudinal.py's save_video.
//
// suffix (the overlay mode) goes into the file name. onConflict is "ask" |
// "overwrite" | "rename" - with "ask" an already-existing file rejects with
// an error carrying exists=true and the colliding filename, so the caller
// can prompt and call again with the user's choice.
export async function saveVideo(blob, extension, destDir, folderName, suffix = "", onConflict = "ask") {
  const form = new FormData();
  form.append("video", blob, `morph_animation.${extension}`);
  form.append("dest_dir", destDir);
  form.append("folder_name", folderName);
  form.append("extension", extension);
  form.append("suffix", suffix);
  form.append("on_conflict", onConflict);
  const response = await fetch("/api/longitudinal/save-video", { method: "POST", body: form });
  if (response.status === 409) {
    const body = await response.json().catch(() => null);
    const error = new Error("file already exists");
    error.exists = true;
    error.filename = body?.detail?.filename ?? "";
    throw error;
  }
  if (!response.ok) throw new Error(await response.text());
  return response.json(); // {saved_to, filename}
}
