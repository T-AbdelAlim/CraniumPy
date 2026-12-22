import * as THREE from "three";
import { GUIDE_COLOR_LIGHT, OKABE_ITO } from "../lib/dataColors.js";

// Facial Anthropometrics workspace's own measurement overlay: a connecting
// line - a smoothed surface trace for a geodesic Linear measurement or an
// Area boundary, a plain straight segment for everything else (straight
// Linear, Angular's legs) - a small arc marking which angle is measured
// (Angular), and a translucent patch of the actual enclosed mesh surface
// (Area). see api/routers/facial.py's _render_geometry for where
// render_paths/render_faces come from (server-computed, not approximated
// here) and for which measurement types actually get one - a straight
// rawPoints line is drawn whenever there's no render_path at all, which is
// the CORRECT rendering for straight Linear/Angular (matching what's
// literally being measured), not just a fallback for when the server
// couldn't trace one (a disconnected mesh) or a measurement still being
// defined (no round trip yet) - see FacialWorkspace.jsx.

const AREA_FILL_OPACITY = 0.32;
const OTHER_HALF_OPACITY = 0.35;
const OTHER_HALF_COLOR = GUIDE_COLOR_LIGHT;
const MIDPLANE_COLOR = OKABE_ITO.skyBlue;
const MIDPLANE_OPACITY = 0.16;
const MIDPLANE_EDGE_OPACITY = 0.55;
const MIDPLANE_MARGIN = 1.06; // of the mesh's own height/depth
const ANGLE_ARC_SEGMENTS = 24;
const ANGLE_ARC_RADIUS_FRACTION = 0.22; // of the shorter leg's own length
const ANGLE_ARC_MAX_RADIUS = 14; // mm - keeps the marker legible without dwarfing short legs

function toVector3(p) {
  return new THREE.Vector3(p.x, p.y, p.z);
}

// how many sampled points per input vertex the smoothed curve gets -
// generous enough that the curve reads as genuinely smooth rather than a
// slightly-softened zigzag, without generating a huge geometry for what's
// still just a thin line.
const SMOOTH_SAMPLES_PER_POINT = 6;
const SMOOTH_SAMPLES_MIN = 24;

// smooth=true draws a Catmull-Rom spline THROUGH the given points instead
// of straight segments between them - only meaningful (and only ever
// passed) for a real server-traced geodesic path (see this file's own
// addFacialMeasurementLines), whose raw vertex-to-vertex route can zigzag
// sharply since "shortest path along the mesh's edge graph" has no reason
// to also be the visually smoothest route across the surface - a Dijkstra
// shortest path hops between whichever adjacent vertices are cheapest,
// same as any other shortest-path-over-a-graph result. splining through
// those exact points keeps the curve anchored to the real traced route
// while reading as smooth as the surface itself, matching every other
// straight (non-traced) connector's own clean look. never applied to a
// plain 2-point straight fallback - nothing to smooth there.
function addLine(group, points, color, closed, smooth = false) {
  if (points.length < 2) return;
  let vectors = points.map(toVector3);
  if (smooth && vectors.length >= 3) {
    const curve = new THREE.CatmullRomCurve3(vectors, closed, "catmullrom", 0.5);
    const samples = Math.max(SMOOTH_SAMPLES_MIN, vectors.length * SMOOTH_SAMPLES_PER_POINT);
    vectors = curve.getPoints(samples);
  } else if (closed) {
    vectors.push(vectors[0].clone());
  }
  const geometry = new THREE.BufferGeometry().setFromPoints(vectors);
  const material = new THREE.LineBasicMaterial({ color, depthTest: false, transparent: true });
  const line = new THREE.Line(geometry, material);
  line.renderOrder = 999; // always visible on top of the mesh surface, same reasoning landmark markers already use
  group.add(line);
}

