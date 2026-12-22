import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource/ibm-plex-sans/latin-400.css'
import '@fontsource/ibm-plex-sans/latin-ext-400.css'
import '@fontsource/ibm-plex-sans/latin-500.css'
import '@fontsource/ibm-plex-sans/latin-ext-500.css'
import '@fontsource/ibm-plex-sans/latin-600.css'
import '@fontsource/ibm-plex-sans/latin-ext-600.css'
import '@fontsource/ibm-plex-mono/latin-400.css'
import '@fontsource/ibm-plex-mono/latin-500.css'
import './index.css'
import App from './App.jsx'
import { applyAppearance, getAppearance } from './lib/appearance.js'

// before the first render, so the page never flashes the other theme
applyAppearance(getAppearance())

// the browser version is still in beta: not every feature has been tested there
const WEB = import.meta.env.VITE_WEB === '1'
document.title = `CraniumPy v${__APP_VERSION__}${WEB ? ' (beta)' : ''}`

const root = createRoot(document.getElementById('root'))
const render = () =>
  root.render(
    <StrictMode>
      <App />
    </StrictMode>,
  )

// the browser version runs the backend in this tab (see src/web/), so it
// has to be up before the app's first request
if (WEB) {
  const { startEngine } = await import('./web/engine.js')
  const { WebLoading } = await import('./web/WebLoading.jsx')
  const show = (text, failed = false, suggestDesktop = false) =>
    root.render(<WebLoading text={text} failed={failed} suggestDesktop={suggestDesktop} />)
  show('starting')
  try {
    await startEngine((text) => show(text))
    render()
  } catch (err) {
    show(err && err.message ? err.message : String(err), true, Boolean(err && err.suggestDesktop))
  }
} else {
  render()
}
