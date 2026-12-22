// shown while the browser version starts Python - a few seconds, longer
// the very first time while the browser caches the libraries
import BrandMark from '../components/BrandMark.jsx'

const LATEST_RELEASE = 'https://github.com/T-AbdelAlim/CraniumPy/releases/latest'

export function WebLoading({ text, failed, suggestDesktop = false }) {
  return (
    <div className="web-loading">
      <BrandMark className="web-loading-mark" />
      <div className="web-loading-brand">
        Cranium<span className="web-loading-py">Py</span>
      </div>
      <p className="hint">v{__APP_VERSION__} (beta)</p>
      <p className={failed ? 'web-loading-error' : 'hint'}>
        {failed ? text : `${text}...`}
        {failed && suggestDesktop && (
          <>
            {' or '}
            <a href={LATEST_RELEASE} target="_blank" rel="noopener">
              use the desktop app
            </a>
            .
          </>
        )}
      </p>
      <p className="hint">runs entirely on this computer, scans never leave it</p>
    </div>
  )
}
