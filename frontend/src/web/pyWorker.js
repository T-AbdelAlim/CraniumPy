// the Python side of the browser version: Pyodide with craniumpy_core and
// the FastAPI routers, answering the /api/* requests the page relays here
// (see engine.js). everything it loads comes from the same origin as the
// page - nothing is fetched from anywhere else, and nothing is sent out.

const status = (text) => self.postMessage({ type: "status", text });

async function boot(trace) {
  const manifest = { ...(await (await fetch("/py/manifest.json")).json()), trace };
  status("starting Python");
  const { loadPyodide } = await import(/* @vite-ignore */ `${self.location.origin}/pyodide/pyodide.mjs`);
  const py = await loadPyodide({ indexURL: "/pyodide/" });
  status("loading libraries");
  await py.loadPackage(manifest.packages, { messageCallback: () => {} });
  await py.loadPackage(manifest.wheels.map((w) => `${self.location.origin}/py/${w}`), { messageCallback: () => {} });
  status("loading CraniumPy");
  for (const archive of manifest.archives) {
    const data = await (await fetch(`/py/${archive}`)).arrayBuffer();
    py.unpackArchive(data, "zip", { extractDir: "/app" });
  }
  py.runPython("import sys; sys.path.insert(0, '/app')");
  if (manifest.trace) py.runPython("import os; os.environ['CRANIUMPY_TRACE'] = '1'");
  const web = py.pyimport("craniumpy_web");
  web.set_live(live);
  status("ready");
  return { py, handle: web.handle, openFiles: web.open_files, room: web.room };
}

// what python sends out while a job runs (see craniumpy_web.set_live)
function live(kind, path, code, media, payload) {
  if (kind === "end") {
    self.postMessage({ type: "live-end" });
    return;
  }
  const view = payload.getBuffer("u8");
  const out = view.data.slice().buffer;
  view.release();
  self.postMessage({ type: "live", path, status: code, headers: [["content-type", media]], body: out }, [out]);
}

// bytes into Python: Python makes the room, they're written into it through
// a view of it. Pyodide's own JS-to-Python copies fail ("offset is out of
// bounds") once its memory is past 2 GB, this way works at any size
function toPython(room, bytes, name = null) {
  const buffer = room(bytes.length, name);
  const view = buffer.getBuffer("u8");
  view.data.set(bytes);
  view.release();
  return buffer;
}

const isUpload = (method, path, headers) =>
  method === "POST" &&
  path === "/api/sessions" &&
  headers.some(([k, v]) => k.toLowerCase() === "content-type" && v.startsWith("multipart/form-data"));

// the scan files out of the upload form, parsed here rather than in Python
// so the form itself never takes up room in Python's memory
// (Python keeps them until open_files takes them)
async function formFiles(room, headers, body) {
  const form = await new Response(body, { headers }).formData();
  for (const value of form.getAll("files")) {
    if (value instanceof File) toPython(room, new Uint8Array(await value.arrayBuffer()), value.name).destroy();
  }
}

// folders on this computer picked in the page. a cohort folder: only what
// a cohort uses is read into python's file system - its spreadsheets and
// its meshes folder. an export folder: only the names of what's already in
// it (empty stand-ins, so "already there?" checks still work), never the
// contents. after each change only the files python wrote are written back.
// nothing in a folder is ever deleted or renamed
const FOLDER_LIMIT = 1024 ** 3;
const folders = new Map(); // root in python's file system -> { handle, seen }

function removeTree(FS, path) {
  if (!FS.analyzePath(path).exists) return;
  for (const name of FS.readdir(path)) {
    if (name === "." || name === "..") continue;
    const full = `${path}/${name}`;
    if (FS.isDir(FS.stat(full).mode)) removeTree(FS, full);
    else FS.unlink(full);
  }
  FS.rmdir(path);
}

async function subfolder(handle, name) {
  try {
    return await handle.getDirectoryHandle(name);
  } catch (err) {
    if (err.name === "NotFoundError" || err.name === "TypeMismatchError") return null;
    throw err;
  }
}

async function openCohortFolder(py, handle) {
  const FS = py.FS;
  const root = "/cohort";
  folders.delete(root);
  removeTree(FS, root);
  FS.mkdirTree(root);
  const seen = new Map();
  const files = [];
  let size = 0;
  async function take(dir, rel, wanted) {
    for await (const [name, entry] of dir.entries()) {
      if (entry.kind !== "file" || !wanted.test(name)) continue;
      const file = await entry.getFile();
      size += file.size;
      if (size > FOLDER_LIMIT) throw new Error("this folder holds more than 1 GB of spreadsheets and meshes - pick the cohort folder itself");
      const path = `${root}/${rel}${name}`;
      FS.writeFile(path, new Uint8Array(await file.arrayBuffer()));
      seen.set(path, +FS.stat(path).mtime);
      files.push(rel + name);
    }
  }
  await take(handle, "", /\.xlsx$/i);
  const meshes = await subfolder(handle, "meshes");
  if (meshes) {
    FS.mkdirTree(`${root}/meshes`);
    await take(meshes, "meshes/", /\.(ply|obj|stl|off)$/i);
  }
  folders.set(root, { handle, seen });
  return { root, files };
}

