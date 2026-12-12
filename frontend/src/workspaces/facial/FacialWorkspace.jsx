import { useEffect, useMemo, useRef, useState } from "react";
import DefinePanel from "./DefinePanel.jsx";
import BatchFailuresSummary from "./BatchFailuresSummary.jsx";
import BatchPicker from "./BatchPicker.jsx";
import BatchReviewPanel from "./BatchReviewPanel.jsx";
import ExportPanel from "./ExportPanel.jsx";
import {
  correctFacialLandmark,
  facialTemplateMeshUrl,
  loadFacialTemplate,
  pickFacialPoint,
  previewFacialMeasurements,
  startFacialBatch,
} from "../../api/facial.js";
import { definitionsFromFile, definitionsToFile, downloadJson } from "./lib/definitions.js";
import { createLatestQueue } from "./lib/latestQueue.js";
import {
  colorForMeasurement,
  colorToThreeHex,
  isRegionType,
  maxPointCount,
  maxPointIndex,
  mergeRenderGeometry,
  onSide,
  SIDE_LABELS,
} from "./lib/points.js";

// 4th top-level workspace alongside Patients/Longitudinal/Cohort (see
// components/shell/Shell.jsx's nav) - define custom point-to-point
// measurements (linear/angular/surface-area) on a template mesh, using the
// exact same ctrl-click/alt-drag landmark interaction the Patients
// workspace already has (Viewer.jsx, entirely unchanged - it's already
// generic over a {name: {x,y,z}} points dict, never fixed to the
// sellion/tragus set lib/landmarks.js hardcodes), then batch-extract them
// across many already-NICP-registered patient meshes with a per-mesh
// review/correction step before exporting. own internal tab strip
// (`workspaces={[]}` passed to Shell), same self-contained pattern
// workspaces/cohort/CohortWorkspace.jsx already established.
//
// both tabs stay mounted (display:none when inactive), same reasoning
// LongitudinalWorkspace.jsx's own Compare/3D-Morphing split already
// documents - switching away and back must not re-load the template or
// re-fetch the batch's current mesh.
export default function FacialWorkspace({ onSnapshotChange, initialSnapshot }) {
  const [templateId, setTemplateId] = useState(initialSnapshot?.templateId ?? null);
  const [templateSource, setTemplateSource] = useState(initialSnapshot?.templateSource ?? "default");
  const [templateStatus, setTemplateStatus] = useState("");
  const [points, setPoints] = useState(initialSnapshot?.points ?? {});
  const [measurements, setMeasurements] = useState(initialSnapshot?.measurements ?? []);
  const [measurementValues, setMeasurementValues] = useState({});
  const [measurementValueErrors, setMeasurementValueErrors] = useState({});
  // purely visual overlay geometry (see api/routers/facial.py's
  // _render_geometry) - a geodesic surface trace for Linear/Angular, an
  // enclosed-region triangle set for Area. deliberately NOT part of the
  // snapshot (recomputable, same reasoning measurementValues already
  // isn't) - the restore effect below re-fetches it alongside values.
  const [measurementRenderPaths, setMeasurementRenderPaths] = useState({});
  const [measurementRenderFaces, setMeasurementRenderFaces] = useState({});
  const [pendingMeasurement, setPendingMeasurement] = useState(null); // {type, pointIds, side?} | null
  // live boundary/fill preview for an in-progress Area measurement, once
  // it has enough points to close a loop - same renderPath/renderFaces
  // shape a confirmed measurement gets, just not yet keyed by a real
  // measurement id (see handlePick, the define-phase segments effect below).
  const [pendingRenderPath, setPendingRenderPath] = useState(null);
  const [pendingRenderFaces, setPendingRenderFaces] = useState(null);
  // measurements switched off on the template while defining, to keep it
  // clear for the next one - display only, they're still measured
  const [hiddenIds, setHiddenIds] = useState([]);
  const [activeTab, setActiveTab] = useState(initialSnapshot?.activeTab ?? "define");
  const [batchId, setBatchId] = useState(initialSnapshot?.batchId ?? null);
  const [batchResults, setBatchResults] = useState(initialSnapshot?.batchResults ?? []);
  const [activeFileIndex, setActiveFileIndex] = useState(initialSnapshot?.activeFileIndex ?? 0);
  const [batchPickStatus, setBatchPickStatus] = useState("");
  const [listStatus, setListStatus] = useState("");
  // points corrected by hand in an earlier session, from a loaded landmarks
  // file: {filename: {pointId: point}} - applied to files of the same name
  // when a batch starts
  const [fileCorrections, setFileCorrections] = useState({});

  const defineViewerRef = useRef(null);
  const batchViewerRef = useRef(null);
  const dragTokenRef = useRef(0);
  const areaPreviewTokenRef = useRef(0);
  // synchronous, monotonically-increasing seed for new point ids (see
  // lib/points.js's maxPointIndex for why this exists and why it's seeded
  // by max index rather than count) - incremented in handlePick BEFORE the
  // async pick round-trip starts, never derived from `points` after one
  // resolves, so two picks fired within the same network-latency window
  // can never land on the same id.
  const nextPointIndexRef = useRef(maxPointIndex(initialSnapshot?.points ?? {}) + 1);
  // the latest points / in-progress measurement, for the async handlers
  // below: a pick or drag that resolves after another one must build on
  // what that one left, not on the state this render closed over. kept in
  // step with every change made here (and re-synced each render).
  const pointsRef = useRef(points);
  const pendingRef = useRef(pendingMeasurement);
  const measurementsRef = useRef(measurements);
  pointsRef.current = points;
  pendingRef.current = pendingMeasurement;
  measurementsRef.current = measurements;

  // drags send their updates through these, one request at a time with
  // only the latest position (see lib/latestQueue.js) - the queues are
  // made once and call whatever handler the latest render left in the ref
  const dragPreviewRef = useRef(null);
  const correctionRef = useRef(null);
  const dragQueueRef = useRef(null);
  const correctionQueueRef = useRef(null);
  // batch check: each file's points as the batch gave them (what "reset"
  // goes back to), and the moves made since, newest last - {filename:
  // [{pointId, point (where it was before the move)}]} - for undo
  const batchOriginalPointsRef = useRef({});
  const [correctionHistory, setCorrectionHistory] = useState({});
  const correctionHistoryRef = useRef({});
  const batchResultsRef = useRef([]);
  if (!dragQueueRef.current) dragQueueRef.current = createLatestQueue((pointId) => dragPreviewRef.current(pointId));
  if (!correctionQueueRef.current) correctionQueueRef.current = createLatestQueue((job) => correctionRef.current(job));

  function commitPoints(next) {
    pointsRef.current = next;
    setPoints(next);
  }

  function commitPending(next) {
    pendingRef.current = next;
    setPendingMeasurement(next);
  }

  useEffect(() => {
    onSnapshotChange?.({ templateId, templateSource, points, measurements, activeTab, batchId, batchResults, activeFileIndex });
  }, [templateId, templateSource, points, measurements, activeTab, batchId, batchResults, activeFileIndex, onSnapshotChange]);

  // loads a template fresh, clearing every point/measurement/batch that
  // belonged to whatever was loaded before - their vertex indices only
  // mean anything against the template they were picked on.
  async function loadTemplate(opts) {
    setTemplateStatus("loading template...");
    try {
      const { templateId: newId, vertexCount, faceCount } = await loadFacialTemplate(opts);
      setTemplateId(newId);
      setTemplateSource(opts.path ? "custom" : "default");
      await defineViewerRef.current?.displayMesh(facialTemplateMeshUrl(newId), { selectionHasTexture: false });
      setTemplateStatus(`${vertexCount} vertices, ${faceCount} faces`);
      commitPoints({});
      nextPointIndexRef.current = 1;
      setMeasurements([]);
      setFileCorrections({});
      setMeasurementValues({});
      setMeasurementValueErrors({});
      setMeasurementRenderPaths({});
      setMeasurementRenderFaces({});
      commitPending(null);
      setBatchId(null);
      setBatchResults([]);
      setActiveFileIndex(0);
    } catch (err) {
      setTemplateStatus(`failed to load template: ${err.message}`);
    }
  }

  // mount only: restore a snapshotted template if it's still cached
  // server-side, otherwise (fresh workspace, or the cache evicted it -
  // see api/routers/facial.py's own FIFO caches) load the default.
  // deliberately doesn't call loadTemplate on the restore-success path -
  // that would wipe the very state being restored. measurementValues/
  // valueErrors are deliberately NOT part of the snapshot (recomputable,
  // no need to persist them) - restored measurements need a fresh preview
  // call here to actually show a number instead of sitting at "..." forever.
  useEffect(() => {
    (async () => {
      if (templateId) {
        try {
          await defineViewerRef.current?.displayMesh(facialTemplateMeshUrl(templateId), { selectionHasTexture: false });
          setTemplateStatus("restored from previous session");
          if (measurements.length > 0) {
            try {
              const { values, valueErrors, renderPaths, renderFaces } = await previewFacialMeasurements(templateId, points, measurements);
              setMeasurementValues(values);
              setMeasurementValueErrors(valueErrors);
              setMeasurementRenderPaths(renderPaths);
              setMeasurementRenderFaces(renderFaces);
            } catch (err) {
              setTemplateStatus(`restored, but couldn't refresh values: ${err.message}`);
            }
          }
          return;
        } catch {
          // evicted - fall through to a fresh default load
        }
      }
      await loadTemplate({ shippedName: "template_face" });
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function handleUseDefaultTemplate() {
    loadTemplate({ shippedName: "template_face" });
  }

  function handleLoadCustomTemplate(path, errorMsg) {
    if (errorMsg) {
      setTemplateStatus(errorMsg);
      return;
    }
    if (path) loadTemplate({ path });
  }

  async function handlePick(rawPoint) {
    const pending = pendingRef.current;
    if (activeTab !== "define" || !pending || !templateId) return;
    if (pending.pointIds.length >= maxPointCount(pending.type)) return;
    // claimed synchronously, before the await below - see
    // nextPointIndexRef's own comment for why this can't be computed from
    // `points` after the pick resolves.
    const id = `p${nextPointIndexRef.current++}`;
    try {
      const { point: snapped } = await pickFacialPoint(templateId, rawPoint);
      const current = pendingRef.current;
      if (!current || current.type !== pending.type) return; // cancelled while the pick was on its way
      if (current.type === "asymmetry" && !onSide(snapped, current.side)) {
        // shown for a moment in place of the template line, then put back
        const message = `that point is on the other half - place it on the highlighted ${SIDE_LABELS[current.side]}`;
        const before = templateStatus;
        setTemplateStatus(message);
        setTimeout(() => setTemplateStatus((now) => (now === message ? before : now)), 4000);
        return;
      }
      const nextPoints = { ...pointsRef.current, [id]: snapped };
      const nextPending = { ...current, pointIds: [...current.pointIds, id] };
      commitPoints(nextPoints);
      commitPending(nextPending);
      await previewPending(nextPoints, nextPending);
    } catch (err) {
      setTemplateStatus(`pick failed: ${err.message}`);
    }
  }

  // live outline/fill for a region (Surface Area or Asymmetry) measurement
  // still being composed - once 3+ points exist there's a real loop to
  // close, so this fires the same preview a confirmed measurement's own
  // renderPath/renderFaces come from, keyed under a throwaway id since
  // there's no real measurement yet (see pendingRenderPath/pendingRenderFaces
  // above). called after every pick, drag and undo of a pending point.
  // token-guarded like handleDrag - a fast run of picks can fire several
  // of these before the first resolves.
  async function previewPending(nextPoints, pending) {
    const token = ++areaPreviewTokenRef.current;
    if (!pending || !isRegionType(pending.type) || pending.pointIds.length < 3) {
      setPendingRenderPath(null);
      setPendingRenderFaces(null);
      return;
    }
    const def = {
      id: "pending",
      name: "pending",
      abbreviation: "pending",
      type: pending.type,
      pointIds: pending.pointIds,
      geodesic: false,
      side: pending.side,
    };
    try {
      const { renderPaths, renderFaces } = await previewFacialMeasurements(templateId, nextPoints, [def]);
      if (token !== areaPreviewTokenRef.current) return;
      setPendingRenderPath(renderPaths[def.id] ?? null);
      setPendingRenderFaces(renderFaces[def.id] ?? null);
    } catch {
      // best-effort live preview only - a still-open/degenerate boundary
      // just means no fill shows yet, not a fatal error for point placement
    }
  }

  // takes the last placed point of the measurement being composed back -
  // repeatable all the way to the first one. the button in the form and
  // ctrl+z both land here. a point another measurement also uses (possible
  // while editing one) stays where it is.
  function handleUndoPoint() {
    const pending = pendingRef.current;
    if (!pending || pending.pointIds.length === 0) return;
    const last = pending.pointIds[pending.pointIds.length - 1];
    const nextPoints = { ...pointsRef.current };
    const sharedWithOthers = measurementsRef.current.some((m) => m.pointIds.includes(last));
    if (!sharedWithOthers && !pending.pointIds.slice(0, -1).includes(last)) delete nextPoints[last];
    const nextPending = { ...pending, pointIds: pending.pointIds.slice(0, -1) };
    commitPoints(nextPoints);
    commitPending(nextPending);
    previewPending(nextPoints, nextPending);
  }

  const undoRef = useRef(handleUndoPoint);
  undoRef.current = handleUndoPoint;
  // ctrl+z in the batch check: the shown file's last move
  const undoCorrectionRef = useRef(null);
  useEffect(() => {
    function onKeyDown(event) {
      if (!(event.ctrlKey || event.metaKey) || event.shiftKey || event.key.toLowerCase() !== "z") return;
      const tag = event.target?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || event.target?.isContentEditable) return; // the text fields keep their own undo
      if (activeTab === "batch") {
        if (undoCorrectionRef.current?.()) event.preventDefault();
        return;
      }
      if (activeTab !== "define" || !pendingRef.current || pendingRef.current.pointIds.length === 0) return;
      event.preventDefault();
      undoRef.current();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeTab]);

  // token-guarded against out-of-order responses (same reasoning
  // Viewer.jsx's own showTemplateOverlay call uses) - a fast drag gesture
  // can fire several of these before the first one's response returns;
  // only the LATEST is ever applied.
  function handleDrag(pointId, point) {
    // a point of an Asymmetry outline stays on its half: dragged across the
    // midline it stops at the last position on that half
    const pendingNow = pendingRef.current;
    const sides = measurementsRef.current
      .filter((m) => m.type === "asymmetry" && m.pointIds.includes(pointId))
      .map((m) => m.side);
    if (pendingNow?.type === "asymmetry" && pendingNow.pointIds.includes(pointId)) sides.push(pendingNow.side);
    if (sides.some((side) => !onSide(point, side))) return;
    commitPoints({ ...pointsRef.current, [pointId]: point });
    dragQueueRef.current(pointId, pointId);
  }

  // the outline/fill and values that depend on a dragged point - of the
  // measurement still being composed as well as of confirmed ones - from
  // the latest point positions
  async function refreshAfterDrag(pointId) {
    const nextPoints = pointsRef.current;
    const pending = pendingRef.current;
    if (pending?.pointIds.includes(pointId)) await previewPending(nextPoints, pending);
    const affected = measurementsRef.current.filter((m) => m.pointIds.includes(pointId));
    if (affected.length === 0 || !templateId) return;
    const affectedIds = affected.map((m) => m.id);
    const token = ++dragTokenRef.current;
    try {
      const { values, valueErrors, renderPaths, renderFaces } = await previewFacialMeasurements(templateId, nextPoints, affected);
      if (token !== dragTokenRef.current) return;
      setMeasurementValues((prev) => ({ ...prev, ...values }));
      setMeasurementValueErrors((prev) => ({ ...prev, ...valueErrors }));
      setMeasurementRenderPaths((prev) => mergeRenderGeometry(prev, affectedIds, renderPaths));
      setMeasurementRenderFaces((prev) => mergeRenderGeometry(prev, affectedIds, renderFaces));
    } catch (err) {
      if (token === dragTokenRef.current) setTemplateStatus(`update failed: ${err.message}`);
    }
  }
  dragPreviewRef.current = refreshAfterDrag;


  function handleStartType(type) {
    commitPending({ type, pointIds: [], ...(type === "asymmetry" ? { side: "right" } : {}) });
    setPendingRenderPath(null);
    setPendingRenderFaces(null);
  }

  // removes the points of the measurement being composed, except ones
  // another measurement also uses
  function dropPendingPoints() {
    const pending = pendingRef.current;
    if (!pending || pending.pointIds.length === 0) return;
    const used = new Set(measurementsRef.current.flatMap((m) => m.pointIds));
    const next = { ...pointsRef.current };
    for (const id of pending.pointIds) if (!used.has(id)) delete next[id];
    commitPoints(next);
  }

  function handleCancelPending() {
    const editing = pendingRef.current?.editing;
    dropPendingPoints();
    if (editing) {
      // back to the measurement as it was before editing it
      commitPoints({ ...pointsRef.current, ...editing.points });
      const restored = [...measurementsRef.current];
      restored.splice(editing.index, 0, editing.measurement);
      measurementsRef.current = restored;
      setMeasurements(restored);
      if (Object.keys(editing.points).length > 0) {
        previewFacialMeasurements(templateId, pointsRef.current, restored.filter((m) => m.pointIds.some((pid) => pid in editing.points)))
          .then(({ values, valueErrors, renderPaths, renderFaces }) => {
            setMeasurementValues((prev) => ({ ...prev, ...values }));
            setMeasurementValueErrors((prev) => ({ ...prev, ...valueErrors }));
            setMeasurementRenderPaths((prev) => ({ ...prev, ...renderPaths }));
            setMeasurementRenderFaces((prev) => ({ ...prev, ...renderFaces }));
          })
          .catch(() => {});
      }
    }
    commitPending(null);
    ++areaPreviewTokenRef.current;
    setPendingRenderPath(null);
    setPendingRenderFaces(null);
  }

  // a confirmed measurement back into the form: its points can be moved,
  // taken back and added to, its name changed; "save changes" puts it back
  // in its place in the list, cancel puts back the measurement as it was
  function handleEditMeasurement(id) {
    if (pendingRef.current) handleCancelPending();
    const list = measurementsRef.current;
    const index = list.findIndex((m) => m.id === id);
    if (index < 0) return;
    setHiddenIds((prev) => prev.filter((hid) => hid !== id)); // in view while and after editing
    const measurement = list[index];
    const snapshot = {};
    for (const pid of measurement.pointIds) if (pointsRef.current[pid]) snapshot[pid] = pointsRef.current[pid];
    const remaining = list.filter((m) => m.id !== id);
    measurementsRef.current = remaining;
    setMeasurements(remaining);
    commitPending({
      type: measurement.type,
      pointIds: [...measurement.pointIds],
      ...(measurement.type === "asymmetry" ? { side: measurement.side } : {}),
      editing: { measurement, index, points: snapshot },
    });
    ++areaPreviewTokenRef.current;
    setPendingRenderPath(measurementRenderPaths[id] ?? null);
    setPendingRenderFaces(measurementRenderFaces[id] ?? null);
  }

  // switching halves starts the outline over - points on the other half
  // can't be part of it
  function handleSideChange(side) {
    const pending = pendingRef.current;
    if (!pending || pending.side === side) return;
    dropPendingPoints();
    commitPending({ ...pending, side, pointIds: [] });
    ++areaPreviewTokenRef.current;
    setPendingRenderPath(null);
    setPendingRenderFaces(null);
  }

  async function handleConfirmMeasurement({ name, abbreviation, geodesic }) {
    if (!pendingMeasurement || !templateId) return;
    const editing = pendingMeasurement.editing;
    const def = {
      id: editing ? editing.measurement.id : crypto.randomUUID(),
      name,
      abbreviation,
      type: pendingMeasurement.type,
      pointIds: pendingMeasurement.pointIds,
      geodesic: pendingMeasurement.type === "linear" ? geodesic : false,
      color: editing ? editing.measurement.color : colorForMeasurement(measurements.length),
      ...(pendingMeasurement.type === "asymmetry" ? { side: pendingMeasurement.side } : {}),
    };
    // an edited measurement's points that it no longer uses (taken back,
    // or the outline started over) go, unless another one uses them
    if (editing) {
      const used = new Set([...measurementsRef.current.flatMap((m) => m.pointIds), ...def.pointIds]);
      const next = { ...pointsRef.current };
      for (const pid of editing.measurement.pointIds) if (!used.has(pid)) delete next[pid];
      commitPoints(next);
    }
    const nextList = [...measurementsRef.current];
    if (editing) nextList.splice(editing.index, 0, def);
    else nextList.push(def);
    measurementsRef.current = nextList;
    setMeasurements(nextList);
    commitPending(null);
    ++areaPreviewTokenRef.current;
    setPendingRenderPath(null);
    setPendingRenderFaces(null);
    try {
      const { values, valueErrors, renderPaths, renderFaces } = await previewFacialMeasurements(templateId, pointsRef.current, [def]);
      setMeasurementValues((prev) => ({ ...prev, ...values }));
      setMeasurementValueErrors((prev) => ({ ...prev, ...valueErrors }));
      setMeasurementRenderPaths((prev) => ({ ...prev, ...renderPaths }));
      setMeasurementRenderFaces((prev) => ({ ...prev, ...renderFaces }));
    } catch (err) {
      setTemplateStatus(`preview failed: ${err.message}`);
    }
  }

  function handleToggleVisible(id) {
    setHiddenIds((prev) => (prev.includes(id) ? prev.filter((hid) => hid !== id) : [...prev, id]));
  }

  // everything off when all are shown, otherwise everything back on
  function handleToggleAllVisible() {
    const anyHidden = measurements.some((m) => hiddenIds.includes(m.id));
    setHiddenIds(anyHidden ? [] : measurements.map((m) => m.id));
  }

  function handleRemoveMeasurement(id) {
    const removed = measurements.find((m) => m.id === id);
    const remaining = measurements.filter((m) => m.id !== id);
    setMeasurements(remaining);
    setMeasurementValues((prev) => {
      const next = { ...prev };
      delete next[id];
      return next;
    });
    setMeasurementValueErrors((prev) => {
      const next = { ...prev };
      delete next[id];
      return next;
    });
    setMeasurementRenderPaths((prev) => {
      const next = { ...prev };
      delete next[id];
      return next;
    });
    setMeasurementRenderFaces((prev) => {
      const next = { ...prev };
      delete next[id];
      return next;
    });
    // a point that only existed for the measurement just removed shouldn't
    // outlive it on screen - but a point still shared with another
    // surviving measurement (or the one currently being defined) must stay.
    if (removed) {
      const stillUsed = new Set(remaining.flatMap((m) => m.pointIds));
      if (pendingMeasurement) for (const pid of pendingMeasurement.pointIds) stillUsed.add(pid);
      setPoints((prev) => {
        const next = { ...prev };
        for (const pid of removed.pointIds) {
          if (!stillUsed.has(pid)) delete next[pid];
        }
        return next;
      });
    }
  }

  // define-phase connecting lines - safe to keep independent of the
  // template's own mesh-load effect (unlike a per-vertex overlay such as
  // showHeatmap, these lines are standalone Three.js objects at absolute
  // point positions, not something that reads the currently-loaded mesh's
  // own geometry, so there's no "drawn before the mesh is ready" race to
  // sequence around).
  useEffect(() => {
    if (!defineViewerRef.current) return;
    const shown = measurements.filter((m) => !hiddenIds.includes(m.id));
    const displayMeasurements = pendingMeasurement
      ? [
          ...shown,
          {
            id: null,
            pointIds: pendingMeasurement.pointIds,
            type: pendingMeasurement.type,
            side: pendingMeasurement.side,
            color: pendingMeasurement.editing?.measurement.color ?? colorForMeasurement(measurements.length),
          },
        ]
      : shown;
    const segments = displayMeasurements
      .map((m) => ({
        type: m.type,
        color: colorToThreeHex(m.color),
        side: m.side ?? null,
        rawPoints: m.pointIds.map((pid) => points[pid]).filter(Boolean),
        renderPath: m.id === null ? pendingRenderPath : measurementRenderPaths[m.id],
        renderFaces: m.id === null ? pendingRenderFaces : measurementRenderFaces[m.id],
      }))
      .filter((seg) => seg.rawPoints.length >= 2);
    // while an asymmetry outline is being placed, the other half of the
    // face is greyed out and see-through, with the midplane between them
    const highlightSide = pendingMeasurement?.type === "asymmetry" ? pendingMeasurement.side : null;
    defineViewerRef.current.showFacialMeasurementLines(segments, { highlightSide });
  }, [measurements, hiddenIds, points, pendingMeasurement, measurementRenderPaths, measurementRenderFaces, pendingRenderPath, pendingRenderFaces]);

  // batch-review connecting lines - same reasoning, driven by the active
  // file's own already-fetched landmark points.
  useEffect(() => {
    if (!batchViewerRef.current) return;
    const active = batchResults[activeFileIndex];
    if (!active || active.status !== "ok") {
      batchViewerRef.current.hideFacialMeasurementLines();
      return;
    }
    const segments = measurements
      .map((m) => ({
        type: m.type,
        color: colorToThreeHex(m.color),
        rawPoints: m.pointIds.map((pid) => active.landmarkPoints[pid]).filter(Boolean),
        renderPath: active.renderPaths?.[m.id],
        renderFaces: active.renderFaces?.[m.id],
      }))
      .filter((seg) => seg.rawPoints.length >= 2);
    batchViewerRef.current.showFacialMeasurementLines(segments);
  }, [measurements, batchResults, activeFileIndex]);

  // the measurement list as a file of its own (see lib/definitions.js) -
  // what was measured, reproducibly, and a starting point to extend or trim
  function handleSaveList() {
    if (measurements.length === 0) return;
    downloadJson(definitionsToFile({ templateSource, points, measurements }), "facial_measurement_definitions.json");
    setListStatus(`saved ${measurements.length} measurement${measurements.length === 1 ? "" : "s"}`);
  }

  // a clean start on the same template: every measurement and point gone
  function handleRemoveAllMeasurements() {
    const count = measurementsRef.current.length + (pendingRef.current?.editing ? 1 : 0);
    if (count > 0 && !window.confirm(`remove all ${count} measurement${count === 1 ? "" : "s"} and their points?`)) return;
    handleCancelPending();
    commitPoints({});
    nextPointIndexRef.current = 1;
    measurementsRef.current = [];
    setMeasurements([]);
    setFileCorrections({});
    setMeasurementValues({});
    setMeasurementValueErrors({});
    setMeasurementRenderPaths({});
    setMeasurementRenderFaces({});
    // a batch run with them no longer matches
    setBatchId(null);
    setBatchResults([]);
    setActiveFileIndex(0);
    setListStatus(count > 0 ? `removed ${count} measurement${count === 1 ? "" : "s"}` : "");
  }

  async function handleLoadList(text, filename) {
    let loaded;
    try {
      loaded = definitionsFromFile(text);
    } catch (err) {
      setListStatus(`couldn't load ${filename}: ${err.message}`);
      return;
    }
    if (
      measurements.length > 0 &&
      !window.confirm(`replace the ${measurements.length} measurement(s) defined now with the ${loaded.measurements.length} in ${filename}?`)
    ) {
      return;
    }
    handleCancelPending();
    commitPoints(loaded.points);
    nextPointIndexRef.current = maxPointIndex(loaded.points) + 1;
    setMeasurements(loaded.measurements);
    setHiddenIds([]);
    setFileCorrections(loaded.corrections);
    setMeasurementValues({});
    setMeasurementValueErrors({});
    setMeasurementRenderPaths({});
    setMeasurementRenderFaces({});
    // a batch run with the old list no longer matches it
    setBatchId(null);
    setBatchResults([]);
    setActiveFileIndex(0);
    const templateNote =
      loaded.template === "custom" && templateSource !== "custom"
        ? " (it was made on a custom template - load that template for the points to land where they were placed)"
        : "";
    const correctedFiles = Object.keys(loaded.corrections).length;
    const correctionNote =
      correctedFiles > 0
        ? `, with corrected points for ${correctedFiles} file${correctedFiles === 1 ? "" : "s"} (used for files of the same name in the next batch)`
        : "";
    setListStatus(
      `loaded ${loaded.measurements.length} measurement${loaded.measurements.length === 1 ? "" : "s"} from ${filename}${correctionNote}${templateNote}`,
    );
    if (!templateId || loaded.measurements.length === 0) return;
    try {
      const { values, valueErrors, renderPaths, renderFaces } = await previewFacialMeasurements(templateId, loaded.points, loaded.measurements);
      setMeasurementValues(values);
      setMeasurementValueErrors(valueErrors);
      setMeasurementRenderPaths(renderPaths);
      setMeasurementRenderFaces(renderFaces);
    } catch (err) {
      setTemplateStatus(`loaded, but couldn't compute the values: ${err.message}`);
    }
  }

  async function handlePathsPicked(paths, errorMsg) {
    if (errorMsg) {
      setBatchPickStatus(errorMsg);
      return;
    }
    if (!paths || paths.length === 0 || !templateId) return;
    setBatchPickStatus(`processing ${paths.length} mesh${paths.length === 1 ? "" : "es"}...`);
    try {
      const { batchId: newBatchId, results } = await startFacialBatch(templateId, paths, points, measurements, fileCorrections);
      batchOriginalPointsRef.current = Object.fromEntries(results.map((r) => [r.filename, { ...(r.landmarkPoints ?? {}) }]));
      commitCorrectionHistory({});
      setBatchId(newBatchId);
      setBatchResults(results);
      setActiveFileIndex(0);
      setBatchPickStatus("");
    } catch (err) {
      setBatchPickStatus(`batch failed: ${err.message}`);
    }
  }

  // a batch mesh's point dragged in review: the marker follows at once,
  // the server's outline and values follow through the correction queue
  // (latest position only, replies in order)
  // (start: the first move of a drag - where the point was goes on the
  // file's undo history)
  function handleCorrect(filename, pointId, point, { start = false } = {}) {
    if (start) {
      const before = batchResultsRef.current.find((r) => r.filename === filename)?.landmarkPoints?.[pointId];
      if (before) {
        const history = correctionHistoryRef.current;
        commitCorrectionHistory({ ...history, [filename]: [...(history[filename] ?? []), { pointId, point: before }] });
      }
    }
    movePoint(filename, pointId, point);
  }

  function movePoint(filename, pointId, point) {
    setBatchResults((prev) =>
      prev.map((r) => (r.filename === filename ? { ...r, landmarkPoints: { ...r.landmarkPoints, [pointId]: point } } : r)),
    );
    correctionQueueRef.current(`${filename}|${pointId}`, { batchId, filename, pointId, point });
  }

  function commitCorrectionHistory(next) {
    correctionHistoryRef.current = next;
    setCorrectionHistory(next);
  }

  // the file's last move taken back (button, ctrl+z in the batch check)
  function handleUndoCorrection(filename) {
    const steps = correctionHistoryRef.current[filename] ?? [];
    if (steps.length === 0) return;
    const { pointId, point } = steps[steps.length - 1];
    commitCorrectionHistory({ ...correctionHistoryRef.current, [filename]: steps.slice(0, -1) });
    movePoint(filename, pointId, point);
  }

  // every point of the file back where the batch put it
  function handleResetCorrections(filename) {
    const original = batchOriginalPointsRef.current[filename] ?? {};
    const current = batchResultsRef.current.find((r) => r.filename === filename)?.landmarkPoints ?? {};
    for (const [pid, p] of Object.entries(original)) {
      const now = current[pid];
      if (now && (now.x !== p.x || now.y !== p.y || now.z !== p.z)) movePoint(filename, pid, p);
    }
    commitCorrectionHistory({ ...correctionHistoryRef.current, [filename]: [] });
  }

  async function sendCorrection({ batchId: forBatch, filename, pointId, point }) {
    try {
      const { values, valueErrors, renderPaths, renderFaces } = await correctFacialLandmark(forBatch, filename, pointId, point);
      const affectedIds = Object.keys(values);
      setBatchResults((prev) =>
        prev.map((r) => {
          if (r.filename !== filename) return r;
          const nextValueErrors = { ...r.valueErrors };
          for (const mid of affectedIds) {
            if (valueErrors[mid]) nextValueErrors[mid] = valueErrors[mid];
            else delete nextValueErrors[mid];
          }
          return {
            ...r,
            values: { ...r.values, ...values },
            valueErrors: nextValueErrors,
            renderPaths: mergeRenderGeometry(r.renderPaths ?? {}, affectedIds, renderPaths),
            renderFaces: mergeRenderGeometry(r.renderFaces ?? {}, affectedIds, renderFaces),
          };
        }),
      );
    } catch (err) {
      setBatchPickStatus(`correction failed: ${err.message}`);
    }
  }
  correctionRef.current = sendCorrection;
  batchResultsRef.current = batchResults;
  undoCorrectionRef.current = () => {
    const filename = batchResults[activeFileIndex]?.filename;
    if (!filename || (correctionHistoryRef.current[filename] ?? []).length === 0) return false;
    handleUndoCorrection(filename);
    return true;
  };


  const landmarkColorByPoint = {};
  for (const m of measurements) {
    for (const pid of m.pointIds) if (!(pid in landmarkColorByPoint)) landmarkColorByPoint[pid] = colorToThreeHex(m.color);
  }
  if (pendingMeasurement) {
    const pendingColor = colorToThreeHex(colorForMeasurement(measurements.length));
    for (const pid of pendingMeasurement.pointIds) if (!(pid in landmarkColorByPoint)) landmarkColorByPoint[pid] = pendingColor;
  }

  // a point stays as long as anything shown uses it
  const shownPointIds = new Set(measurements.filter((m) => !hiddenIds.includes(m.id)).flatMap((m) => m.pointIds));
  for (const pid of pendingMeasurement?.pointIds ?? []) shownPointIds.add(pid);
  const shownPoints = useMemo(
    () => Object.fromEntries(Object.entries(points).filter(([pid]) => shownPointIds.has(pid))),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [points, measurements, hiddenIds, pendingMeasurement],
  );

  const okCount = batchResults.filter((r) => r.status === "ok").length;

  return (
    <div className="facial-ws">
      <div className="facial-ws-tabs">
        <button type="button" className={activeTab === "define" ? "facial-ws-tab active" : "facial-ws-tab"} onClick={() => setActiveTab("define")}>
          Define
        </button>
        <button
          type="button"
          className={activeTab === "batch" ? "facial-ws-tab active" : "facial-ws-tab"}
          onClick={() => setActiveTab("batch")}
          disabled={measurements.length === 0}
        >
          Batch
        </button>
      </div>
      <div className="facial-ws-content">
        <div style={{ display: activeTab === "define" ? undefined : "none" }}>
          <DefinePanel
            viewerRef={defineViewerRef}
            points={shownPoints}
            landmarkColorByPoint={landmarkColorByPoint}
            onPick={handlePick}
            onDrag={handleDrag}
            templateStatus={templateStatus}
            templateSource={templateSource}
            onLoadCustomTemplate={handleLoadCustomTemplate}
            onUseDefaultTemplate={handleUseDefaultTemplate}
            measurements={measurements}
            measurementValues={measurementValues}
            measurementValueErrors={measurementValueErrors}
            pendingMeasurement={pendingMeasurement}
            onStartType={handleStartType}
            onSideChange={handleSideChange}
            onUndoPoint={handleUndoPoint}
            onConfirmMeasurement={handleConfirmMeasurement}
            onCancelPending={handleCancelPending}
            onRemoveMeasurement={handleRemoveMeasurement}
            onEditMeasurement={handleEditMeasurement}
            hiddenIds={hiddenIds}
            onToggleVisible={handleToggleVisible}
            onToggleAllVisible={handleToggleAllVisible}
            canProceedToBatch={measurements.length > 0}
            onProceedToBatch={() => setActiveTab("batch")}
            onSaveList={handleSaveList}
            onLoadList={handleLoadList}
            onRemoveAll={handleRemoveAllMeasurements}
            listStatus={listStatus}
          />
        </div>
        <div style={{ display: activeTab === "batch" ? undefined : "none" }}>
          {batchId ? (
            <>
              <BatchFailuresSummary results={batchResults} />
              <BatchReviewPanel
                viewerRef={batchViewerRef}
                batchId={batchId}
                results={batchResults}
                activeIndex={activeFileIndex}
                onActiveIndexChange={setActiveFileIndex}
                measurements={measurements}
                onCorrect={handleCorrect}
                undoCount={(correctionHistory[batchResults[activeFileIndex]?.filename] ?? []).length}
                movedCount={countMoved(batchOriginalPointsRef.current[batchResults[activeFileIndex]?.filename], batchResults[activeFileIndex]?.landmarkPoints)}
                onUndoCorrection={handleUndoCorrection}
                onResetCorrections={handleResetCorrections}
              />
              <ExportPanel
                batchId={batchId}
                resultCount={batchResults.length}
                okCount={okCount}
                hasAsymmetry={measurements.some((m) => m.type === "asymmetry")}
              />
            </>
          ) : (
            <BatchPicker onPathsPicked={handlePathsPicked} status={batchPickStatus} />
          )}
        </div>
      </div>
    </div>
  );
}

// how many of a file's points are elsewhere than where the batch put them
function countMoved(original, current) {
  if (!original || !current) return 0;
  return Object.entries(original).filter(([pid, p]) => {
    const now = current[pid];
    return now && (now.x !== p.x || now.y !== p.y || now.z !== p.z);
  }).length;
}