// the closed smooth curve through a region's raw points - the same curve
// the server measures along (craniumpy_core.facial_measurements.
// smooth_closed_curve) - kept on its half for Asymmetry.
function addRawOutline(group, rawPoints, color, side) {
  const curve = new THREE.CatmullRomCurve3(rawPoints.map(toVector3), true, "catmullrom", 0.5);
  const points = curve.getPoints(Math.max(SMOOTH_SAMPLES_MIN, rawPoints.length * SMOOTH_SAMPLES_PER_POINT * 2));
  if (side === "right") for (const p of points) p.x = Math.min(p.x, 0);
  if (side === "left") for (const p of points) p.x = Math.max(p.x, 0);
  addLine(group, points, color, false);
}

// a small arc between an Angular measurement's two straight-line legs, at
// its own vertex - a plain "this is the angle being measured" marker, built
// from the three raw landmark positions (rawPoints = [a, vertex, c], the
// same order compute_measurement itself reads them in) using the identical
// straight-vector math angle_degrees uses server-side
// (craniumpy_core.facial_measurements.angle_degrees) - entirely client-side,
// no round trip needed since it only depends on positions already in hand.
function addAngleArc(group, rawPoints, color) {
  if (rawPoints.length < 3) return;
  const [a, vertexPoint, c] = rawPoints;
  const vertex = toVector3(vertexPoint);
  const toA = toVector3(a).sub(vertex);
  const toC = toVector3(c).sub(vertex);
  const lenA = toA.length();
  const lenC = toC.length();
  if (lenA < 1e-6 || lenC < 1e-6) return;
  const dirA = toA.clone().normalize();
  const dirC = toC.clone().normalize();

  let axis = new THREE.Vector3().crossVectors(dirA, dirC);
  if (axis.lengthSq() < 1e-10) {
    // legs are (near-)parallel or anti-parallel - no well-defined rotation
    // plane from the two directions alone; pick any axis orthogonal to dirA.
    const helper = Math.abs(dirA.x) < 0.9 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0);
    axis = new THREE.Vector3().crossVectors(dirA, helper);
    if (axis.lengthSq() < 1e-10) return;
  }
  axis.normalize();

  const angle = dirA.angleTo(dirC);
  const radius = Math.min(ANGLE_ARC_MAX_RADIUS, Math.min(lenA, lenC) * ANGLE_ARC_RADIUS_FRACTION);
  const points = [];
  for (let i = 0; i <= ANGLE_ARC_SEGMENTS; i++) {
    const t = (angle * i) / ANGLE_ARC_SEGMENTS;
    const dir = dirA.clone().applyAxisAngle(axis, t);
    points.push(vertex.clone().addScaledVector(dir, radius));
  }
  const geometry = new THREE.BufferGeometry().setFromPoints(points);
  const material = new THREE.LineBasicMaterial({ color, depthTest: false, transparent: true, opacity: 0.85 });
  const arc = new THREE.Line(geometry, material);
  arc.renderOrder = 999;
  group.add(arc);
}

// the subtle colored patch of actual mesh surface a Surface Area
// measurement encloses - renderFaces is a flat [x, y, z, x, y, z, ...]
// triangle soup, every 9 numbers one triangle (see api/routers/facial.py's
// _render_geometry / craniumpy_core.facial_measurements.BoundaryTopology.
// face_indices). polygon-offset so it sits just in front of the otherwise-
// coincident mesh surface without z-fighting; depth-tested (unlike the
// connecting lines above) so it reads as embedded IN the surface, properly
// occluded on the far side of the head the way the mesh itself would be.
function addAreaFill(group, renderFaces, color) {
  // flat [x, y, z, x, y, z, ...], 3 corners per triangle
  if (!renderFaces || renderFaces.length < 9) return;
  const positions = Float32Array.from(renderFaces);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  const material = new THREE.MeshBasicMaterial({
    color,
    transparent: true,
    opacity: AREA_FILL_OPACITY,
    side: THREE.DoubleSide,
    depthWrite: false,
    polygonOffset: true,
    polygonOffsetFactor: -4,
    polygonOffsetUnits: -4,
  });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.renderOrder = 500;
  group.add(mesh);
}

