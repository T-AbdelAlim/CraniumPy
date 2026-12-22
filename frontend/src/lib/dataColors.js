// colours that carry data - landmarks, measurement lines, heatmaps, groups -
// kept apart from the interface's own colours (index.css). picked to stay
// distinguishable with a colour-vision deficiency: the categorical ones are
// the Okabe-Ito set, signed deviations get a zero-centred blue - neutral -
// red scale, unsigned distances get Viridis. api/figure_colors.py has the
// same values for the saved figures - keep the two in sync.

export const OKABE_ITO = {
  orange: 0xe69f00,
  skyBlue: 0x56b4e9,
  green: 0x009e73,
  yellow: 0xf0e442,
  blue: 0x0072b2,
  vermillion: 0xd55e00,
  purple: 0xcc79a7,
  grey: 0x6b7a7f,
};

export const LANDMARK_COLORS = {
  sellion: OKABE_ITO.green,
  left_tragus: OKABE_ITO.vermillion,
  right_tragus: OKABE_ITO.blue,
  alt_frontal: OKABE_ITO.purple,
};

// red, blue and green as the panels name them, in their colour-vision-safe
// versions
export const MEASUREMENT_COLORS = { hc: OKABE_ITO.vermillion, bpd: OKABE_ITO.blue, ofd: OKABE_ITO.green };

// groups, timepoints, series - in this order
export const CATEGORICAL = [
  OKABE_ITO.blue,
  OKABE_ITO.orange,
  OKABE_ITO.green,
  OKABE_ITO.vermillion,
  OKABE_ITO.skyBlue,
  OKABE_ITO.purple,
  OKABE_ITO.yellow,
  OKABE_ITO.grey,
];

// the mesh itself, when no colour is encoding anything
export const MESH_COLOR = 0xc9d1ce;

// lines and markers that are guides, not data (midlines, contours, frames)
export const GUIDE_COLOR = 0x6b7a7f;
export const GUIDE_COLOR_LIGHT = 0x9aa6a9;

export const AXIS_COLORS = { x: OKABE_ITO.vermillion, y: OKABE_ITO.green, z: OKABE_ITO.blue };

// review markers: to be removed / found but kept
export const REMOVE_COLOR = OKABE_ITO.vermillion;
export const KEEP_COLOR = OKABE_ITO.yellow;
export const SELECTED_COLOR = 0x237c78;
export const UNSELECTED_COLOR = 0x9aa6a9;

export const hex = (value) => `#${value.toString(16).padStart(6, "0")}`;

// ColorBrewer RdBu, reversed: blue below zero, red above
const DIVERGING_STOPS = [0x2166ac, 0x67a9cf, 0xd1e5f0, 0xf7f7f7, 0xfddbc7, 0xef8a62, 0xb2182b];

// matplotlib's viridis, 9 evenly spaced samples
const VIRIDIS_STOPS = [0x440154, 0x472d7b, 0x3b528b, 0x2c728e, 0x21918c, 0x28ae80, 0x5ec962, 0xaddc30, 0xfde725];

const channels = (value) => [((value >> 16) & 255) / 255, ((value >> 8) & 255) / 255, (value & 255) / 255];

function sample(stops, t) {
  const x = Math.max(0, Math.min(1, t)) * (stops.length - 1);
  const i = Math.min(stops.length - 2, Math.floor(x));
  const f = x - i;
  const a = channels(stops[i]);
  const b = channels(stops[i + 1]);
  return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
}

// t in [-1, 1], 0 = neutral. [r, g, b] in 0..1
export const diverging = (t) => sample(DIVERGING_STOPS, (Math.max(-1, Math.min(1, t)) + 1) / 2);

// t in [0, 1]. [r, g, b] in 0..1
export const viridis = (t) => sample(VIRIDIS_STOPS, t);

// the same scales for a CSS scalar bar, bottom to top
const cssGradient = (stops) => `linear-gradient(to top, ${stops.map(hex).join(", ")})`;
export const DIVERGING_CSS = cssGradient(DIVERGING_STOPS);
export const VIRIDIS_CSS = cssGradient(VIRIDIS_STOPS);
