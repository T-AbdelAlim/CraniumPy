import { useEffect, useState } from "react";
import {
  downloadFacialBatchExport,
  exportFacialBatchFolder,
  facialExportId,
  getFacialHeatmapRange,
} from "../../api/facial.js";
import { isDesktopApp, openFolderNative, pickFolderNative } from "../../lib/desktop.js";
import { canUseLocalFolder, pickExportFolder, shownPath } from "../../lib/localFolder.js";

// the figures an export can draw, each into a folder of its own
// (figures_{id}/{kind}/); asymmetry only when the list has an asymmetry
// measurement - the full heatmap, and one folder per measurement with its
// region alone
const FIGURE_KINDS = [
  { kind: "measurements", label: "all measurements", folder: "measurements/" },
  { kind: "asymmetry", label: "asymmetry heatmaps: full, and each selected region", folder: "asymmetry/", asymmetry: true },
  { kind: "clean", label: "clean mesh", folder: "clean/" },
];

function availableKinds(hasAsymmetry) {
  return FIGURE_KINDS.filter((k) => hasAsymmetry || !k.asymmetry).map((k) => k.kind);
}

// after final review, the batch's export. in the desktop app it goes into a
// folder of its own, named by the export id (or a name given here):
// the Excel workbook - identifiers, one column per measurement
// ("Name (ABBR)"), a colour legend sheet and a "failed" sheet if anything
// errored, plus a statistics and a methods sheet: per measurement, does
// any mesh differ from the rest - see craniumpy_core/batch_statistics.py) -
// the landmarks file (the list plus each file's reviewed points,
// loadable again in the define tab), and optionally a figures folder with
// a png per mesh and overview sheets. every file carries the export id -
// see api/routers/facial.py's export_batch_folder. the browser version does
// the same into a folder picked on this computer (Chrome or Edge - the
// meshes themselves are read-only there, so "next to the meshes" isn't an
// option); other browsers get the workbook alone as a download.
// the workbook is also what the Cohort workspace loads as an attached
// "custom measurements" dataset - see cohort/CustomMeasurementsPanel.jsx.
// asymmetry values are computed on export, from each mesh's reviewed
// points (a mirror fit per mesh).
export default function ExportPanel({ batchId, resultCount, okCount, hasAsymmetry = false }) {
  const desktop = isDesktopApp();
  // the whole export (workbook, landmarks, figures) into a folder
  const full = desktop || canUseLocalFolder();
  const exportId = facialExportId(batchId);
  const [destDir, setDestDir] = useState("");
  const [folderName, setFolderName] = useState("");
  // which figures to draw - every available kind unless unticked
  const [kinds, setKinds] = useState(() => availableKinds(hasAsymmetry));
  const [status, setStatus] = useState("");
  const [savedTo, setSavedTo] = useState("");
  const [busy, setBusy] = useState(false);
  // one colour range for every heatmap of the batch: its own (computed over
  // all meshes) unless a custom one is set here
  const [batchRange, setBatchRange] = useState(null); // {min, max} | null
  const [rangeStatus, setRangeStatus] = useState("");
  const [customRange, setCustomRange] = useState(false);
  const [rangeMin, setRangeMin] = useState("");
  const [rangeMax, setRangeMax] = useState("");
  const selectedKinds = kinds.filter((k) => availableKinds(hasAsymmetry).includes(k));
  const figures = full && selectedKinds.length > 0;
  const withHeatmap = full && selectedKinds.includes("asymmetry");

  useEffect(() => {
    setKinds(availableKinds(hasAsymmetry));
  }, [hasAsymmetry]);

  useEffect(() => {
    setBatchRange(null);
    setRangeStatus("");
  }, [batchId]);

  useEffect(() => {
    if (!withHeatmap || batchRange || !batchId) return;
    let cancelled = false;
    setRangeStatus("computing the batch's range (a mirror fit per mesh)...");
    getFacialHeatmapRange(batchId)
      .then((r) => {
        if (cancelled) return;
        setBatchRange(r);
        setRangeStatus("");
        setRangeMin((v) => (v === "" ? r.min.toFixed(2) : v));
        setRangeMax((v) => (v === "" ? r.max.toFixed(2) : v));
      })
      .catch((err) => !cancelled && setRangeStatus(`couldn't compute the range: ${err.message}`));
    return () => {
      cancelled = true;
    };
  }, [withHeatmap, batchRange, batchId]);

  const customMin = Number.parseFloat(rangeMin);
  const customMax = Number.parseFloat(rangeMax);
  const customValid = Number.isFinite(customMin) && Number.isFinite(customMax) && customMax > customMin;
  const rangeBlocksExport = withHeatmap && (customRange ? !customValid : !batchRange && !rangeStatus.startsWith("couldn't"));
  const needsFolder = full && !desktop && !destDir;

  async function handlePickFolder() {
    if (!desktop) {
      try {
        const picked = await pickExportFolder();
        if (picked) setDestDir(picked.path);
      } catch (err) {
        setStatus(`couldn't open the folder: ${err.message}`);
      }
      return;
    }
    const folder = await pickFolderNative((msg) => setStatus(`couldn't open the folder picker: ${msg}`));
    if (folder) setDestDir(folder);
  }

  async function handleExport() {
    setBusy(true);
    setSavedTo("");
    const steps = [hasAsymmetry && "computing the asymmetry values", figures && "drawing the figures"].filter(Boolean);
    setStatus(steps.length > 0 ? `${steps.join(", ")}...` : "exporting...");
    try {
      if (full) {
        const result = await exportFacialBatchFolder(batchId, {
          destDir,
          folderName: folderName.trim() || null,
          figureKinds: selectedKinds,
          heatmapRange: withHeatmap && customRange ? { min: customMin, max: customMax } : null,
        });
        if (desktop) setSavedTo(result.savedTo);
        setStatus(`saved ${result.files.length} file${result.files.length === 1 ? "" : "s"} to ${shownPath(result.savedTo)}`);
      } else {
        await downloadFacialBatchExport(batchId);
        setStatus("");
      }
    } catch (err) {
      setStatus(`export failed: ${err.message}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="facial-export-panel">
      <p className="hint">
        {okCount} of {resultCount} files measured successfully.
        {hasAsymmetry && " the asymmetry values are computed when you export."} the workbook also tests, per
        measurement, whether any mesh differs from the rest of the batch (statistics sheet, with the methods and
        references).
      </p>
      {full && (
        <div className="facial-export-options">
          <label className="facial-export-row">
            <span>save in</span>
            <span className="facial-export-dest" title={destDir ? shownPath(destDir) : desktop ? "the folder of the first mesh" : ""}>
              {destDir ? shownPath(destDir) : desktop ? "next to the meshes" : "no folder chosen yet"}
            </span>
            <button type="button" onClick={handlePickFolder} disabled={busy}>
              choose folder...
            </button>
          </label>
          <label className="facial-export-row">
            <span>folder name</span>
            <input
              type="text"
              value={folderName}
              placeholder={exportId}
              onChange={(e) => setFolderName(e.target.value)}
              disabled={busy}
            />
          </label>
          <div className="facial-export-kinds" role="group" aria-label="figures">
            <span>figures (figures_{exportId}/, a folder per type, with overview sheets)</span>
            {FIGURE_KINDS.filter((k) => hasAsymmetry || !k.asymmetry).map((k) => (
              <div key={k.kind} className="facial-export-kind">
                <label className="facial-export-check">
                  <input
                    type="checkbox"
                    checked={kinds.includes(k.kind)}
                    onChange={(e) =>
                      setKinds((prev) => (e.target.checked ? [...prev, k.kind] : prev.filter((x) => x !== k.kind)))
                    }
                    disabled={busy}
                  />
                  {k.label} <span className="hint">({k.folder})</span>
                </label>
                {k.kind === "asymmetry" && withHeatmap && (
                  <div className="facial-export-range">
                    <span className="hint">
                      blue: further in than the mirror image, red: further out. colour range, the same for every mesh,
                      full and regions:{" "}
                      {batchRange ? `${batchRange.min.toFixed(2)} to ${batchRange.max.toFixed(2)} mm (computed over the batch)` : rangeStatus}
                    </span>
                    <label className="facial-export-check">
                      <input type="checkbox" checked={customRange} onChange={(e) => setCustomRange(e.target.checked)} disabled={busy} />
                      custom range
                    </label>
                    {customRange && (
                      <div className="facial-export-range-values">
                        <label>
                          min
                          <input type="number" step="0.05" value={rangeMin} onChange={(e) => setRangeMin(e.target.value)} disabled={busy} />
                        </label>
                        <label>
                          max
                          <input type="number" step="0.05" value={rangeMax} onChange={(e) => setRangeMax(e.target.value)} disabled={busy} />
                        </label>
                        <span className="hint">mm</span>
                        {!customValid && <span className="hint">max has to be above min</span>}
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))}
            {!hasAsymmetry && <span className="hint">asymmetry figures need an asymmetry measurement in the list.</span>}
          </div>
          <p className="hint">
            files are named with the export id ({exportId}); the landmarks file can be loaded again in the define tab.
          </p>
        </div>
      )}
      {!full && (
        <p className="hint">figures and the landmarks file need Chrome or Edge (they're saved into a folder), or the desktop app.</p>
      )}
      <button type="button" onClick={handleExport} disabled={busy || rangeBlocksExport || needsFolder}>
        {full ? "confirm & export" : "confirm & export to Excel"}
      </button>
      {status && <p className="status-line">{status}</p>}
      {savedTo && (
        <button type="button" onClick={() => openFolderNative(savedTo, (msg) => setStatus(`couldn't open the folder: ${msg}`))}>
          open folder
        </button>
      )}
    </div>
  );
}
