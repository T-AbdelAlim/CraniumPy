import InfoTooltip from "../../components/InfoTooltip.jsx";

const KIND_NOTE = { bulge: "wide bulge, may be real skull shape", added: "added by hand" };

const HELP =
  "Looks for cap tips, folds and hair that stick out of the cranial vault. Red areas are pulled back onto the " +
  "smooth head surface around them, yellow ones are left alone. Nothing changes until you press remove.";

// "find protrusions": search, check what was found on the mesh, remove.
// sits between align and preprocess mesh, all state lives in App.jsx.
export default function ProtrusionReview({
  review,
  removedCount,
  busy,
  status,
  disabled,
  addRadius,
  manual,
  onManualChange,
  onFind,
  onToggle,
  onHighlight,
  onAddRadiusChange,
  onRemove,
  onClose,
  onUndo,
}) {
  return (
    <div className="protrusion-review">
      {!review && removedCount === 0 && (
        <div className="toggle-row">
          <button type="button" className="button-subtle" onClick={onFind} disabled={disabled || busy}>
            {busy ? "looking for protrusions..." : "find protrusions"}
          </button>
          <InfoTooltip text={HELP} />
        </div>
      )}
      {removedCount > 0 && (
        <div className="toggle-row">
          <span className="hint">
            {removedCount} {removedCount === 1 ? "area" : "areas"} removed from this scan
          </span>
          <button type="button" className="button-subtle" onClick={onUndo} disabled={disabled || busy}>
            undo removal
          </button>
        </div>
      )}
      {review && (
        <>
          {review.missingPercent != null && (
            <p className="protrusion-warning">
              {review.missingPercent}% of the cranial vault is missing on this scan. Check every area, the smooth
              surface is a guess where there is no scan.
            </p>
          )}
          {review.areas.length === 0 ? (
            <p className="hint">no protrusions found</p>
          ) : (
            <ul className="protrusion-list">
              {review.areas.map((area) => (
                <li key={area.id} onMouseEnter={() => onHighlight(area.id)} onMouseLeave={() => onHighlight(null)}>
                  <label className="checkbox">
                    <input
                      type="checkbox"
                      checked={review.selected.includes(area.id)}
                      disabled={busy}
                      onChange={() => onToggle(area.id)}
                    />
                    <span>
                      {area.location} | {area.height_mm.toFixed(1)} mm high, {area.area_cm2.toFixed(1)} cm²
                      {KIND_NOTE[area.kind] && <span className="protrusion-note">{KIND_NOTE[area.kind]}</span>}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          )}
          {review.areas.length > 0 && (
            <>
              <p className="hint">Red is removed, yellow is kept. Click an area to switch it.</p>
              <button type="button" onClick={onRemove} disabled={disabled || busy || review.selected.length === 0}>
                {busy ? "working..." : `remove ${review.selected.length} selected`}
              </button>
            </>
          )}
          <button type="button" className="button-subtle" onClick={() => onManualChange(!manual)} disabled={busy}>
            {manual ? "stop manual area selection" : "manual area selection"}
          </button>
          {manual && (
            <div className="template-controls">
              <p className="hint">
                <strong>ctrl/cmd-click</strong> the head to mark an area.
              </p>
              <label htmlFor="protrusion-radius">radius: {addRadius} mm</label>
              <input
                id="protrusion-radius"
                type="range"
                min="2"
                max="15"
                step="1"
                value={addRadius}
                onChange={(e) => onAddRadiusChange(Number(e.target.value))}
              />
            </div>
          )}
          <button type="button" className="button-subtle" onClick={onClose} disabled={busy}>
            {review.areas.length > 0 ? "keep everything" : "close"}
          </button>
        </>
      )}
      {status && <p className="status-line">{status}</p>}
    </div>
  );
}
