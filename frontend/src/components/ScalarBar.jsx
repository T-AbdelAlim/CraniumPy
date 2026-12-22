import { DIVERGING_CSS, VIRIDIS_CSS } from "../lib/dataColors.js";

// the colour scale of a heatmap on screen, in mm. "diverging" runs from
// -max to +max with 0 in the middle (signed deviations), "sequential" from
// 0 to max (unsigned distances). high/low name what the two ends mean
// where that isn't obvious (e.g. "out"/"in").
export default function ScalarBar({ kind, max, label, high, low }) {
  const value = max.toFixed(1);
  const diverging = kind === "diverging";
  return (
    <div className="heatmap-scalar-bar">
      <span>
        {diverging ? "+" : ""}
        {value} mm{high ? ` ${high}` : ""}
        {label ? ` ${label}` : ""}
      </span>
      <div className="scalar-bar-scale">
        <div className="scalar-bar-gradient" style={{ background: diverging ? DIVERGING_CSS : VIRIDIS_CSS }} />
        {diverging && <span className="scalar-bar-zero">0</span>}
      </div>
      <span>
        {diverging ? `-${value}` : "0"} mm{low ? ` ${low}` : ""}
      </span>
    </div>
  );
}
