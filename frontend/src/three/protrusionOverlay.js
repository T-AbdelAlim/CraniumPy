import * as THREE from "three";
import { KEEP_COLOR, REMOVE_COLOR } from "../lib/dataColors.js";

// the areas "find protrusions" came up with, painted on the aligned mesh so
// they can be checked before anything is removed. the triangles come from
// the backend (POST /api/sessions/{id}/protrusions), in the same frame as
// the mesh on screen. red goes, yellow stays.

const SELECTED_COLOR = REMOVE_COLOR;
const UNSELECTED_COLOR = KEEP_COLOR;

export function addProtrusions(sceneBag, areas) {
  const root = new THREE.Group();
  const meshes = areas.map((area) => {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.Float32BufferAttribute(area.triangles, 3));
    geometry.computeVertexNormals();
    const mesh = new THREE.Mesh(
      geometry,
      new THREE.MeshStandardMaterial({
        side: THREE.DoubleSide,
        roughness: 0.85,
        metalness: 0,
        // same surface as the mesh underneath - pull it a hair forward
        polygonOffset: true,
        polygonOffsetFactor: -2,
        polygonOffsetUnits: -2,
      }),
    );
    mesh.userData.protrusionId = area.id;
    root.add(mesh);
    return mesh;
  });
  sceneBag.scene.add(root);
  return { root, meshes };
}

export function styleProtrusions(handle, selectedIds, highlightedId) {
  for (const mesh of handle?.meshes ?? []) {
    const id = mesh.userData.protrusionId;
    const color = selectedIds.includes(id) ? SELECTED_COLOR : UNSELECTED_COLOR;
    mesh.material.color.set(color);
    mesh.material.emissive.set(color);
    mesh.material.emissiveIntensity = id === highlightedId ? 0.9 : 0.25;
  }
}

export function removeProtrusions(sceneBag, handle) {
  if (!handle?.root) return;
  sceneBag.scene.remove(handle.root);
  for (const mesh of handle.meshes) {
    mesh.geometry.dispose();
    mesh.material.dispose();
  }
}
