#!/usr/bin/env bash
# check.sh — the one quality gate. Runs every linter/type-checker/test the project
# has, for both backend and frontend, and fails on the first problem. This is what a
# CI job (and a pre-push habit) should run. Everything here is already configured;
# nothing new is installed.
#
#   ./scripts/check.sh            # run all gates
#
# Requires: the backend virtualenv (.venv) and frontend node_modules installed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PYTHON:-.venv/bin/python}"

echo "== ruff =="
"$PY" -m ruff check backend/jobscout backend/tests

echo "== mypy =="
"$PY" -m mypy backend/jobscout

echo "== no session/home path markers in tracked files =="
# Ban session-tag prefixes and absolute home paths from committed sources
# (excl. reports/). Patterns are assembled at runtime so the banned literals
# never appear contiguously in this file.
_p1="G"; _p1="${_p1}B-"; _p2="G"; _p2="${_p2}B_"; _p3_seg="(^|/)"; _p3="g"; _p3="${_p3}b/"
_p4="G"; _p4="${_p4}B-jobsearch"; _p5="/"; _p5="${_p5}Users/"
marker_hit=0
while IFS= read -r -d '' f; do
  case "$f" in
    reports/*) continue ;;
    *.png|*.jpg|*.jpeg|*.gif|*.webp|*.ico|*.gz|*.woff|*.woff2) continue ;;
  esac
  [ -f "$f" ] || continue
  if grep -E -q -e "$_p1" -e "$_p2" -e "${_p3_seg}${_p3}" -e "$_p4" -e "$_p5" -- "$f"; then
    echo "forbidden marker in tracked file: $f" >&2
    grep -E -n -e "$_p1" -e "$_p2" -e "${_p3_seg}${_p3}" -e "$_p4" -e "$_p5" -- "$f" >&2 || true
    marker_hit=1
  fi
done < <(git ls-files -z)
if [ "$marker_hit" -ne 0 ]; then
  exit 1
fi

echo "== api-docs drift =="
"$PY" scripts/check_api_docs.py

echo "== pytest =="       # from repo root so sources.yaml (CWD-relative) resolves
"$PY" -m pytest backend/tests -q

echo "== frontend: tsc + vite build =="
# Call the local binaries directly, NOT via `npx`: `npx` in this non-interactive
# subshell (under `set -euo pipefail`) intermittently hangs on its
# package-resolution / update check with no output. The .bin symlinks are always
# present when node_modules is installed.
( cd frontend && ./node_modules/.bin/tsc --noEmit && ./node_modules/.bin/vite build )

echo "== all checks passed =="
