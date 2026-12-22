import { Fragment, useState } from "react";
import { LANDMARK_LABELS, LANDMARK_DESCRIPTIONS, activeLandmarkNames } from "../../lib/landmarks.js";
import SaveFolderControl from "../../components/SaveFolderControl.jsx";
import InfoTooltip from "../../components/InfoTooltip.jsx";
import ProtrusionReview from "./ProtrusionReview.jsx";

// deliberately just a plain metric-name list, not the full explainer prose
// (frontend/src/lib/measurementExplainers.js's own longer text) - a hover
// glossary, not a lesson; the per-metric "what does this mean" detail
// still lives on the Analysis workspace's own InfoTooltips once results
// are in. frontal bossing angle is listed for BOTH targets - it's not
// cranium-only, craniumpy_core.cohort.measure_mean_shape computes it on
// either branch (frontal_bossing(mesh, sellion, slice_height), no target
// check gating it).
const CRANIUM_METRICS_TEXT = "OFD, BPD, cephalic index, head circumference, volume, symmetry, frontal bossing.";
const FACE_METRICS_TEXT =
  "Facial symmetry, forehead angle, ridge protrusion, temporal hollowing, parabolic deviation, frontal bossing.";

// the trim sphere's adjustment axes, named for what moving them does to the
// head on screen rather than for the axis letter - this is a control you use
// by watching the sphere, not by doing arithmetic in the registered frame.
const SPHERE_AXES = [
  { key: "dx", label: "move left / right" },
  { key: "dy", label: "move down / up" },
  { key: "dz", label: "move back / front" },
];

const BLANK_SPHERE_ADJUST = { dx: 0, dy: 0, dz: 0, radius: null };

