import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// Function form (not a plain object) so we can read env before building the
// config. `scripts/run.sh` is the ONE place that decides the backend's port —
// it dynamically picks a free one (preferring 8001, falling back to whatever
// the OS hands out if that's taken) and writes it to `frontend/.env.local`
// (gitignored, dev-machine-local) as `VITE_API_PORT`. This file just reads
// that — it never hand-syncs a second copy of the port number again. That
// hand-sync is exactly what broke local dev before: this file said `:8000`,
// run.sh said `:8001`, and nobody noticed until the UI loaded with nothing
// working behind it. Falls back to 8001 for a bare `npm run dev` without
// run.sh (matches run.sh's own default when the port isn't busy).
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
