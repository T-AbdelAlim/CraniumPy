// shared by CompareTab.jsx (one static heatmap per ready slot) and the 3D
// Morphing tab (lerps between two consecutive stages' own heatmaps across
// each leg, the same way it already lerps mesh vertices and measurement
// overlay points) - both need the exact same thing: "each stage's own
// per-vertex distance (mm) from whatever reference this mode picks", just
// applied to a different set of stages in each caller. every mesh this
// workspace ever loads is already NICP-fit to a shared template (staged
// from Preprocessing, or loaded as an already-fit file - see
// TimepointSlot.jsx), so any two of them are already vertex-correspondent -
// nothing here establishes correspondence, it only computes a diff between
// meshes that already share one.
import { computeLongitudinalDiff } from "../../../api/longitudinal.js";

// stages: array of {ref: {sessionId, stage}} (or any object carrying a
// `ref` - callers pass their own richer shape straight through, only `ref`
// is read here) in the relevant order. mode: "fixed" | "longitudinal" |
// "template". option: for "fixed", the index into `stages` to use as the
// reference; for "template", either a shipped template's own name (a
// plain string) or a full mesh ref ({sessionId, stage}, e.g. an uploaded
// custom template - see MorphingTab.jsx's customTemplateSessionId); ignored
// for "longitudinal". returns an array parallel to `stages` - heatmaps[i] is
// null only where there's genuinely no reference to diff against yet
// (stage 0 in "longitudinal" mode, which has no predecessor - "fixed" mode
// diffs the reference stage against itself for real, a legitimate
// all-near-zero heatmap, rather than leaving it null: LongitudinalMorphViewer's
// per-frame lerp needs BOTH leg endpoints non-null to render anything at
// all, and with the common 2-timepoint case the reference is always one of
// those two endpoints - see this repo's own notes on the "distance heatmap
// never shows" bug). every diff fires in parallel (each pair is independent
// of every other), not as a serial chain - the point of the whole exercise
// is computing this once, up front, cheaply.
//
// vsNext (only read in "longitudinal" mode) flips which neighbour each stage
// is measured against: heatmaps[i] is stage i against stage i+1 instead of
// against stage i-1, so the LAST stage is the one left null. the morph
// animation uses this so a leg's colours are relative to where that leg
// is heading, not where it came from. CompareTab leaves it off.
//
// sizeCorrection scales each stage to its reference's centroid size before
// the diff (between visits of a growing child the plain distance is mostly
// growth); realign adds a best-fit rotation - see
// craniumpy_core.cohort.match_size.
export async function computeDistanceHeatmaps(stages, mode, option, { vsNext = false, sizeCorrection = false, realign = false } = {}) {
  const heatmaps = new Array(stages.length).fill(null);
  const opts = { sizeCorrection, realign };

  if (mode === "fixed") {
    const referenceRef = stages[option]?.ref;
    if (!referenceRef) return heatmaps;
    await Promise.all(
      stages.map(async (s, i) => {
        const diff = await computeLongitudinalDiff(referenceRef, s.ref, opts);
        heatmaps[i] = diff.heatmap;
      }),
    );
  } else if (mode === "longitudinal" && vsNext) {
    await Promise.all(
      stages.slice(0, -1).map(async (s, i) => {
        const diff = await computeLongitudinalDiff(stages[i + 1].ref, s.ref, opts);
        heatmaps[i] = diff.heatmap;
      }),
    );
  } else if (mode === "longitudinal") {
    await Promise.all(
      stages.slice(1).map(async (s, idx) => {
        const i = idx + 1;
        const diff = await computeLongitudinalDiff(stages[i - 1].ref, s.ref, opts);
        heatmaps[i] = diff.heatmap;
      }),
    );
  } else if (mode === "template") {
    const referenceRef = typeof option === "string" ? { template: option } : option;
    await Promise.all(
      stages.map(async (s, i) => {
        const diff = await computeLongitudinalDiff(referenceRef, s.ref, opts);
        heatmaps[i] = diff.heatmap;
      }),
    );
  }

  return heatmaps;
}
