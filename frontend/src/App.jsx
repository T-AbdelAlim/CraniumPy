import { Suspense, lazy, useEffect, useRef, useState } from "react";
import Shell from "./components/shell/Shell.jsx";
import Viewer from "./components/Viewer.jsx";
import UploadPanel from "./workspaces/data/UploadPanel.jsx";
import MeshViewToggles from "./workspaces/data/MeshViewToggles.jsx";
import PreprocessingPanel from "./workspaces/preprocessing/PreprocessingPanel.jsx";
import AnalysisPanel from "./workspaces/analysis/AnalysisPanel.jsx";
import PatientMetadataForm from "./components/PatientMetadataForm.jsx";
import ConfirmDialog from "./components/ConfirmDialog.jsx";
import StagedWorkspaceDialog from "./components/StagedWorkspaceDialog.jsx";
import { mergeStagedMeshesIntoSlots } from "./workspaces/longitudinal/lib/slots.js";
import { listCohortPatients } from "./api/cohort.js";
import { canUseLocalFolder, pickCohortFolder } from "./lib/localFolder.js";
import {
  meshUrl,
  startAlign,
  startClip,
  startRun,
  pollStatus,
  getRegisteredTransform,
  getClipPreview,
  freezeNicpResult,
  fetchShippedTemplates,
  templateMeshUrl,
  customTemplateMeshUrl,
  uploadCustomTemplate,
  uploadSession,
  openFromPaths,
  nicpPreviewMeshUrl,
  nicpResultMeshUrl,
  saveMeshes,
  closeSession,
  getResults,
  measureRegistered,
  saveAnalysis,
  saveToCohort,
  analysisBundleUrl,
  switchTarget,
  detectLandmarks,
  findProtrusions,
  addProtrusion,
  removeProtrusions,
} from "./api/sessions.js";
import { LANDMARK_NAMES, ALT_FRONTAL_NAME, LANDMARK_COLORS, nextUnpickedLandmark } from "./lib/landmarks.js";
import { heatmapMaxAbs } from "./three/measurementsLayer.js";
import { KEEP_COLOR, MESH_COLOR, REMOVE_COLOR, hex } from "./lib/dataColors.js";
import ScalarBar from "./components/ScalarBar.jsx";
import { applyTransform, applyInverseTransform } from "./lib/transform.js";
import { defaultTemplateForTarget, templateChoiceStorageKey, customTemplatePathStorageKey } from "./lib/templates.js";
import { isDesktopApp, pickFileNative, pickFolderNative, pickExcelFileNative, waitForNativeDropPaths, openFolderNative } from "./lib/desktop.js";
import { hasMeshFile, hasTextureFile, primaryMeshFile } from "./lib/meshFiles.js";

// the four workspaces beyond a single patient load on first visit rather
// than up front - most sessions never open some of them, and the initial
// bundle is what a slow machine waits on before anything shows.
const CohortWorkspace = lazy(() => import("./workspaces/cohort/CohortWorkspace.jsx"));
const LongitudinalWorkspace = lazy(() => import("./workspaces/longitudinal/LongitudinalWorkspace.jsx"));
const FacialWorkspace = lazy(() => import("./workspaces/facial/FacialWorkspace.jsx"));
const MeanShapeWorkspace = lazy(() => import("./workspaces/meanshape/MeanShapeWorkspace.jsx"));

function LazyWorkspace({ children }) {
  return <Suspense fallback={<p className="hint">Loading...</p>}>{children}</Suspense>;
}

const WORKSPACES = [
  { id: "data", label: "Data" },
  { id: "preprocessing", label: "Preprocessing" },
  { id: "analysis", label: "Analysis" },
];

// cumulative % through run-pipeline's two chained jobs (/clip then /run),
// keyed by pipeline.py's own stage names - not measured, just ordered so
// the slow step (repair, pymeshfix) gets the most room on the bar. "repair"
// only actually shows up on the first press per session (cached after
// that) - on a cached press the bar just jumps straight from "register" to
// "clip", which is honest since that phase really was fast that time.
// "nicp" isn't in here - fitting a template is its own separate action
// (see handleFitTemplate) with its own numeric, stiffness-step-weighted
// progress bar, not squeezed into this coarse stage-weight guess.
const RUN_STAGE_PROGRESS = { register: 5, repair: 15, clip: 60, resample: 75, analyze: 92 };

// backend stage identifiers aren't always meant to be read literally -
// "starting" in particular is just the one-tick placeholder
// SessionStore.run_job (api/sessions.py) sets before a job's real first
// stage report ever arrives, so shown as-is it's just the bare word
// "starting" sitting under a 0% bar with no detail attached. every status
// line driven by a poll loop's (stage, detail) callback should read
// through this instead of interpolating stage/detail directly.
function describeStage(stage, detail) {
  if (stage === "starting") return "Preparing...";
  return detail ? `${stage} - ${detail}` : stage;
}

// just the filename off a full path, Windows (backslash) or POSIX (forward
// slash) - cohortPath comes from a native file dialog, so it's always a
// real OS path, never a URL.
function baseName(path) {
  return path.split(/[\\/]/).pop();
}

// which template an already-preprocessed mesh was registered to, from the
// name CraniumPy itself gave it (_rg_F / _rg_FN face, _rg_C / _rg_CN
// cranium, and the demo cohort's _F_rg_N / _C_rg_N); null when the name
// doesn't say
function targetFromMeshName(name) {
  const stem = (name || "").replace(/\.[^.]+$/, "");
  if (/(_rg_FN?|_F_rg_N)$/i.test(stem)) return "face";
  if (/(_rg_CN?|_C_rg_N)$/i.test(stem)) return "cranium";
  return null;
}

// see displayedMeshKeyRef. target has to be part of this key, not just
// descriptor - /mesh/{stage} (meshUrl below) doesn't take target in the
// URL at all, it serves whatever the session's own active_target
// currently is (see api/sessions.py's Session.switch_active_target) - so
// the exact same descriptor ("result", "registered", ...) refers to a
// completely different mesh once the active target changes. leaving
// target out of this key was the bug behind "switch to cranium, run it,
// switch back to face and the mesh doesn't change" - both targets' own
// "result" stage collided on the same key, so the cache check wrongly
// concluded nothing needed reloading, leaving cranium's mesh on screen
// under face's own overlays/landmarks/template comparison.
function meshDisplayKey(sid, target, descriptor) {
  return `${sid}:${target}:${descriptor}`;
}

const NICP_DEFAULTS = { alphaStart: 200, alphaEnd: 1, alphaSteps: 20, gamma: 1.0, distThreshold: 10.0, innerIters: 3 };

// the trim sphere as it comes out of the backend's own tuning. dx/dy/dz are
// a displacement in the registered frame; radius null means "whatever the
// default works out to for this patient and target" (the cranial default is
// a fixed 175mm, the facial one scales off inter-tragus distance), which is
// why the panel reads the real number back off the preview geometry rather
// than hardcoding one.
const BLANK_SPHERE_ADJUST = { dx: 0, dy: 0, dz: 0, radius: null };

function sphereAdjustToOverlay(adjust) {
  return { offset: [adjust.dx, adjust.dy, adjust.dz], radius: adjust.radius };
}

// null rather than [0,0,0]/default, so an untouched sphere sends nothing at
// all to /clip and the backend keeps using its own numbers.
function sphereAdjustToRequest(adjust) {
  const moved = adjust.dx !== 0 || adjust.dy !== 0 || adjust.dz !== 0;
  return {
    sphereCenterOffset: moved ? [adjust.dx, adjust.dy, adjust.dz] : null,
    sphereRadius: adjust.radius ?? null,
  };
}

// the fields that genuinely differ per IMAGE rather than per patient - reset
// to blank on a fresh upload even in "same patient, new image" mode (see
// handleUploaded/PatientMetadataForm's freeze toggle), where every other
// field carries over unchanged instead of being retyped. file_name/file_path
// aren't in this list - they're never frozen at all, always overwritten from
// whatever was just uploaded (see handleUploaded) - that's also what keeps a
// same-patient follow-up's cohort row from colliding with the first visit's:
// api/results_bundle.py's _row_key upserts on file_path/file_name, so two
// genuinely different files always land as two separate rows.
const PER_IMAGE_METADATA_FIELDS = ["date_imaging", "age_imaging", "image_timing", "surgical_status", "free_variable"];

// every patient/visit field, blank - file_name/file_path get filled in
// separately on upload (see handleUploaded), the rest are the user's to
// type. matches api/schemas.py's PatientMetadata field set.
const BLANK_PATIENT_METADATA = {
  file_name: "",
  file_path: "",
  patient_id: "",
  date_of_birth: "",
  diagnosis: "",
  sex: "",
  date_imaging: "",
  age_imaging: "",
  image_timing: "",
  surgical_status: "",
  treatment: "",
  date_of_intervention: "",
  age_intervention_months: "",
  free_variable: "",
};