// while an Asymmetry outline is placed, the half it can't go on is drawn
// at half opacity: the mesh itself turns translucent, and an opaque copy
// of the triangles on the chosen half (centre on that half - patient's
// right = x < 0, the same split the server uses, see
// craniumpy_core.facial_measurements.half_vertex_mask) is drawn over it in
// the mesh's own material. the mesh's opacity is put back when the overlay
// is removed. the triangle choice is cached per geometry, side and
// placement, since the overlay is rebuilt on every pick and drag.
const halfIndexCache = new WeakMap();

function halfTriangleIndices(child, side) {
  let perGeometry = halfIndexCache.get(child.geometry);
  if (!perGeometry) {
    perGeometry = {};
    halfIndexCache.set(child.geometry, perGeometry);
  }
  const key = `${side}:${child.matrixWorld.elements.join(",")}`;
  if (!perGeometry[key]) {
    const position = child.geometry.attributes.position;
    const index = child.geometry.index;
    const count = index ? index.count : position.count;
    const a = new THREE.Vector3();
    const b = new THREE.Vector3();
    const c = new THREE.Vector3();
    const kept = [];
    for (let i = 0; i + 2 < count; i += 3) {
      const ia = index ? index.getX(i) : i;
      const ib = index ? index.getX(i + 1) : i + 1;
      const ic = index ? index.getX(i + 2) : i + 2;
      a.fromBufferAttribute(position, ia).applyMatrix4(child.matrixWorld);
      b.fromBufferAttribute(position, ib).applyMatrix4(child.matrixWorld);
      c.fromBufferAttribute(position, ic).applyMatrix4(child.matrixWorld);
      const cx = (a.x + b.x + c.x) / 3;
      if (side === "right" ? cx < 0 : cx > 0) kept.push(ia, ib, ic);
    }
    perGeometry[key] = kept;
  }
  return perGeometry[key];
}

function addHalfFocus(group, meshObject, side) {
  if (!meshObject || (side !== "left" && side !== "right")) return;
  meshObject.updateMatrixWorld(true);
  const restore = [];
  meshObject.traverse((child) => {
    if (!child.isMesh || !child.geometry?.attributes?.position || Array.isArray(child.material)) return;
    const kept = halfTriangleIndices(child, side);
    if (kept.length === 0) return;

    const geometry = child.geometry.clone();
    geometry.setIndex(kept);
    const material = child.material.clone();
    material.transparent = false;
    material.opacity = 1;
    material.depthWrite = true;
    material.polygonOffset = true;
    material.polygonOffsetFactor = -1;
    material.polygonOffsetUnits = -1;
    const copy = new THREE.Mesh(geometry, material);
    copy.matrixAutoUpdate = false;
    copy.matrix.copy(child.matrixWorld);
    copy.raycast = () => {}; // picking stays on the real mesh
    group.add(copy);

    const original = child.material;
    restore.push({
      material: original,
      transparent: original.transparent,
      opacity: original.opacity,
      depthWrite: original.depthWrite,
      color: original.color ? original.color.clone() : null,
      map: original.map ?? null,
      vertexColors: original.vertexColors,
    });
    original.transparent = true;
    original.opacity = OTHER_HALF_OPACITY;
    original.depthWrite = false;
    original.color?.setHex(OTHER_HALF_COLOR);
    if ("map" in original) original.map = null;
    original.vertexColors = false;
    original.needsUpdate = true;
  });
  group.userData.restoreMaterials = restore;
  addMidplane(group, meshObject);
}

