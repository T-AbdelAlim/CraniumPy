import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { readFileSync } from 'node:fs'

const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf-8'))

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  // the app version, shown in the header and the page title
  define: { __APP_VERSION__: JSON.stringify(pkg.version) },
  server: {
    // lets `npm run dev` hit the real FastAPI backend (desktop/app.py's
    // uvicorn instance) without any CORS config - app code just fetches
    // root-absolute paths like /api/sessions, same as it will once served
    // through FastAPI's own StaticFiles mount in every other run mode.
    proxy: { '/api': 'http://127.0.0.1:8734' },
  },
})
