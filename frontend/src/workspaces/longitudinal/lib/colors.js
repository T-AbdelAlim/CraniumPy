import { CATEGORICAL, GUIDE_COLOR, GUIDE_COLOR_LIGHT, MEASUREMENT_COLORS, OKABE_ITO, hex } from "../../../lib/dataColors.js";

// per-slot palette for the Longitudinal workspace - each timepoint gets its
// own colour family so its 3D overlays (HC ring/BPD/OFD, metopic contour,
// frontal bossing profile) and its legend swatch all read as the same
// "thing" across the comparison, distinct from every other slot's. one
// categorical data colour per slot (see lib/dataColors.js), with a lighter
// and a darker shade of it; slots past the list repeat.
function shade(value, toward, amount) {
  const mix = (shift) => {
    const c = (value >> shift) & 255;
    return Math.round(c + (toward - c) * amount);
  };
  return (mix(16) << 16) | (mix(8) << 8) | mix(0);
}

const PALETTE = CATEGORICAL.map((color, index) =>
  // the baseline keeps the single-patient view's own measurement colours, so
  // the two read the same; later timepoints use one shade family each
  index === 0
    ? { swatch: hex(color), ...MEASUREMENT_COLORS }
    : { swatch: hex(color), hc: color, bpd: shade(color, 255, 0.45), ofd: shade(color, 0, 0.35) },
);

export function slotColor(index) {
  return PALETTE[index % PALETTE.length];
}

// the {hc, bpd, ofd} shape addMeasurementsOverlay's colors param expects -
// same values as slotColor, just the subset that overlay needs.
export function measurementsColors(index) {
  const { hc, bpd, ofd } = slotColor(index);
  return { hc, bpd, ofd };
}

// metopicOverlay/frontalBossingOverlay each key their own overlay elements
// slightly differently (contour/parabola/central/temporal/frontalAngle/
// midline vs. profile/angle/reference) - both derived from the same two
// "primary" (bpd-ish) and "secondary" (ofd-ish) hues per slot so a given
// timepoint reads as one consistent color story across every overlay type,
// rather than needing a separate hand-picked palette per overlay.
export function metopicColors(index) {
  const { hc, bpd, ofd } = slotColor(index);
  return { contour: GUIDE_COLOR, parabola: bpd, central: hc, temporal: ofd, frontalAngle: bpd, midline: GUIDE_COLOR_LIGHT };
}

export function frontalBossingColors(index) {
  const { hc, bpd } = slotColor(index);
  return { profile: GUIDE_COLOR_LIGHT, angle: bpd, reference: hc };
}

// 5 maximally-distinct colors for the Correspondence tab's "check
// correspondence" markers - deliberately unrelated to the per-slot PALETTE
// above (these color individual sample POINTS, not timepoints), picked so
// no two are easily confused even on a small sphere marker: point i gets
// the same color on every mesh it's shown on, so a mismatched
// correspondence (the same color landing somewhere totally different)
// jumps out immediately.
export const CORRESPONDENCE_MARKER_COLORS = [OKABE_ITO.orange, OKABE_ITO.blue, OKABE_ITO.green, OKABE_ITO.vermillion, OKABE_ITO.purple];
