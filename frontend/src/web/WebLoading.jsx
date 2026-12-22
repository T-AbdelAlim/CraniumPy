// shown while the browser version starts Python - a few seconds, longer
// the very first time while the browser caches the libraries
import BrandMark from '../components/BrandMark.jsx'

export function WebLoading({ text, failed }) {
  return (
    <div className="web-loading">
      <BrandMark className="web-loading-mark" />
      <div className="web-loading-brand">
        Cranium<span className="web-loading-py">Py</span>
      </div>
      <p className="hint">v{__APP_VERSION__} (beta)</p>
      <p className={failed ? 'web-loading-error' : 'hint'}>{failed ? text : `${text}...`}</p>
      <p className="hint">runs entirely on this computer, scans never leave it</p>
    </div>
  )
}