export default function PreprocessingPanel({
  target,
  onTargetChange,
  useAltFrontal,
  onUseAltFrontalChange,
  landmarks,
  alignSucceeded,
  landmarksChangedSinceAlign,
  pipelineRan,
  alignStatus,
  onAlign,
  onAdjustPicks,
  onBackToClipStep,
  canGoBackToClipStep,
  pipelineBusy,
  runSettingsChanged,
  onReset,
  onAutoLandmarks,
  autoLandmarking,
  autoLandmarkFlags,
  protrusionReview,
  sphereAdjust,
  onSphereAdjustChange,
  onConfirmSphere,
  sphereConfirmed,
  sphereDefaultRadius,
  sphereAdjustAvailable,
  comTranslation,
  onComTranslationChange,
  resampleMode,
  onResampleModeChange,
  vertexCount,
  onVertexCountChange,
  nicpParams,
  onNicpParamsChange,
  onRunPipeline,
  runStarted,
  runProgress,
  runStatus,
  runError,
  shippedTemplates,
  showTemplateOverlay,
  onShowTemplateOverlayChange,
  selectedTemplate,
  onTemplateChange,
  isDesktop,
  customTemplatePath,
  customTemplateName,
  onCustomTemplateBrowse,
  onCustomTemplateFile,
  templateOffset,
  templateStatus,
  onFitTemplate,
  nicpFitStarted,
  nicpProgress,
  nicpStatus,
  nicpError,
  nicpResultReady,
  useNicpMesh,
  onUseNicpMeshChange,
  onStageForLongitudinal,
  saveMeshesStatus,
  saveDestDir,
  onChooseSaveFolder,
  onUseDefaultSaveFolder,
  savedMeshesFolder,
  onGoToSaveFolder,
}) {
  const [showSphereAdjust, setShowSphereAdjust] = useState(false);
  // the slider works in real millimetres, and its ends are pinned to the
  // DEFAULT radius (50%-150% of it) rather than to the current one: a range
  // derived from the value it contains puts the thumb at the same fraction
  // of the track no matter what the value is, so it looked stuck in the
  // middle while the sphere itself resized underneath it. the default is
  // what this patient and target actually resolve to - fixed for the
  // cranium, scaled off inter-tragus distance for the face.
  const sphereRadius = sphereAdjust?.radius ?? sphereDefaultRadius ?? 0;
  const sphereIsDefault =
    sphereAdjust.dx === 0 && sphereAdjust.dy === 0 && sphereAdjust.dz === 0 && sphereAdjust.radius === null;
  const names = activeLandmarkNames(useAltFrontal);
  const allPicked = names.every((n) => n in landmarks);
  // align/adjust picks stay available after a run: either one takes this
  // target back to the aligned, not-yet-clipped step (App.jsx's
  // handleAlign/handleAdjustPicks), so changing a landmark never needs
  // "reset" and its lost picks any more. target/com-translation/resample
  // can still be changed and re-run without re-aligning - /clip and /run
  // always re-derive registration from the current landmarks + target.
  const alignDisabled = !allPicked || !landmarksChangedSinceAlign || pipelineBusy;
  const adjustDisabled = !alignSucceeded || pipelineBusy;
  const runDisabled = !alignSucceeded || landmarksChangedSinceAlign || pipelineBusy;
  const [showNicpAdvanced, setShowNicpAdvanced] = useState(false);
  const [stageTimepoint, setStageTimepoint] = useState("t0");
  const [stagedNote, setStagedNote] = useState("");

  async function handleStage() {
    setStagedNote("staging...");
    try {
      await onStageForLongitudinal(stageTimepoint);
      setStagedNote(`staged as ${stageTimepoint} (${target})`);
    } catch (err) {
      setStagedNote(`couldn't stage: ${err.message}`);
    }
  }

  function renderItem(name) {
    const p = landmarks[name];
    const flag = p ? autoLandmarkFlags[name] : undefined;
    return (
      <li key={name} data-name={name} className={[p ? "picked" : "", flag ? "flagged" : ""].join(" ").trim()}>
        <span className="landmark-swatch" />
        <span className="landmark-label">{LANDMARK_LABELS[name]}</span>
        <span className="landmark-sep"> | </span>
        <span className="landmark-desc">{LANDMARK_DESCRIPTIONS[name]}</span>
        <span className="landmark-value">{p ? `${p.x.toFixed(1)}, ${p.y.toFixed(1)}, ${p.z.toFixed(1)}` : "not picked"}</span>
        {flag && <span className="landmark-flag">check: {flag}</span>}
      </li>
    );
  }

  return (
    <section>
      <p className="target-picker-header">interested in:</p>
      <div className="target-card-row">
        <label className={target === "cranium" ? "target-card active" : "target-card"}>
          <input
            type="radio"
            name="target"
            checked={target === "cranium"}
            disabled={pipelineBusy}
            onChange={() => onTargetChange("cranium")}
            className="visually-hidden"
          />
          <span className="target-card-title">Cranial Vault</span>
          <span className="target-card-teaser">OFD, BPD, cephalic index, HC...</span>
          <InfoTooltip text={CRANIUM_METRICS_TEXT} />
        </label>
        <label className={target === "face" ? "target-card active" : "target-card"}>
          <input
            type="radio"
            name="target"
            checked={target === "face"}
            disabled={pipelineBusy}
            onChange={() => onTargetChange("face")}
            className="visually-hidden"
          />
          <span className="target-card-title">Face &amp; Forehead</span>
          <span className="target-card-teaser">Facial asymmetry, forehead shape...</span>
          <InfoTooltip text={FACE_METRICS_TEXT} />
        </label>
      </div>

      <p className="hint">
        <strong>ctrl/cmd-click</strong> to place a point, <strong>ctrl- or alt-drag</strong> to move one. Pick in this
        order, or let them be placed automatically:
      </p>
      <button type="button" onClick={onAutoLandmarks} disabled={pipelineBusy || autoLandmarking || alignSucceeded}>
        {autoLandmarking ? "finding landmarks..." : "automated landmarking"}
      </button>
      {alignSucceeded && <p className="hint">reset to run automated landmarking again</p>}
      <ol id="landmark-list">{names.map(renderItem)}</ol>
      {target === "cranium" && (
        <label className="checkbox">
          <input type="checkbox" checked={useAltFrontal} onChange={(e) => onUseAltFrontalChange(e.target.checked)} />
          use a secondary frontal landmark (e.g. subnasale) for the displayed/saved mesh
        </label>
      )}

      <div className="toggle-row">
        <button type="button" onClick={onAlign} disabled={alignDisabled}>
          align
        </button>
        <button type="button" className="button-subtle" onClick={onAdjustPicks} disabled={adjustDisabled}>
          adjust picks
        </button>
        <button type="button" className="button-subtle" onClick={onReset} disabled={pipelineBusy}>
          reset
        </button>
      </div>
      {canGoBackToClipStep && (
        <button type="button" className="button-subtle" onClick={onBackToClipStep} disabled={pipelineBusy}>
          back to clip step (keeps landmarks)
        </button>
      )}
      <p className="status-line">{alignStatus}</p>

      {alignSucceeded && !pipelineRan && (
        <ProtrusionReview {...protrusionReview} disabled={pipelineBusy || landmarksChangedSinceAlign} />
      )}

      {sphereAdjustAvailable && (
        <>
          <button type="button" className="disclosure-toggle" onClick={() => setShowSphereAdjust((v) => !v)}>
            adjust clipping sphere
          </button>
          {showSphereAdjust && (
            <div className="template-controls">
              {SPHERE_AXES.map(({ key, label }) => (
                <Fragment key={key}>
                  <label htmlFor={`sphere-${key}`}>{label}</label>
                  <input
                    id={`sphere-${key}`}
                    type="range"
                    min="-60"
                    max="60"
                    step="1"
                    value={sphereAdjust[key]}
                    onChange={(e) => onSphereAdjustChange({ ...sphereAdjust, [key]: Number(e.target.value) })}
                  />
                </Fragment>
              ))}
              <label htmlFor="sphere-radius">radius</label>
              <input
                id="sphere-radius"
                type="range"
                min={Math.round((sphereDefaultRadius ?? 0) * 0.5)}
                max={Math.round((sphereDefaultRadius ?? 0) * 1.5)}
                step="1"
                value={Math.round(sphereRadius)}
                onChange={(e) => onSphereAdjustChange({ ...sphereAdjust, radius: Number(e.target.value) })}
              />
            </div>
          )}
          {showSphereAdjust && (
            <>
              <p className={sphereConfirmed ? "status-line" : "hint"}>
                {sphereConfirmed
                  ? `clipping with this sphere: radius ${Math.round(sphereRadius)}mm, centre moved ` +
                    `${sphereAdjust.dx}, ${sphereAdjust.dy}, ${sphereAdjust.dz}mm`
                  : "not applied yet - confirm to clip with this sphere"}
              </p>
              <button type="button" onClick={onConfirmSphere} disabled={sphereConfirmed}>
                confirm sphere
              </button>
              <button
                type="button"
                className="button-subtle"
                onClick={() => onSphereAdjustChange(BLANK_SPHERE_ADJUST)}
                disabled={sphereIsDefault}
              >
                reset sphere
              </button>
            </>
          )}
        </>
      )}

      <label className="checkbox">
        <input type="checkbox" checked={comTranslation} onChange={(e) => onComTranslationChange(e.target.checked)} />
        center-of-mass correction
      </label>

      <p className="hint">finalize the mesh:</p>
      <label className="checkbox">
        <input type="radio" name="resample-mode" checked={resampleMode === "none"} onChange={() => onResampleModeChange("none")} />
        no resampling
      </label>
      <label className="checkbox">
        <input
          type="radio"
          name="resample-mode"
          checked={resampleMode === "resample"}
          onChange={() => onResampleModeChange("resample")}
        />
        resample to{" "}
        <input
          id="vertex-count"
          type="number"
          min="500"
          max="200000"
          step="500"
          value={vertexCount}
          disabled={resampleMode !== "resample"}
          onChange={(e) => onVertexCountChange(Number(e.target.value) || 10000)}
        />{" "}
        vertices
      </label>

      <button type="button" onClick={onRunPipeline} disabled={runDisabled}>
        preprocess mesh
      </button>
      {runSettingsChanged && (
        <p className="hint">settings changed since this result was made - press "preprocess mesh" again to apply them</p>
      )}
      {runStarted && (
        <>
          <div className={runError ? "progress-bar error" : "progress-bar"}>
            <div className="progress-bar-fill" style={{ width: `${runProgress}%` }} />
          </div>
          <p className="progress-label">{runStatus}</p>
        </>
      )}

      {/* only reachable once "preprocess mesh" has actually completed - a
          template comparison (or a fit) against the bare /align-only mesh
          would be comparing against something before its CoM correction,
          repair, and clip ever ran, which is misleading. */}
      {pipelineRan && (
        <>
          <p className="hint">compare against / fit a reference template:</p>
          <div className="template-controls">
            <select value={selectedTemplate} onChange={(e) => onTemplateChange(e.target.value)}>
              {shippedTemplates.map((t) => (
                <option key={t.name} value={t.name}>
                  {t.description}
                </option>
              ))}
              <option value="custom">custom template...</option>
            </select>
            {selectedTemplate === "custom" &&
              (isDesktop ? (
                <div className="toggle-row">
                  <button type="button" onClick={onCustomTemplateBrowse}>
                    browse...
                  </button>
                  <span className="hint">
                    {customTemplatePath ? customTemplatePath.split(/[\\/]/).pop() : "no file picked yet"}
                  </span>
                </div>
              ) : (
                <>
                  <input
                    type="file"
                    accept=".ply,.obj,.stl,.glb,.gltf"
                    onChange={(e) => onCustomTemplateFile(e.target.files[0])}
                  />
                  <p className="hint">{customTemplateName || "no file picked yet (won't be remembered next time)"}</p>
                  <p className="hint">a browser-uploaded custom template can only be used for the overlay, not for fitting - pick a shipped one to fit against instead.</p>
                </>
              ))}
          </div>

          <label className="checkbox">
            <input
              type="checkbox"
              checked={showTemplateOverlay}
              onChange={(e) => onShowTemplateOverlayChange(e.target.checked)}
            />
            compare to template
          </label>
          {templateStatus && <p className="status-line">{templateStatus}</p>}
          {templateOffset && (
            <p className="hint">
              center-of-gravity offset from template: {templateOffset.total.toFixed(1)}mm total (x{" "}
              {templateOffset.x.toFixed(1)}, y {templateOffset.y.toFixed(1)}, z {templateOffset.z.toFixed(1)})
            </p>
          )}

          <button type="button" className="disclosure-toggle" onClick={() => setShowNicpAdvanced((v) => !v)}>
            {showNicpAdvanced ? "hide" : "show"} advanced fit parameters
          </button>
          {showNicpAdvanced && (
            <div className="template-controls">
              <label htmlFor="nicp-alpha-start">stiffness start</label>
              <input
                id="nicp-alpha-start"
                type="number"
                step="1"
                value={nicpParams.alphaStart}
                onChange={(e) => onNicpParamsChange({ ...nicpParams, alphaStart: Number(e.target.value) || 0 })}
              />
              <label htmlFor="nicp-alpha-end">stiffness end</label>
              <input
                id="nicp-alpha-end"
                type="number"
                step="1"
                value={nicpParams.alphaEnd}
                onChange={(e) => onNicpParamsChange({ ...nicpParams, alphaEnd: Number(e.target.value) || 0 })}
              />
              <label htmlFor="nicp-alpha-steps">stiffness steps</label>
              <input
                id="nicp-alpha-steps"
                type="number"
                min="1"
                step="1"
                value={nicpParams.alphaSteps}
                onChange={(e) => onNicpParamsChange({ ...nicpParams, alphaSteps: Number(e.target.value) || 1 })}
              />
              <label htmlFor="nicp-gamma">gamma</label>
              <input
                id="nicp-gamma"
                type="number"
                step="0.1"
                value={nicpParams.gamma}
                onChange={(e) => onNicpParamsChange({ ...nicpParams, gamma: Number(e.target.value) || 0 })}
              />
              <label htmlFor="nicp-dist-threshold">distance threshold (mm)</label>
              <input
                id="nicp-dist-threshold"
                type="number"
                step="0.5"
                value={nicpParams.distThreshold}
                onChange={(e) => onNicpParamsChange({ ...nicpParams, distThreshold: Number(e.target.value) || 0 })}
              />
              <label htmlFor="nicp-inner-iters">inner iterations</label>
              <input
                id="nicp-inner-iters"
                type="number"
                min="1"
                step="1"
                value={nicpParams.innerIters}
                onChange={(e) => onNicpParamsChange({ ...nicpParams, innerIters: Number(e.target.value) || 1 })}
              />
            </div>
          )}
          <p className="hint">
            interested in Longitudinal analysis (comparing this patient across timepoints)? point correspondence
            requires a NICP fit - stage this mesh for Longitudinal once the fit below completes.
          </p>
          <button type="button" onClick={onFitTemplate} disabled={pipelineBusy}>
            fit template (NICP) - same topology across every patient
          </button>
          {nicpFitStarted && (
            <>
              <div className={nicpError ? "progress-bar error" : "progress-bar"}>
                <div className="progress-bar-fill" style={{ width: `${nicpProgress}%` }} />
              </div>
              <p className="progress-label">{nicpStatus}</p>
            </>
          )}
          {nicpResultReady && (
            <>
              <label className="checkbox">
                <input type="checkbox" checked={useNicpMesh} onChange={(e) => onUseNicpMeshChange(e.target.checked)} />
                continue with the NICP-fitted mesh in the viewer (including Analysis)
              </label>
              {useNicpMesh && (
                <p className="hint">
                  the Asymmetry heatmap always shows on the original mesh regardless - it's colored per-vertex, which
                  doesn't carry over to the NICP-fitted mesh's own, different vertex layout.
                </p>
              )}
              <div className="stage-longitudinal-control">
                <label>
                  timepoint:
                  <select value={stageTimepoint} onChange={(e) => setStageTimepoint(e.target.value)}>
                    {["t0", "t1", "t2", "t3", "t4", "t5"].map((tp) => (
                      <option key={tp} value={tp}>
                        {tp}
                      </option>
                    ))}
                  </select>
                </label>
                <button type="button" onClick={handleStage}>
                  stage for Longitudinal
                </button>
                {stagedNote && <p className="hint">{stagedNote}</p>}
              </div>
            </>
          )}

          {/* meshes save automatically after Align/Preprocess Mesh/NICP fit
              (see App.jsx's autoSaveMeshes) - this just shows where the last
              one landed, and lets the destination be redirected. */}
          <p className="status-line">{saveMeshesStatus}</p>
          <SaveFolderControl
            isDesktop={isDesktop}
            saveDestDir={saveDestDir}
            onChooseSaveFolder={onChooseSaveFolder}
            onUseDefaultSaveFolder={onUseDefaultSaveFolder}
            savedLocation={savedMeshesFolder}
            onGoToSaveFolder={onGoToSaveFolder}
          />
        </>
      )}
    </section>
  );
}
