import { useEffect, useRef, useState } from "react";
import Viewer from "../../components/Viewer.jsx";
import BatchPicker from "../facial/BatchPicker.jsx";
import { computeMeanShapeWithOutliers, meanShapeDownloadUrl, meanShapeMeshUrl } from "../../api/cohort.js";
import { sanitizeSegment } from "../cohort/lib/naming.js";
import { heatmapMax } from "../../three/measurementsLayer.js";
import ScalarBar from "../../components/ScalarBar.jsx";
import { isDesktopApp, waitForNativeDropPaths } from "../../lib/desktop.js";
import { MESH_EXTENSIONS, extOf } from "../../lib/meshFiles.js";
import { readMeshesFromDisk } from "../../lib/localFolder.js";

// 5th and final top-level workspace (see components/shell/Shell.jsx's nav)
// - a freeform mean-shape tool: add any set of meshes assumed already
// NICP-fitted to the same template (not tied to a loaded cohort
// spreadsheet the way workspaces/cohort/tabs/MeanShapeTab.jsx is - a plain
// picked-paths list instead), then average them into a single mean shape.
// reuses facial/BatchPicker.jsx as-is for the picker (already fully
// generic - the picked meshes are read straight off disk, see that
// component's own docstring).
//
// a mesh whose topology/vertex count doesn't match the majority of the
// group is automatically excluded rather than aborting the whole
// computation, and reported back by filename+reason (see
// craniumpy_core.cohort.mean_shape_with_outliers) - the same "leave it out
// and report it" requirement facial/BatchFailuresSummary.jsx now also
// surfaces for the Facial Anthropometrics batch, just with a majority-vote
// reference here since (unlike that workspace) there's no pre-designated
// template to compare against.
export default function MeanShapeWorkspace({ onSnapshotChange, initialSnapshot }) {
  const viewerRef = useRef(null);
  const [meshPaths, setMeshPaths] = useState(initialSnapshot?.meshPaths ?? []);
  const [pickStatus, setPickStatus] = useState("");
  const [computing, setComputing] = useState(false);
  const [status, setStatus] = useState("");
  // {resultId, vertexCount, sourceCount, heatmap, excluded} | null -
  // deliberately kept in the snapshot (unlike Facial's own measurementValues)
  // since it's a real result the user computed, not something trivially
  // re-fetched - restored on mount below if the server cache still has it.
  const [result, setResult] = useState(initialSnapshot?.result ?? null);
  const [subscript, setSubscript] = useState("");

  useEffect(() => {
    onSnapshotChange?.({ meshPaths, result });
  }, [meshPaths, result, onSnapshotChange]);

  // mount only: restore a snapshotted mean shape into the viewer if the
  // server-side cache (api/routers/cohort.py's _mean_shape_cache, small and
  // FIFO-evicted) still has it - same "try to restore, fall back to a clean
  // slate on failure" pattern FacialWorkspace.jsx's own template-restore
  // effect uses.
  useEffect(() => {
    if (!result) return;
    (async () => {
      try {
        await viewerRef.current?.displayMesh(meanShapeMeshUrl(result.resultId), { selectionHasTexture: false });
        viewerRef.current.showSequentialHeatmap(result.heatmap);
        viewerRef.current.setMeshOpacity(1.0);
      } catch {
        setResult(null);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function handlePathsPicked(paths, errorMsg) {
    if (errorMsg) {
      setPickStatus(errorMsg);
      return;
    }
    if (!paths || paths.length === 0) return;
    setMeshPaths((prev) => {
      const merged = [...prev];
      for (const p of paths) if (!merged.includes(p)) merged.push(p);
      return merged;
    });
    setPickStatus("");
  }

  function handleRemovePath(path) {
    setMeshPaths((prev) => prev.filter((p) => p !== path));
  }

  // dropped straight onto the viewer (see Viewer.jsx's onFilesDropped) - an
  // alternative to BatchPicker's own file/folder buttons, one at a time or
  // several at once (a plain multi-file OS drag drops them all in one
  // event). computeMeanShapeWithOutliers reads the meshes straight off
  // disk, so it needs paths: in the desktop app waitForNativeDropPaths
  // races pywebview's native drop resolution against a short timeout, and
  // only the dropped mesh files that resolved get added; in the browser the
  // python in this tab reads the dropped files from disk (same as
  // BatchPicker). anything that didn't make it reports back instead of
  // silently vanishing.
  async function handleFilesDropped(files) {
    const meshNames = files.map((f) => f.name).filter((n) => MESH_EXTENSIONS.includes(extOf(n)));
    if (meshNames.length === 0) {
      setPickStatus("No .ply/.obj/.stl found in the files you dropped");
      return;
    }
    setPickStatus("resolving dropped file(s)...");
    let resolved;
    if (isDesktopApp()) {
      const nativePaths = await waitForNativeDropPaths(meshNames);
      resolved = meshNames.filter((n) => nativePaths?.[n]).map((n) => nativePaths[n]);
    } else {
      // browser version: the dropped files themselves are read from disk by
      // the python in this tab, same as BatchPicker's own drop
      try {
        resolved = await readMeshesFromDisk(files);
      } catch (err) {
        setPickStatus(`Couldn't read the dropped files: ${err.message}`);
        return;
      }
    }
    if (resolved.length === 0) {
      setPickStatus("Couldn't resolve a real file path for the dropped file(s) - this needs the desktop app.");
      return;
    }
    handlePathsPicked(resolved, null);
    // says so explicitly rather than leaving the picked-list count as the
    // only evidence: a drop that adds nothing and a drop that adds
    // everything otherwise look identical for the moment before the list
    // re-renders, which makes "nothing happened" impossible to tell apart
    // from "it worked".
    setPickStatus(
      resolved.length < meshNames.length
        ? `added ${resolved.length} of ${meshNames.length} dropped file(s) - the rest didn't resolve to a real path and were skipped.`
        : `added ${resolved.length} mesh${resolved.length === 1 ? "" : "es"}.`
    );
  }

  async function handleCompute() {
    setComputing(true);
    setStatus("computing mean shape...");
    setResult(null);
    try {
      const response = await computeMeanShapeWithOutliers(meshPaths);
      await viewerRef.current.displayMesh(meanShapeMeshUrl(response.resultId), { selectionHasTexture: false });
      viewerRef.current.showSequentialHeatmap(response.heatmap);
      viewerRef.current.setMeshOpacity(1.0);
      setResult(response);
      setStatus("");
    } catch (err) {
      setStatus(`failed: ${err.message}`);
    } finally {
      setComputing(false);
    }
  }

  function handleDownload() {
    if (!result) return;
    const base = `mean_shape_${result.sourceCount}_meshes`;
    const filename = subscript.trim() ? `${base}_${sanitizeSegment(subscript)}.ply` : `${base}.ply`;
    window.location.href = meanShapeDownloadUrl(result.resultId, filename);
  }

  function basename(path) {
    return path.split(/[\\/]/).pop();
  }

  return (
    <div className="meanshape-ws">
      <div className="meanshape-ws-viewer">
        <Viewer
          ref={viewerRef}
          wireframe={false}
          textureEnabled={false}
          landmarks={{}}
          landmarkColors={{}}
          onFilesDropped={handleFilesDropped}
        />
        {!result && <p className="hint overlay">Pick meshes and compute a mean shape to see it here.</p>}
        {result && (
          <ScalarBar kind="sequential" max={heatmapMax(result.heatmap)} label="spread" />
        )}
      </div>
      <div className="meanshape-ws-sidebar">
        <p className="hint">
          Add meshes already NICP-fitted to the same template (drag and drop onto the viewer, one at a time or
          several at once, or use the buttons below), then compute their averaged mean shape - a vertex-by-vertex
          average, meaningful because same-template meshes share exact point correspondence. A mesh with a different
          topology or vertex count is automatically excluded and reported, never silently dropped.
        </p>
        <BatchPicker onPathsPicked={handlePathsPicked} status={pickStatus} />
        {meshPaths.length > 0 && (
          <>
            <p className="hint">
              {meshPaths.length} mesh{meshPaths.length === 1 ? "" : "es"} picked:
            </p>
            <ul className="meanshape-ws-picked-list">
              {meshPaths.map((p) => (
                <li key={p}>
                  <span>{basename(p)}</span>
                  <button type="button" className="button-subtle" onClick={() => handleRemovePath(p)}>
                    remove
                  </button>
                </li>
              ))}
            </ul>
            <button type="button" className="button-subtle" onClick={() => setMeshPaths([])}>
              clear all
            </button>
          </>
        )}
        <button type="button" onClick={handleCompute} disabled={computing || meshPaths.length === 0}>
          compute mean shape
        </button>
        {status && <p className="status-line">{status}</p>}

        {result && (
          <>
            <p className="hint">
              {result.sourceCount} mesh{result.sourceCount === 1 ? "" : "es"} averaged, {result.vertexCount} vertices.
            </p>
            {result.excluded.length > 0 && (
              <div className="meanshape-ws-excluded">
                <p className="hint">
                  {result.excluded.length} excluded:
                </p>
                <ul>
                  {result.excluded.map((e) => (
                    <li key={e.path}>
                      <strong>{basename(e.path)}</strong>: {e.reason}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <label htmlFor="meanshape-subscript">filename subscript (optional)</label>
            <input
              id="meanshape-subscript"
              type="text"
              value={subscript}
              onChange={(e) => setSubscript(e.target.value)}
              placeholder="e.g. cohort-a"
            />
            <button type="button" className="button-subtle" onClick={handleDownload}>
              download mesh (.ply)
            </button>
          </>
        )}
      </div>
    </div>
  );
}