function App() {
  const viewerRef = useRef(null);
  // "{sessionId}:{descriptor}" for whatever's currently loaded in the
  // viewer (descriptor is a /mesh/{stage} stage name, or "nicp-result") -
  // updated by every displayMesh call via markMeshDisplayed below.
  // handleTargetChange checks this before reloading anything: switching
  // between two targets that are BOTH still in their blank "never run"
  // state needs the original mesh on screen either way, so without this
  // check it would re-fetch/re-parse/re-frame the exact same GLB on every
  // toggle even though nothing visible actually changes.
  const displayedMeshKeyRef = useRef(null);
  const [sessionId, setSessionId] = useState(null);
  const [meshLabel, setMeshLabel] = useState("");
  // feedback for the viewer's own drag-and-drop drop zone (see
  // handleFilesDropped/Viewer.jsx's onFilesDropped) - separate from
  // UploadPanel's own local status text, since the drop target is the
  // viewer canvas, not the sidebar UploadPanel renders in. cleared on every
  // fresh upload (handleUploaded), regardless of which path produced it, so
  // a stale drop message can't linger over a mesh loaded by browsing instead.
  const [dropStatus, setDropStatus] = useState("");
  // files dropped onto the main viewer while it already has a mesh loaded -
  // held here until the "Replace current mesh?" confirm resolves (see
  // handleFilesDroppedGate).
  const [pendingDropFiles, setPendingDropFiles] = useState(null);
  const [selectionHasTexture, setSelectionHasTexture] = useState(false);
  const [wireframe, setWireframe] = useState(false);
  const [textureEnabled, setTextureEnabled] = useState(false);
  const [hasTexture, setHasTexture] = useState(false);
  const [activeWorkspace, setActiveWorkspace] = useState("data");
  // "patients" (everything else in this file) | "cohort" (batch/cohort
  // analysis across already-exported patients - see
  // workspaces/cohort/CohortWorkspace.jsx) | "longitudinal" (side-by-side
  // comparison of two or more already-registered images of the same
  // patient, or against a reference - see
  // workspaces/longitudinal/LongitudinalWorkspace.jsx). a full remount on
  // switch, not a dual-mounted-hidden Viewer - see CohortWorkspace's own
  // module comment for why that tradeoff is fine for v1: the backend
  // session is untouched either way, only in-progress frontend
  // landmark/align state resets - which is exactly why a switch that would
  // actually lose something gets confirmed first, see handleAppModeChange.
  const [appMode, setAppMode] = useState("patients");
  // meshes staged for Longitudinal from the Preprocessing panel's own
  // "stage for Longitudinal" control (see handleStageForLongitudinal) -
  // {sessionId, target, stage: "nicp_result", timepoint, label}. not
  // cleared just by staging more (staging again just appends) or by
  // switching AWAY from Longitudinal without visiting it - only once
  // they're actually acted on: loaded, declined, or merged into an
  // existing snapshot (see handleAppModeChange/handleLoadStagedWorkspace/
  // handleLoadCleanWorkspace, all three of which clear this). leaving a
  // consumed batch sitting here used to be a real bug - the NEXT staging
  // action would re-append to it, and the following merge would replay
  // THIS batch's (possibly since-closed) session ids back on top of the
  // workspace's own live state, silently blanking a timepoint that had
  // been working fine.
  const [stagedLongitudinalMeshes, setStagedLongitudinalMeshes] = useState([]);
  // the batch handed to the NEXT LongitudinalWorkspace mount, moved here at
  // the same moment stagedLongitudinalMeshes is cleared. the two have to be
  // separate: clearing the staged array is what stops a consumed batch
  // being replayed later (see handleLoadStagedWorkspace), but the clear and
  // the workspace switch happen in ONE handler, so they land in one React
  // batch - the remount then read the already-emptied array and "load
  // staged workspace" came up blank every single time, which is what made
  // staging look like it had stopped working altogether.
  const [stagedMeshesForMount, setStagedMeshesForMount] = useState([]);
  // shown once a switch to "longitudinal" is about to actually commit (see
  // handleAppModeChange) while stagedLongitudinalMeshes isn't empty - see
  // StagedWorkspaceDialog.jsx.
  const [showStagedPrompt, setShowStagedPrompt] = useState(false);
  // whether the NEXT mount of LongitudinalWorkspace should seed its slots
  // from stagedLongitudinalMeshes - read once, at mount (LongitudinalWorkspace
  // gets a full remount on every appMode switch, see appMode's own comment),
  // so this only needs to reflect "what was just chosen", not stay in sync
  // afterward.
  const [loadStagedIntoLongitudinal, setLoadStagedIntoLongitudinal] = useState(false);

  // one lightweight, JSON-safe snapshot per workspace, kept current by that
  // workspace's own onSnapshotChange (see LongitudinalWorkspace.jsx/
  // CohortWorkspace.jsx) - null until that workspace has been visited at
  // least once. this is what replaced the old "switching workspaces clears
  // the current one, are you sure?" confirm guard: nothing is ever actually
  // discarded on a switch anymore, so there's nothing left to confirm -
  // instead, RETURNING to a workspace that has one of these offers "load
  // previous workspace" (seed the fresh remount from it) or "load clean
  // workspace" (discard it, mount blank) via the same StagedWorkspaceDialog
  // the Preprocessing->Longitudinal staging flow already uses.
  const [longitudinalSnapshot, setLongitudinalSnapshot] = useState(null);
  const [cohortSnapshot, setCohortSnapshot] = useState(null);
  const [facialSnapshot, setFacialSnapshot] = useState(null);
  const [meanShapeSnapshot, setMeanShapeSnapshot] = useState(null);
  // { mode, snapshot } while a restore prompt is up, else null. "patients"
  // has no real snapshot object (its state already lives in App.jsx, which
  // never unmounts on a switch - see appMode's own comment) - snapshot is
  // just `true` there, a sentinel meaning "there's a session to redisplay".
  const [pendingRestore, setPendingRestore] = useState(null);
  // whether the NEXT mount of LongitudinalWorkspace/CohortWorkspace should
  // seed itself from longitudinalSnapshot/cohortSnapshot - same one-shot,
  // read-once-at-mount pattern loadStagedIntoLongitudinal already uses.
  const [loadSnapshotIntoLongitudinal, setLoadSnapshotIntoLongitudinal] = useState(false);
  const [loadSnapshotIntoCohort, setLoadSnapshotIntoCohort] = useState(false);
  const [loadSnapshotIntoFacial, setLoadSnapshotIntoFacial] = useState(false);
  const [loadSnapshotIntoMeanShape, setLoadSnapshotIntoMeanShape] = useState(false);

  // a session id can be held by more than just the Patients workspace:
  // staging copies it into stagedLongitudinalMeshes, and once Longitudinal
  // has been visited its snapshot holds one per slot. closing a session
  // releases its meshes server-side (see api/routers/mesh.py's
  // close_session), so releasing one those still point at leaves a
  // timepoint that can never load its mesh again - every later request for
  // it 404s and the slot just sits there empty. that's what made "stage a
  // mesh, then open the next patient" quietly break the staged timepoint.
  function isSessionHeldElsewhere(id) {
    if (id == null) return false;
    if (stagedLongitudinalMeshes.some((m) => m.sessionId === id)) return true;
    // in flight between the staged array and the workspace's own snapshot -
    // a short window, but the one a "stage, then open the next patient"
    // sequence lands in.
    if (stagedMeshesForMount.some((m) => m.sessionId === id)) return true;
    return !!longitudinalSnapshot?.slots?.some((s) => s.sessionId === id);
  }

  // closeSession, minus the sessions another workspace is still relying on.
  function releaseSessionIfUnused(id) {
    if (!isSessionHeldElsewhere(id)) closeSession(id);
  }

  async function handleStageForLongitudinal(timepoint) {
    // a frozen copy, not this live session - see /freeze-nicp
    const { sessionId: frozenSessionId } = await freezeNicpResult(sessionId);
    // re-staging an already-staged timepoint replaces it rather than
    // appending a second entry - without this, staging t1 twice inflated
    // stagedLongitudinalMeshes.length (shown directly as the
    // StagedWorkspaceDialog count) past the number of distinct timepoints
    // that actually end up as slots (mergeStagedMeshesIntoSlots already
    // collapses duplicates by timepoint, last-write-wins - this just keeps the raw
    // array's own length agreeing with that).
    setStagedLongitudinalMeshes((prev) => [
      ...prev.filter((m) => m.timepoint !== timepoint),
      {
        sessionId: frozenSessionId,
        target,
        stage: "nicp_result",
        timepoint,
        label: patientMetadata.patient_id || patientMetadata.file_name || "patient",
      },
    ]);
  }

  // the Shell nav's own onAppModeChange - switching is always immediate now
  // (nothing is ever discarded, see longitudinalSnapshot's own comment
  // above), except for two detours that need a choice first: freshly staged
  // meshes waiting for Longitudinal with NOTHING to merge them into yet
  // (see the branch below for when there's already a real snapshot), or a
  // preserved snapshot from the last time the target workspace was visited.
  function handleAppModeChange(nextMode) {
    if (nextMode === appMode) return;
    if (nextMode === "longitudinal" && stagedLongitudinalMeshes.length > 0) {
      // same "does this snapshot actually carry anything" check the
      // hasSnapshot computation below uses for every other workspace.
      const hasExistingLongitudinalSnapshot = longitudinalSnapshot?.slots?.some((s) => s.sessionId || s.ready);
      if (hasExistingLongitudinalSnapshot) {
        // the workspace already holds real state from a previous visit -
        // added/replaced timepoints, trend selections, an export folder...
        // that's the latest, authoritative picture of "what this workspace
        // actually contains", so it always wins now: freshly staged meshes
        // merge into it (same per-timepoint "last write wins" rule
        // mergeStagedMeshesIntoSlots always applies) instead of competing
        // with it through the staged-vs-clean prompt below, which used to
        // silently offer only the ORIGINAL staged mesh(es) and lose
        // everything done in the workspace since - see this app's own
        // notes on "the workspace should always remember its latest state,
        // regardless of what was staged earlier".
        setLongitudinalSnapshot((prev) => ({ ...prev, slots: mergeStagedMeshesIntoSlots(prev.slots, stagedLongitudinalMeshes) }));
        setStagedLongitudinalMeshes([]);
        setLoadSnapshotIntoLongitudinal(true);
        setLoadStagedIntoLongitudinal(false);
        setAppMode(nextMode);
        return;
      }
      setShowStagedPrompt(true);
      return;
    }
    const snapshot =
      nextMode === "longitudinal" ? longitudinalSnapshot
      : nextMode === "cohort" ? cohortSnapshot
      : nextMode === "facial" ? facialSnapshot
      : nextMode === "meanshape" ? meanShapeSnapshot
      : nextMode === "patients" && sessionId != null ? true // patients has no real snapshot object - its state already lives in App.jsx (see appMode's own comment)
      : null;
    // a workspace reports its own snapshot up on every state change,
    // including the blank state right after a fresh mount/"load clean" -
    // that's still a real (truthy) object, just an empty one, so the check
    // has to look at whether it actually carries anything worth restoring,
    // not just whether it exists at all.
    const hasSnapshot =
      nextMode === "longitudinal" ? snapshot?.slots?.some((s) => s.sessionId || s.ready)
      : nextMode === "cohort" ? snapshot?.rows?.length > 0
      : nextMode === "facial" ? snapshot?.measurements?.length > 0 || snapshot?.batchResults?.length > 0
      : nextMode === "meanshape" ? snapshot?.meshPaths?.length > 0 || !!snapshot?.result
      : !!snapshot;
    if (hasSnapshot) {
      setPendingRestore({ mode: nextMode, snapshot });
      return;
    }
    setLoadStagedIntoLongitudinal(false);
    setAppMode(nextMode);
  }

  function handleRestorePrevious() {
    const { mode } = pendingRestore;
    setPendingRestore(null);
    if (mode === "longitudinal") setLoadSnapshotIntoLongitudinal(true);
    if (mode === "cohort") setLoadSnapshotIntoCohort(true);
    if (mode === "facial") setLoadSnapshotIntoFacial(true);
    if (mode === "meanshape") setLoadSnapshotIntoMeanShape(true);
    setLoadStagedIntoLongitudinal(false);
    setAppMode(mode);
  }

  function handleRestoreClean() {
    const { mode } = pendingRestore;
    setPendingRestore(null);
    if (mode === "longitudinal") {
      setLongitudinalSnapshot(null);
      setLoadSnapshotIntoLongitudinal(false);
    }
    if (mode === "cohort") {
      setCohortSnapshot(null);
      setLoadSnapshotIntoCohort(false);
    }
    if (mode === "facial") {
      setFacialSnapshot(null);
      setLoadSnapshotIntoFacial(false);
    }
    if (mode === "meanshape") {
      setMeanShapeSnapshot(null);
      setLoadSnapshotIntoMeanShape(false);
    }
    if (mode === "patients") {
      releaseSessionIfUnused(sessionId);
      setSessionId(null);
      setPatientMetadata(BLANK_PATIENT_METADATA);
      resetPreprocessingState();
    }
    setLoadStagedIntoLongitudinal(false);
    setAppMode(mode);
  }

  function handleLoadStagedWorkspace() {
    setLoadStagedIntoLongitudinal(true);
    setLoadSnapshotIntoLongitudinal(false);
    setShowStagedPrompt(false);
    // this batch of staged meshes has now actually been acted on - clearing
    // it here (not just in handleAppModeChange's own merge branch above) is
    // what stops it from being a real bug: without this, a LATER staging
    // action re-appends to an array that still silently carries these same
    // entries, so the very next merge replays THIS batch's session ids back
    // on top of the workspace's own live state - including ones that have
    // since been closed (e.g. Per-patient closes its current session on the
    // next upload), silently blanking a timepoint that was working fine.
    // handed over first, since the clear below takes effect in the same
    // render as the switch - see stagedMeshesForMount.
    setStagedMeshesForMount(stagedLongitudinalMeshes);
    setStagedLongitudinalMeshes([]);
    setAppMode("longitudinal");
  }

  function handleLoadCleanWorkspace() {
    setLoadStagedIntoLongitudinal(false);
    setShowStagedPrompt(false);
    // same reasoning as handleLoadStagedWorkspace above - declining this
    // batch is still "acting on" it. leaving it in place would silently
    // re-inject the very meshes just declined the next time something else
    // gets staged and this workspace is revisited.
    setStagedMeshesForMount([]);
    setStagedLongitudinalMeshes([]);
    setAppMode("longitudinal");
  }

  // re-displays the correct current-stage mesh into a freshly (re)mounted
  // Viewer - unlike a target switch (handleTargetChange), nothing about the
  // pipeline state itself changed here, only the Viewer instance: this
  // component never unmounts across an appMode switch (see appMode's own
  // comment), but <Viewer> only renders inside the "patients" JSX branch,
  // so switching away and back always leaves a brand new, empty Viewer even
  // though sessionId/pipelineRan/etc are all still exactly as they were.
  // mirrors captureTargetSnapshot's own meshStage computation.
  async function redisplayCurrentPatientMesh() {
    if (sessionId == null) return;
    const meshStage = pipelineRan ? "result" : alignSucceeded ? "registered" : "original";
    const descriptor = showingNicpResult ? "nicp-result" : meshStage;
    await viewerRef.current?.displayMesh(
      showingNicpResult ? nicpResultMeshUrl(sessionId) : meshUrl(sessionId, meshStage),
      { selectionHasTexture: showingNicpResult ? false : selectionHasTexture },
    );
    displayedMeshKeyRef.current = meshDisplayKey(sessionId, target, descriptor);
    setMeshRevision((n) => n + 1);
    // the meshRevision bump re-fetches a real run's results, which redraws
    // the Analysis overlays on this new Viewer - "skip preprocessing"
    // results aren't re-fetched, so they get the same nudge by hand.
    if (skipPreprocessingMode) setAnalysisResults((r) => (r ? { ...r } : r));
  }

  const [target, setTarget] = useState("cranium");
  // what "preprocessing already performed" measures the mesh as: guessed
  // from the file name on upload, changeable next to that button
  const [skipTarget, setSkipTarget] = useState("cranium");
  const [useAltFrontal, setUseAltFrontal] = useState(false);
  // the 4th landmark only ever takes part in a cranial registration - kept
  // picked (and the checkbox kept ticked) while the face is selected, just
  // not used there.
  const altFrontalActive = useAltFrontal && target === "cranium";
  const [landmarks, setLandmarks] = useState({}); // always raw-mesh coordinates
  // last automated landmarking result for this scan: its subnasale fills the
  // secondary frontal landmark if that gets ticked later, and flags marks
  // points worth checking by hand (cleared per point once it's dragged)
  const [autoLandmarks, setAutoLandmarks] = useState(null);
  const [autoLandmarking, setAutoLandmarking] = useState(false);
  // "find protrusions": {areas, selected: [ids], missingPercent} while the
  // found areas are being checked on the aligned mesh, null otherwise.
  // nothing is removed until the user says so.
  const [protrusionReview, setProtrusionReview] = useState(null);
  const [protrusionsRemoved, setProtrusionsRemoved] = useState(0);
  const [protrusionBusy, setProtrusionBusy] = useState(false);
  const [protrusionStatus, setProtrusionStatus] = useState("");
  const [protrusionHighlight, setProtrusionHighlight] = useState(null);
  const [protrusionRadius, setProtrusionRadius] = useState(5);
  // ctrl-click marks an area only while this is on, see "manual area selection"
  const [protrusionManual, setProtrusionManual] = useState(false);
  // bumped whenever the review is closed or replaced, so a slow search
  // can't open one over a newer state
  const protrusionRequestRef = useRef(0);
  // one captureTargetSnapshot() object per target that's been switched away
  // from this session (see below), reapplied by handleTargetChange when
  // switching back - so returning to a target already processed shows
  // exactly the scene left behind (mesh stage, template compare, analysis
  // results, all of it) instead of re-running align/clip/run against it.
  // mirrors the backend's own per-target snapshot (see api/sessions.py's
  // Session.switch_active_target) - the two are always written/read
  // together, in handleTargetChange, so they can't drift apart. reset on a
  // fresh upload/full reset, alongside everything else in
  // resetPreprocessingState.
  const [targetSnapshots, setTargetSnapshots] = useState({});

  // mirrors legacy's exact flag set (app.js:715-745) - see the plan for why
  // this isn't simplified down to a couple of booleans.
  const [alignSucceeded, setAlignSucceeded] = useState(false);
  const [landmarksChangedSinceAlign, setLandmarksChangedSinceAlign] = useState(true);
  const [adjustingInAlignedFrame, setAdjustingInAlignedFrame] = useState(false);
  const [registeredTransform, setRegisteredTransform] = useState(null);

  // the clip preview is a pre-commit aid: it's there between "align" and
  // "preprocess mesh" for whichever target is selected, and gone once that
  // target's clip has actually happened (it would only describe a cut
  // that's already been made). it's derived from that state by the effect
  // further down rather than switched on and off by hand - a one-way
  // "suppressed" flag used to hide it for the rest of the session after
  // the first run, so the other target's planes never came back, and
  // nothing redrew it after returning from another workspace.
  // bumped per draw request, so a slow preview fetch can't paint over a
  // newer state.
  const clipPreviewRequestRef = useRef(0);

  // the geometry behind the preview, kept so the panel can show the trim
  // sphere's real (patient-dependent, for the face) default radius in mm.
  const [clipPreviewGeometry, setClipPreviewGeometry] = useState(null);
  // how far the user has moved/resized that sphere, in the registered
  // frame. radius null = whatever the backend's default works out to. this
  // is sent to /clip verbatim, so the drawn sphere IS the one that cuts.
  const [sphereAdjust, setSphereAdjust] = useState(BLANK_SPHERE_ADJUST);
  const sphereAdjustRef = useRef(sphereAdjust);
  sphereAdjustRef.current = sphereAdjust;
  // dragging a slider shows a proposal; the clip only cuts with it once
  // it's been confirmed. until then - and again after any further change -
  // the sphere sent to /clip is the tuned default, which is what the panel
  // says in as many words rather than leaving it to be inferred from a
  // drawing.
  const [sphereConfirmed, setSphereConfirmed] = useState(false);

  function handleSphereAdjustChange(next) {
    setSphereAdjust(next);
    setSphereConfirmed(false);
  }


  // the overlay's disc callback is installed imperatively and then outlives
  // the render that installed it, so it has to reach handleTargetChange
  // through a ref that's refreshed every render. calling the captured
  // closure directly would run a handleTargetChange that still believes
  // nothing has been aligned yet - which sends the switch down the blank
  // "never aligned" path and silently drops the preview.
  const handleTargetChangeRef = useRef(null);
  handleTargetChangeRef.current = handleTargetChange;
  const [pipelineRan, setPipelineRan] = useState(false);
  // true when analysisResults came from "skip preprocessing" (the uploaded
  // mesh treated as already registered - see handleSkipPreprocessing) rather
  // than a real /run - the results-fetch effect below skips re-fetching in
  // that case, since there's nothing to re-fetch.
  const [skipPreprocessingMode, setSkipPreprocessingMode] = useState(false);
  const [aligning, setAligning] = useState(false);
  const [alignStatus, setAlignStatus] = useState("");

  const [comTranslation, setComTranslation] = useState(true);
  // "none" | "resample" - mutually exclusive ways to finalize the clipped
  // mesh before measuring. fitting a template (NICP) is a separate action
  // (see handleFitTemplate), not one of these - it needs a real, completed
  // run to fit onto (see resetPreprocessingState/pipelineRan gating below),
  // not something you'd pick before that run even happens.
  const [resampleMode, setResampleMode] = useState("none");
  const [vertexCount, setVertexCount] = useState(10000);
  const [nicpParams, setNicpParams] = useState(NICP_DEFAULTS);
  const currentRunSettings = JSON.stringify({
    comTranslation,
    resample: resampleMode === "resample" ? vertexCount : null,
    sphere: sphereConfirmed ? sphereAdjust : null,
  });

  const [runningPipeline, setRunningPipeline] = useState(false);
  const [runStarted, setRunStarted] = useState(false);
  // the settings the current result was produced with, compared against
  // the panel's current ones so a changed checkbox doesn't silently leave
  // the old result (and its numbers) standing as if it reflected it.
  const [lastRunSettings, setLastRunSettings] = useState(null);

  // the clip-sphere controls go the moment "preprocess mesh" is pressed,
  // not when the run finishes - the clip is already under way by then, and
  // a slider that still moves says otherwise.
  const sphereAdjustAvailable = clipPreviewGeometry !== null && alignSucceeded && !runStarted && !pipelineRan;
  const [runProgress, setRunProgress] = useState(0);
  const [runStatus, setRunStatus] = useState("");
  const [runError, setRunError] = useState(false);
  // "fit template" - a separate, explicit action against the already-
  // finished result mesh (see handleFitTemplate), with its own progress
  // bar driven by real stiffness-step counts instead of a guessed stage
  // weight, plus a live preview of the template converging (see
  // nicpPollingRef below).
  const [fittingTemplate, setFittingTemplate] = useState(false);
  const [nicpFitStarted, setNicpFitStarted] = useState(false);
  const [nicpProgress, setNicpProgress] = useState(0);
  const [nicpStatus, setNicpStatus] = useState("");
  const [nicpError, setNicpError] = useState(false);
  const nicpPollingRef = useRef(false);
  const [saveMeshesStatus, setSaveMeshesStatus] = useState("");
  // desktop-only override for where save/export writes - null means the
  // default (next to the original mesh file, session.source_dir on the
  // backend). shared between "save meshes" and "export analysis" since
  // it's one destination choice, not two.
  const [saveDestDir, setSaveDestDir] = useState(null);
  // the REAL folder the last "save meshes"/"export analysis" actually
  // wrote to (the backend's own "saved_to", not saveDestDir - see
  // SaveFolderControl.jsx's own comment on why those two can differ) -
  // each has its own, since the two actions can land in different folders
  // (different settings -> different result folder name, see the
  // README's own "Saving your results" section). null until a desktop
  // save actually succeeds; "go to save folder" stays disabled until then.
  const [lastSavedMeshesFolder, setLastSavedMeshesFolder] = useState(null);
  const [lastSavedAnalysisFolder, setLastSavedAnalysisFolder] = useState(null);
  // bumped after every displayMesh() call so the template-overlay effect
  // (below) knows to re-show against whatever mesh is now on screen -
  // Viewer.displayMesh already drops any active overlay itself since the
  // mesh it was comparing against is about to be disposed.
  const [meshRevision, setMeshRevision] = useState(0);

  const [shippedTemplates, setShippedTemplates] = useState([]);
  const [showTemplateOverlay, setShowTemplateOverlay] = useState(false);
  const [selectedTemplate, setSelectedTemplate] = useState("");
  const [customTemplatePath, setCustomTemplatePath] = useState(""); // desktop
  const [customTemplateBlobUrl, setCustomTemplateBlobUrl] = useState(""); // browser
  const [customTemplateName, setCustomTemplateName] = useState("");
  const [templateOffset, setTemplateOffset] = useState(null);
  const [templateStatus, setTemplateStatus] = useState("");

  const [analysisResults, setAnalysisResults] = useState(null);
  const [analysisStatus, setAnalysisStatus] = useState("");
  // "asymmetry" | "metopic" - only meaningful when a facial result carries
  // both (see craniumpy_core.metopic's module docstring) - AnalysisPanel's
  // mode toggle sets this, and it's what picks which live viewer overlay
  // shows (see the results-fetch effect below).
  const [analysisViewMode, setAnalysisViewMode] = useState("metopic");
  // mesh opacity while an Analysis overlay (HC-line, heatmap, or metopic
  // contour) is showing - never touches the overlay's own lines/markers,
  // just the underlying mesh surface (see Viewer.jsx's setMeshOpacity).
  // same slider for cranial and facial. 0.35 default keeps the overlay
  // readable without hiding the mesh surface entirely - see Viewer.jsx's
  // ANALYSIS_DEFAULT_MESH_OPACITY, which this mirrors.
  const [analysisMeshOpacity, setAnalysisMeshOpacity] = useState(0.35);
  // whether the NICP-fitted mesh (rather than the patient's own plain
  // result mesh) is what the viewer should be showing - a real user
  // choice (PreprocessingPanel's "continue with NICP mesh" checkbox, see
  // handleUseNicpMeshChange), not just a transient flag: it starts true
  // the moment a fit succeeds (see handleFitTemplate) but then persists
  // across workspace switches until the user says otherwise, the same way
  // every other per-target preprocessing choice does (see
  // captureTargetSnapshot/applyTargetSnapshot). craniometrics/frontal-
  // bossing/metopic overlays are all plain 3D points/lines, independent of
  // the mesh's own vertex layout, so they read correctly on either mesh -
  // but the asymmetry heatmap is a literal per-VERTEX-INDEX color array
  // computed against result_mesh's own vertices (see
  // craniumpy_core.asymmetry), so the Analysis-tab overlay effect below
  // always shows result_mesh specifically while asymmetry's heatmap is the
  // active view, regardless of this - there's no valid way to show a
  // result_mesh-indexed heatmap on the NICP mesh's own, entirely different
  // vertex set.
  const [showingNicpResult, setShowingNicpResult] = useState(false);
  // whether a NICP fit has actually SUCCEEDED for the current session+
  // target - separate from showingNicpResult (which the user can toggle
  // freely once this is true) so unchecking "continue with NICP mesh"
  // doesn't also hide the checkbox itself. reset alongside showingNicpResult
  // everywhere that resets it; never touched by the checkbox.
  const [nicpResultReady, setNicpResultReady] = useState(false);
  const [exportingAnalysis, setExportingAnalysis] = useState(false);
  const [exportAnalysisStatus, setExportAnalysisStatus] = useState("");
  // separate from exportAnalysisStatus above so the two lines can't get
  // concatenated/overwrite each other - only set on a successful desktop
  // save that actually targeted a cohort file (cohortMode !== "none"), see
  // handleExportAnalysis. cleared alongside it everywhere else.
  const [exportCohortStatus, setExportCohortStatus] = useState("");
  // "export analysis" checkboxes (AnalysisPanel, above the export button) -
  // a standing preference like saveDestDir/cohortMode below, not
  // per-target/per-run state, so it deliberately isn't reset by
  // resetPreprocessingState or the target-switch snapshot machinery.
  const [exportMeasurements, setExportMeasurements] = useState(true);
  const [exportAsymmetry, setExportAsymmetry] = useState(true);

  // patient/visit metadata form (sidebar) - see PatientMetadataForm.jsx and
  // api/schemas.py's PatientMetadata. cohortMode/cohortPath deliberately
  // DON'T reset on a fresh upload (see handleUploaded) - unlike the 6
  // per-patient fields, "which cohort file am I building" is a
  // batch-level choice that should survive across a whole session of
  // uploading one patient after another, not just one.
  const [patientMetadata, setPatientMetadata] = useState(BLANK_PATIENT_METADATA);
  const [cohortMode, setCohortMode] = useState("none"); // "none" | "create" | "append"
  const [cohortPath, setCohortPath] = useState(null);
  // what to show for it: the path itself on desktop, the picked folder's
  // name in the browser (where python sees it under /cohort)
  const [cohortLabel, setCohortLabel] = useState(null);
  // "load from cohort" dropdown (PatientMetadataForm.jsx) - replaces the
  // old standalone "same patient, new image" checkbox. cohortPatients is
  // this cohort's own patient list (see api/results_bundle.py's
  // list_cohort_patients), fetched whenever cohortPath changes/refreshes;
  // selectedCohortPatientId is which one (if any) is currently picked.
  // picking one freezes the form exactly like the old checkbox did (see
  // handleCohortPatientSelect/handleUploaded below) - a fresh upload keeps
  // every field except file_name/file_path (always overwritten - see
  // PER_IMAGE_METADATA_FIELDS' own comment) and PER_IMAGE_METADATA_FIELDS
  // (reset blank, since those genuinely need new input for a new image).
  // stays selected across uploads until the user picks "new patient" -
  // processing a third, fourth, ... image of the same patient in a row
  // shouldn't need reselecting each time.
  const [cohortPatients, setCohortPatients] = useState([]);
  const [selectedCohortPatientId, setSelectedCohortPatientId] = useState("");

  async function handleUploaded({
    sessionId: newSessionId,
    meshLabel: newMeshLabel,
    filePath: newFilePath,
    selectionHasTexture: newSelectionHasTexture,
    registeredFrame,
  }) {
    releaseSessionIfUnused(sessionId); // release whatever session this one is replacing, unless Longitudinal still holds it
    setSessionId(newSessionId);
    setMeshLabel(newMeshLabel);
    // the mesh's own geometry first, its file name as a fallback
    setSkipTarget(registeredFrame ?? targetFromMeshName(newMeshLabel) ?? target);
    setSelectionHasTexture(newSelectionHasTexture);
    setWireframe(false);
    setDropStatus("");
    resetPreprocessingState();
    if (selectedCohortPatientId) {
      // everything except file_name/file_path carries over unchanged, then
      // the per-image fields reset blank for fresh input - see
      // PER_IMAGE_METADATA_FIELDS.
      setPatientMetadata((prev) => {
        const next = { ...prev, file_name: newMeshLabel || "", file_path: newFilePath || "" };
        for (const field of PER_IMAGE_METADATA_FIELDS) next[field] = "";
        return next;
      });
    } else {
      // a fresh mesh means a new patient - carrying over the previous
      // patient's sex/treatment/etc by accident is worse than having to
      // retype, so every field resets, not just the identity ones.
      setPatientMetadata({ ...BLANK_PATIENT_METADATA, file_name: newMeshLabel || "", file_path: newFilePath || "" });
    }
    // viewerRef.current can be null if the user switched away from the
    // Patients workspace while the upload request itself was still in
    // flight (unmounting Viewer) - the session still opened successfully,
    // so state below still applies; redisplayCurrentPatientMesh picks the
    // mesh back up once the user returns to this workspace.
    if (viewerRef.current) {
      const { hasTexture: loadedHasTexture } = await viewerRef.current.displayMesh(meshUrl(newSessionId), {
        selectionHasTexture: newSelectionHasTexture,
      });
      displayedMeshKeyRef.current = meshDisplayKey(newSessionId, target, "original");
      setHasTexture(loadedHasTexture);
      setTextureEnabled(loadedHasTexture);
    }
    setMeshRevision((n) => n + 1);
    // jump straight to the region-of-interest picker (Preprocessing's own
    // first control) instead of leaving the user on the Data tab having to
    // find it themselves - same "auto-advance after an async action"
    // pattern handleSkipPreprocessing already uses for Analysis.
    setActiveWorkspace("preprocessing");
  }

  // dropped onto the viewer canvas (see Viewer.jsx's onFilesDropped) - an
  // alternative to UploadPanel's "choose file(s)..." browse button, only
  // wired up while the Data tab is active (see the Viewer prop below).
  // plain browser drag-and-drop never exposes a real filesystem path (same
  // limitation UploadPanel's own <input type=file> branch has) - in the
  // desktop app, waitForNativeDropPaths races pywebview's own native drop
  // resolution (see desktop/app.py's _register_native_drop) against a
  // short timeout, and if every dropped file resolved to a real path, this
  // opens straight from those paths instead - the exact same
  // openFromPaths flow "choose file(s)..." itself uses, so a dropped mesh
  // gets file_path pre-filled and can save straight back next to its
  // source, same as a browsed one. falls back to the plain browser-bytes
  // upload (no real path) whenever that didn't happen - the web app
  // always, or the rare case a path didn't resolve in time.
  async function handleFilesDropped(files) {
    const names = files.map((f) => f.name);
    if (!hasMeshFile(names)) {
      setDropStatus("No .ply/.obj/.stl found in the files you dropped");
      return;
    }
    setDropStatus("Uploading...");
    try {
      const nativePaths = await waitForNativeDropPaths(names);
      const resolvedPaths = nativePaths && names.every((n) => nativePaths[n]) ? names.map((n) => nativePaths[n]) : null;

      const { sessionId: newSessionId, registeredFrame } = resolvedPaths
        ? await openFromPaths(resolvedPaths)
        : await uploadSession(files);
      const primaryName = primaryMeshFile(names);
      const filePath = resolvedPaths && primaryName ? resolvedPaths[names.indexOf(primaryName)] : "";

      // no success message - handleUploaded already clears dropStatus
      // (see its own setDropStatus("") near the top) as part of loading
      // the mesh, so the viewer just shows the loaded mesh, not text
      // sitting in the middle of it. (browsing still shows its own
      // vertex/face count, in UploadPanel's own sidebar status line - that
      // one isn't overlaid on the 3D view, so it stays.)
      await handleUploaded({
        sessionId: newSessionId,
        meshLabel: primaryName ?? "",
        filePath,
        selectionHasTexture: hasTextureFile(names),
        registeredFrame,
      });
    } catch (err) {
      setDropStatus(`Upload failed: ${err.message}`);
    }
  }

  // "replace current mesh?" gate in front of handleFilesDropped - dropping
  // a file onto a viewer that already has something loaded used to replace
  // it silently, on this viewer and every other one in the app alike (see
  // TimepointSlot.jsx's own onFilesDropped for the Longitudinal Compare
  // viewers). skips the gate entirely when there's nothing loaded yet, same
  // as before.
  function handleFilesDroppedGate(files) {
    if (sessionId != null) {
      setPendingDropFiles(files);
      return;
    }
    handleFilesDropped(files);
  }

  function confirmReplaceMesh() {
    const files = pendingDropFiles;
    setPendingDropFiles(null);
    handleFilesDropped(files);
  }

  function handlePatientMetadataFieldChange(field, value) {
    setPatientMetadata((prev) => ({ ...prev, [field]: value }));
  }

  // "none" clears the cohort target immediately. "create"/"append" open the
  // matching native dialog (Save vs Open - see desktop/app.py's
  // pick_excel_file) and only commit to the new mode once a real path comes
  // back, so a cancelled dialog leaves the previous choice in place instead
  // of silently switching to a mode with no path behind it. either way, a
  // freshly (re)picked cohort also refreshes cohortPatients - a "create"
  // pick almost always comes back empty (nothing saved into a brand new
  // file yet), but "append" is picking an EXISTING file specifically to
  // read prior patients back out of, so it has to actually fetch.
  async function handleCohortModeChange(mode) {
    if (mode === "none") {
      setCohortMode("none");
      setCohortPath(null);
      setCohortLabel(null);
      setCohortPatients([]);
      setSelectedCohortPatientId("");
      return;
    }
    let path = null;
    let label = null;
    if (isDesktopApp()) {
      path = await pickExcelFileNative(mode === "create", (msg) =>
        setExportAnalysisStatus(`Couldn't open the file picker: ${msg}`)
      );
      label = path;
    } else {
      try {
        const picked = await pickCohortFolder(mode === "create");
        path = picked?.path ?? null;
        label = picked?.label ?? null;
      } catch (err) {
        setExportAnalysisStatus(`Couldn't open the cohort folder: ${err.message}`);
      }
    }
    if (path) {
      setCohortMode(mode);
      setCohortPath(path);
      setCohortLabel(label);
      setSelectedCohortPatientId("");
      try {
        setCohortPatients(await listCohortPatients(path));
      } catch {
        setCohortPatients([]);
      }
    }
  }

  // picking a patient_id from PatientMetadataForm's "load from cohort"
  // dropdown - freezes the form onto that patient's own details, read back
  // from this cohort (see api/results_bundle.py's list_cohort_patients),
  // the same way the old "same patient, new image" checkbox froze onto
  // whatever was already typed in. "" (the "new patient" option) just
  // un-freezes without touching any field, same as unchecking that old
  // checkbox did.
  function handleCohortPatientSelect(patientId) {
    setSelectedCohortPatientId(patientId);
    if (!patientId) return;
    const picked = cohortPatients.find((p) => p.patient_id === patientId);
    if (!picked) return;
    setPatientMetadata((prev) => ({
      ...prev,
      patient_id: picked.patient_id,
      date_of_birth: picked.date_of_birth,
      diagnosis: picked.diagnosis,
      sex: picked.sex,
      treatment: picked.treatment,
      date_of_intervention: picked.date_of_intervention,
    }));
  }

  function resetPreprocessingState() {
    setLandmarks({});
    setAutoLandmarks(null);
    closeProtrusionReview();
    setProtrusionsRemoved(0);
    setTargetSnapshots({});
    setAlignSucceeded(false);
    setAdjustingInAlignedFrame(false);
    setRegisteredTransform(null);
    setPipelineRan(false);
    setLandmarksChangedSinceAlign(true);
    setAlignStatus("");
    setRunningPipeline(false);
    setRunStarted(false);
    setRunProgress(0);
    setRunStatus("");
    setRunError(false);
    setShowTemplateOverlay(false);
    nicpPollingRef.current = false;
    setFittingTemplate(false);
    setNicpFitStarted(false);
    setNicpProgress(0);
    setNicpStatus("");
    setNicpError(false);
    setShowingNicpResult(false);
    setNicpResultReady(false);
    setSaveMeshesStatus("");
    setSaveDestDir(null);
    setLastSavedMeshesFolder(null);
    setLastSavedAnalysisFolder(null);
    setAnalysisResults(null);
    setAnalysisStatus("");
    setExportingAnalysis(false);
    setExportAnalysisStatus("");
    setExportCohortStatus("");
    setSkipPreprocessingMode(false);
    setClipPreviewGeometry(null);
    setSphereAdjust(BLANK_SPHERE_ADJUST);
    setSphereConfirmed(false);
    setLastRunSettings(null);
    hideClipPreview();
  }

  // the sphere is the one part of the preview the user can drag around, and
  // it has to answer immediately - this moves and rescales the drawn sphere
  // in place rather than rebuilding the overlay on every slider tick.
  useEffect(() => {
    viewerRef.current?.updateClipSphere(sphereAdjustToOverlay(sphereAdjust));
  }, [sphereAdjust]);

  // the registered frame is the frame the clip geometry is expressed in,
  // so right after align is the one moment the planes can be drawn
  // honestly. both regions go up at once - clicking the unselected one's
  // disc is just another way to switch target (see clipPreviewOverlay.js).
  async function refreshClipPreview(activeTarget) {
    const request = ++clipPreviewRequestRef.current;
    if (!sessionId || !viewerRef.current) return;
    try {
      const [cranium, face] = await Promise.all([
        getClipPreview(sessionId, "cranium"),
        getClipPreview(sessionId, "face"),
      ]);
      if (request !== clipPreviewRequestRef.current) return;
      setClipPreviewGeometry({ cranium, face });
      viewerRef.current?.showClipPreview(
        { cranium, face },
        { selectedTarget: activeTarget, onSelectTarget: (next) => handleTargetChangeRef.current?.(next) },
      );
      // a re-show (target switch, restored target) rebuilds the sphere at
      // its default size - put the user's adjustment back on it.
      viewerRef.current?.updateClipSphere(sphereAdjustToOverlay(sphereAdjustRef.current));
    } catch {
      // it's a preview - failing to draw it must never read as a failure
      // of the align it hangs off, so this stays silent.
    }
  }

  function hideClipPreview() {
    clipPreviewRequestRef.current += 1;
    viewerRef.current?.hideClipPreview();
  }

  // the preview belongs on screen exactly while the selected target is
  // aligned but not yet clipped. meshRevision is in here because loading
  // any mesh drops the preview (see Viewer.jsx's displayMesh) - a target
  // switch, a quiet re-align, or a fresh Viewer after coming back from
  // another workspace all land here and get it redrawn.
  const clipPreviewWanted = appMode === "patients" && sessionId != null && alignSucceeded && !pipelineRan && !runningPipeline && !protrusionReview;
  useEffect(() => {
    if (clipPreviewWanted) refreshClipPreview(target);
    else hideClipPreview();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clipPreviewWanted, target, meshRevision]);

  function closeProtrusionReview() {
    protrusionRequestRef.current += 1;
    setProtrusionReview(null);
    setProtrusionBusy(false);
    setProtrusionStatus("");
    setProtrusionHighlight(null);
    setProtrusionManual(false);
  }

  function handleToggleProtrusion(id) {
    setProtrusionReview((prev) =>
      prev && {
        ...prev,
        selected: prev.selected.includes(id) ? prev.selected.filter((s) => s !== id) : [...prev.selected, id],
      },
    );
  }

  // meshRevision for the same reason as the clip preview: loading a mesh
  // takes the overlay down with it.
  const protrusionAreas = protrusionReview?.areas ?? null;
  const protrusionSelection = protrusionReview?.selected;
  useEffect(() => {
    viewerRef.current?.showProtrusions(protrusionAreas, handleToggleProtrusion);
  }, [protrusionAreas, meshRevision, appMode]);
  useEffect(() => {
    if (protrusionSelection) viewerRef.current?.styleProtrusions(protrusionSelection, protrusionHighlight);
  }, [protrusionSelection, protrusionHighlight, protrusionAreas, meshRevision, appMode]);

  async function handleFindProtrusions() {
    const request = ++protrusionRequestRef.current;
    setProtrusionBusy(true);
    setProtrusionStatus("");
    try {
      const { areas, missing_percent: missingPercent } = await findProtrusions(sessionId);
      if (request !== protrusionRequestRef.current) return;
      // wide bulges can be real skull shape, so those are for the user to tick
      setProtrusionReview({ areas, missingPercent, selected: areas.filter((a) => a.kind === "sharp").map((a) => a.id) });
    } catch (err) {
      if (request === protrusionRequestRef.current) setProtrusionStatus(`search failed: ${err.message}`);
    } finally {
      if (request === protrusionRequestRef.current) setProtrusionBusy(false);
    }
  }

  async function handleAddProtrusion(point) {
    if (protrusionBusy || !protrusionManual) return;
    const request = ++protrusionRequestRef.current;
    setProtrusionBusy(true);
    setProtrusionStatus("adding area...");
    try {
      const area = await addProtrusion(sessionId, point, protrusionRadius);
      if (request !== protrusionRequestRef.current) return;
      setProtrusionReview((prev) => prev && { ...prev, areas: [...prev.areas, area], selected: [...prev.selected, area.id] });
      setProtrusionStatus("");
    } catch (err) {
      if (request === protrusionRequestRef.current) setProtrusionStatus(`couldn't add an area there: ${err.message}`);
    } finally {
      if (request === protrusionRequestRef.current) setProtrusionBusy(false);
    }
  }

  // ids empty = undo. the scan itself changes, so both targets start again
  // from the align step (same picks, no clicking needed).
  async function handleRemoveProtrusions(ids) {
    setProtrusionBusy(true);
    setProtrusionStatus(ids.length ? "removing..." : "putting the scan back...");
    try {
      await removeProtrusions(sessionId, ids);
      setTargetSnapshots({});
      setProtrusionsRemoved(ids.length);
      closeProtrusionReview();
      await handleAlign();
    } catch (err) {
      setProtrusionBusy(false);
      setProtrusionStatus(`failed: ${err.message}`);
    }
  }

  // desktop-only: opens the native folder dialog and remembers the choice
  // for both "save meshes" and "export analysis" - null (the default)
  // means "next to the original mesh file", handled entirely on the
  // backend (see api/schemas.py's SaveRequest.dest_dir).
  async function handleChooseSaveFolder() {
    const folder = await pickFolderNative((msg) => setSaveMeshesStatus(`Couldn't open the folder picker: ${msg}`));
    if (folder) setSaveDestDir(folder);
  }

  function handleUseDefaultSaveFolder() {
    setSaveDestDir(null);
  }

  // "go to save folder" (SaveFolderControl.jsx) - folder is whichever of
  // lastSavedMeshesFolder/lastSavedAnalysisFolder the caller's own control
  // is showing; the button itself is already disabled whenever that's
  // null, so a real call here always has a real folder to open.
  async function handleGoToSaveFolder(folder) {
    await openFolderNative(folder, (msg) => setSaveMeshesStatus(`Couldn't open the folder: ${msg}`));
  }

  // called automatically after Align/Preprocess Mesh/NICP fit succeeds -
  // desktop-only (writes straight next to the source file, or saveDestDir if
  // the user picked one via "change save folder..."). a 400 (no real source
  // path for this session - e.g. a plain browser upload) is a silent no-op
  // here rather than falling back to a forced zip download: that fallback
  // made sense for an explicit button click, but auto-triggering a browser
  // download after every Align click would be a surprising side effect of
  // something meant to be quiet/automatic.
  async function autoSaveMeshes() {
    if (!isDesktopApp()) return;
    setSaveMeshesStatus("Saving...");
    try {
      const { saved_to: savedTo } = await saveMeshes(sessionId, saveDestDir, comTranslation);
      setSaveMeshesStatus(`Saved to ${savedTo}`);
      setLastSavedMeshesFolder(savedTo);
    } catch (err) {
      if (err.status === 400) {
        // this function already returned early in browser mode, so a 400
        // here only ever means the ONE thing: this session has no real
        // file path to save next to (see api/routers/mesh.py's
        // _resolve_dest_dir). that happens to a mesh whose native path
        // never resolved - a drag-drop that fell back to a plain browser
        // upload (see handleFilesDropped). clearing the status silently
        // made that indistinguishable from a save that worked, so nothing
        // ever appeared next to the mesh and nothing said why.
        setSaveMeshesStatus(
          'Not saved automatically: this mesh was not opened from a file path. ' +
            'Use "change save folder..." below to pick where results should go.'
        );
        return;
      }
      setSaveMeshesStatus(`Save failed: ${err.message}`);
    }
  }

  useEffect(() => {
    fetchShippedTemplates()
      .then(setShippedTemplates)
      .catch(() => {});
  }, []);

  // re-derives the default template choice whenever target changes,
  // preferring whatever was last picked for that target (remembered
  // per-target, same as legacy) - ported from
  // frontend_legacy/app.js's populateTemplateSelect.
  //
  // gated on shippedTemplates actually being loaded: setting
  // selectedTemplate before the <select>'s real options exist briefly
  // renders a value with nothing to match it, and the browser's own
  // selection-repair for that mismatch can fire a spurious change event
  // once the options do arrive - which looks exactly like the user
  // picking "custom" and gets persisted to localStorage. waiting for the
  // list avoids ever rendering that mismatch in the first place.
  useEffect(() => {
    if (shippedTemplates.length === 0) return;
    const remembered = localStorage.getItem(templateChoiceStorageKey(target));
    setSelectedTemplate(remembered || defaultTemplateForTarget(target, useAltFrontal, comTranslation));
    setCustomTemplatePath(localStorage.getItem(customTemplatePathStorageKey(target)) || "");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target, shippedTemplates]);

  // the shipped cranial templates come in four variants - one per
  // (frontal landmark, CoM) combination - because each is built in that
  // exact registered frame. so unlike a remembered *preference*, which
  // frame is correct isn't the user's choice at all: ticking the 4th
  // landmark or toggling CoM changes which of the four is the only one
  // that will line up, and leaving the previous pick selected shows an
  // overlay that's visibly offset from a perfectly good registration.
  // switching automatically is the point.
  //
  // "custom" is left alone - if the user picked their own file, they mean
  // it, and there's no variant of it to switch to.
  useEffect(() => {
    if (shippedTemplates.length === 0) return;
    if (target !== "cranium" || selectedTemplate === "custom") return;
    const derived = defaultTemplateForTarget(target, useAltFrontal, comTranslation);
    if (derived === selectedTemplate) return;
    setSelectedTemplate(derived);
    localStorage.setItem(templateChoiceStorageKey(target), derived);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [useAltFrontal, comTranslation, shippedTemplates]);

  function handleTemplateChange(name) {
    setSelectedTemplate(name);
    localStorage.setItem(templateChoiceStorageKey(target), name);
  }

  async function handleCustomTemplateBrowse() {
    const paths = await pickFileNative(false, (msg) => setTemplateStatus(`Couldn't open the file picker: ${msg}`));
    if (!paths || paths.length === 0) return;
    setCustomTemplatePath(paths[0]);
    localStorage.setItem(customTemplatePathStorageKey(target), paths[0]);
  }

  async function handleCustomTemplateFile(file) {
    if (!file) return;
    try {
      if (customTemplateBlobUrl) URL.revokeObjectURL(customTemplateBlobUrl);
      const blobUrl = await uploadCustomTemplate(file);
      setCustomTemplateBlobUrl(blobUrl);
      setCustomTemplateName(file.name);
    } catch (err) {
      setTemplateStatus(`Upload failed: ${err.message}`);
    }
  }

  // resolves the current template selection to a loadable GLB url - null
  // if "custom" is picked but nothing's actually there yet.
  function resolveTemplateUrl() {
    if (selectedTemplate !== "custom") return templateMeshUrl(selectedTemplate);
    return isDesktopApp() ? (customTemplatePath ? customTemplateMeshUrl(customTemplatePath) : null) : customTemplateBlobUrl || null;
  }

  // gated on pipelineRan, not just showTemplateOverlay - comparing against
  // an /align-only mesh (no repair/CoM-nudge/clip yet) is misleading, so
  // the comparison only ever runs against a completed "preprocess mesh"
  // result. PreprocessingPanel only renders the checkbox once pipelineRan
  // anyway, but this covers the case where pipelineRan flips back to false
  // (reset) while a comparison from a previous run was still showing.
  //
  // also gated on being on the Preprocessing tab specifically - the
  // checkbox living there is a Preprocessing-workspace control, and its
  // state staying checked shouldn't make the template comparison bleed
  // into the Analysis workspace's own overlays (HC-line, heatmap, forehead
  // morphology, frontal bossing) once the user switches tabs. switching
  // back to Preprocessing with the checkbox still on re-shows it exactly
  // as it was, no re-toggle needed.
  useEffect(() => {
    async function refresh() {
      if (!showTemplateOverlay || !pipelineRan || activeWorkspace !== "preprocessing") {
        viewerRef.current?.hideTemplateOverlay();
        setTemplateOffset(null);
        setTemplateStatus("");
        return;
      }
      const url = resolveTemplateUrl();
      if (!url) {
        setTemplateStatus("Pick a custom template file first.");
        setTemplateOffset(null);
        return;
      }
      if (!viewerRef.current) return; // switched away from Patients mid-load
      const offset = await viewerRef.current.showTemplateOverlay(url);
      setTemplateOffset(offset);
      setTemplateStatus(offset ? "" : "Upload a mesh first.");
    }
    refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    showTemplateOverlay,
    pipelineRan,
    activeWorkspace,
    selectedTemplate,
    customTemplatePath,
    customTemplateBlobUrl,
    meshRevision,
  ]);

  // the mesh currently on screen is the aligned one for as long as
  // alignSucceeded holds (reset is the only thing that reverts to the
  // original) - so any point raycast off it, whether from a fresh pick or
  // a drag, is in the aligned frame and needs converting back to raw for
  // storage. this is keyed on alignSucceeded rather than
  // adjustingInAlignedFrame (which is a marker-visibility toggle, not a
  // frame indicator) - the bug this fixes: picking a new landmark (e.g.
  // the secondary frontal one, added after an initial align) always used
  // to store the raw click point untransformed, silently corrupting it.
  function handlePick(point) {
    const raw = alignSucceeded ? applyInverseTransform(point, registeredTransform) : point;
    setLandmarks((prev) => {
      const name = nextUnpickedLandmark(prev, altFrontalActive);
      return name ? { ...prev, [name]: raw } : prev;
    });
    setLandmarksChangedSinceAlign(true);
  }

  function handleDrag(name, point) {
    const raw = alignSucceeded ? applyInverseTransform(point, registeredTransform) : point;
    setLandmarks((prev) => ({ ...prev, [name]: raw }));
    setAutoLandmarks((prev) => {
      if (!prev?.flags?.[name]) return prev;
      const { [name]: _checked, ...flags } = prev.flags;
      return { ...prev, flags };
    });
    setLandmarksChangedSinceAlign(true);
  }

  // everything about the CURRENT target's preprocessing/analysis scene that
  // isn't already covered by another restore mechanism - selectedTemplate/
  // customTemplatePath/templateOffset are deliberately left out, since the
  // existing localStorage-backed effect (above) and the template-overlay
  // effect (below) already re-derive those from target on their own any
  // time it changes, snapshotting them here would just fight that. nicpParams
  // is a standing preference, not per-scene, so it's left alone too.
  //
  // alignSucceeded/landmarksChangedSinceAlign/registeredTransform/
  // adjustingInAlignedFrame/alignStatus are ALSO deliberately left out, for
  // a similar but stronger reason: landmarks are shared across targets (see
  // the landmarks state above), and register()'s core landmark-triangle fit
  // - the part registeredTransform actually captures - doesn't depend on
  // target at all (only an unrelated, purely-cosmetic recenter step
  // downstream of it does, for facial specifically - see
  // craniumpy_core.pipeline.register). so "aligned, landmarks unchanged" is
  // just as true after switching target as it was before - forcing the
  // user back through "align" again on every switch would be asking them
  // to redo something that's still valid. handleTargetChange below quietly
  // re-runs align (cheap - no repair/decimation, unlike clip/run) against
  // the new target when this holds, purely to keep the registered-mesh
  // preview accurate; align/adjust picks themselves stay exactly as they
  // were throughout, never flipping back to "not yet aligned".
  function captureTargetSnapshot() {
    return {
      meshStage: pipelineRan ? "result" : alignSucceeded ? "registered" : "original",
      showingNicpResult,
      nicpResultReady,
      pipelineRan,
      runStarted,
      runProgress,
      runStatus,
      runError,
      comTranslation,
      resampleMode,
      vertexCount,
      showTemplateOverlay,
      fittingTemplate,
      nicpFitStarted,
      nicpProgress,
      nicpStatus,
      nicpError,
      saveMeshesStatus,
      lastSavedMeshesFolder,
      analysisResults,
      analysisStatus,
      analysisViewMode,
      exportingAnalysis,
      exportAnalysisStatus,
      exportCohortStatus,
      lastSavedAnalysisFolder,
      skipPreprocessingMode,
      lastRunSettings,
    };
  }

  function applyTargetSnapshot(snapshot) {
    setPipelineRan(snapshot.pipelineRan);
    setRunStarted(snapshot.runStarted);
    setRunProgress(snapshot.runProgress);
    setRunStatus(snapshot.runStatus);
    setRunError(snapshot.runError);
    setComTranslation(snapshot.comTranslation);
    setResampleMode(snapshot.resampleMode);
    setVertexCount(snapshot.vertexCount);
    setShowTemplateOverlay(snapshot.showTemplateOverlay);
    setFittingTemplate(snapshot.fittingTemplate);
    setNicpFitStarted(snapshot.nicpFitStarted);
    setNicpProgress(snapshot.nicpProgress);
    setNicpStatus(snapshot.nicpStatus);
    setNicpError(snapshot.nicpError);
    setShowingNicpResult(snapshot.showingNicpResult);
    setNicpResultReady(snapshot.nicpResultReady);
    setSaveMeshesStatus(snapshot.saveMeshesStatus);
    setLastSavedMeshesFolder(snapshot.lastSavedMeshesFolder);
    setAnalysisResults(snapshot.analysisResults);
    setAnalysisStatus(snapshot.analysisStatus);
    setAnalysisViewMode(snapshot.analysisViewMode);
    setExportingAnalysis(snapshot.exportingAnalysis);
    setExportAnalysisStatus(snapshot.exportAnalysisStatus);
    setExportCohortStatus(snapshot.exportCohortStatus);
    setLastSavedAnalysisFolder(snapshot.lastSavedAnalysisFolder);
    setSkipPreprocessingMode(snapshot.skipPreprocessingMode);
    setLastRunSettings(snapshot.lastRunSettings ?? null);
  }

  // a target that's never been clipped/run this session - same "nothing
  // done yet" state resetPreprocessingState puts a fresh upload in, minus
  // the fields that aren't target-scoped (landmarks, the align state, saveDestDir, ...).
  function applyBlankTargetState() {
    setPipelineRan(false);
    setRunStarted(false);
    setRunProgress(0);
    setRunStatus("");
    setRunError(false);
    setShowTemplateOverlay(false);
    setFittingTemplate(false);
    setNicpFitStarted(false);
    setNicpProgress(0);
    setNicpStatus("");
    setNicpError(false);
    setShowingNicpResult(false);
    setNicpResultReady(false);
    setSaveMeshesStatus("");
    setLastSavedMeshesFolder(null);
    setAnalysisResults(null);
    setAnalysisStatus("");
    setAnalysisViewMode("metopic");
    setExportingAnalysis(false);
    setExportAnalysisStatus("");
    setLastSavedAnalysisFolder(null);
    setExportCohortStatus("");
    setSkipPreprocessingMode(false);
    setLastRunSettings(null);
  }

  // snapshots the OLD target's scene, then either restores NEW target's own
  // snapshot (if both the frontend and the backend agree one exists) or
  // resets its clip/run state to blank - either way with zero
  // recomputation, no automatic re-running of clip/run. the backend's own
  // restored flag (see api/sessions.py's Session.switch_active_target) is
  // what actually decides which branch to take: the frontend snapshot
  // always exists exactly when the backend one does, since
  // handleTargetChange is the only place either gets written, but trusting
  // the backend keeps the two from ever being able to drift - the backend
  // fields are what save/export actually reads, so they're the ones that
  // matter.
  //
  // align is deliberately handled separately from both of those branches -
  // see captureTargetSnapshot's comment for why it isn't target-scoped at
  // all. a target that's otherwise blank still gets a quiet, cheap re-align
  // (no repair/decimation, unlike clip/run) when the landmarks that
  // produced alignSucceeded are still unchanged, purely to keep the
  // registered-mesh preview accurate for the new target - align/adjust
  // picks themselves never flip back to "not yet aligned" over this.
  async function handleTargetChange(newTarget) {
    if (newTarget === target) return;
    closeProtrusionReview();
    // the two targets' trim spheres are arrived at differently (a fixed
    // 175mm against a multiple of this patient's inter-tragus distance), so
    // carrying an adjustment across would mean something else on arrival.
    setSphereAdjust(BLANK_SPHERE_ADJUST);
    sphereAdjustRef.current = BLANK_SPHERE_ADJUST;
    setSphereConfirmed(false);
    const oldTarget = target;
    const outgoingSnapshot = captureTargetSnapshot();
    setTargetSnapshots((prev) => ({ ...prev, [oldTarget]: outgoingSnapshot }));

    // the 4th (secondary frontal) landmark is a cranium-only option, but it
    // stays picked across a switch to the face - see altFrontalActive. it
    // used to be deleted here, which marked the alignment stale, so the
    // face never got its quiet re-align and coming back to the cranium
    // meant picking subnasale again.
    setTarget(newTarget);

    let restored = false;
    if (sessionId) {
      try {
        ({ restored } = await switchTarget(sessionId, newTarget));
      } catch {
        // no session yet, or the switch itself failed - fall through to the
        // blank-state branch below, same as a target that was never run.
      }
    }

    const incomingSnapshot = targetSnapshots[newTarget];
    if (restored && incomingSnapshot) {
      applyTargetSnapshot(incomingSnapshot);
      if (sessionId) {
        // on the Analysis tab, with a completed run, the Analysis-tab
        // overlay effect below (watching analysisResults/analysisViewMode,
        // both of which applyTargetSnapshot just changed) is ABOUT to
        // notice this and reload+decorate the result/nicp-result mesh
        // itself, in one place - doing it again here would race it: two
        // independent displayMesh calls for the same key, with no
        // guarantee which one's showMeasurementsOverlay/setMeshOpacity
        // work (only that effect does that part) actually lands on the
        // mesh that ends up on screen. that was the "switch target twice,
        // come back to Analysis, mesh is no longer opaque/overlay-less"
        // bug - and the same race could just as easily have landed on the
        // plain result mesh instead of the NICP one when "continue with
        // NICP mesh" was on, for the identical reason. also deliberately
        // NOT bumping meshRevision in this case: that would additionally
        // trigger the results-fetch effect to re-fetch already-correct
        // (just-restored) results AND reset analysisViewMode back to its
        // default, undoing what applyTargetSnapshot above just restored.
        const onAnalysisTabWithResults = activeWorkspace === "analysis" && incomingSnapshot.pipelineRan;
        if (!onAnalysisTabWithResults) {
          const descriptor = incomingSnapshot.showingNicpResult ? "nicp-result" : incomingSnapshot.meshStage;
          const neededKey = meshDisplayKey(sessionId, newTarget, descriptor);
          // skip the fetch/GLTF-parse/camera-refit entirely when what's
          // already on screen is already exactly this - e.g. toggling back
          // and forth without touching anything else in between.
          if (displayedMeshKeyRef.current !== neededKey && viewerRef.current) {
            await viewerRef.current.displayMesh(
              incomingSnapshot.showingNicpResult ? nicpResultMeshUrl(sessionId) : meshUrl(sessionId, incomingSnapshot.meshStage),
              { selectionHasTexture: incomingSnapshot.showingNicpResult ? false : selectionHasTexture },
            );
            displayedMeshKeyRef.current = neededKey;
          }
          setMeshRevision((n) => n + 1);
        }
      }
      // the two targets' registrations differ (the facial one is recentred),
      // so the raw<->aligned conversion picks and drags go through has to
      // be the one for the target now on screen, not the one left behind.
      // the clip preview follows from the restored state by itself (see
      // clipPreviewWanted).
      if (sessionId) {
        try {
          setRegisteredTransform(await getRegisteredTransform(sessionId));
        } catch {
          // this target was never aligned - nothing to convert with yet
        }
      }
      return;
    }

    applyBlankTargetState();
    if (!sessionId) return;

    if (alignSucceeded && !landmarksChangedSinceAlign) {
      // still-valid landmarks - re-register (fast) against the new target
      // rather than forcing the user through "align" again. handleAlign
      // itself handles the mesh reload/key-tracking and leaves
      // alignSucceeded true throughout.
      await handleAlign(newTarget);
      return;
    }

    // never aligned at all yet (or landmarks changed) - genuinely blank,
    // same plain original mesh a fresh upload starts on. if the target
    // being LEFT was also still in that state (the common "just exploring
    // the toggle" case before picking landmarks), this is a no-op: same
    // mesh already showing.
    const neededKey = meshDisplayKey(sessionId, newTarget, "original");
    if (displayedMeshKeyRef.current !== neededKey && viewerRef.current) {
      await viewerRef.current.displayMesh(meshUrl(sessionId, "original"), { selectionHasTexture });
      displayedMeshKeyRef.current = neededKey;
    }
    setMeshRevision((n) => n + 1);
  }

  async function handleAutoLandmarks() {
    setAutoLandmarking(true);
    setAlignStatus("finding landmarks...");
    try {
      const found = await detectLandmarks(sessionId);
      const placed = { sellion: found.sellion, left_tragus: found.left_tragus, right_tragus: found.right_tragus };
      if (altFrontalActive) placed[ALT_FRONTAL_NAME] = found.subnasale;
      const flags = { ...found.flags };
      if (flags.subnasale) flags[ALT_FRONTAL_NAME] = flags.subnasale;
      setLandmarks(placed);
      setAutoLandmarks({ subnasale: found.subnasale, flags });
      setLandmarksChangedSinceAlign(true);
      const toCheck = Object.keys(flags).filter((n) => n in placed);
      setAlignStatus(
        toCheck.length
          ? `landmarks placed - check the marked ${toCheck.length === 1 ? "point" : "points"} before aligning`
          : "landmarks placed - check them, then align",
      );
    } catch (err) {
      setAlignStatus(`automated landmarking failed: ${err.message}`);
    } finally {
      setAutoLandmarking(false);
    }
  }

  function handleUseAltFrontalChange(enabled) {
    setUseAltFrontal(enabled);
    // the subnasale from automated landmarking fills the 4th point straight
    // away instead of waiting for a click
    if (enabled && autoLandmarks && !(ALT_FRONTAL_NAME in landmarks)) {
      setLandmarks((prev) => ({ ...prev, [ALT_FRONTAL_NAME]: autoLandmarks.subnasale }));
      setLandmarksChangedSinceAlign(true);
      return;
    }
    // the 4th point is picked on the aligned mesh, not on a clipped (and
    // possibly CoM-shifted) result - so ticking it after a run first goes
    // back to the clip step, where there's something to click on.
    if (enabled && pipelineRan && alignSucceeded && !(ALT_FRONTAL_NAME in landmarks)) {
      handleAlign();
    }
    if (!enabled && ALT_FRONTAL_NAME in landmarks) {
      setLandmarks((prev) => {
        const { [ALT_FRONTAL_NAME]: _drop, ...rest } = prev;
        return rest;
      });
      // dropping an already-picked point that fed the current alignment
      // means what's on screen no longer matches the active landmark set.
      setLandmarksChangedSinceAlign(true);
    }
  }

  async function handleAdjustPicks() {
    if (!alignSucceeded) return;
    // picks are adjusted on the aligned mesh - after a run, that means
    // going back to the clip step first (the result mesh is clipped and
    // may be CoM-shifted, so a click on it can't be mapped back to the
    // raw scan with the align transform).
    if (pipelineRan) await handleAlign();
    setAdjustingInAlignedFrame(true);
    setLandmarksChangedSinceAlign(true);
  }

  // "back to clip step": re-aligns with the same picks, which discards this
  // target's clip/run (repair stays cached) and puts the clip preview and
  // trim-sphere controls back - the way to re-clip with another sphere,
  // other settings, or adjusted picks without "reset" throwing the
  // landmarks away.
  async function handleBackToClipStep() {
    await handleAlign();
  }

  async function handleReset() {
    if (protrusionsRemoved > 0) {
      try {
        await removeProtrusions(sessionId, []);
      } catch (err) {
        setAlignStatus(`couldn't reset: ${err.message}`);
        return;
      }
    }
    resetPreprocessingState();
    if (viewerRef.current) {
      await viewerRef.current.displayMesh(meshUrl(sessionId, "original"), { selectionHasTexture });
      displayedMeshKeyRef.current = meshDisplayKey(sessionId, target, "original");
    }
    setMeshRevision((n) => n + 1);
  }

  // "preprocessing already performed" - treats the uploaded mesh (already
  // an _rg_C/_rg_F/_rg_CN/_rg_FN file, say) as already fully registered, and
  // jumps straight to Analysis with real numbers - no landmark picking, no
  // /align+/clip+/run. see api/routers/mesh.py's measure_registered for why
  // this reuses the Longitudinal workspace's own "already registered"
  // measurement path rather than faking a full pipeline run.
  async function handleSkipPreprocessing() {
    setAnalysisStatus("Measuring...");
    try {
      // measured as the template it was registered to - a face mesh
      // measured as a cranium gives a 30 cm head circumference
      const measureTarget = skipTarget;
      if (measureTarget !== target) setTarget(measureTarget);
      const results = await measureRegistered(sessionId, measureTarget);
      setAnalysisResults(results);
      setAnalysisViewMode("metopic");
      setAnalysisStatus("");
      setPipelineRan(true);
      setSkipPreprocessingMode(true);
      setActiveWorkspace("analysis");
    } catch (err) {
      setAnalysisStatus(`Failed to measure: ${err.message}`);
    }
  }

  // targetOverride lets handleTargetChange trigger a quiet re-align against
  // the target it's switching TO before that target-change's own setTarget
  // call has actually committed - reading the target state directly here
  // would still see the OLD value (state setters don't update the current
  // closure synchronously), sending the wrong target to the backend.
  async function handleAlign(targetOverride) {
    const alignTarget = targetOverride ?? target;
    closeProtrusionReview();
    setAligning(true);
    setAlignStatus("Preparing...");
    try {
      await startAlign(sessionId, {
        target: alignTarget,
        landmarks: LANDMARK_NAMES.map((n) => landmarks[n]),
        altFrontalLandmark: alignTarget === "cranium" && useAltFrontal ? landmarks[ALT_FRONTAL_NAME] : undefined,
      });
      const result = await pollStatus(sessionId, (stage, detail) => {
        if (stage === "error") setAlignStatus(`Error: ${detail}`);
        else if (stage !== "done") setAlignStatus(describeStage(stage, detail));
      });
      if (result.status === "done") {
        // viewerRef.current can be null here - the user switched away from
        // the Patients workspace (unmounting Viewer) while this poll was
        // still in flight. the backend job still succeeded, so every state
        // update below still applies regardless; only the live display
        // update is skippable, and redisplayCurrentPatientMesh picks the
        // right mesh stage back up once the user returns to this workspace.
        if (viewerRef.current) {
          await viewerRef.current.displayMesh(meshUrl(sessionId, "registered"), { selectionHasTexture });
          displayedMeshKeyRef.current = meshDisplayKey(sessionId, alignTarget, "registered");
        }
        setMeshRevision((n) => n + 1);
        const transform = await getRegisteredTransform(sessionId);
        setRegisteredTransform(transform);
        // a fresh align throws away this target's clip/run on the backend
        // (see /align's clear_clip_result), so the frontend goes back to
        // the same aligned, not-yet-clipped step - this is what "back to
        // clip step" and re-aligning after a run rely on.
        applyBlankTargetState();
        setAlignSucceeded(true);
        setAdjustingInAlignedFrame(false);
        setLandmarksChangedSinceAlign(false);
        setAlignStatus("Rigid alignment: ✓");
        await autoSaveMeshes();
      }
    } catch (err) {
      setAlignStatus(`Failed to start: ${err.message}`);
    } finally {
      setAligning(false);
    }
  }

  // resolves the current template selection into what /run's NicpConfig
  // needs - null if "custom" is picked in browser mode (no persisted
  // server-side mesh to point a backend job at - the browser-uploaded blob
  // only ever lived in this tab, see uploadCustomTemplate). returns
  // undefined (not null) in that unsupported-combo case so the caller can
  // tell "no template pickable at all yet" apart from "a real config".
  function resolveNicpRequestConfig() {
    if (selectedTemplate !== "custom") return { template: selectedTemplate, ...nicpParams };
    if (isDesktopApp() && customTemplatePath) return { customTemplatePath, ...nicpParams };
    return undefined;
  }

  async function handleRunPipeline() {
    closeProtrusionReview();
    // the clip is being committed - the preview has done its job (and stays
    // hidden from here on through clipPreviewWanted)
    hideClipPreview();
    setRunningPipeline(true);
    setRunStarted(true);
    setRunError(false);
    setRunProgress(0);
    setRunStatus("");
    // /clip throws away everything a previous run of this target produced
    // on the backend - the result mesh, its measurements, and any template
    // fit. leaving the frontend's copies in place meant a re-run kept
    // offering "continue with the NICP mesh" and "stage for Longitudinal"
    // for a fit that no longer existed.
    setPipelineRan(false);
    setSkipPreprocessingMode(false);
    setAnalysisResults(null);
    setShowTemplateOverlay(false);
    setShowingNicpResult(false);
    setNicpResultReady(false);
    setNicpFitStarted(false);
    setNicpProgress(0);
    setNicpStatus("");
    setNicpError(false);
    const settingsForThisRun = currentRunSettings;

    let lastPercent = 0;
    function onStage(stage, detail) {
      if (stage === "error") {
        setRunError(true);
        setRunStatus(`error: ${detail}`);
      } else if (stage !== "done") {
        // stages aren't strictly ordered - register_and_clip_cranial
        // re-registers the now-repaired mesh right after repair finishes,
        // so "register" legitimately reports a second time, after
        // "repair", on a fresh (uncached) repair. clamping to never go
        // below lastPercent keeps the bar moving forward regardless.
        const percent = Math.max(RUN_STAGE_PROGRESS[stage] ?? lastPercent, lastPercent);
        lastPercent = percent;
        setRunProgress(percent);
        setRunStatus(describeStage(stage, detail));
      }
    }

    try {
      await startClip(sessionId, {
        target,
        landmarks: LANDMARK_NAMES.map((n) => landmarks[n]),
        altFrontalLandmark: altFrontalActive ? landmarks[ALT_FRONTAL_NAME] : undefined,
        comTranslation,
        // unconfirmed means unapplied: nothing is sent and the backend
        // cuts with its own tuned sphere.
        ...sphereAdjustToRequest(sphereConfirmed ? sphereAdjust : BLANK_SPHERE_ADJUST),
      });
      const clipResult = await pollStatus(sessionId, onStage);
      if (clipResult.status !== "done") return;

      await startRun(sessionId, { nVertices: resampleMode === "resample" ? vertexCount : null });
      const runResult = await pollStatus(sessionId, onStage);
      if (runResult.status === "done") {
        setPipelineRan(true);
        // default to showing the template comparison once there's a real,
        // fully-preprocessed mesh to compare against - the user has to
        // opt back out, not in, every time.
        setShowTemplateOverlay(true);
        // same possibly-unmounted-Viewer race as handleAlign above.
        if (viewerRef.current) {
          await viewerRef.current.displayMesh(meshUrl(sessionId, "result"), { selectionHasTexture });
          displayedMeshKeyRef.current = meshDisplayKey(sessionId, target, "result");
        }
        setMeshRevision((n) => n + 1);
        setRunProgress(100);
        setRunStatus("Run complete: ✓");
        setLastRunSettings(settingsForThisRun);
        await autoSaveMeshes();
      }
    } catch (err) {
      setRunError(true);
      setRunStatus(`failed to start: ${err.message}`);
    } finally {
      setRunningPipeline(false);
    }
  }

  // fits the selected template onto the already-completed result mesh -
  // re-invokes /run (no /clip - re-targets the same already-clipped mesh,
  // same "tweak and re-run without redoing clip" pattern handleRunPipeline
  // itself relies on), only reachable once pipelineRan. runs its own
  // progress bar off the real (current, total) stiffness-step counts
  // instead of a guessed stage weight, and polls the live preview endpoint
  // in parallel so the template visibly deforms onto the mesh as it fits.
  // deliberately never touches result_mesh/craniometrics on the backend
  // (see /run's handler) - it only produces the extra saved artifact
  // (session.nicp_result_mesh) - but once the fit's done, the viewer
  // switches to showing THAT mesh (see setShowingNicpResult below), since
  // that's the thing the user just asked to see. the Analysis-tab overlay
  // effect is what puts the patient's own result_mesh back once it's
  // actually needed (craniometrics/heatmap/metopic are all computed
  // against result_mesh, not the fit).
  async function handleFitTemplate() {
    const nicpConfig = resolveNicpRequestConfig();
    if (nicpConfig === undefined) {
      setNicpError(true);
      setNicpStatus("pick a custom template file first (or use a shipped one)");
      return;
    }

    setFittingTemplate(true);
    setNicpFitStarted(true);
    setNicpError(false);
    setNicpProgress(0);
    setNicpStatus("");

    nicpPollingRef.current = true;
    (async () => {
      while (nicpPollingRef.current) {
        try {
          await viewerRef.current.updateNicpPreview(`${nicpPreviewMeshUrl(sessionId)}?t=${Date.now()}`);
        } catch {
          // no preview yet (fit hasn't finished its first stiffness step)
          // or a transient load error - either way, just try again next
          // tick rather than surfacing it as a real failure.
        }
        await new Promise((resolve) => setTimeout(resolve, 800));
      }
    })();

    let lastPercent = 0;
    function onStage(stage, detail, progress) {
      if (stage === "error") {
        setNicpError(true);
        setNicpStatus(`error: ${detail}`);
        return;
      }
      if (stage === "done") return;
      let percent = lastPercent;
      if (stage === "nicp" && progress?.total) {
        percent = Math.round((progress.current / progress.total) * 100);
      }
      percent = Math.max(percent, lastPercent);
      lastPercent = percent;
      setNicpProgress(percent);
      setNicpStatus(
        stage === "nicp" && progress?.total
          ? `fitting template - stiffness step ${progress.current}/${progress.total}`
          : describeStage(stage, detail),
      );
    }

    try {
      await startRun(sessionId, { nVertices: null, nicp: nicpConfig });
      const result = await pollStatus(sessionId, onStage);
      if (result.status === "done") {
        setNicpProgress(100);
        setNicpStatus("Fit complete: ✓");
        // show the thing the user just fit, not the patient's own mesh
        // unchanged - this also tears down the live preview object (see
        // Viewer.jsx's displayMesh), so the finally block's own
        // hideNicpPreview call below becomes a harmless no-op for the
        // success path, same as it always was for the failure path.
        // same possibly-unmounted-Viewer race as handleAlign above.
        if (viewerRef.current) {
          await viewerRef.current.displayMesh(nicpResultMeshUrl(sessionId), { selectionHasTexture: false });
          displayedMeshKeyRef.current = meshDisplayKey(sessionId, target, "nicp-result");
        }
        setShowingNicpResult(true);
        setNicpResultReady(true);
        // land on just the fitted mesh, not a template comparison drawn on
        // top of it - if "compare to template" was checked, switch it back
        // off rather than re-showing it against the new result; the user
        // can turn it on again themselves if they want that. this also
        // covers the "mesh stuck looking like the deforming preview"
        // symptom the redraw-against-the-fit-result behavior could hit,
        // since there's now nothing left to redraw.
        setShowTemplateOverlay(false);
        viewerRef.current?.hideTemplateOverlay();
        await autoSaveMeshes();
      }
    } catch (err) {
      setNicpError(true);
      setNicpStatus(`failed to start: ${err.message}`);
    } finally {
      nicpPollingRef.current = false;
      // the only place the fit's visualization (red wireframe+nodes
      // template, dimmed patient mesh) ever gets torn down - on failure
      // this is what puts the viewer back to showing the patient's own
      // mesh normally; on success, the displayMesh call above already tore
      // it down as part of loading the fit result, so this is a no-op by
      // the time it runs.
      viewerRef.current?.hideNicpPreview();
      setFittingTemplate(false);
      // on success, showTemplateOverlay was just switched off above, so
      // this bump just lets the compare-to-template effect (and anything
      // else keyed on meshRevision, e.g. the Analysis tab's overlays)
      // notice the mesh actually changed - not a redraw request.
      setMeshRevision((n) => n + 1);
    }
  }

  // PreprocessingPanel's "continue with NICP mesh" checkbox - only ever
  // reachable once nicpResultReady, so sessionId/the NICP mesh itself are
  // both guaranteed to exist. swaps the viewer immediately (this is what
  // makes it visible on the Preprocessing tab itself, not just next time
  // Analysis opens) - the Analysis-tab overlay effect below reads this
  // same state on its own next run (a fresh fetch, or a view-mode switch),
  // so the two never have to coordinate directly.
  async function handleUseNicpMeshChange(checked) {
    setShowingNicpResult(checked);
    const descriptor = checked ? "nicp-result" : "result";
    const neededKey = meshDisplayKey(sessionId, target, descriptor);
    if (displayedMeshKeyRef.current !== neededKey && viewerRef.current) {
      await viewerRef.current.displayMesh(
        checked ? nicpResultMeshUrl(sessionId) : meshUrl(sessionId, "result"),
        { selectionHasTexture: checked ? false : selectionHasTexture },
      );
      displayedMeshKeyRef.current = neededKey;
    }
    setMeshRevision((n) => n + 1);
  }

  // fetches craniometrics/asymmetry/metopic once a completed run exists and
  // the Analysis tab is actually open - re-fetches on meshRevision too, so
  // re-running the pipeline (target switch, a fresh NICP fit) with the tab
  // already open picks up the new numbers instead of showing stale ones.
  // resets analysisViewMode back to "metopic" (Forehead Morphology, the
  // default view) on every fresh fetch so a mode picked for a previous
  // session/run doesn't silently carry over.
  useEffect(() => {
    const onAnalysisTab = activeWorkspace === "analysis";
    if (!onAnalysisTab || !pipelineRan || !sessionId) {
      viewerRef.current?.hideMeasurementsOverlay();
      viewerRef.current?.hideHeatmap();
      viewerRef.current?.hideMetopicOverlay();
      viewerRef.current?.hideFrontalBossingOverlay();
      return;
    }
    // "skip preprocessing" already set analysisResults directly (see
    // handleSkipPreprocessing) - there's no /run output to re-fetch here,
    // and doing so anyway would just be a redundant round-trip.
    if (skipPreprocessingMode) return;
    let cancelled = false;
    (async () => {
      setAnalysisStatus("Loading...");
      try {
        const results = await getResults(sessionId);
        if (cancelled) return;
        setAnalysisResults(results);
        setAnalysisViewMode("metopic");
        setAnalysisStatus("");
      } catch (err) {
        if (!cancelled) setAnalysisStatus(`Failed to load results: ${err.message}`);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeWorkspace, pipelineRan, sessionId, meshRevision, skipPreprocessingMode]);

  // fires on mount and every time appMode transitions back to "patients" -
  // see redisplayCurrentPatientMesh's own comment for why a fresh Viewer
  // needs this even though nothing about the session itself changed.
  // no-ops on its own (sessionId == null) whenever there's nothing to show
  // yet, or this is the very first mount and appMode isn't "patients" at all.
  useEffect(() => {
    if (appMode === "patients") redisplayCurrentPatientMesh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [appMode]);

  // drives the live viewer overlay to match whatever's currently loaded and
  // selected (HC-line/BPD/OFD for cranial, heatmap or the metopic contour
  // overlay for facial) - kept separate from the fetch above so toggling
  // AnalysisPanel's asymmetry/metopic switch swaps overlays immediately,
  // with no re-fetch needed.
  useEffect(() => {
    if (!analysisResults) return;
    let cancelled = false;
    (async () => {
      // mirrors AnalysisPanel.jsx's own showMeasurements/showAsymmetry/
      // showMetopic derivation exactly, so the live 3D overlay always
      // matches whatever the panel's numbers/mode-toggle are currently
      // showing. two different pairings can each need the toggle now -
      // cranial's own craniometrics+asymmetry, or facial's metopic+
      // asymmetry - see AnalysisPanel.jsx for why those are mutually
      // exclusive. the non-asymmetry side is the default view (see the
      // results-fetch effect above resetting to "metopic"), asymmetry only
      // shows once explicitly selected.
      const showModeToggle =
        (analysisResults.craniometrics && analysisResults.asymmetry) ||
        (analysisResults.metopic && analysisResults.asymmetry);
      const showAsymmetry = analysisResults.asymmetry && (!showModeToggle || analysisViewMode === "asymmetry");
      const showMeasurements = analysisResults.craniometrics && (!showModeToggle || analysisViewMode !== "asymmetry");
      const showMetopic = analysisResults.metopic && (!showModeToggle || analysisViewMode !== "asymmetry");

      // craniometrics/frontal-bossing/metopic overlays are plain 3D points/
      // lines, independent of the mesh's own vertex layout, so they read
      // correctly on either mesh - respect "continue with NICP mesh" (see
      // PreprocessingPanel.jsx, handleUseNicpMeshChange) for those. the
      // asymmetry heatmap can't: it's a literal per-VERTEX-INDEX color
      // array computed against result_mesh's own vertices (see
      // craniumpy_core.asymmetry), so it always needs result_mesh
      // specifically regardless of that checkbox - there's no valid way to
      // show a result_mesh-indexed heatmap on the NICP mesh's own, entirely
      // different vertex set.
      const wantNicpMesh = showingNicpResult && !showAsymmetry;
      const descriptor = wantNicpMesh ? "nicp-result" : "result";
      const neededKey = meshDisplayKey(sessionId, target, descriptor);
      if (displayedMeshKeyRef.current !== neededKey) {
        await viewerRef.current?.displayMesh(
          wantNicpMesh ? nicpResultMeshUrl(sessionId) : meshUrl(sessionId, "result"),
          { selectionHasTexture: wantNicpMesh ? false : selectionHasTexture },
        );
        if (cancelled) return;
        displayedMeshKeyRef.current = neededKey;
      }

      viewerRef.current?.hideMeasurementsOverlay();
      viewerRef.current?.hideHeatmap();
      viewerRef.current?.hideMetopicOverlay();
      viewerRef.current?.hideFrontalBossingOverlay();
      if (showMeasurements) {
        viewerRef.current?.showMeasurementsOverlay({
          hcPolygon: analysisResults.craniometrics.hc_slice_polygon,
          frontOpt: analysisResults.craniometrics.front_opt,
          occOpt: analysisResults.craniometrics.occ_opt,
          lhOpt: analysisResults.craniometrics.lh_opt,
          rhOpt: analysisResults.craniometrics.rh_opt,
        });
      }
      if (showMetopic) {
        viewerRef.current?.showMetopicOverlay(analysisResults.metopic);
      } else if (showAsymmetry) {
        viewerRef.current?.showHeatmap(analysisResults.asymmetry.heatmap);
      }
      // not mutually exclusive with anything above except the asymmetry
      // heatmap specifically (see AnalysisPanel.jsx's showFrontalBossing) -
      // computed for both targets, shows alongside craniometrics/cranial
      // measurements or facial's Forehead Morphology overlay, just not the
      // plain asymmetry view.
      if (analysisResults.frontal_bossing && !showAsymmetry) {
        viewerRef.current?.showFrontalBossingOverlay(analysisResults.frontal_bossing);
      }
      // each show*Overlay call above just reset the mesh to its own default
      // opacity - apply the user's actual slider value on top of that. the
      // slider is only on the cranial measurements screen (see
      // AnalysisPanel.jsx), everything else stays fully opaque
      viewerRef.current?.setMeshOpacity(showMeasurements ? analysisMeshOpacity : 1.0);
    })();
    return () => {
      cancelled = true;
    };
    // deliberately not deps of this effect (see handleAnalysisMeshOpacityChange
    // for the opacity one): dragging the opacity slider shouldn't rebuild the
    // whole overlay. showingNicpResult/sessionId/selectionHasTexture are
    // read fresh off the closure each run rather than watched directly -
    // this effect already re-runs on every natural trigger (a fresh fetch,
    // or a view-mode switch), so it never needs to coordinate with
    // handleUseNicpMeshChange (the other place showingNicpResult drives a
    // swap) beyond that.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analysisResults, analysisViewMode]);

  function handleAnalysisMeshOpacityChange(value) {
    setAnalysisMeshOpacity(value);
    viewerRef.current?.setMeshOpacity(value);
  }

  // desktop-first-then-bundle-download fallback (unlike autoSaveMeshes,
  // which just no-ops on a 400 - see its own comment for why an explicit
  // export click is the case where falling back to a forced browser
  // download actually makes sense). patientMetadata rides along either way
  // (POST body or GET query params -
  // see api/sessions.js's saveAnalysis/analysisBundleUrl); cohortPath only
  // on the desktop/POST path, since a one-shot zip download has nowhere
  // persistent to append a cohort row into.
  async function handleExportAnalysis() {
    setExportingAnalysis(true);
    setExportCohortStatus("");
    const exportSelection = { measurements: exportMeasurements, asymmetry: exportAsymmetry, meshes: true };
    if (isDesktopApp()) {
      setExportAnalysisStatus("Exporting...");
      const targetCohortPath = cohortMode !== "none" ? cohortPath : null;
      try {
        const { saved_to: savedTo } = await saveAnalysis(
          sessionId, saveDestDir, patientMetadata, targetCohortPath, exportSelection,
        );
        setExportAnalysisStatus(`Saved to ${savedTo}`);
        setLastSavedAnalysisFolder(savedTo);
        if (targetCohortPath) {
          setExportCohortStatus(`added to cohort ${baseName(targetCohortPath)}: ${targetCohortPath}`);
          // picks up the patient just saved (new or updated) so the "load
          // from cohort" dropdown can offer them back immediately, without
          // needing the cohort file to be re-picked - keeps the previous
          // list on a transient read failure rather than blanking it.
          listCohortPatients(targetCohortPath)
            .then(setCohortPatients)
            .catch(() => {});
        }
        setExportingAnalysis(false);
        return;
      } catch (err) {
        if (err.status !== 400) {
          setExportAnalysisStatus(`Export failed: ${err.message}`);
          setExportingAnalysis(false);
          return;
        }
      }
    }
    if (cohortMode !== "none" && cohortPath) {
      setExportAnalysisStatus("Adding to the cohort...");
      try {
        await saveToCohort(sessionId, patientMetadata, cohortPath, exportSelection);
        setExportCohortStatus(`added to cohort ${cohortLabel}`);
        listCohortPatients(cohortPath)
          .then(setCohortPatients)
          .catch(() => {});
      } catch (err) {
        setExportAnalysisStatus(`Adding to the cohort failed: ${err.message}`);
        setExportingAnalysis(false);
        return;
      }
    }
    setExportAnalysisStatus("");
    setExportingAnalysis(false);
    window.location.href = analysisBundleUrl(sessionId, patientMetadata, exportSelection);
  }

  // what the viewer actually shows: raw picks on the raw mesh before
  // alignment, the same picks re-projected into the aligned frame while
  // either "adjust picks" is active or the secondary-frontal checkbox gets
  // ticked post-align with no 4th point picked yet (so there's something
  // to click against for that extra point), or nothing once aligned and
  // neither applies - this alone gives "remove landmarks after
  // registration, only show them when adjust (or an unplaced alt-frontal
  // pick) is toggled" with no separate hide/show bookkeeping. the
  // "!landmarks[ALT_FRONTAL_NAME]" half matters: without it, a session
  // that had all 4 landmarks (including alt-frontal) picked from the
  // start never hides them after align at all, since useAltFrontal alone
  // stays true forever once ticked - only the *unplaced* 4th-point case
  // needs the aligned markers kept visible as click targets. locked to
  // hidden again once the pipeline has run - landmark *positions* are
  // locked in at that point (align/adjust picks stay disabled); only
  // target/resample tuning can still trigger a re-run.
  const showAlignedLandmarks =
    alignSucceeded &&
    !pipelineRan &&
    (adjustingInAlignedFrame || (altFrontalActive && !landmarks[ALT_FRONTAL_NAME]));
  const displayLandmarks = !alignSucceeded
    ? landmarks
    : showAlignedLandmarks
      ? Object.fromEntries(Object.entries(landmarks).map(([n, p]) => [n, applyTransform(p, registeredTransform)]))
      : {};

  const onPreprocessingTab = activeWorkspace === "preprocessing";
  // picking/dragging only means something on the raw or aligned mesh - a
  // clipped result can't be mapped back to the raw scan (see handlePick)
  const pickingAllowed = onPreprocessingTab && !(pipelineRan && alignSucceeded);
  const pipelineBusy = aligning || runningPipeline || fittingTemplate;
  const runSettingsChanged =
    pipelineRan && !skipPreprocessingMode && lastRunSettings != null && lastRunSettings !== currentRunSettings;
  const onAnalysisTab = activeWorkspace === "analysis";
  const inspectorTitle = onPreprocessingTab ? "Preprocessing" : onAnalysisTab ? "Analysis" : "Data";

  // shared by all 3 appMode branches below - "you have previous work in
  // this workspace, pick it back up or start clean?" (see pendingRestore's
  // own comment). same component the Preprocessing->Longitudinal staging
  // prompt uses, just with its own title/message instead of that flow's
  // hardcoded copy.
  const restoreDialog = pendingRestore && (
    <StagedWorkspaceDialog
      title="Previous session found"
      message={`You have previous ${
        pendingRestore.mode === "longitudinal" ? "Longitudinal"
        : pendingRestore.mode === "cohort" ? "Cohort"
        : pendingRestore.mode === "facial" ? "Facial Anthropometrics"
        : pendingRestore.mode === "meanshape" ? "Mean Shape"
        : "Patients"
      } work from earlier in this session. Load it, or start clean?`}
      confirmLabel="load previous workspace"
      onLoadStaged={handleRestorePrevious}
      onLoadClean={handleRestoreClean}
    />
  );

  if (appMode === "cohort") {
    return (
      <>
        <Shell
          appMode={appMode}
          onAppModeChange={handleAppModeChange}
          workspaces={[]}
          workspace={
            <LazyWorkspace>
              <CohortWorkspace
                onSnapshotChange={setCohortSnapshot}
                initialSnapshot={loadSnapshotIntoCohort ? cohortSnapshot : null}
              />
            </LazyWorkspace>
          }
          inspectorTitle={null}
          inspector={null}
        />
        {restoreDialog}
        {showStagedPrompt && (
          <StagedWorkspaceDialog
            count={stagedLongitudinalMeshes.length}
            onLoadStaged={handleLoadStagedWorkspace}
            onLoadClean={handleLoadCleanWorkspace}
          />
        )}
      </>
    );
  }

  if (appMode === "facial") {
    return (
      <>
        <Shell
          appMode={appMode}
          onAppModeChange={handleAppModeChange}
          workspaces={[]}
          workspace={
            <LazyWorkspace>
              <FacialWorkspace
                onSnapshotChange={setFacialSnapshot}
                initialSnapshot={loadSnapshotIntoFacial ? facialSnapshot : null}
              />
            </LazyWorkspace>
          }
          inspectorTitle={null}
          inspector={null}
        />
        {restoreDialog}
        {showStagedPrompt && (
          <StagedWorkspaceDialog
            count={stagedLongitudinalMeshes.length}
            onLoadStaged={handleLoadStagedWorkspace}
            onLoadClean={handleLoadCleanWorkspace}
          />
        )}
      </>
    );
  }

  if (appMode === "meanshape") {
    return (
      <>
        <Shell
          appMode={appMode}
          onAppModeChange={handleAppModeChange}
          workspaces={[]}
          workspace={
            <LazyWorkspace>
              <MeanShapeWorkspace
                onSnapshotChange={setMeanShapeSnapshot}
                initialSnapshot={loadSnapshotIntoMeanShape ? meanShapeSnapshot : null}
              />
            </LazyWorkspace>
          }
          inspectorTitle={null}
          inspector={null}
        />
        {restoreDialog}
        {showStagedPrompt && (
          <StagedWorkspaceDialog
            count={stagedLongitudinalMeshes.length}
            onLoadStaged={handleLoadStagedWorkspace}
            onLoadClean={handleLoadCleanWorkspace}
          />
        )}
      </>
    );
  }

  if (appMode === "longitudinal") {
    return (
      <>
        <Shell
          appMode={appMode}
          onAppModeChange={handleAppModeChange}
          workspaces={[]}
          workspace={
            <LazyWorkspace>
              <LongitudinalWorkspace
                onSnapshotChange={setLongitudinalSnapshot}
                initialStagedMeshes={loadStagedIntoLongitudinal ? stagedMeshesForMount : []}
                initialSnapshot={loadSnapshotIntoLongitudinal ? longitudinalSnapshot : null}
              />
            </LazyWorkspace>
          }
          inspectorTitle={null}
          inspector={null}
        />
        {restoreDialog}
        {showStagedPrompt && (
          <StagedWorkspaceDialog
            count={stagedLongitudinalMeshes.length}
            onLoadStaged={handleLoadStagedWorkspace}
            onLoadClean={handleLoadCleanWorkspace}
          />
        )}
      </>
    );
  }

  return (
    <>
    <Shell
      appMode={appMode}
      onAppModeChange={handleAppModeChange}
      contextLabel={meshLabel}
      workspaces={WORKSPACES}
      activeWorkspace={activeWorkspace}
      onWorkspaceChange={setActiveWorkspace}
      inspectorTitle={inspectorTitle}
      metadataForm={
        sessionId != null && (
          <PatientMetadataForm
            metadata={patientMetadata}
            onFieldChange={handlePatientMetadataFieldChange}
            isDesktop={isDesktopApp()}
            cohortMode={cohortMode}
            cohortInBrowser={canUseLocalFolder()}
            cohortPath={cohortLabel}
            onCohortModeChange={handleCohortModeChange}
            cohortPatients={cohortPatients}
            selectedCohortPatientId={selectedCohortPatientId}
            onCohortPatientSelect={handleCohortPatientSelect}
          />
        )
      }
      inspector={
        onPreprocessingTab ? (
          <PreprocessingPanel
            target={target}
            onTargetChange={handleTargetChange}
            useAltFrontal={altFrontalActive}
            onUseAltFrontalChange={handleUseAltFrontalChange}
            landmarks={landmarks}
            alignSucceeded={alignSucceeded}
            landmarksChangedSinceAlign={landmarksChangedSinceAlign}
            pipelineRan={pipelineRan}
            alignStatus={alignStatus}
            onAlign={() => handleAlign()}
            onAdjustPicks={handleAdjustPicks}
            onBackToClipStep={handleBackToClipStep}
            canGoBackToClipStep={pipelineRan && alignSucceeded && !skipPreprocessingMode}
            pipelineBusy={pipelineBusy}
            runSettingsChanged={runSettingsChanged}
            onReset={handleReset}
            onAutoLandmarks={handleAutoLandmarks}
            autoLandmarking={autoLandmarking}
            autoLandmarkFlags={autoLandmarks?.flags ?? {}}
            protrusionReview={{
              review: protrusionReview,
              removedCount: protrusionsRemoved,
              busy: protrusionBusy,
              status: protrusionStatus,
              addRadius: protrusionRadius,
              manual: protrusionManual,
              onManualChange: setProtrusionManual,
              onFind: handleFindProtrusions,
              onToggle: handleToggleProtrusion,
              onHighlight: setProtrusionHighlight,
              onAddRadiusChange: setProtrusionRadius,
              onRemove: () => handleRemoveProtrusions(protrusionReview.selected),
              onClose: closeProtrusionReview,
              onUndo: () => handleRemoveProtrusions([]),
            }}
            sphereAdjust={sphereAdjust}
            onSphereAdjustChange={handleSphereAdjustChange}
            onConfirmSphere={() => setSphereConfirmed(true)}
            sphereConfirmed={sphereConfirmed}
            sphereDefaultRadius={clipPreviewGeometry?.[target]?.spheres?.[0]?.radius ?? null}
            sphereAdjustAvailable={sphereAdjustAvailable}
            comTranslation={comTranslation}
            onComTranslationChange={setComTranslation}
            resampleMode={resampleMode}
            onResampleModeChange={setResampleMode}
            vertexCount={vertexCount}
            onVertexCountChange={setVertexCount}
            nicpParams={nicpParams}
            onNicpParamsChange={setNicpParams}
            onRunPipeline={handleRunPipeline}
            runStarted={runStarted}
            runProgress={runProgress}
            runStatus={runStatus}
            runError={runError}
            shippedTemplates={shippedTemplates}
            showTemplateOverlay={showTemplateOverlay}
            onShowTemplateOverlayChange={setShowTemplateOverlay}
            selectedTemplate={selectedTemplate}
            onTemplateChange={handleTemplateChange}
            isDesktop={isDesktopApp()}
            customTemplatePath={customTemplatePath}
            customTemplateName={customTemplateName}
            onCustomTemplateBrowse={handleCustomTemplateBrowse}
            onCustomTemplateFile={handleCustomTemplateFile}
            templateOffset={templateOffset}
            templateStatus={templateStatus}
            onFitTemplate={handleFitTemplate}
            nicpFitStarted={nicpFitStarted}
            nicpProgress={nicpProgress}
            nicpStatus={nicpStatus}
            nicpError={nicpError}
            nicpResultReady={nicpResultReady}
            useNicpMesh={showingNicpResult}
            onUseNicpMeshChange={handleUseNicpMeshChange}
            onStageForLongitudinal={handleStageForLongitudinal}
            saveMeshesStatus={saveMeshesStatus}
            saveDestDir={saveDestDir}
            onChooseSaveFolder={handleChooseSaveFolder}
            onUseDefaultSaveFolder={handleUseDefaultSaveFolder}
            savedMeshesFolder={lastSavedMeshesFolder}
            onGoToSaveFolder={handleGoToSaveFolder}
          />
        ) : onAnalysisTab ? (
          <AnalysisPanel
            pipelineRan={pipelineRan}
            analysisResults={analysisResults}
            analysisStatus={analysisStatus}
            analysisViewMode={analysisViewMode}
            onSetAnalysisViewMode={setAnalysisViewMode}
            analysisMeshOpacity={analysisMeshOpacity}
            onAnalysisMeshOpacityChange={handleAnalysisMeshOpacityChange}
            onExportAnalysis={handleExportAnalysis}
            exportingAnalysis={exportingAnalysis}
            exportAnalysisStatus={exportAnalysisStatus}
            exportCohortStatus={exportCohortStatus}
            exportMeasurements={exportMeasurements}
            onExportMeasurementsChange={setExportMeasurements}
            exportAsymmetry={exportAsymmetry}
            onExportAsymmetryChange={setExportAsymmetry}
            isDesktop={isDesktopApp()}
            saveDestDir={saveDestDir}
            onChooseSaveFolder={handleChooseSaveFolder}
            onUseDefaultSaveFolder={handleUseDefaultSaveFolder}
            savedAnalysisFolder={lastSavedAnalysisFolder}
            onGoToSaveFolder={handleGoToSaveFolder}
          />
        ) : (
          <>
            <UploadPanel onUploaded={handleUploaded} />
            {sessionId != null && !pipelineRan && (
              <div className="skip-preprocessing">
                <label htmlFor="skip-target">already preprocessed mesh, registered to</label>
                <select id="skip-target" value={skipTarget} onChange={(e) => setSkipTarget(e.target.value)}>
                  <option value="cranium">Cranial Vault</option>
                  <option value="face">Face &amp; Forehead</option>
                </select>
                <button type="button" className="button-subtle" onClick={handleSkipPreprocessing}>
                  Preprocessing already performed - move to analysis
                </button>
              </div>
            )}
            {sessionId != null && (
              <MeshViewToggles
                wireframe={wireframe}
                onWireframeChange={setWireframe}
                textureEnabled={textureEnabled}
                onTextureChange={setTextureEnabled}
                textureDisabled={!hasTexture}
              />
            )}
          </>
        )
      }
      workspace={
        <>
          <Viewer
            ref={viewerRef}
            wireframe={wireframe}
            textureEnabled={textureEnabled}
            landmarks={displayLandmarks}
            landmarkColors={LANDMARK_COLORS}
            onPick={!pickingAllowed ? undefined : protrusionReview ? handleAddProtrusion : handlePick}
            onDrag={pickingAllowed && !protrusionReview ? handleDrag : undefined}
            onFilesDropped={handleFilesDroppedGate}
          />
          {sessionId == null && !dropStatus && <p className="hint overlay">Upload a mesh to begin.</p>}
          {dropStatus && <p className="hint overlay">{dropStatus}</p>}
          {onAnalysisTab &&
            analysisResults?.asymmetry &&
            (!analysisResults?.metopic || analysisViewMode === "asymmetry") && (
            <ScalarBar kind="diverging" max={heatmapMaxAbs(analysisResults.asymmetry.heatmap)} />
          )}
          {protrusionReview?.areas.length > 0 && (
            <div className="viewer-legend">
              <div className="viewer-legend-row">
                <span className="viewer-legend-swatch" style={{ background: hex(REMOVE_COLOR) }} />
                will be removed
              </div>
              <div className="viewer-legend-row">
                <span className="viewer-legend-swatch" style={{ background: hex(KEEP_COLOR) }} />
                found, kept
              </div>
            </div>
          )}
          {fittingTemplate && (
            <div className="viewer-legend">
              <div className="viewer-legend-row">
                <span className="viewer-legend-swatch" style={{ background: "var(--viewport-template)" }} />
                deforming template
              </div>
              <div className="viewer-legend-row">
                <span className="viewer-legend-swatch" style={{ background: hex(MESH_COLOR) }} />
                target mesh (patient)
              </div>
            </div>
          )}
          {/* the static "compare to template" overlay - only when a fit
              isn't also using the same mesh for its own legend above (see
              Viewer.jsx's updateNicpPreview, which repurposes this exact
              object during a fit). templateOffset is only non-null once
              the overlay actually rendered against a real mesh. */}
          {!fittingTemplate && onPreprocessingTab && showTemplateOverlay && templateOffset && (
            <div className="viewer-legend">
              <div className="viewer-legend-row">
                <span className="viewer-legend-swatch" style={{ background: "var(--viewport-template)" }} />
                template
              </div>
              <div className="viewer-legend-row">
                <span className="viewer-legend-swatch" style={{ background: hex(MESH_COLOR) }} />
                patient mesh
              </div>
            </div>
          )}
        </>
      }
    />
    {restoreDialog}
    {pendingDropFiles && (
      <ConfirmDialog
        title="Replace current mesh?"
        message="Loading a new mesh here will replace the one currently loaded. Continue?"
        confirmLabel="Replace"
        cancelLabel="Cancel"
        onConfirm={confirmReplaceMesh}
        onCancel={() => setPendingDropFiles(null)}
      />
    )}
    {showStagedPrompt && (
      <StagedWorkspaceDialog
        count={stagedLongitudinalMeshes.length}
        onLoadStaged={handleLoadStagedWorkspace}
        onLoadClean={handleLoadCleanWorkspace}
      />
    )}
    </>
  );
}

export default App;
