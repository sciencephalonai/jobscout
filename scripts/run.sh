#!/usr/bin/env bash
# run.sh — start JobScout backend (uvicorn, port chosen dynamically — see
# below) and frontend (Vite, :5173 or the next free port Vite finds) for local
# development. Clears any stale uvicorn first to avoid the DuckDB
# single-writer lock crash. Backend logs -> /tmp/jobscout_api.log,
# frontend logs -> /tmp/jobscout_fe.log. Stop with scripts/stop.sh.
set -euo pipefail

# --- Resolve repo root from this script's own location and cd there ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

# --- Prefer the project's isolated virtualenv if present ---
# Keeps the backend off any shared (e.g. anaconda) interpreter. Falls back to
# whatever `uvicorn` is on PATH when no .venv exists.
if [[ -x "${REPO_ROOT}/.venv/bin/uvicorn" ]]; then
  UVICORN="${REPO_ROOT}/.venv/bin/uvicorn"
  PY="${REPO_ROOT}/.venv/bin/python"
  echo "Using project virtualenv: ${REPO_ROOT}/.venv"
else
  UVICORN="uvicorn"
  PY="python3"
  echo "No .venv found — using 'uvicorn' from PATH ($(command -v uvicorn 2>/dev/null || echo 'NOT FOUND'))."
  echo "  Tip: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'"
fi

# --- Backend port: dynamic selection, one source of truth ---
# Prefer 8001 (muscle memory / bookmarked API docs links) but never just fail
# if it's taken — ask the OS for any free ephemeral port instead. An explicit
# JOBSCOUT_API_PORT always wins outright (no availability check — that's the
# caller's own call, e.g. CI pinning a port). Whichever port is chosen gets
# written to frontend/.env.local as VITE_API_PORT, which vite.config.ts reads
# for its proxy target — ONE place decides the port now, instead of this
# script and vite.config.ts each hardcoding their own copy of the number (that
# hand-sync drifting apart is exactly what broke local dev before: this script
# said :8001, vite.config.ts said :8000, and the UI loaded with nothing
# working behind it).
pick_free_port() {
  "${PY}" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'
}

if [[ -n "${JOBSCOUT_API_PORT:-}" ]]; then
  API_PORT="${JOBSCOUT_API_PORT}"
elif lsof -iTCP:8001 -sTCP:LISTEN -n >/dev/null 2>&1; then
  API_PORT="$(pick_free_port)"
  echo "Port 8001 is busy — dynamically picked a free port instead: ${API_PORT}"
else
  API_PORT="8001"
fi
echo "VITE_API_PORT=${API_PORT}" > "${REPO_ROOT}/frontend/.env.local"
API_LOG="/tmp/jobscout_api.log"
FE_LOG="/tmp/jobscout_fe.log"
API_PID_FILE="/tmp/jobscout_api.pid"
FE_PID_FILE="/tmp/jobscout_fe.pid"
API_URL="http://127.0.0.1:${API_PORT}/openapi.json"

# --- PREFLIGHT: .env presence and key sanity (warn, don't hard-fail) ---
if [[ ! -f "${REPO_ROOT}/.env" ]]; then
  echo "ERROR: .env not found at ${REPO_ROOT}/.env (copy .env.example and fill keys)." >&2
  exit 1
fi

check_key() {
  local key="$1"
  # Match KEY=, KEY="", KEY=, or commented/missing -> warn.
  local val
  val="$(grep -E "^[[:space:]]*${key}[[:space:]]*=" "${REPO_ROOT}/.env" 2>/dev/null | tail -n 1 | cut -d= -f2- || true)"
  # Strip surrounding quotes and whitespace.
  val="$(printf '%s' "${val}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")"
  if [[ -z "${val}" ]]; then
    echo "WARNING: ${key} appears unset/empty in .env — related features may not work." >&2
  fi
}
check_key "GOOGLE_API_KEY"    # REQUIRED: embeddings (no fallback exists)
# LLM: DeepSeek OR NVIDIA suffices (auto-fallback both directions).
if ! grep -Eq '^[[:space:]]*(DEEPSEEK_API_KEY|NVIDIA_API_KEY)[[:space:]]*=[[:space:]]*[^[:space:]]' "${REPO_ROOT}/.env"; then
  echo "WARNING: neither DEEPSEEK_API_KEY nor NVIDIA_API_KEY is set — enrichment/deep-match/resume parsing disabled." >&2
fi
check_key "ADZUNA_APP_ID"

# --- Clear stale backend processes to release the DuckDB write lock ---
echo "Clearing any stale 'uvicorn backend.jobscout' processes..."
pkill -f "uvicorn backend.jobscout" || true
sleep 1

