import { useEffect, useRef, useState } from "react";
import { fetchShippedTemplates } from "../../../api/sessions.js";
import { saveHeatmapFigures } from "../../../api/longitudinal.js";
import LongitudinalMorphViewer from "../LongitudinalMorphViewer.jsx";
import MorphControl from "../MorphControl.jsx";
import UploadPanel from "../../data/UploadPanel.jsx";
import { computeDistanceHeatmaps } from "../lib/distanceHeatmap.js";
import { resampleStageOverlays } from "../lib/overlayMorph.js";
import { slotStageRef, slotLabel, stageMeshUrl } from "../lib/meshRef.js";
import { exportFolderName } from "../lib/exportNaming.js";
import { isDesktopApp, pickFolderNative } from "../../../lib/desktop.js";
import { canUseLocalFolder, joinShown, pickExportFolder, shownPath } from "../../../lib/localFolder.js";

// the "custom template" distanceTemplate value that means "whatever was
// uploaded via customTemplateSessionId below", as opposed to every other
// possible value (a shipped template's own name string) - never a name a
// real shipped template could actually have, so a plain equality check is
// enough to tell the two apart.
const CUSTOM_TEMPLATE_VALUE = "__custom__";

// replaces the old "Correspondence" tab entirely - there's nothing left to
// establish. every ready slot is already NICP-fit to a shared template
// before it's ever ready (staged from Preprocessing, or loaded as an
// already-fit file - see TimepointSlot.jsx), so any two of them already
// share point correspondence by construction. this tab is now purely
// visualization: pick which ready timepoints to include, pick an overlay
// (the same three modes Compare tab has, animated here instead of static),
// and play/scrub/export the morph.
//
// ONE large viewer, not a side-by-side pair sharing a CSS grid row with
// anything else - that sharing was the actual cause of the old panel's
// "canvas resizes mid-morph, exported video comes out corrupted" bug: a
// sibling panel's own content changing width mid-playback (heatmap
// checkbox, filenames of different lengths) shifted the grid's own column
// widths, which resized the WebGL canvas underneath the running animation.
// captureStream's video track expects a CONSTANT resolution for its whole
// recording - a canvas that resizes mid-stream is exactly what produced the
// corrupted export. giving this viewer its own fixed-width, nothing-else-
// sharing-the-row container removes the resize trigger entirely.
export default function MorphingTab({ slots, exportDestDir, onExportDestDirChange }) {
  const readyIndices = slots.map((s, i) => i).filter((i) => slots[i].ready);

  // null = "auto: every ready slot, always" (reactive to slots becoming
  // ready) - the moment the user unchecks/rechecks anything, this becomes
  // an explicit set and stops auto-following new ready slots (ordinary
  // checkbox-group expectations: a manual choice shouldn't get silently
  // overridden by something else finishing later).
  const [manualSelection, setManualSelection] = useState(null);
  const [overlayMode, setOverlayMode] = useState("measurements"); // "measurements" | "asymmetry" | "distance" | "none"
  const [distanceMode, setDistanceMode] = useState("fixed"); // "fixed" | "longitudinal" | "template"
  const [exportingHeatmaps, setExportingHeatmaps] = useState(false);
  const [distanceReferenceIndex, setDistanceReferenceIndex] = useState(readyIndices[0] ?? 0);
  const [templates, setTemplates] = useState([]);
  const [distanceTemplate, setDistanceTemplate] = useState("");
  const [sizeCorrection, setSizeCorrection] = useState(false);
  const [realign, setRealign] = useState(false);
  // an uploaded (not shipped) reference mesh for "custom template" mode -
  // just another session, the same way a TimepointSlot's own "Load
  // pre-registered file" gets one, except this one only ever gets diffed
  // against (see computeDistanceHeatmaps' "template" mode), never fit to
  // or displayed on its own. UploadPanel (reused as-is below) already
  // shows the uploaded file's own name/status, so there's nothing else to
  // track here.
  const [customTemplateSessionId, setCustomTemplateSessionId] = useState(null);
  const [status, setStatus] = useState("");

  const morphViewerRef = useRef(null);
  const loadedKeyRef = useRef(null);
  const loadPromiseRef = useRef(null);
  // fullscreens the WHOLE tab (toolbars + MorphControl + canvas together),
  // not just the canvas - see MorphControl.jsx's own handleToggleFullscreen
  // comment for why fullscreen used to hide every control including its
  // own exit button.
  const fullscreenRef = useRef(null);

  useEffect(() => {
    fetchShippedTemplates()
      .then((list) => {
        setTemplates(list);
        if (list.length > 0) setDistanceTemplate((prev) => prev || list[0].name);
      })
      .catch(() => {});
  }, []);

  const selectedIndices = manualSelection ?? new Set(readyIndices);

  function toggleStage(i) {
    setManualSelection((prev) => {
      const base = new Set(prev ?? readyIndices);
      if (base.has(i)) base.delete(i);
      else base.add(i);
      return base;
    });
  }

  const orderedStages = [...selectedIndices]
    .filter((i) => slots[i]?.ready)
    .sort((a, b) => a - b)
    .map((i) => ({ index: i, slot: slots[i] }));
  const sequenceKey = orderedStages.map((s) => `${s.slot.sessionId}:${s.slot.stage}`).join(",");

  // loads the mesh sequence into the viewer exactly once per distinct
  // sequenceKey - memoized via loadedKeyRef/loadPromiseRef so re-running
  // this for an unrelated reason (overlay mode changing, below) is a cheap
  // no-op instead of a real reload. "never reload older meshes unless the
  // user removes or starts over" - changing which stages are SELECTED (via
  // toggleStage) is the only thing that changes sequenceKey.
  function ensureSequenceLoaded(key, urls) {
    if (loadedKeyRef.current === key && loadPromiseRef.current) return loadPromiseRef.current;
    loadedKeyRef.current = key;
    const promise = morphViewerRef.current.loadSequence(urls);
    loadPromiseRef.current = promise;
    // a failed load mustn't stay memoized - every later attempt for the
    // same timepoints (picking an overlay, re-ticking a timepoint) would
    // just get the same rejected promise back and the morph could never
    // recover without leaving the workspace.
    promise.catch(() => {
      if (loadPromiseRef.current === promise) {
        loadedKeyRef.current = null;
        loadPromiseRef.current = null;
      }
    });
    return promise;
  }

  useEffect(() => {
    if (orderedStages.length < 2) return undefined;
    let cancelled = false;
    (async () => {
      try {
        setStatus("loading sequence...");
        const urls = orderedStages.map((s) => stageMeshUrl(s.slot.sessionId, s.slot.stage));
        await ensureSequenceLoaded(sequenceKey, urls);
        if (!cancelled) setStatus("");
      } catch (err) {
        if (!cancelled) setStatus(`failed to load sequence: ${err.message}`);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sequenceKey]);

  // applies whichever overlay is currently picked - always waits on the
  // (memoized, usually already-resolved) sequence load first, same
  // "mesh has to actually be there before touching its overlay" reasoning
  // every other viewer in this workspace already follows.
  useEffect(() => {
    if (orderedStages.length < 2) return undefined;
    let cancelled = false;
    (async () => {
      try {
        const urls = orderedStages.map((s) => stageMeshUrl(s.slot.sessionId, s.slot.stage));
        await ensureSequenceLoaded(sequenceKey, urls);
        if (cancelled) return;
        const viewer = morphViewerRef.current;
        if (!viewer) return;

        if (overlayMode === "none") {
          viewer.hideHeatmap();
          viewer.hideOverlaySequence();
          return;
        }
        if (overlayMode === "asymmetry") {
          viewer.hideOverlaySequence();
          viewer.showHeatmapSequence(orderedStages.map((s) => s.slot.measurements?.asymmetry?.heatmap ?? null));
          return;
        }
        if (overlayMode === "distance") {
          viewer.hideOverlaySequence();
          const usingCustomTemplate = distanceMode === "template" && distanceTemplate === CUSTOM_TEMPLATE_VALUE;
          if (distanceMode === "template" && !distanceTemplate) return;
          if (usingCustomTemplate && !customTemplateSessionId) {
            setStatus("distance heatmap: upload a custom template file first");
            return;
          }
          setStatus("computing distance heatmap...");
          const stages = orderedStages.map((s) => ({ ref: slotStageRef(s.slot) }));
          const referencePos = orderedStages.findIndex((s) => s.index === distanceReferenceIndex);
          const option =
            distanceMode === "fixed" ? (referencePos >= 0 ? referencePos : 0)
            : usingCustomTemplate ? { sessionId: customTemplateSessionId, stage: "original" }
            : distanceTemplate;
          const heatmaps = await computeDistanceHeatmaps(stages, distanceMode, option, { vsNext: true, sizeCorrection, realign });
          if (cancelled) return;
          // computeDistanceHeatmaps' own "fixed" mode silently returns an
          // all-null array when it can't resolve a reference (see
          // lib/distanceHeatmap.js) - showHeatmapSequence(heatmaps) would
          // otherwise happily "succeed" with nothing to actually show,
          // leaving the mesh untinted with no error anywhere to explain why.
          if (heatmaps.every((h) => h === null)) {
            setStatus("distance heatmap: no valid reference found");
            return;
          }
          viewer.showHeatmapSequence(heatmaps);
          setStatus("");
          return;
        }
        if (overlayMode === "measurements") {
          viewer.hideHeatmap();
          viewer.showOverlaySequence(orderedStages.map((s) => resampleStageOverlays(s.slot.measurements)));
        }
      } catch (err) {
        if (!cancelled) setStatus(`overlay failed: ${err.message}`);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sequenceKey, overlayMode, distanceMode, distanceReferenceIndex, distanceTemplate, customTemplateSessionId, sizeCorrection, realign]);

  if (readyIndices.length < 2) {
    return <p className="hint">Register at least two timepoints in the Compare tab to morph between them.</p>;
  }

  const videoFolderName = exportFolderName("morph", slots, orderedStages.map((s) => s.index));

  async function handleChooseExportFolder() {
    if (!isDesktopApp()) {
      try {
        const picked = await pickExportFolder();
        if (picked) onExportDestDirChange(picked.path);
      } catch (err) {
        setStatus(`Couldn't open the folder: ${err.message}`);
      }
      return;
    }
    const folder = await pickFolderNative((msg) => setStatus(`Couldn't open the folder picker: ${msg}`));
    if (folder) onExportDestDirChange(folder);
  }

  // one 300dpi front-view figure per consecutive pair of the visualized
  // stages (n stages -> n-1 figures), each stage's own surface coloured by
  // its distance to the next one - written to <export folder>/heatmaps/.
  // independent of the overlay picked above: it always compares each stage
  // with its successor.
  async function handleExportHeatmapFigures() {
    setExportingHeatmaps(true);
    setStatus("generating heatmap figures...");
    try {
      const stages = orderedStages.map((s) => ({ ref: slotStageRef(s.slot), label: slotLabel(s.slot, s.index), index: s.index }));
      const { saved_to: savedTo, files } = await saveHeatmapFigures(stages, exportDestDir, videoFolderName, { sizeCorrection, realign });
      setStatus(`Saved ${files.length} heatmap figure${files.length === 1 ? "" : "s"} to ${shownPath(savedTo)}`);
    } catch (err) {
      setStatus(`heatmap export failed: ${err.message}`);
    } finally {
      setExportingHeatmaps(false);
    }
  }

  return (
    <div ref={fullscreenRef} className="longitudinal-morphing-tab">
      <div className="longitudinal-toolbar">
        <span className="hint">timepoints:</span>
        {readyIndices.map((i) => (
          <label key={slots[i].id}>
            <input type="checkbox" checked={selectedIndices.has(i)} onChange={() => toggleStage(i)} />
            {slotLabel(slots[i], i)}
          </label>
        ))}
      </div>
      <div className="longitudinal-toolbar">
        <label>
          overlay:{" "}
          <select value={overlayMode} onChange={(e) => setOverlayMode(e.target.value)}>
            <option value="measurements">measurements</option>
            <option value="asymmetry">asymmetry heatmap</option>
            <option value="distance">distance heatmap</option>
            <option value="none">none</option>
          </select>
        </label>
        {overlayMode === "distance" && (
          <>
            <label>
              <input type="radio" checked={distanceMode === "fixed"} onChange={() => setDistanceMode("fixed")} />
              reference:{" "}
              <select
                disabled={distanceMode !== "fixed"}
                value={distanceReferenceIndex}
                onChange={(e) => setDistanceReferenceIndex(Number(e.target.value))}
              >
                {orderedStages.map((s) => (
                  <option key={s.slot.id} value={s.index}>
                    {slotLabel(s.slot, s.index)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <input type="radio" checked={distanceMode === "longitudinal"} onChange={() => setDistanceMode("longitudinal")} />
              longitudinal timing (each vs. next)
            </label>
            <label>
              <input type="radio" checked={distanceMode === "template"} onChange={() => setDistanceMode("template")} />
              reference template:{" "}
              <select disabled={distanceMode !== "template"} value={distanceTemplate} onChange={(e) => setDistanceTemplate(e.target.value)}>
                {templates.map((t) => (
                  <option key={t.name} value={t.name}>
                    {t.name}
                  </option>
                ))}
                <option value={CUSTOM_TEMPLATE_VALUE}>custom (upload a file)...</option>
              </select>
            </label>
            <label title="scales each mesh to its reference's centroid size first, so the colours show the change in shape rather than growth - the orientation stays the one from the landmark registration">
              <input type="checkbox" checked={sizeCorrection} onChange={(e) => setSizeCorrection(e.target.checked)} />
              size correction
            </label>
            <label title="also turns each mesh onto its reference (best-fit rotation over all points) - can hide part of a real local change, so off by default">
              <input type="checkbox" checked={realign} onChange={(e) => setRealign(e.target.checked)} />
              re-align (rotation)
            </label>
          </>
        )}
      </div>
      {distanceMode === "template" && distanceTemplate === CUSTOM_TEMPLATE_VALUE && (
        <UploadPanel onUploaded={({ sessionId }) => setCustomTemplateSessionId(sessionId)} />
      )}
      {(isDesktopApp() || canUseLocalFolder()) && (
        <div className="longitudinal-toolbar">
          <span className="hint">
            video export folder: {exportDestDir ? joinShown(exportDestDir, videoFolderName) : "no folder chosen yet"}
          </span>
          <button type="button" className="button-subtle" onClick={handleChooseExportFolder}>
            select export folder...
          </button>
          <button
            type="button"
            className="button-subtle"
            onClick={handleExportHeatmapFigures}
            disabled={!exportDestDir || exportingHeatmaps}
            title="one 300 dpi front-view figure per consecutive pair of selected timepoints, saved in a heatmaps folder inside the export folder"
          >
            export heatmap figures
          </button>
        </div>
      )}
      {status && <p className="status-line">{status}</p>}

      <div className="longitudinal-morphing-viewer">
        <MorphControl
          onT={(t) => morphViewerRef.current?.setT(t)}
          morphViewerRef={morphViewerRef}
          fullscreenRef={fullscreenRef}
          exportDestDir={exportDestDir}
          videoFolderName={videoFolderName}
          overlaySuffix={overlayMode}
        />
        <div className="longitudinal-morphing-viewer-canvas">
          <LongitudinalMorphViewer ref={morphViewerRef} />
        </div>
      </div>
    </div>
  );
}
