#!/usr/bin/env bash
# OpenJocasta Fedora Linux launcher
# Starts Ollama (if not running), the backend API server via .venv/bin/python,
# and the Vite frontend HUD cleanly on localhost.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"

VENV_PYTHON="${REPO_ROOT}/.venv/bin/python"
JOCASTA_CLI="${REPO_ROOT}/.venv/bin/jocasta"
FRONTEND_DIR="${REPO_ROOT}/frontend"
STATE_DIR="${HOME}/.openjarvis"

JOCASTA_HOST="${JOCASTA_HOST:-127.0.0.1}"
JOCASTA_PORT="${JOCASTA_PORT:-8000}"
JOCASTA_HUD_PORT="${JOCASTA_HUD_PORT:-5173}"
OLLAMA_HOST="${OLLAMA_HOST:-http://127.0.0.1:11434}"

OPEN_BROWSER=0
for arg in "$@"; do
  case "$arg" in
    --open)
      OPEN_BROWSER=1
      ;;
    -h|--help)
      cat <<EOF
Usage: $(basename "$0") [--open]

Starts OpenJocasta on Linux:
  1. Ensures Ollama is running (starts 'ollama serve' if installed and stopped)
  2. Launches the backend API server via .venv/bin/python (${JOCASTA_HOST}:${JOCASTA_PORT})
  3. Launches the frontend HUD via Vite (127.0.0.1:${JOCASTA_HUD_PORT})

Options:
  --open      Open the HUD URL in the default browser once ready
  -h, --help  Show this help message
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

if [[ ! -x "${VENV_PYTHON}" ]]; then
  echo "Error: Python virtualenv not found at ${VENV_PYTHON}" >&2
  echo "Run: cd \"${REPO_ROOT}\" && uv sync --python 3.12 --extra server --extra desktop --extra dev" >&2
  exit 1
fi

if [[ ! -f "${JOCASTA_CLI}" ]]; then
  echo "Error: CLI entrypoint not found at ${JOCASTA_CLI}" >&2
  echo "Run: cd \"${REPO_ROOT}\" && uv sync --python 3.12 --extra server --extra desktop --extra dev" >&2
  exit 1
fi

if [[ ! -d "${FRONTEND_DIR}/node_modules" ]]; then
  echo "Error: Frontend dependencies not installed in ${FRONTEND_DIR}/node_modules" >&2
  echo "Run: cd \"${FRONTEND_DIR}\" && npm install --engine-strict=false" >&2
  exit 1
fi

mkdir -p "${STATE_DIR}"

# Load optional user keys file without printing secrets
if [[ -f "${STATE_DIR}/cloud-keys.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${STATE_DIR}/cloud-keys.env"
  set +a
fi

OLLAMA_PID=""
BACKEND_PID=""
FRONTEND_PID=""

cleanup() {
  local exit_code=$?
  trap - EXIT INT TERM

  if [[ -n "${FRONTEND_PID}" ]] && kill -0 "${FRONTEND_PID}" 2>/dev/null; then
    kill "${FRONTEND_PID}" 2>/dev/null || true
    wait "${FRONTEND_PID}" 2>/dev/null || true
  fi

  if [[ -n "${BACKEND_PID}" ]] && kill -0 "${BACKEND_PID}" 2>/dev/null; then
    kill "${BACKEND_PID}" 2>/dev/null || true
    wait "${BACKEND_PID}" 2>/dev/null || true
  fi

  if [[ -n "${OLLAMA_PID}" ]] && kill -0 "${OLLAMA_PID}" 2>/dev/null; then
    kill "${OLLAMA_PID}" 2>/dev/null || true
    wait "${OLLAMA_PID}" 2>/dev/null || true
  fi

  exit "${exit_code}"
}
trap cleanup EXIT INT TERM

# 1. Start Ollama if not already running
if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 2 "${OLLAMA_HOST}/api/tags" >/dev/null 2>&1; then
  echo "[OpenJocasta] Ollama is already running at ${OLLAMA_HOST}"
elif command -v ollama >/dev/null 2>&1; then
  echo "[OpenJocasta] Starting Ollama (logs: ${STATE_DIR}/ollama.log)..."
  ollama serve >>"${STATE_DIR}/ollama.log" 2>&1 &
  OLLAMA_PID=$!
  for _ in $(seq 1 30); do
    if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 1 "${OLLAMA_HOST}/api/tags" >/dev/null 2>&1; then
      echo "[OpenJocasta] Ollama ready at ${OLLAMA_HOST}"
      break
    fi
    if ! kill -0 "${OLLAMA_PID}" 2>/dev/null; then
      echo "[OpenJocasta] Warning: Ollama exited early; check ${STATE_DIR}/ollama.log" >&2
      OLLAMA_PID=""
      break
    fi
    sleep 0.5
  done
else
  echo "[OpenJocasta] Warning: 'ollama' not found on PATH; continuing without local Ollama." >&2
fi

# 2. Launch backend API server via .venv/bin/python
echo "[OpenJocasta] Starting backend API server on http://${JOCASTA_HOST}:${JOCASTA_PORT}..."
"${VENV_PYTHON}" "${JOCASTA_CLI}" serve --host "${JOCASTA_HOST}" --port "${JOCASTA_PORT}" &
BACKEND_PID=$!

for _ in $(seq 1 40); do
  if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 1 "http://${JOCASTA_HOST}:${JOCASTA_PORT}/health" >/dev/null 2>&1; then
    echo "[OpenJocasta] Backend API server is healthy."
    break
  fi
  if ! kill -0 "${BACKEND_PID}" 2>/dev/null; then
    echo "[OpenJocasta] Error: Backend API server exited unexpectedly." >&2
    exit 1
  fi
  sleep 0.5
done

# 3. Launch frontend HUD via Vite
HUD_URL="http://127.0.0.1:${JOCASTA_HUD_PORT}/jocasta"
echo "[OpenJocasta] Starting frontend HUD at ${HUD_URL}..."
(
  cd "${FRONTEND_DIR}"
  OPENJARVIS_VITE_PROXY_TARGET="http://${JOCASTA_HOST}:${JOCASTA_PORT}" \
    ./node_modules/.bin/vite --host 127.0.0.1 --port "${JOCASTA_HUD_PORT}"
) &
FRONTEND_PID=$!

if [[ "${OPEN_BROWSER}" -eq 1 ]] && command -v xdg-open >/dev/null 2>&1; then
  sleep 2
  xdg-open "${HUD_URL}" >/dev/null 2>&1 || true
fi

echo "[OpenJocasta] Running. HUD: ${HUD_URL} | API: http://${JOCASTA_HOST}:${JOCASTA_PORT}"
echo "[OpenJocasta] Press Ctrl+C to stop."

wait -n "${BACKEND_PID}" "${FRONTEND_PID}"