# Belt-and-suspenders: a name-pattern pkill can miss a process whose visible
# command line doesn't literally contain "uvicorn" (observed repeatedly — an
# orphaned worker surviving a machine sleep/reload shows up as a bare
# interpreter path with no matching argv string, and pkill -f silently skips
# it, leaving DuckDB's single-writer lock held with nothing listening on the
# port to explain why). Kill whoever actually holds the DB file lock instead —
# that's unambiguous regardless of how the process's argv got rewritten.
DB_FILE="${REPO_ROOT}/jobscout.duckdb"
if [[ -f "${DB_FILE}" ]]; then
  # lsof -t can print MULTIPLE newline-separated PIDs (a second process with
  # the file open too) — quoting that whole blob as one `kill` argument fails
  # silently (kill errors on the malformed multi-line "PID", swallowed by
  # `|| true` below), leaving the real orphaned holder uncleared. Iterate
  # unquoted so the shell word-splits it into separate PIDs.
  # Also verify each PID is actually a python/uvicorn process before killing
  # it — lsof reports WHOEVER has the file open (a duckdb CLI session, a
  # backup job), and killing an unrelated process on someone's machine on
  # the strength of "it happened to have this file open" is a worse outcome
  # than leaving a genuine stale lock for the user to clear by hand.
  for LOCK_PID in $(lsof -t "${DB_FILE}" 2>/dev/null || true); do
    LOCK_CMD="$(ps -p "${LOCK_PID}" -o comm= 2>/dev/null || true)"
    if [[ "${LOCK_CMD}" == *python* || "${LOCK_CMD}" == *uvicorn* ]]; then
      echo "Clearing stale DuckDB lock holder (PID ${LOCK_PID}, ${LOCK_CMD})..."
      kill "${LOCK_PID}" 2>/dev/null || true
    else
      echo "DuckDB lock held by PID ${LOCK_PID} (${LOCK_CMD:-unknown}) — not a python/uvicorn process, leaving it alone."
    fi
  done
  sleep 1
fi

# --- Start the backend (must run from repo root: loads sources.yaml etc.) ---
echo "Starting backend (uvicorn) -> ${API_LOG}"
: > "${API_LOG}"
"${UVICORN}" backend.jobscout.api.main:app --host 127.0.0.1 --port "${API_PORT}" \
  >> "${API_LOG}" 2>&1 &
API_PID=$!
echo "${API_PID}" > "${API_PID_FILE}"

# --- Poll until the backend answers 200 on /openapi.json (timeout ~20s) ---
echo -n "Waiting for backend on ${API_URL} "
backend_up=0
for _ in $(seq 1 40); do
  code="$(curl -s -o /dev/null -w '%{http_code}' "${API_URL}" 2>/dev/null || true)"
  if [[ "${code}" == "200" ]]; then
    backend_up=1
    echo "OK"
    break
  fi
  # Bail early if the backend process already died.
  if ! kill -0 "${API_PID}" 2>/dev/null; then
    echo "FAILED (process exited)"
    break
  fi
  echo -n "."
  sleep 0.5
done

if [[ "${backend_up}" -ne 1 ]]; then
  echo "ERROR: backend did not become healthy within ~20s." >&2
  echo "----- last 20 lines of ${API_LOG} -----" >&2
  tail -n 20 "${API_LOG}" >&2 || true
  echo "---------------------------------------" >&2
  exit 1
fi

# --- Start the frontend (Vite dev server; proxies /api -> ${API_PORT} via
# frontend/.env.local, written above) ---
echo "Starting frontend (npm run dev) -> ${FE_LOG}"
: > "${FE_LOG}"
(
  cd "${REPO_ROOT}/frontend" && npm run dev
) >> "${FE_LOG}" 2>&1 &
FE_PID=$!
echo "${FE_PID}" > "${FE_PID_FILE}"

# --- Summary ---
cat <<EOF

JobScout is starting up.

  Frontend : http://localhost:5173  (Vite bumps to 5174/5175/... on its own if busy — check ${FE_LOG} for the actual URL it printed)
  API docs : http://localhost:${API_PORT}/docs

  Backend log  : ${API_LOG}  (PID $(cat "${API_PID_FILE}" 2>/dev/null || echo '?'))
  Frontend log : ${FE_LOG}  (PID $(cat "${FE_PID_FILE}" 2>/dev/null || echo '?'))

  Check health : scripts/health.sh
  Stop both    : scripts/stop.sh

Note: the frontend may take a few seconds more to compile — tail ${FE_LOG} if needed.
EOF
