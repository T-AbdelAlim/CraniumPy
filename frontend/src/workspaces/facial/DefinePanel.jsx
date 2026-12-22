import { useRef } from "react";
import Viewer from "../../components/Viewer.jsx";
import MeasurementForm from "./MeasurementForm.jsx";
import MeasurementLegend from "./MeasurementLegend.jsx";
import { isDesktopApp, pickFileNative } from "../../lib/desktop.js";
import { isBrowserVersion, pickLocalFile } from "../../lib/localFolder.js";

// the definition phase: place points on the template (ctrl-click) and move
// them (alt-drag) exactly like the Patients workspace's own landmark
// picking (see Viewer.jsx - reused completely unchanged, just fed a
// dynamic points dict instead of the fixed sellion/tragus set), build up
// measurements against it, see live values, then move to Batch once ready.
export default function DefinePanel({
  viewerRef,
  points,
  landmarkColorByPoint,
  onPick,
  onDrag,
  templateStatus,
  templateSource,
  onLoadCustomTemplate,
  onUseDefaultTemplate,
  measurements,
  measurementValues,
  measurementValueErrors,
  pendingMeasurement,
  onStartType,
  onSideChange,
  onUndoPoint,
  onConfirmMeasurement,
  onCancelPending,
  onRemoveMeasurement,
  onEditMeasurement,
  hiddenIds,
  onToggleVisible,
  onToggleAllVisible,
  canProceedToBatch,
  onProceedToBatch,
  onSaveList,
  onLoadList,
  onRemoveAll,
  listStatus,
}) {
  const listInputRef = useRef(null);
  const hiddenCount = measurements.filter((m) => hiddenIds.includes(m.id)).length;

  async function handleListFile(event) {
    const file = event.target.files?.[0];
    event.target.value = ""; // the same file can be picked again
    if (file) onLoadList(await file.text(), file.name);
  }

  async function handleChooseCustomTemplate() {
    if (!isDesktopApp()) {
      try {
        const picked = await pickLocalFile(".ply,.obj,.stl");
        if (picked) onLoadCustomTemplate(picked.path, null);
      } catch (err) {
        onLoadCustomTemplate(null, `Couldn't read the file: ${err.message}`);
      }
      return;
    }
    const paths = await pickFileNative(false, (msg) => onLoadCustomTemplate(null, msg));
    if (!paths || paths.length === 0) return;
    onLoadCustomTemplate(paths[0], null);
  }

  return (
    <div className="facial-define-panel">
      <div className="facial-toolbar">
        <span className="hint">
          template: {templateSource === "custom" ? "custom" : "face (nasion origin)"} - {templateStatus}
        </span>
        {templateSource === "custom" ? (
          <button type="button" className="button-subtle" onClick={onUseDefaultTemplate}>
            use default template
          </button>
        ) : (
          (isDesktopApp() || isBrowserVersion()) && (
            <button type="button" className="button-subtle" onClick={handleChooseCustomTemplate}>
              use custom template...
            </button>
          )
        )}
      </div>

      <div className="facial-define-layout">
        <div className="facial-define-viewer">
          <Viewer ref={viewerRef} wireframe={false} textureEnabled={false} landmarks={points} landmarkColors={landmarkColorByPoint} onPick={onPick} onDrag={onDrag} />
          <p className="hint facial-define-hint">ctrl-click to place a point, alt-drag to move one, ctrl+z to take the last one back.</p>
        </div>
        <div className="facial-define-sidebar">
          <MeasurementForm
            key={pendingMeasurement?.editing ? `edit-${pendingMeasurement.editing.measurement.id}` : "new"}
            editing={pendingMeasurement?.editing?.measurement ?? null}
            pendingType={pendingMeasurement?.type ?? null}
            pendingPointCount={pendingMeasurement?.pointIds.length ?? 0}
            pendingSide={pendingMeasurement?.side ?? null}
            existingNames={measurements.map((m) => m.name)}
            existingAbbreviations={measurements.map((m) => m.abbreviation)}
            onStartType={onStartType}
            onSideChange={onSideChange}
            onUndoPoint={onUndoPoint}
            onConfirm={onConfirmMeasurement}
            onCancel={onCancelPending}
          />
          {measurements.length > 0 && (
            <label className="checkbox facial-show-all">
              <input
                type="checkbox"
                checked={hiddenCount === 0}
                ref={(el) => {
                  if (el) el.indeterminate = hiddenCount > 0 && hiddenCount < measurements.length;
                }}
                onChange={onToggleAllVisible}
              />
              show all on the template
              {hiddenCount > 0 && <span className="hint">({hiddenCount} hidden, still measured)</span>}
            </label>
          )}
          <MeasurementLegend
            measurements={measurements}
            values={measurementValues}
            valueErrors={measurementValueErrors}
            onRemove={onRemoveMeasurement}
            onEdit={onEditMeasurement}
            hiddenIds={hiddenIds}
            onToggleVisible={onToggleVisible}
          />
          <div className="facial-list-io">
            <button type="button" className="button-subtle" onClick={onSaveList} disabled={measurements.length === 0}>
              save measurement definitions...
            </button>
            <button type="button" className="button-subtle" onClick={() => listInputRef.current?.click()}>
              load measurement definitions...
            </button>
            <button
              type="button"
              className="button-subtle"
              onClick={onRemoveAll}
              disabled={measurements.length === 0 && !pendingMeasurement}
            >
              remove all measurements
            </button>
            <input ref={listInputRef} type="file" accept=".json,application/json" hidden onChange={handleListFile} />
          </div>
          {listStatus && <p className="hint">{listStatus}</p>}
          <button type="button" onClick={onProceedToBatch} disabled={!canProceedToBatch}>
            continue to batch extraction
          </button>
          {!canProceedToBatch && <p className="hint">define at least one measurement first.</p>}
        </div>
      </div>
    </div>
  );
}
