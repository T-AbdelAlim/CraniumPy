import { MEASUREMENT_TYPE_UNITS } from "./lib/points.js";

// shared by DefinePanel (live values against the template) and
// BatchReviewPanel (the currently-reviewed file's own values) - same
// swatch/name/value row either way, just fed different values/valueErrors.
// deferredTypes: measurement types whose value isn't computed here (the
// batch's asymmetry values, computed on export).
// hiddenIds/onToggleVisible: with a handler, a checkbox per measurement
// shows or hides it on the mesh - it stays in the list either way.
export default function MeasurementLegend({ measurements, values, valueErrors, onRemove, onEdit, deferredTypes = [], hiddenIds = [], onToggleVisible }) {
  if (measurements.length === 0) {
    return <p className="hint">No measurements defined yet.</p>;
  }
  return (
    <ul className="facial-legend">
      {measurements.map((m) => {
        const value = values?.[m.id];
        const error = valueErrors?.[m.id];
        const unit = MEASUREMENT_TYPE_UNITS[m.type];
        const deferred = !error && value == null && deferredTypes.includes(m.type);
        const hidden = hiddenIds.includes(m.id);
        return (
          <li key={m.id} className={hidden ? "facial-legend-row facial-legend-row-hidden" : "facial-legend-row"}>
            {onToggleVisible && (
              <input
                type="checkbox"
                checked={!hidden}
                onChange={() => onToggleVisible(m.id)}
                title={hidden ? "show on the template" : "hide on the template"}
                aria-label={`show ${m.name} on the template`}
              />
            )}
            <span className="facial-legend-swatch" style={{ background: m.color }} />
            <span className="facial-legend-label">
              {m.name} ({m.abbreviation})
            </span>
            <span
              className={error ? "facial-legend-value facial-legend-value-error" : "facial-legend-value"}
              title={error || (deferred ? "computed when you export" : "")}
            >
              {error ? "—" : deferred ? "on export" : value == null ? "…" : `${value.toFixed(2)} ${unit}`}
            </span>
            {onEdit && (
              <button type="button" className="button-subtle" onClick={() => onEdit(m.id)}>
                edit
              </button>
            )}
            {onRemove && (
              <button type="button" className="button-subtle" onClick={() => onRemove(m.id)}>
                remove
              </button>
            )}
          </li>
        );
      })}
    </ul>
  );
}
