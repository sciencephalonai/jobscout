import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// Function form (not a plain object) so we can read env before building the
// config. `frontend/.env.local` (gitignored, dev-machine-local) is the ONE
// place the backend's port is recorded as `VITE_API_PORT`; this file just
// reads it — it never hand-syncs a second copy of the port number again.
// That hand-sync is exactly what broke local dev before: this file said
// `:8000`, the backend said `:8001`, and nobody noticed until the UI loaded
// with nothing working behind it. Two things keep the file honest, so it
// works no matter how the backend was started: `scripts/run.sh` dynamically
// picks a free port (preferring 8001) and writes it BEFORE starting uvicorn;
// `api/main.py`'s own lifespan (`_sync_frontend_api_port`) ALSO writes it on
// every backend startup, from whatever port uvicorn actually bound to (its
// own `--port` flag, or 8000 if that flag was never passed) — so even a bare
// `uvicorn backend.jobscout.api.main:app --reload`, with no run.sh involved
// at all, self-corrects a stale value instead of silently drifting from it.
// Falls back to 8001 only when the file doesn't exist yet at all (a first
// `npm run dev` before the backend has ever started once).
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_')
  const apiPort = env.VITE_API_PORT || '8001'

  return {
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      proxy: {
        '/api': `http://127.0.0.1:${apiPort}`
      }
    },
    build: {
      rollupOptions: {
        output: {
          // Split the third-party runtime out of the app chunk by COARSE stable
          // groups (not per-package — that just trades one warning for a request
          // waterfall). Vendors change only on dependency bumps, so a normal code
          // edit re-downloads just the small app chunk. This splits the former
          // single 603 kB entry chunk (which tripped Vite's 500 kB advisory) at
          // the source rather than raising the limit.
          //
          // Function form (not the `{ name: [pkgs] }` object map) purely for the
          // `return 'vendor'` fallback below: it buckets EVERY dependency, named
          // or not, so a future `npm i <big-thing>` can't silently re-inflate the
          // entry chunk. The object map groups enumerated packages just as well
          // but leaves unlisted deps in the entry chunk.
          manualChunks(id) {
            if (!id.includes('node_modules')) return undefined
            // @phosphor-icons/react's path contains a "react" segment, so it MUST
            // be tested before the react regex below or it lands in react-vendor.
            if (id.includes('@phosphor-icons')) return 'icons-vendor'
            if (id.includes('@tanstack')) return 'query-vendor'
            // react needs the anchored regex, not a loose includes('react'): a
            // substring test would also swallow react-query, @phosphor-icons/react,
            // etc. react + react-dom + router stay in ONE chunk — separating them
            // is the classic init-order white-screen.
            if (/node_modules[\\/](react|react-dom|scheduler|react-router|react-router-dom|@remix-run[\\/]router)[\\/]/.test(id)) {
              return 'react-vendor'
            }
            // ponytail: catch-all — small today (react-query is out, dompurify,
            // date-fns, the font package land here). If a HEAVY dep lands here the
            // 500 kB advisory re-fires on `vendor` itself; that's the signal to
            // give it its own named bucket above.
            return 'vendor'
          },
        },
      },
    },
  }
})