async function openExportFolder(py, handle) {
  const FS = py.FS;
  const root = "/export";
  folders.delete(root);
  removeTree(FS, root);
  const seen = new Map();
  // two levels deep: the export's own folder and the one inside it (heatmaps)
  async function names(dir, path, depth) {
    FS.mkdirTree(path);
    for await (const [name, entry] of dir.entries()) {
      const full = `${path}/${name}`;
      if (entry.kind === "directory") {
        if (depth < 2) await names(entry, full, depth + 1);
      } else {
        FS.writeFile(full, new Uint8Array(0));
        seen.set(full, +FS.stat(full).mtime);
      }
    }
  }
  await names(handle, root, 0);
  folders.set(root, { handle, seen });
  return { root };
}

async function writeBack(py) {
  const FS = py.FS;
  for (const [root, folder] of folders) {
    async function walk(path, dir) {
      for (const name of FS.readdir(path)) {
        if (name === "." || name === "..") continue;
        const full = `${path}/${name}`;
        const stat = FS.stat(full);
        if (FS.isDir(stat.mode)) {
          let sub = null;
          await walk(full, async () => (sub ??= await (await dir()).getDirectoryHandle(name, { create: true })));
        } else if (folder.seen.get(full) !== +stat.mtime) {
          const file = await (await dir()).getFileHandle(name, { create: true });
          const writable = await file.createWritable();
          await writable.write(FS.readFile(full));
          await writable.close();
          folder.seen.set(full, +stat.mtime);
        }
      }
    }
    await walk(root, async () => folder.handle);
  }
}

// a single file picked in the page, for python to read (never written back)
function putFile(py, file, bytes) {
  const dir = "/picked";
  py.FS.mkdirTree(dir);
  const path = `${dir}/${file.name}`;
  py.FS.writeFile(path, new Uint8Array(bytes));
  return path;
}

// files picked in the page, read-only, straight from disk whenever python
// reads them - nothing is copied into memory up front, so a batch of
// hundreds of scans takes no room until each one is opened
let mounts = 0;
function mountFiles(py, files) {
  const FS = py.FS;
  const dir = `/mounted/${++mounts}`;
  FS.mkdirTree(dir);
  FS.mount(FS.filesystems.WORKERFS, { files }, dir);
  return files.map((f) => `${dir}/${f.name}`);
}

async function task(data) {
  const py = (await ready).py;
  if (data.type === "folder") return openCohortFolder(py, data.handle);
  if (data.type === "export-folder") return openExportFolder(py, data.handle);
  if (data.type === "file") return putFile(py, data.file, await data.file.arrayBuffer());
  if (data.type === "mount") return mountFiles(py, data.files);
  throw new Error(`unknown task ${data.type}`);
}

const TASKS = new Set(["folder", "export-folder", "file", "mount"]);

let ready = null;
self.onmessage = async ({ data }) => {
  if (data.type === "start") {
    ready = boot(data.trace);
    ready.catch((err) => status(`failed: ${err && err.message ? err.message : err}`));
    return;
  }
  if (TASKS.has(data.type)) {
    try {
      self.postMessage({ type: "task", id: data.id, result: await task(data) });
    } catch (err) {
      self.postMessage({ type: "task", id: data.id, error: String(err && err.message ? err.message : err) });
    }
    return;
  }
  const { id, method, path, query, headers, body } = data;
  try {
    const { handle, openFiles, room } = await ready;
    let result;
    if (isUpload(method, path, headers)) {
      await formFiles(room, headers, body);
      result = await openFiles();
    } else {
      const content = body && body.byteLength ? toPython(room, new Uint8Array(body)) : null;
      try {
        result = await handle(method, path, query, headers, content);
      } finally {
        if (content) content.destroy();
      }
    }
    if (method !== "GET") {
      try {
        await writeBack((await ready).py);
      } catch (err) {
        result.destroy();
        throw new Error(`couldn't write to the folder you picked: ${err && err.message ? err.message : err}`);
      }
    }
    const code = result.get(0);
    const outHeaders = result.get(1).toJs();
    // copied out of Python's memory right away - a view into it can go
    // stale as soon as that memory grows
    const payload = result.get(2);
    const view = payload.getBuffer("u8");
    const out = view.data.slice().buffer;
    view.release();
    payload.destroy();
    result.destroy();
    self.postMessage({ type: "response", id, status: code, headers: outHeaders, body: out }, [out]);
  } catch (err) {
    const text = new TextEncoder().encode(JSON.stringify({ detail: String(err && err.message ? err.message : err) })).buffer;
    self.postMessage(
      { type: "response", id, status: 500, headers: [["content-type", "application/json"]], body: text },
      [text],
    );
  }
};
