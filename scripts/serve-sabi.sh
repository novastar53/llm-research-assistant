#!/usr/bin/env bash
# Start the Scientist explorer with the read-only copilot backed by Sabi-Noema on Modal.
#
# Usage:
#   ./scripts/serve-sabi.sh --repo /path/to/experiments [--host 127.0.0.1] [--port 8000]
#
# Loads SABI_URL, SABI_PROXY_KEY, and SABI_PROXY_SECRET from .env in this
# script's trusted installation directory, or from an explicit --env-file.
# .env files in the current working directory and target experiment repository
# are never loaded automatically so an untrusted checkout cannot redirect
# exported credentials. Credentials stay in the backend environment and are
# never printed.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

REPO_PATH=""
MULTI=0
ENV_FILE=""
EXTRA_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)
      [[ $# -ge 2 ]] || { echo "error: --repo requires a path" >&2; exit 2; }
      REPO_PATH="$2"
      shift 2
      ;;
    --repo=*)
      REPO_PATH="${1#*=}"
      shift
      ;;
    --repos|--repos=*)
      MULTI=1
      EXTRA_ARGS+=("$1")
      shift
      ;;
    --env-file)
      [[ $# -ge 2 ]] || { echo "error: --env-file requires a path" >&2; exit 2; }
      ENV_FILE="$2"
      shift 2
      ;;
    *)
      EXTRA_ARGS+=("$1")
      shift
      ;;
  esac
done

if [[ -z "${ENV_FILE}" && -f "${PROJECT_ROOT}/.env" ]]; then
  ENV_FILE="${PROJECT_ROOT}/.env"
fi

ALLOWED_KEY_RE='^(SABI_URL|SABI_MODEL|SABI_PROXY_KEY|SABI_PROXY_SECRET|SCIENTIST_CHAT_[A-Z_]+)$'
DOUBLE_QUOTED_RE='^"([^"]*)"[[:space:]]*(#.*)?$'
SINGLE_QUOTED_RE="^'([^']*)'[[:space:]]*(#.*)?$"

if [[ -n "${ENV_FILE}" ]]; then
  if [[ ! -f "${ENV_FILE}" ]]; then
    echo "error: env file not found: ${ENV_FILE}" >&2
    exit 1
  fi
  # Parse dotenv strictly as data — never source or eval untrusted repository files.
  while IFS= read -r raw_line || [[ -n "${raw_line}" ]]; do
    line="${raw_line%$'\r'}"
    [[ "${line}" =~ ^[[:space:]]*# || "${line}" =~ ^[[:space:]]*$ ]] && continue
    line="${line#export }"
    if [[ ! "${line}" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      echo "error: invalid dotenv line in ${ENV_FILE} (expected KEY=VALUE)" >&2
      exit 1
    fi
    key="${BASH_REMATCH[1]}"
    value="${BASH_REMATCH[2]}"
    if [[ ! "${key}" =~ ${ALLOWED_KEY_RE} ]]; then
      echo "error: unsupported variable '${key}' in ${ENV_FILE}" >&2
      exit 1
    fi
    if [[ "${value}" =~ ${DOUBLE_QUOTED_RE} ]]; then
      value="${BASH_REMATCH[1]}"
    elif [[ "${value}" =~ ${SINGLE_QUOTED_RE} ]]; then
      value="${BASH_REMATCH[1]}"
    else
      value="${value%%#*}"
      value="${value%"${value##*[![:space:]]}"}"
    fi
    if [[ "${value}" == *'`'* || "${value}" == *'$('* || "${value}" == *'${'* ]]; then
      echo "error: shell expansion syntax is not allowed in ${ENV_FILE} (${key})" >&2
      exit 1
    fi
    export "${key}=${value}"
  done < "${ENV_FILE}"
fi

: "${SABI_URL:=https://novastar53--sabi-noema-15-serve.modal.run}"
: "${SABI_MODEL:=sabi-noema-1.5}"

missing=()
for var in SABI_PROXY_KEY SABI_PROXY_SECRET; do
  if [[ -z "${!var:-}" ]]; then
    missing+=("${var}")
  fi
done
if [[ ${#missing[@]} -gt 0 ]]; then
  echo "error: missing required environment variables: ${missing[*]}" >&2
  echo "Set them in a gitignored .env file (or export them) before starting." >&2
  exit 1
fi

if [[ "${SABI_URL}" != https://* ]]; then
  echo "error: SABI_URL must use https://" >&2
  exit 1
fi

export SCIENTIST_CHAT_API_KEY="${SABI_PROXY_KEY}.${SABI_PROXY_SECRET}"
export SCIENTIST_CHAT_ENDPOINT="${SABI_URL%/}/v1"
export SCIENTIST_CHAT_MODEL="${SABI_MODEL}"
export SCIENTIST_CHAT_ALLOW_HOSTED=1
export SCIENTIST_CHAT_TIMEOUT="${SCIENTIST_CHAT_TIMEOUT:-180}"
export SCIENTIST_CHAT_TURN_TIMEOUT="${SCIENTIST_CHAT_TURN_TIMEOUT:-600}"
# Sabi-Noema reasons verbosely; disable thinking for fast tool use by default
# (set SABI_ENABLE_THINKING=1 to enable deep reasoning traces).
export SCIENTIST_CHAT_ENABLE_THINKING="${SCIENTIST_CHAT_ENABLE_THINKING:-${SABI_ENABLE_THINKING:-0}}"
# Sabi-Noema-1.5 serves an 8,192-token context shared between prompt and output.
# Keep the cumulative tool budget ~10k chars below MAX_CONTEXT_CHARS so the system
# prompt, tool schemas, explorer context, and assistant calls do not crowd out
# already-delivered file contents before the final answer.
export SCIENTIST_CHAT_MAX_OUTPUT_TOKENS="${SCIENTIST_CHAT_MAX_OUTPUT_TOKENS:-1024}"
export SCIENTIST_CHAT_MAX_CONTEXT_CHARS="${SCIENTIST_CHAT_MAX_CONTEXT_CHARS:-26000}"
export SCIENTIST_CHAT_MAX_TOOL_CHARS="${SCIENTIST_CHAT_MAX_TOOL_CHARS:-4000}"
export SCIENTIST_CHAT_MAX_TOTAL_TOOL_CHARS="${SCIENTIST_CHAT_MAX_TOTAL_TOOL_CHARS:-16000}"

# Register a local Ollama profile alongside Sabi-Noema for in-GUI switching.
if [[ -z "${SCIENTIST_CHAT_PROFILES:-}" && "${SABI_DISABLE_LOCAL_PROFILE:-0}" != "1" ]]; then
  export SCIENTIST_CHAT_PROFILES="{\"ollama\":{\"label\":\"${LOCAL_CHAT_MODEL:-qwen2.5:3b} (local Ollama)\",\"base_url\":\"http://127.0.0.1:11434/v1\",\"model\":\"${LOCAL_CHAT_MODEL:-qwen2.5:3b}\",\"timeout_seconds\":60,\"max_context_chars\":120000}}"
fi

echo "Starting explorer with Sabi-Noema (${SCIENTIST_CHAT_MODEL}) at ${SCIENTIST_CHAT_ENDPOINT}" >&2

if [[ -z "${SCIENTIST_BIN:-}" ]]; then
  if [[ -x "${PROJECT_ROOT}/.venv/bin/scientist" ]]; then
    SCIENTIST_BIN="${PROJECT_ROOT}/.venv/bin/scientist"
  else
    SCIENTIST_BIN="$(command -v scientist || true)"
  fi
fi
if [[ -z "${SCIENTIST_BIN}" ]]; then
  echo "error: scientist CLI not found; run 'uv sync' in ${PROJECT_ROOT}" >&2
  exit 1
fi

if [[ "$MULTI" == 1 ]]; then
  [[ -z "$REPO_PATH" ]] || { echo "error: choose either --repo or --repos" >&2; exit 2; }
  exec "${SCIENTIST_BIN}" serve --chat --chat-allow-hosted "${EXTRA_ARGS[@]}"
fi
exec "${SCIENTIST_BIN}" --repo "${REPO_PATH:-.}" serve --chat --chat-allow-hosted "${EXTRA_ARGS[@]}"
