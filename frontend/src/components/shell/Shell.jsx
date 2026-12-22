import { useState } from "react";
import { Box, Layers, Moon, Scale, ScanFace, Sun, TrendingUp, User, Users } from "lucide-react";
import ResizablePane from "./ResizablePane.jsx";
import BrandMark from "../BrandMark.jsx";
import { VIEWPORT_MODES, getAppearance, setAppearance } from "../../lib/appearance.js";

const APP_MODES = [
  { id: "patients", label: "Per patient", icon: User },
  { id: "longitudinal", label: "Longitudinal", icon: TrendingUp },
  { id: "facial", label: "Facial Anthropometrics", icon: ScanFace },
  { id: "meanshape", label: "Mean Shape", icon: Layers },
  { id: "cohort", label: "Cohort", icon: Users },
];

const VIEWPORT_LABELS = { theme: "same as the theme", light: "light", dark: "dark" };

// the persistent application shell: left nav, top context bar, center
// workspace (with its own tab strip), right inspector. the nav switches
// between the top-level app modes - "Per patient" (single-patient
// preprocess/analyze/export, everything else in this app), "Longitudinal"
// (follow-up comparison across a patient's own timepoints - see
// workspaces/longitudinal/LongitudinalWorkspace.jsx), "Facial Anthropometrics"
// (custom point-to-point measurements batch-extracted across many
// NICP-registered meshes - see workspaces/facial/FacialWorkspace.jsx),
// "Mean Shape" (a freeform, non-cohort-driven mean-shape tool across any
// picked set of same-template meshes - see
// workspaces/meanshape/MeanShapeWorkspace.jsx), and "Cohort" (batch/cohort
// analysis across already-exported patients - see
// workspaces/cohort/CohortWorkspace.jsx). no routing here either -
// workspace switching is local tab state until patient persistence gives
// routes something real to key on (:patientId). a bottom jobs bar slots
// into this grid once an async job (register, analyze) actually exists to
// report on.
//
// nav/inspector are each wrapped in a ResizablePane (its own width/collapse
// state) rather than fixed grid columns - "auto 1fr auto" below just lets
// each pane's own inline-styled width drive its track directly, so Shell
// itself carries no width state.
export default function Shell({
  contextLabel,
  appMode,
  onAppModeChange,
  workspaces,
  activeWorkspace,
  onWorkspaceChange,
  workspace,
  inspectorTitle,
  inspector,
  metadataForm,
}) {
  const [appearance, setAppearanceState] = useState(getAppearance);
  const toggleTheme = () => setAppearanceState(setAppearance({ theme: appearance.theme === "dark" ? "light" : "dark" }));
  const nextViewport = () =>
    setAppearanceState(
      setAppearance({ viewport: VIEWPORT_MODES[(VIEWPORT_MODES.indexOf(appearance.viewport) + 1) % VIEWPORT_MODES.length] }),
    );

  return (
    <div className="shell">
      <header className="shell-topbar">
        <span className="shell-brand">
          <BrandMark className="shell-brand-mark" />
          <span>
            Cranium<span className="shell-brand-py">Py</span>
          </span>
          {import.meta.env.VITE_WEB === "1" && (
            <span className="shell-beta" title={`v${__APP_VERSION__} (beta) - the browser version, not every feature has been tested here yet`}>
              beta
            </span>
          )}
        </span>
        {contextLabel && <span className="shell-context">{contextLabel}</span>}
        <div className="shell-topbar-actions">
          {/* GPL-3.0 notice and the licenses of everything bundled (scripts/third_party_licenses.py) */}
          <a
            className="icon-button"
            href="/licenses.txt"
            target="_blank"
            rel="noopener"
            title="License and third-party notices"
            aria-label="License and third-party notices"
          >
            <Scale size={18} strokeWidth={1.75} />
          </a>
          <button
            type="button"
            className="icon-button"
            title={`3D view background: ${VIEWPORT_LABELS[appearance.viewport]}`}
            aria-label={`3D view background: ${VIEWPORT_LABELS[appearance.viewport]}`}
            onClick={nextViewport}
          >
            <Box size={18} strokeWidth={1.75} />
          </button>
          <button
            type="button"
            className="icon-button"
            title={appearance.theme === "dark" ? "Light mode" : "Dark mode"}
            aria-label={appearance.theme === "dark" ? "Light mode" : "Dark mode"}
            onClick={toggleTheme}
          >
            {appearance.theme === "dark" ? <Sun size={18} strokeWidth={1.75} /> : <Moon size={18} strokeWidth={1.75} />}
          </button>
        </div>
      </header>

      <ResizablePane side="left" defaultWidth={230} storageKey="nav">
        <nav className="shell-nav">
          <div className="shell-nav-top">
            <h3 className="metadata-form-title">Workspace</h3>
            {APP_MODES.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                className={appMode === id ? "shell-nav-item active" : "shell-nav-item"}
                onClick={() => onAppModeChange(id)}
              >
                <Icon size={17} strokeWidth={1.75} />
                {label}
              </button>
            ))}
          </div>
          {metadataForm && <div className="shell-nav-bottom">{metadataForm}</div>}
        </nav>
      </ResizablePane>

      <main className="shell-workspace">
        {workspaces.length > 0 && (
          <div className="shell-workspace-tabs">
            {workspaces.map((w) => (
              <button
                key={w.id}
                type="button"
                className={w.id === activeWorkspace ? "shell-tab active" : "shell-tab"}
                onClick={() => onWorkspaceChange(w.id)}
              >
                {w.label}
              </button>
            ))}
          </div>
        )}
        <div className="shell-workspace-content">{workspace}</div>
      </main>

      <ResizablePane side="right" defaultWidth={320} storageKey="inspector">
        <aside className="shell-inspector">
          <h2>{inspectorTitle}</h2>
          {inspector}
        </aside>
      </ResizablePane>
    </div>
  );
}
