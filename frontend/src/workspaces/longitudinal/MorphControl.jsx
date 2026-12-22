import { useEffect, useRef, useState } from "react";
import { triggerDownload } from "../../lib/download.js";
import { saveVideo } from "../../api/longitudinal.js";
import { joinShown } from "../../lib/localFolder.js";
import { sweepTimes } from "./lib/frameExport.js";

// seconds for one full A -> B sweep - the dropdown's own choices.
const SWEEP_SECONDS_OPTIONS = [0.5, 1, 2, 4, 8];
const DEFAULT_SWEEP_SECONDS = 4;

// drives t through one full A -> B -> A round trip at the given per-leg
// duration, calling setTFn every frame - the exported video's own
// animation, kept separate from the play/pause loop above (which runs
// indefinitely) since an export needs to know exactly when it's done so
// it can stop recording.
//
// forwardOnly drives a single start -> end pass instead (and leaves t at 1
// when it's done, rather than snapping back to 0, since the clip ends on
// the final timepoint).
function runRoundTripSweep(secondsPerLeg, setTFn, forwardOnly = false) {
  return new Promise((resolve) => {
    const totalSeconds = forwardOnly ? secondsPerLeg : secondsPerLeg * 2;
    let start = null;
    function tick(now) {
      if (start === null) start = now;
      const elapsed = (now - start) / 1000;
      if (elapsed >= totalSeconds) {
        setTFn(forwardOnly ? 1 : 0);
        resolve();
        return;
      }
      if (forwardOnly) {
        setTFn(Math.max(0, Math.min(1, elapsed / secondsPerLeg)));
        requestAnimationFrame(tick);
        return;
      }
      const t = elapsed <= secondsPerLeg ? elapsed / secondsPerLeg : 1 - (elapsed - secondsPerLeg) / secondsPerLeg;
      setTFn(Math.max(0, Math.min(1, t)));
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  });
}

function extensionForMimeType(mimeType) {
  return mimeType.startsWith("video/mp4") ? "mp4" : "webm";
}

// scrubber + play/pause for LongitudinalMorphViewer - a plain 0..1 range
// input always available (manual scrub), plus an optional auto-play
// ping-pong loop (start -> end -> start, chaining through every leg in
// between when the viewer's loaded a sequence of more than two timepoints -
// see LongitudinalMorphViewer.jsx's own setT) for a hands-free preview, at a
// user-chosen speed. onT fires on every change, scrub or animated alike -
// the parent just forwards it straight to the viewer's imperative setT(t).
// the readout is a bare percentage, not "62% from Timepoint 0 to Timepoint
// 1" - a leg-label version of this used to widen/rejumble the whole toolbar
// as playback moved between legs with different-length labels, which read
// as the panel itself jittering. this component never needs to know how
// many legs there are - that's entirely the viewer's own concern.
//
// morphViewerRef (optional) additionally enables "export video": one full
// start -> end -> start sweep at the current speed, rendered frame by frame
// and encoded with WebCodecs (see lib/frameExport.js), or where that isn't
// available, captured live off the viewer's own canvas via the browser's
// MediaRecorder (see LongitudinalMorphViewer.jsx's startRecording/
// stopRecording) - no GIF
// encoder library, the recording itself needs no server round-trip either.
// a real video clip rather than a GIF: better quality per byte (no
// 256-color palette limit, which a smooth heatmap gradient would show as
// visible banding), and MediaRecorder is already built into the browser
// this app runs in either way (a Chromium engine, whether that's a real
// browser tab or the desktop app's own pywebview/WebView2 window) - a GIF
// would need a whole extra JS encoder dependency for a strictly worse
// result.
//
// exportDestDir/videoFolderName (optional, a picked export folder - see
// MorphingTab.jsx's own folder-picker control) redirect the finished
// recording to a real save-to-folder call (api/routers/longitudinal.py's
// save_video) instead of the plain browser download below - the ONE step
// that does round-trip through the backend, since only it can write to an
// arbitrary filesystem path.
//
// overlaySuffix (the selected overlay mode - see MorphingTab.jsx) is added to
// the saved file name. when that file already exists in the export folder,
// the user is asked whether to overwrite it, keep both (the new one gets a
// _2/_3 suffix) or skip saving - asked after recording, with the recording
// still in memory, so a "rename" never costs a second take.
export default function MorphControl({ onT, morphViewerRef, fullscreenRef, exportDestDir, videoFolderName, overlaySuffix = "" }) {
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [sweepSeconds, setSweepSeconds] = useState(DEFAULT_SWEEP_SECONDS);
  const [playbackMode, setPlaybackMode] = useState("continuous"); // "continuous" | "forward"
  const [exporting, setExporting] = useState(false);
  const [exportStatus, setExportStatus] = useState("");
  const [conflict, setConflict] = useState(null); // { filename, resolve } while the overwrite/rename prompt is up
  const [opacity, setOpacity] = useState(1);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const directionRef = useRef(1);
  const rafRef = useRef(null);
  const lastRef = useRef(null);
  const sweepSecondsRef = useRef(sweepSeconds);
  const forwardOnlyRef = useRef(false);
  const tRef = useRef(0);

  useEffect(() => {
    onT(t);
  }, [t]);

  useEffect(() => {
    morphViewerRef?.current?.setMeshOpacity(opacity);
  }, [opacity, morphViewerRef]);

  // synced from the browser's own fullscreenchange event, not just the
  // button click - Escape (or the browser/OS's own fullscreen exit
  // control) leaves fullscreen without ever calling handleToggleFullscreen,
  // and the button's own label needs to reflect that either way.
  //
  // fullscreenRef points at MorphingTab.jsx's own outer wrapper (toolbars +
  // this control + the canvas, all together) rather than anything inside
  // LongitudinalMorphViewer - fullscreening just the viewer's internal
  // canvas-only container used to take every control (including this
  // button) out of view the moment fullscreen started, leaving only Escape
  // as a way out. plain Fullscreen API here, nothing viewer-specific about
  // it.
  useEffect(() => {
    function onFullscreenChange() {
      setIsFullscreen(document.fullscreenElement === fullscreenRef?.current);
    }
    document.addEventListener("fullscreenchange", onFullscreenChange);
    return () => document.removeEventListener("fullscreenchange", onFullscreenChange);
  }, [fullscreenRef]);

  function handleToggleFullscreen() {
    if (!fullscreenRef?.current) return;
    if (document.fullscreenElement === fullscreenRef.current) document.exitFullscreen?.();
    else fullscreenRef.current.requestFullscreen?.();
  }

  // read from the tick loop below via a ref, not the sweepSeconds state
  // directly - so changing speed mid-playback takes effect on the very
  // next frame instead of only once the RAF loop's own effect re-runs
  // (which setPlaying/playing already have to control separately).
  useEffect(() => {
    sweepSecondsRef.current = sweepSeconds;
  }, [sweepSeconds]);

  useEffect(() => {
    forwardOnlyRef.current = playbackMode === "forward";
  }, [playbackMode]);

  tRef.current = t;

  // play from the top: a forward sweep that already finished sits at 100%,
  // so pressing play again restarts it from 0 instead of doing nothing.
  function handleTogglePlay() {
    if (!playing && forwardOnlyRef.current) {
      directionRef.current = 1;
      if (tRef.current >= 1) {
        tRef.current = 0;
        setT(0);
      }
    }
    setPlaying((p) => !p);
  }

  useEffect(() => {
    if (!playing) return undefined;
    lastRef.current = null;
    function tick(now) {
      if (lastRef.current == null) lastRef.current = now;
      const dt = (now - lastRef.current) / 1000;
      lastRef.current = now;
      let next = tRef.current + (directionRef.current * dt) / sweepSecondsRef.current;
      if (forwardOnlyRef.current) {
        if (next >= 1) {
          tRef.current = 1;
          setT(1);
          setPlaying(false);
          return;
        }
      } else if (next >= 1) {
        next = 1;
        directionRef.current = -1;
      } else if (next <= 0) {
        next = 0;
        directionRef.current = 1;
      }
      tRef.current = next;
      setT(next);
      rafRef.current = requestAnimationFrame(tick);
    }
    rafRef.current = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafRef.current);
  }, [playing]);

  // saves into the export folder; when the file's already there, waits for
  // the user's overwrite/rename/skip answer and retries. returns the saved
  // path, or null if they chose to skip.
  async function saveWithConflictPrompt(blob, extension) {
    let onConflict = "ask";
    for (;;) {
      try {
        const { saved_to: savedTo, filename } = await saveVideo(
          blob, extension, exportDestDir, videoFolderName, overlaySuffix, onConflict,
        );
        return joinShown(savedTo, filename);
      } catch (err) {
        if (!err.exists) throw err;
        onConflict = await new Promise((resolve) => setConflict({ filename: err.filename, resolve }));
        setConflict(null);
        if (onConflict === "skip") return null;
      }
    }
  }

  // tries every mimeType the browser claims to support, one whole
  // recording attempt at a time, instead of trusting the first one blindly
  // - see LongitudinalMorphViewer.jsx's own supportedVideoMimeTypes/
  // stopRecording comments for why: isTypeSupported()===true isn't a
  // guarantee a codec will actually work for THIS stream, and on some
  // WebView2/Chromium builds a broken one doesn't error, it just never
  // calls onstop - previously that left the export stuck on "recording..."
  // forever with no way out. stopRecording's own timeout now bounds each
  // attempt, and abortRecording cleans up a still-stuck one before moving
  // to the next candidate.
  async function deliverVideo(blob, extension) {
    if (exportDestDir) {
      // desktop, with a destination folder picked (see MorphingTab.jsx's
      // own folder-picker control) - write the bytes straight to disk
      // instead of a browser download, same folder-naming convention
      // the Trends tab's "export results" uses.
      const savedPath = await saveWithConflictPrompt(blob, extension);
      setExportStatus(savedPath ? `Saved to ${savedPath}` : "Not saved (file already exists)");
    } else {
      const url = URL.createObjectURL(blob);
      triggerDownload(url, overlaySuffix ? `morph_animation_${overlaySuffix}.${extension}` : `morph_animation.${extension}`);
      // the download itself is synchronous (the anchor click fires
      // immediately), but WebView2/some browsers read the blob lazily
      // right after - revoking too early can turn that into an empty/
      // corrupt file, so this waits a beat rather than revoking inline.
      setTimeout(() => URL.revokeObjectURL(url), 30_000);
      setExportStatus("");
    }
  }

  // frame by frame first (see lib/frameExport.js - no frozen start, an even
  // 30 fps); real-time recording only where this engine can't encode frames
  // itself, or that path fails.
  async function handleExportVideo() {
    if (!morphViewerRef?.current || exporting) return;
    const viewer = morphViewerRef.current;
    setPlaying(false);
    setExporting(true);
    let lastError = null;
    if (viewer.canRenderVideo()) {
      const forwardOnly = forwardOnlyRef.current;
      let blob = null;
      try {
        setExportStatus("rendering video...");
        blob = await viewer.renderSweepVideo({
          times: sweepTimes(sweepSecondsRef.current, forwardOnly, 30),
          onProgress: (p) => setExportStatus(`rendering video... ${Math.round(p * 100)}%`),
        });
      } catch (err) {
        lastError = err;
        console.warn("frame-by-frame video export failed, recording the canvas instead:", err);
      }
      if (blob) {
        // the viewer was driven directly - bring the slider back in line
        // with where the sweep ended
        tRef.current = forwardOnly ? 1 : 0;
        setT(tRef.current);
        try {
          await deliverVideo(blob, "mp4");
        } catch (err) {
          setExportStatus(`export failed: ${err.message}`);
        }
        setExporting(false);
        return;
      }
    }
    const candidates = viewer.getSupportedVideoMimeTypes();
    if (candidates.length === 0) {
      setExportStatus(`export failed: ${lastError ? lastError.message : "this browser can't record video (MediaRecorder isn't supported here)"}`);
      setExporting(false);
      return;
    }
    for (let i = 0; i < candidates.length; i++) {
      setExportStatus(i === 0 ? "recording..." : "recording (retrying with a different video format)...");
      try {
        viewer.startRecording({ mimeType: candidates[i] });
        await runRoundTripSweep(sweepSecondsRef.current, setT, forwardOnlyRef.current);
        const { blob, mimeType } = await viewer.stopRecording();
        if (!blob || blob.size === 0) throw new Error("the recording came out empty");
        await deliverVideo(blob, extensionForMimeType(mimeType));
        lastError = null;
        break;
      } catch (err) {
        lastError = err;
        viewer.abortRecording();
      }
    }
    if (lastError) setExportStatus(`export failed: ${lastError.message}`);
    setExporting(false);
  }

  return (
    <div className="longitudinal-morph-control">
      <button type="button" onClick={handleTogglePlay} disabled={exporting}>
        {playing ? "pause" : "play"}
      </button>
      <input
        type="range"
        min={0}
        max={1}
        step={0.01}
        value={t}
        disabled={exporting}
        onChange={(e) => {
          setPlaying(false);
          setT(Number(e.target.value));
        }}
      />
      <label className="longitudinal-morph-speed">
        speed
        <select value={sweepSeconds} onChange={(e) => setSweepSeconds(Number(e.target.value))} disabled={exporting}>
          {SWEEP_SECONDS_OPTIONS.map((s) => (
            <option key={s} value={s}>
              {s}s / sweep
            </option>
          ))}
        </select>
      </label>
      <label className="longitudinal-morph-speed">
        playback
        <select value={playbackMode} onChange={(e) => setPlaybackMode(e.target.value)} disabled={exporting}>
          <option value="continuous">continuous</option>
          <option value="forward">forward sweep</option>
        </select>
      </label>
      <span className="hint longitudinal-morph-readout">{Math.round(t * 100)}%</span>
      <label className="longitudinal-morph-opacity">
        opacity
        <input
          type="range"
          min={0.1}
          max={1}
          step={0.05}
          value={opacity}
          disabled={exporting}
          onChange={(e) => setOpacity(Number(e.target.value))}
        />
      </label>
      {morphViewerRef && (
        <button type="button" className="button-subtle" onClick={handleExportVideo} disabled={exporting}>
          export video
        </button>
      )}
      {fullscreenRef && (
        <button type="button" className="button-subtle" onClick={handleToggleFullscreen} disabled={exporting}>
          {isFullscreen ? "exit fullscreen" : "fullscreen"}
        </button>
      )}
      {/* always rendered (visibility toggled via CSS, not conditional
          mounting) so this reserves fixed layout space whether idle,
          recording, or showing an error - a conditionally-mounted status
          chip used to grow/shrink the whole toolbar row every time export
          started or finished. */}
      <span className={exportStatus ? "hint longitudinal-morph-export-status is-visible" : "hint longitudinal-morph-export-status"}>
        {exportStatus}
      </span>
      {conflict && (
        <div className="confirm-dialog-backdrop">
          <div className="confirm-dialog">
            <h3>File already exists</h3>
            <p>{conflict.filename} is already in the export folder. Overwrite it, or keep both and save this one under a new name?</p>
            <div className="confirm-dialog-actions">
              <button type="button" className="button-subtle" onClick={() => conflict.resolve("skip")}>
                don't save
              </button>
              <button type="button" className="button-subtle" onClick={() => conflict.resolve("rename")}>
                rename (keep both)
              </button>
              <button type="button" onClick={() => conflict.resolve("overwrite")}>
                overwrite
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
