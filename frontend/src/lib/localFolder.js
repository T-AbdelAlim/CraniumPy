// browser version only: a folder or file on this computer, picked here and
// read by the python running in this tab (see web/pyWorker.js). nothing is
// uploaded anywhere - the page can't reach any other address (see the
// network lock in web/build_web.py). writing back into a folder needs
// Chrome or Edge, the browsers that let a page write to a folder it was given

import { MESH_EXTENSIONS, extOf } from "./meshFiles.js";

const engine = () => window.craniumpyEngine;

export const isBrowserVersion = () => Boolean(engine());

export const canUseLocalFolder = () => isBrowserVersion() && typeof window.showDirectoryPicker === "function";

const cancelled = (err) => err && err.name === "AbortError";

function randomId() {
  const bytes = crypto.getRandomValues(new Uint8Array(4));
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// a cohort folder: for "create", a new cohort_{id}/ folder inside the one
// picked (same layout the desktop app makes), written on the first save;
// otherwise the folder holding the cohort spreadsheet and its id-mapping
// file. resolves to { path, label } (path is where python sees the file,
// label what to show), or null when the picker was cancelled
export async function pickCohortFolder(create) {
  let handle;
  try {
    handle = await window.showDirectoryPicker({ id: "craniumpy-cohort", mode: "readwrite" });
  } catch (err) {
    if (cancelled(err)) return null;
    throw err;
  }
  const { root, files } = await engine().openFolder(handle);
  if (create) {
    const name = `cohort_${randomId()}`;
    return { path: `${root}/${name}/${name}.xlsx`, label: `${handle.name}/${name}/${name}.xlsx` };
  }
  const sheets = files.filter((f) => !f.includes("/") && f.toLowerCase().endsWith(".xlsx"));
  let cohorts = sheets.filter((f) => !/_id_mapping\.xlsx$/i.test(f));
  if (cohorts.length > 1) {
    const paired = cohorts.filter((f) => sheets.includes(f.replace(/\.xlsx$/i, "_id_mapping.xlsx")));
    if (paired.length) cohorts = paired;
  }
  if (cohorts.length === 0) throw new Error(`no cohort spreadsheet in ${handle.name}`);
  if (cohorts.length > 1) throw new Error(`more than one cohort spreadsheet in ${handle.name} - pick the folder of just one cohort`);
  return { path: `${root}/${cohorts[0]}`, label: `${handle.name}/${cohorts[0]}` };
}

// one file for python to read, e.g. a measurements spreadsheet. resolves
// to { path, name }, or null when nothing was picked
export function pickLocalFile(accept) {
  return new Promise((resolve, reject) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = accept;
    input.addEventListener("cancel", () => resolve(null));
    input.addEventListener("change", () => {
      const file = input.files[0];
      if (!file) return resolve(null);
      engine()
        .putFile(file)
        .then((path) => resolve({ path, name: file.name }), reject);
    });
    input.click();
  });
}

// a folder to save exports into (Longitudinal's figures, spreadsheets and
// videos). resolves to { path, label } like pickCohortFolder, or null
export async function pickExportFolder() {
  let handle;
  try {
    handle = await window.showDirectoryPicker({ id: "craniumpy-export", mode: "readwrite" });
  } catch (err) {
    if (cancelled(err)) return null;
    throw err;
  }
  const { root } = await engine().openExportFolder(handle);
  shownRoots.set(root, handle.name);
  return { path: root, label: handle.name };
}

// where python's paths into a picked folder are shown as the folder's own name
const shownRoots = new Map();

// a saved-to path the way the user knows it: "/export/x" -> "<picked folder>/x"
export function shownPath(path) {
  for (const [root, name] of shownRoots) {
    if (path === root || path.startsWith(`${root}/`)) return name + path.slice(root.length);
  }
  return path;
}

// a folder plus a name inside it, written the way this platform shows paths
export const joinShown = (dir, name) => (isBrowserVersion() ? shownPath(`${dir}/${name}`) : `${dir}\\${name}`);

const isMesh = (name) => MESH_EXTENSIONS.includes(extOf(name));

// mesh files for python to read straight from disk, nothing copied up
// front (see mountFiles in web/pyWorker.js). resolves to their paths
export async function readMeshesFromDisk(files) {
  const meshes = files.filter((f) => isMesh(f.name));
  return meshes.length ? engine().mountFiles(meshes) : [];
}

function chooseFiles(setup) {
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    setup(input);
    input.addEventListener("cancel", () => resolve([]));
    input.addEventListener("change", () => resolve(Array.from(input.files)));
    input.click();
  });
}

// one or more mesh files. resolves to their paths ([] when nothing was picked)
export async function pickMeshFiles() {
  const files = await chooseFiles((input) => {
    input.multiple = true;
    input.accept = MESH_EXTENSIONS.map((e) => `.${e}`).join(",");
  });
  return readMeshesFromDisk(files);
}

// every mesh directly inside one folder (not its subfolders), the same as
// the desktop app's folder pick. resolves to their paths, or null when cancelled
export async function pickMeshFolder() {
  let files;
  if (typeof window.showDirectoryPicker === "function") {
    let handle;
    try {
      handle = await window.showDirectoryPicker({ id: "craniumpy-meshes", mode: "read" });
    } catch (err) {
      if (cancelled(err)) return null;
      throw err;
    }
    files = [];
    for await (const entry of handle.values()) {
      if (entry.kind === "file" && isMesh(entry.name)) files.push(await entry.getFile());
    }
  } else {
    const all = await chooseFiles((input) => {
      input.webkitdirectory = true;
    });
    if (all.length === 0) return null;
    files = all.filter((f) => f.webkitRelativePath.split("/").length === 2);
  }
  files.sort((a, b) => a.name.localeCompare(b.name));
  return readMeshesFromDisk(files);
}
