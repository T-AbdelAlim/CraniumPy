// light/dark interface, and the 3D viewport's background on its own - a
// dark viewport in a light app (or the other way round) is often what
// shows a mesh best. kept on <html> as data-theme / data-viewport, which
// index.css keys its colours on; the viewers pick up the change through
// the "appearance" event (see three/scene.js).

const THEME_KEY = "craniumpy-theme"; // "light" | "dark"
const VIEWPORT_KEY = "craniumpy-viewport"; // "theme" | "light" | "dark"

export const VIEWPORT_MODES = ["theme", "light", "dark"];

function stored(key, allowed) {
  try {
    const value = localStorage.getItem(key);
    return allowed.includes(value) ? value : null;
  } catch {
    return null;
  }
}

function store(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // private window or storage off - the choice just won't outlive the page
  }
}

export function getAppearance() {
  return {
    theme: stored(THEME_KEY, ["light", "dark"]) ?? "dark",
    viewport: stored(VIEWPORT_KEY, VIEWPORT_MODES) ?? "theme",
  };
}

export function applyAppearance({ theme, viewport }) {
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.dataset.viewport = viewport === "theme" ? theme : viewport;
  window.dispatchEvent(new Event("appearance"));
}

export function setAppearance(next) {
  const appearance = { ...getAppearance(), ...next };
  store(THEME_KEY, appearance.theme);
  store(VIEWPORT_KEY, appearance.viewport);
  applyAppearance(appearance);
  return appearance;
}

// viewport colours as three.js colour numbers, read off the CSS so
// there's one place that defines them
function viewportToken(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return /^#[0-9a-f]{6}$/i.test(value) ? parseInt(value.slice(1), 16) : fallback;
}

export const viewportColor = () => viewportToken("--viewport-bg", 0x1c272c);

// the template, in the overlay and while it's fitted - follows the viewport
// background (see scene.js), so it's marked on its materials
export const templateColor = () => viewportToken("--viewport-template", 0x146c66);

export function templateMaterial(material) {
  material.color.setHex(templateColor());
  material.userData.templateColor = true;
  return material;
}
