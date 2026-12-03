// the measurement list as a file of its own - every point and measurement
// definition, so the same measurements can be taken again later (or by
// someone else) and the list reloaded to extend or trim it. points are
// stored as template coordinates; on loading they snap to the nearest vertex
// of the template that is open, like a ctrl-click does.
import { isRegionType, MEASUREMENT_TYPE_LABELS, pointCountValid } from "./points.js";

export const DEFINITIONS_FORMAT = "craniumpy-facial-measurements";
export const LANDMARKS_FORMAT = "craniumpy-facial-landmarks"; // an export's landmarks file - the list plus each file's points
export const DEFINITIONS_VERSION = 1;

export function definitionsToFile({ templateSource, points, measurements }) {
  const used = new Set(measurements.flatMap((m) => m.pointIds));
  const keptPoints = {};
  for (const [id, p] of Object.entries(points)) if (used.has(id)) keptPoints[id] = { x: p.x, y: p.y, z: p.z };
  return {
    format: DEFINITIONS_FORMAT,
    version: DEFINITIONS_VERSION,
    app_version: __APP_VERSION__,
    template: templateSource === "custom" ? "custom" : "template_face",
    points: keptPoints,
    measurements: measurements.map((m) => ({
      name: m.name,
      abbreviation: m.abbreviation,
      type: m.type,
      point_ids: m.pointIds,
      geodesic: m.type === "linear" ? !!m.geodesic : false,
      color: m.color,
      ...(m.type === "asymmetry" ? { side: m.side } : {}),
    })),
  };
}

// parses and checks a saved list, or an export's landmarks file (the same
// list, plus each file's reviewed points); throws an Error saying what's
// wrong. measurements get fresh ids - ids only have to be unique within a
// session. corrections: {filename: {pointId: point}}, the points corrected
// by hand in the session the landmarks file came from.
export function definitionsFromFile(text) {
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error("this file isn't a measurement definitions file (not valid JSON)");
  }
  if (data?.format !== DEFINITIONS_FORMAT && data?.format !== LANDMARKS_FORMAT) {
    throw new Error("this file isn't a CraniumPy measurement definitions or landmarks file");
  }
  if (typeof data.version !== "number" || data.version > DEFINITIONS_VERSION) {
    throw new Error("these measurement definitions were saved by a newer CraniumPy - update the app to load it");
  }
  const points = {};
  for (const [id, p] of Object.entries(data.points ?? {})) {
    if (![p?.x, p?.y, p?.z].every((v) => Number.isFinite(v))) throw new Error(`point ${id} has no valid coordinates`);
    points[id] = { x: p.x, y: p.y, z: p.z };
  }
  const names = new Set();
  const abbreviations = new Set();
  const measurements = (data.measurements ?? []).map((m, i) => {
    const label = m?.name || `measurement ${i + 1}`;
    if (!(m?.type in MEASUREMENT_TYPE_LABELS)) throw new Error(`${label}: unknown type "${m?.type}"`);
    if (!m.name || !m.abbreviation) throw new Error(`${label}: needs a name and an abbreviation`);
    if (names.has(m.name) || abbreviations.has(m.abbreviation)) throw new Error(`${label}: name or abbreviation used twice`);
    names.add(m.name);
    abbreviations.add(m.abbreviation);
    const pointIds = Array.isArray(m.point_ids) ? m.point_ids : [];
    const missing = pointIds.filter((pid) => !(pid in points));
    if (missing.length > 0) throw new Error(`${label}: point(s) ${missing.join(", ")} missing from the file`);
    if (!pointCountValid(m.type, pointIds.length)) throw new Error(`${label}: wrong number of points for a ${MEASUREMENT_TYPE_LABELS[m.type]} measurement`);
    if (m.type === "asymmetry" && m.side !== "left" && m.side !== "right") throw new Error(`${label}: needs a side (left or right)`);
    return {
      id: crypto.randomUUID(),
      name: m.name,
      abbreviation: m.abbreviation,
      type: m.type,
      pointIds,
      geodesic: m.type === "linear" ? !!m.geodesic : false,
      color: typeof m.color === "string" ? m.color : "#4ade80",
      ...(m.type === "asymmetry" ? { side: m.side } : {}),
    };
  });
  const corrections = {};
  if (data.format === LANDMARKS_FORMAT) {
    for (const [filename, file] of Object.entries(data.files ?? {})) {
      const fixed = {};
      for (const pid of file?.corrected ?? []) {
        const p = file.points?.[pid];
        if (pid in points && [p?.x, p?.y, p?.z].every((v) => Number.isFinite(v))) fixed[pid] = { x: p.x, y: p.y, z: p.z };
      }
      if (Object.keys(fixed).length > 0) corrections[filename] = fixed;
    }
  }
  return {
    points,
    measurements,
    template: data.template,
    corrections,
    regionCount: measurements.filter((m) => isRegionType(m.type)).length,
  };
}

export function downloadJson(data, filename) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}
