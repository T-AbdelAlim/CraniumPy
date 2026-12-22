import { useState } from "react";
import { isDesktopApp, pickFileNative, pickFolderNative, waitForNativeDropPaths } from "../../lib/desktop.js";
import { listMeshesInFolder } from "../../api/facial.js";
import { MESH_EXTENSIONS, extOf } from "../../lib/meshFiles.js";
import { isBrowserVersion, pickMeshFiles, pickMeshFolder, readMeshesFromDisk } from "../../lib/localFolder.js";

// the batch review step reloads each mesh fresh from disk on demand (see
// api/routers/facial.py's own module docstring - never more than one full
// mesh in memory at a time), so it needs files it can re-read: real paths
// in the desktop app, and in the browser files read straight from disk by
// the python in this tab (lib/localFolder.js's readMeshesFromDisk), never
// copied into memory up front.
export default function BatchPicker({ onPathsPicked, status }) {
  const [isDraggingOver, setIsDraggingOver] = useState(false);

  async function handlePickFiles() {
    if (!isDesktopApp()) {
      try {
        const paths = await pickMeshFiles();
        if (paths.length > 0) onPathsPicked(paths, null);
      } catch (err) {
        onPathsPicked(null, `Couldn't read the files: ${err.message}`);
      }
      return;
    }
    const paths = await pickFileNative(true, (msg) => onPathsPicked(null, `Couldn't open the file picker: ${msg}`));
    if (paths && paths.length > 0) onPathsPicked(paths, null);
  }

  async function handlePickFolder() {
    if (!isDesktopApp()) {
      try {
        const paths = await pickMeshFolder();
        if (paths === null) return;
        if (paths.length === 0) onPathsPicked(null, "No .ply/.obj/.stl files directly in that folder");
        else onPathsPicked(paths, null);
      } catch (err) {
        onPathsPicked(null, `Couldn't read the folder: ${err.message}`);
      }
      return;
    }
    const folder = await pickFolderNative((msg) => onPathsPicked(null, `Couldn't open the folder picker: ${msg}`));
    if (!folder) return;
    try {
      const paths = await listMeshesInFolder(folder);
      if (paths.length === 0) {
        onPathsPicked(null, `No .ply/.obj/.stl files found in ${folder}`);
        return;
      }
      onPathsPicked(paths, null);
    } catch (err) {
      onPathsPicked(null, `Couldn't list meshes: ${err.message}`);
    }
  }

  // drag-and-drop straight onto the picker, one file at a time or several
  // at once (a plain multi-file OS drag drops them all in one event) - same
  // waitForNativeDropPaths resolution workspaces/meanshape/MeanShapeWorkspace.jsx's
  // own drop handling already uses. in the browser the dropped files
  // themselves are read from disk, no path needed.
  function handleDragEnter(event) {
    event.preventDefault();
    setIsDraggingOver(true);
  }

  function handleDragOver(event) {
    event.preventDefault();
  }

  function handleDragLeave(event) {
    if (event.currentTarget.contains(event.relatedTarget)) return;
    setIsDraggingOver(false);
  }

  async function handleDrop(event) {
    event.preventDefault();
    setIsDraggingOver(false);
    const files = Array.from(event.dataTransfer?.files || []);
    const meshNames = files.map((f) => f.name).filter((n) => MESH_EXTENSIONS.includes(extOf(n)));
    if (meshNames.length === 0) {
      onPathsPicked(null, "No .ply/.obj/.stl found in the files you dropped");
      return;
    }
    if (!isDesktopApp()) {
      try {
        onPathsPicked(await readMeshesFromDisk(files), null);
      } catch (err) {
        onPathsPicked(null, `Couldn't read the dropped files: ${err.message}`);
      }
      return;
    }
    const nativePaths = await waitForNativeDropPaths(meshNames);
    const resolved = meshNames.filter((n) => nativePaths?.[n]).map((n) => nativePaths[n]);
    if (resolved.length === 0) {
      onPathsPicked(null, "Couldn't resolve a real file path for the dropped file(s) - this needs the desktop app.");
      return;
    }
    onPathsPicked(resolved, null);
  }

  if (!isDesktopApp() && !isBrowserVersion()) {
    return <p className="hint">Batch extraction needs the desktop app or the browser version.</p>;
  }

  return (
    <div
      className={isDraggingOver ? "facial-batch-picker viewer-drag-active" : "facial-batch-picker"}
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      <button type="button" onClick={handlePickFiles}>
        choose mesh file(s)...
      </button>
      <button type="button" className="button-subtle" onClick={handlePickFolder}>
        choose a folder of meshes...
      </button>
      {status && <p className="status-line">{status}</p>}
      {isDraggingOver && <p className="viewer-drop-hint">Drop to add mesh(es)</p>}
    </div>
  );
}