// a thin translucent plane at x = 0, where the two halves meet
function addMidplane(group, meshObject) {
  const box = new THREE.Box3().setFromObject(meshObject);
  if (box.isEmpty()) return;
  const size = box.getSize(new THREE.Vector3());
  const centre = box.getCenter(new THREE.Vector3());
  const depth = size.z * MIDPLANE_MARGIN;
  const height = size.y * MIDPLANE_MARGIN;
  // PlaneGeometry lies in x/y - turned about y it lies in z/y, at x = 0
  const geometry = new THREE.PlaneGeometry(depth, height);
  const material = new THREE.MeshBasicMaterial({
    color: MIDPLANE_COLOR,
    transparent: true,
    opacity: MIDPLANE_OPACITY,
    side: THREE.DoubleSide,
    depthWrite: false,
  });
  const plane = new THREE.Mesh(geometry, material);
  plane.rotation.y = Math.PI / 2;
  plane.position.set(0, centre.y, centre.z);
  plane.renderOrder = 450;
  plane.raycast = () => {};
  group.add(plane);
  const edge = new THREE.LineSegments(
    new THREE.EdgesGeometry(geometry),
    new THREE.LineBasicMaterial({ color: MIDPLANE_COLOR, transparent: true, opacity: MIDPLANE_EDGE_OPACITY, depthWrite: false }),
  );
  edge.rotation.copy(plane.rotation);
  edge.position.copy(plane.position);
  edge.raycast = () => {};
  group.add(edge);
}

// segments: [{type: "linear"|"angular"|"area"|"asymmetry", color, rawPoints: [{x,y,z}],
// renderPath?: [{x,y,z}], renderFaces?: [x, y, z, ...]}] - one entry per
// measurement (plus, while composing one, a synthetic entry for the
// in-progress pick order). renderPath/renderFaces are the server-computed
// surface trace/enclosed-region triangles; a connecting line prefers them
// over rawPoints whenever present, so it visibly hugs the mesh surface even
// for a Linear measurement whose own computed VALUE is a straight 3D
// distance - only a still-composing measurement (no round trip yet) or one
// whose path genuinely couldn't be traced falls back to a plain straight
// segment between the raw points.
// options.highlightSide/meshObject: the other half of the mesh at half
// opacity (see addHalfFocus).
export function addFacialMeasurementLines(sceneBag, segments, { highlightSide = null, meshObject = null } = {}) {
  const group = new THREE.Group();
  addHalfFocus(group, meshObject, highlightSide);
  for (const segment of segments) {
    const { type, color, rawPoints, renderPath, renderFaces } = segment;
    if (type === "area" || type === "asymmetry") {
      // the server's outline is the smooth curve through the points, laid
      // onto the surface (and kept off the other half for Asymmetry) -
      // closed without a repeated end point. before it arrives (the round
      // trip still on its way) the same curve is drawn through the raw
      // points; with only 2 points, a straight line between them.
      if (renderPath && renderPath.length >= 3) addLine(group, renderPath, color, true, true);
      else if (rawPoints.length >= 3) addRawOutline(group, rawPoints, color, type === "asymmetry" ? segment.side : null);
      else addLine(group, rawPoints, color, false);
      addAreaFill(group, renderFaces, color);
      continue;
    }
    // renderPath only exists for a geodesic Linear measurement (see
    // api/routers/facial.py's _render_geometry) - straight Linear and
    // Angular (no surface-path toggle at all) always fall back to
    // rawPoints, a plain straight connector, which is exactly what should
    // be drawn for them.
    const usingServerPath = renderPath && renderPath.length >= 2;
    addLine(group, usingServerPath ? renderPath : rawPoints, color, false, usingServerPath);
    if (type === "angular") addAngleArc(group, rawPoints, color);
  }
  sceneBag.scene.add(group);
  return group;
}

export function removeFacialMeasurementLines(sceneBag, group) {
  if (!group) return;
  for (const { material, transparent, opacity, depthWrite, color, map, vertexColors } of group.userData.restoreMaterials ?? []) {
    material.transparent = transparent;
    material.opacity = opacity;
    material.depthWrite = depthWrite;
    if (color) material.color.copy(color);
    if ("map" in material) material.map = map;
    material.vertexColors = vertexColors;
    material.needsUpdate = true;
  }
  sceneBag.scene.remove(group);
  group.traverse((child) => {
    child.geometry?.dispose();
    child.material?.dispose();
  });
}
