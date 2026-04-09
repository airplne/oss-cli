#!/usr/bin/env bash
set -euo pipefail

MODE="prompt-only"
MODEL="${OLLAMA_MODEL:-gpt-oss:20b}"
OLLAMA_API_URL="${OLLAMA_API_URL:-http://127.0.0.1:11434}"
MODEL_TRANSPORT="${OSS_MODEL_TRANSPORT:-cli}"
REQUEST_LABEL=""
PROMPT_TEXT=""
PROMPT_FILE=""
TASK_FILE=""
RUN_TIMEOUT_SECONDS="${OSS_TIMEOUT_SECONDS:-120}"
CWD_OVERRIDE=""
RUNS_DIR_OVERRIDE=""
REPO_ROOT_OVERRIDE=""
SKIP_MODEL_CALL="false"
JSON_SUMMARY="false"
STATUS_FILE=""
STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
HEARTBEAT_PID=""

declare -a READ_PATHS=()
declare -a COMMANDS=()

usage() {
  cat <<'EOF'
Usage:
  ./ollama-repo-run.sh --mode <prompt-only|repo-read|repo-execution> [options]

Options:
  --mode <mode>             Execution mode.
  --model <model>           Ollama model tag. Default: gpt-oss:20b
  --prompt <text>           Inline task prompt.
  --prompt-file <path>      File containing the task prompt.
  --task-file <path>        Additional task file to append to the prompt.
  --path <repo-relative>    File to snapshot into repo-read / repo-execution context. Repeatable.
  --command <cmd>           Shell command to execute in repo-execution mode. Repeatable.
  --cwd <path>              Working directory for repo-execution commands. Default: current directory.
  --runs-dir <path>         Output root for receipts/transcripts. Default: <repo>/.oss/runs
  --repo-root <path>        Override repo root detection.
  --label <text>            Optional short run label.
  --skip-model              Build receipts/transcript input but skip the Ollama model call.
  --json-summary            Emit a machine-readable JSON summary to stdout.
  --status-file <path>      Optional JSON status output for live parent polling.
  --help                    Show this help.

Examples:
  ./ollama-repo-run.sh \
    --mode prompt-only \
    --prompt "Summarize the difference between prompt-only and repo-execution mode."

  ./ollama-repo-run.sh \
    --mode repo-read \
    --path docs/project-context.md \
    --prompt "Using only the provided file snapshot, list the repo layout bullets."

  ./ollama-repo-run.sh \
    --mode repo-execution \
    --command "pwd" \
    --command "git rev-parse --show-toplevel" \
    --prompt "Report the working directory and repo root from the command receipts only."
EOF
}

log() {
  printf '[oss-ollama] %s\n' "$1"
}

fail() {
  printf '[oss-ollama] ERROR: %s\n' "$1" >&2
  exit 1
}

write_status() {
  [[ -n "$STATUS_FILE" ]] || return 0

  local state="$1"
  local phase="$2"
  local message="$3"
  local current_command_index="${4:-}"
  local current_command="${5:-}"
  local phase_started_at="${6:-$STARTED_AT}"
  local heartbeat_at
  heartbeat_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  mkdir -p "$(dirname "$STATUS_FILE")"

  STATUS_FILE="$STATUS_FILE" \
  STATUS_STATE="$state" \
  STATUS_PHASE="$phase" \
  STATUS_MESSAGE="$message" \
  STATUS_CURRENT_COMMAND_INDEX="$current_command_index" \
  STATUS_CURRENT_COMMAND="$current_command" \
  STATUS_PHASE_STARTED_AT="$phase_started_at" \
  STATUS_HEARTBEAT_AT="$heartbeat_at" \
  MODE="$MODE" \
  MODEL="$MODEL" \
  RUN_DIR="${RUN_DIR:-}" \
  RECEIPT_FILE="${RECEIPT_FILE:-}" \
  node <<'NODE'
const fs = require('fs');

const currentCommandIndex = process.env.STATUS_CURRENT_COMMAND_INDEX
  ? Number(process.env.STATUS_CURRENT_COMMAND_INDEX)
  : null;

const payload = {
  state: process.env.STATUS_STATE,
  phase: process.env.STATUS_PHASE,
  message: process.env.STATUS_MESSAGE,
  mode: process.env.MODE,
  model: process.env.MODEL,
  runDir: process.env.RUN_DIR || null,
  receiptPath: process.env.RECEIPT_FILE || null,
  currentCommandIndex,
  currentCommand: process.env.STATUS_CURRENT_COMMAND || null,
  phaseStartedAt: process.env.STATUS_PHASE_STARTED_AT,
  heartbeatAt: process.env.STATUS_HEARTBEAT_AT,
  updatedAt: new Date().toISOString(),
};

fs.writeFileSync(process.env.STATUS_FILE, JSON.stringify(payload, null, 2) + '\n');
NODE
}

start_status_heartbeat() {
  local child_pid="$1"
  local state="$2"
  local phase="$3"
  local message="$4"
  local current_command_index="${5:-}"
  local current_command="${6:-}"
  local phase_started_at="${7:-$STARTED_AT}"

  [[ -n "$STATUS_FILE" ]] || return 0

  (
    while kill -0 "$child_pid" 2>/dev/null; do
      write_status "$state" "$phase" "$message" "$current_command_index" "$current_command" "$phase_started_at"
      sleep 5
    done
  ) &
  HEARTBEAT_PID="$!"
}

stop_status_heartbeat() {
  if [[ -n "$HEARTBEAT_PID" ]]; then
    kill "$HEARTBEAT_PID" 2>/dev/null || true
    wait "$HEARTBEAT_PID" 2>/dev/null || true
    HEARTBEAT_PID=""
  fi
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || fail "$1 is required but not installed"
}

ensure_ollama_reachable() {
  require_command curl
  if ! curl -fsS "${OLLAMA_API_URL}/api/tags" >/dev/null; then
    fail "Ollama API is unreachable at ${OLLAMA_API_URL}"
  fi
}

strip_ansi_stream() {
  sed -r 's/\x1B\[[0-9;?]*[ -/]*[@-~]//g'
}

snapshot_file() {
  local source_path="$1"
  local relative_path="$2"
  local destination="$3"

  mkdir -p "$(dirname "$destination")"
  cp "$source_path" "$destination"

  SOURCE_PATH="$source_path" SNAPSHOT_PATH="$destination" RELATIVE_PATH="$relative_path" READ_MANIFEST="$READ_MANIFEST" node <<'NODE'
const fs = require('fs');
const crypto = require('crypto');

const sourcePath = process.env.SOURCE_PATH;
const snapshotPath = process.env.SNAPSHOT_PATH;
const relativePath = process.env.RELATIVE_PATH;
const manifestPath = process.env.READ_MANIFEST;
const sha256 = crypto.createHash('sha256').update(fs.readFileSync(sourcePath)).digest('hex');

const entry = {
  requested: relativePath,
  resolved: sourcePath,
  snapshot: snapshotPath,
  sha256,
};

fs.appendFileSync(manifestPath, JSON.stringify(entry) + '\n');
NODE
}

record_command_receipt() {
  local index="$1"
  local command="$2"
  local exit_code="$3"
  local stdout_file="$4"
  local stderr_file="$5"
  local cwd="$6"

  COMMAND_INDEX="$index" COMMAND_TEXT="$command" EXIT_CODE="$exit_code" STDOUT_FILE="$stdout_file" STDERR_FILE="$stderr_file" COMMAND_CWD="$cwd" COMMAND_MANIFEST="$COMMAND_MANIFEST" node <<'NODE'
const fs = require('fs');

const entry = {
  index: Number(process.env.COMMAND_INDEX),
  command: process.env.COMMAND_TEXT,
  exitCode: Number(process.env.EXIT_CODE),
  cwd: process.env.COMMAND_CWD,
  stdout: process.env.STDOUT_FILE,
  stderr: process.env.STDERR_FILE,
};

fs.appendFileSync(process.env.COMMAND_MANIFEST, JSON.stringify(entry) + '\n');
NODE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      MODE="${2:-}"
      shift 2
      ;;
    --model)
      MODEL="${2:-}"
      shift 2
      ;;
    --prompt)
      PROMPT_TEXT="${2:-}"
      shift 2
      ;;
    --prompt-file)
      PROMPT_FILE="${2:-}"
      shift 2
      ;;
    --task-file)
      TASK_FILE="${2:-}"
      shift 2
      ;;
    --path)
      READ_PATHS+=("${2:-}")
      shift 2
      ;;
    --command)
      COMMANDS+=("${2:-}")
      shift 2
      ;;
    --cwd)
      CWD_OVERRIDE="${2:-}"
      shift 2
      ;;
    --runs-dir)
      RUNS_DIR_OVERRIDE="${2:-}"
      shift 2
      ;;
    --repo-root)
      REPO_ROOT_OVERRIDE="${2:-}"
      shift 2
      ;;
    --label)
      REQUEST_LABEL="${2:-}"
      shift 2
      ;;
    --skip-model)
      SKIP_MODEL_CALL="true"
      shift
      ;;
    --json-summary)
      JSON_SUMMARY="true"
      shift
      ;;
    --status-file)
      STATUS_FILE="${2:-}"
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      fail "Unknown argument: $1"
      ;;
  esac
done

case "$MODE" in
  prompt-only|repo-read|repo-execution)
    ;;
  *)
    fail "Unsupported mode: $MODE"
    ;;
esac

case "$MODEL_TRANSPORT" in
  cli|api)
    ;;
  *)
    fail "Unsupported model transport: $MODEL_TRANSPORT"
    ;;
esac

require_command git
require_command node

if [[ "$SKIP_MODEL_CALL" != "true" ]]; then
  require_command ollama
  ensure_ollama_reachable
fi

REPO_ROOT="${REPO_ROOT_OVERRIDE:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
CWD="${CWD_OVERRIDE:-$(pwd)}"
RUNS_DIR="${RUNS_DIR_OVERRIDE:-${REPO_ROOT}/.oss/runs}"

[[ -n "$PROMPT_TEXT" || -n "$PROMPT_FILE" || -n "$TASK_FILE" ]] || fail "Provide --prompt, --prompt-file, or --task-file"
[[ -n "$PROMPT_FILE" && -f "$PROMPT_FILE" ]] && true || [[ -z "$PROMPT_FILE" ]] || fail "--prompt-file not found: $PROMPT_FILE"
[[ -n "$TASK_FILE" && -f "$TASK_FILE" ]] && true || [[ -z "$TASK_FILE" ]] || fail "--task-file not found: $TASK_FILE"

if [[ "$MODE" == "repo-read" && "${#READ_PATHS[@]}" -eq 0 ]]; then
  fail "repo-read mode requires at least one --path"
fi

if [[ "$MODE" == "repo-execution" && "${#COMMANDS[@]}" -eq 0 ]]; then
  fail "repo-execution mode requires at least one --command"
fi

timestamp="$(date +%Y%m%d-%H%M%S-%N)"
slug_label="$(printf '%s' "${REQUEST_LABEL:-$MODE}" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9' '-')"
RUN_DIR="${RUNS_DIR}/${timestamp}-${slug_label}"

mkdir -p "$RUN_DIR"/{request,context,commands,response}

REQUEST_PROMPT_FILE="$RUN_DIR/request/prompt.txt"
MODEL_INPUT_FILE="$RUN_DIR/request/model-input.md"
READ_MANIFEST="$RUN_DIR/context/read-paths.jsonl"
COMMAND_MANIFEST="$RUN_DIR/commands/manifest.jsonl"
RECEIPT_FILE="$RUN_DIR/receipt.json"
TRANSCRIPT_FILE="$RUN_DIR/transcript.md"
RAW_RESPONSE_FILE="$RUN_DIR/response/raw.json"
TEXT_RESPONSE_FILE="$RUN_DIR/response/assistant.txt"
MODEL_ERROR_FILE="$RUN_DIR/response/error.txt"
REPO_METADATA_FILE="$RUN_DIR/context/repo-metadata.txt"
TASK_CONTENT_FILE="$RUN_DIR/request/task-source.txt"

: > "$READ_MANIFEST"
: > "$COMMAND_MANIFEST"

write_status "running" "setup" "Preparing run artifacts."

{
  [[ -n "$PROMPT_TEXT" ]] && printf '%s\n' "$PROMPT_TEXT"
  if [[ -n "$PROMPT_FILE" ]]; then
    printf '\n# Prompt File: %s\n\n' "$PROMPT_FILE"
    cat "$PROMPT_FILE"
  fi
  if [[ -n "$TASK_FILE" ]]; then
    printf '\n# Task File: %s\n\n' "$TASK_FILE"
    cat "$TASK_FILE"
  fi
} > "$TASK_CONTENT_FILE"

cp "$TASK_CONTENT_FILE" "$REQUEST_PROMPT_FILE"

if [[ "$MODE" != "prompt-only" ]]; then
  git_status_output="$(git -C "$REPO_ROOT" status --short 2>/dev/null || true)"
  git_status_lines="$(printf '%s\n' "$git_status_output" | sed '/^$/d' | wc -l | tr -d ' ')"
  {
    printf 'repoRoot=%s\n' "$REPO_ROOT"
    printf 'cwd=%s\n' "$CWD"
    printf 'gitHead=%s\n' "$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || printf 'UNKNOWN')"
    printf 'gitStatusEntries=%s\n' "$git_status_lines"
  } > "$REPO_METADATA_FILE"
fi

if [[ "$MODE" != "prompt-only" ]]; then
  for requested_path in "${READ_PATHS[@]}"; do
    resolved_path="$(realpath "${REPO_ROOT}/${requested_path}")"
    [[ -f "$resolved_path" ]] || fail "--path must point to a file inside the repo: $requested_path"
    case "$resolved_path" in
      "$REPO_ROOT"/*) ;;
      *) fail "--path resolves outside repo root: $requested_path" ;;
    esac
    snapshot_destination="$RUN_DIR/context/files/${requested_path}"
    snapshot_file "$resolved_path" "$requested_path" "$snapshot_destination"
  done
fi

command_count=0
command_failures=0

if [[ "$MODE" == "repo-execution" ]]; then
  command_index=0
  for command_text in "${COMMANDS[@]}"; do
    command_index=$((command_index + 1))
    stdout_file="$RUN_DIR/commands/$(printf '%02d' "$command_index").stdout.txt"
    stderr_file="$RUN_DIR/commands/$(printf '%02d' "$command_index").stderr.txt"
    phase_started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    set +e
    (
      cd "$CWD"
      bash -lc "$command_text"
    ) >"$stdout_file" 2>"$stderr_file" &
    command_pid="$!"
    write_status "running" "command-running" "Running repo-execution command." "$command_index" "$command_text" "$phase_started_at"
    start_status_heartbeat "$command_pid" "running" "command-running" "Running repo-execution command." "$command_index" "$command_text" "$phase_started_at"
    wait "$command_pid"
    exit_code="$?"
    set -e
    stop_status_heartbeat
    write_status "running" "command-finished" "Repo-execution command finished." "$command_index" "$command_text" "$phase_started_at"
    record_command_receipt "$command_index" "$command_text" "$exit_code" "$stdout_file" "$stderr_file" "$CWD"
    command_count=$((command_count + 1))
    if [[ "$exit_code" -ne 0 ]]; then
      command_failures=$((command_failures + 1))
    fi
  done

  [[ -s "$COMMAND_MANIFEST" ]] || fail "repo-execution mode produced no command receipt"
fi

{
  printf '# MODE: %s\n\n' "$(printf '%s' "$MODE" | tr '[:lower:]' '[:upper:]' | tr '-' ' ')"
  case "$MODE" in
    prompt-only)
      printf '> TRUST: Prompt-only mode. No repo access or shell execution was performed by this wrapper.\n\n'
      ;;
    repo-read)
      printf '> TRUST: Repo-read mode. Real repo files were snapshotted into this run, but no shell commands were executed.\n\n'
      ;;
    repo-execution)
      printf '> TRUST: Repo-execution mode. Commands were executed locally by the wrapper and recorded in machine-readable receipts.\n\n'
      ;;
  esac

  printf '## Task\n\n'
  cat "$TASK_CONTENT_FILE"

  if [[ "$MODE" != "prompt-only" ]]; then
    printf '\n## Repo Metadata\n\n'
    cat "$REPO_METADATA_FILE"
  fi

  if [[ "$MODE" != "prompt-only" && -s "$READ_MANIFEST" ]]; then
    printf '\n## Snapshotted Files\n\n'
    while IFS= read -r line; do
      relative_path="$(ENTRY="$line" node -p "JSON.parse(process.env.ENTRY).requested")"
      snapshot_path="$(ENTRY="$line" node -p "JSON.parse(process.env.ENTRY).snapshot")"
      printf '### %s\n\n' "$relative_path"
      printf '```text\n'
      cat "$snapshot_path"
      printf '\n```\n\n'
    done < "$READ_MANIFEST"
  fi

  if [[ "$MODE" == "repo-execution" ]]; then
    printf '\n## Command Receipts\n\n'
    while IFS= read -r line; do
      command_text="$(ENTRY="$line" node -p "JSON.parse(process.env.ENTRY).command")"
      exit_code="$(ENTRY="$line" node -p "JSON.parse(process.env.ENTRY).exitCode")"
      stdout_path="$(ENTRY="$line" node -p "JSON.parse(process.env.ENTRY).stdout")"
      stderr_path="$(ENTRY="$line" node -p "JSON.parse(process.env.ENTRY).stderr")"
      printf '### Command\n\n'
      printf '`%s`\n\n' "$command_text"
      printf 'Exit code: `%s`\n\n' "$exit_code"
      printf 'Stdout:\n\n```text\n'
      sed -n '1,200p' "$stdout_path"
      printf '\n```\n\n'
      if [[ -s "$stderr_path" ]]; then
        printf 'Stderr:\n\n```text\n'
        sed -n '1,200p' "$stderr_path"
        printf '\n```\n\n'
      fi
    done < "$COMMAND_MANIFEST"
  fi

  printf '\n## Response Contract\n\n'
  printf '%s\n' '- Use only the provided artifacts.'
  printf '%s\n' '- Do not claim repo access in prompt-only mode.'
  printf '%s\n' '- Do not claim shell execution unless command receipts are provided.'
  printf '%s\n' '- If evidence is missing, say so explicitly.'
  printf '%s\n' '- Keep the answer short and directly tied to the proof task.'
} > "$MODEL_INPUT_FILE"

MODEL_STATUS="completed"

if [[ "$SKIP_MODEL_CALL" == "true" ]]; then
  MODEL_STATUS="skipped"
  write_status "completed" "model-skipped" "Model call skipped by request."
  printf 'MODEL_CALL_SKIPPED\n' > "$TEXT_RESPONSE_FILE"
else
  if [[ "$MODEL_TRANSPORT" == "api" ]]; then
    MODEL="$MODEL" MODEL_INPUT_FILE="$MODEL_INPUT_FILE" RAW_RESPONSE_FILE="$RAW_RESPONSE_FILE" node <<'NODE'
const fs = require('fs');

const model = process.env.MODEL;
const prompt = fs.readFileSync(process.env.MODEL_INPUT_FILE, 'utf8');
const payload = {
  model,
  prompt,
  stream: false,
  think: false,
  options: {
    temperature: 0,
  },
};

fs.writeFileSync(
  process.env.RAW_RESPONSE_FILE + '.request.json',
  JSON.stringify(payload, null, 2),
);
NODE

    phase_started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    set +e
    curl -fsS \
      --max-time "$RUN_TIMEOUT_SECONDS" \
      -H 'Content-Type: application/json' \
      -d @"${RAW_RESPONSE_FILE}.request.json" \
      "${OLLAMA_API_URL}/api/generate" > "$RAW_RESPONSE_FILE" 2> "$MODEL_ERROR_FILE" &
    curl_pid="$!"
    write_status "running" "model-running" "Waiting on model response via API." "" "" "$phase_started_at"
    start_status_heartbeat "$curl_pid" "running" "model-running" "Waiting on model response via API." "" "" "$phase_started_at"
    wait "$curl_pid"
    curl_exit="$?"
    set -e
    stop_status_heartbeat

    if [[ "$curl_exit" -ne 0 ]]; then
      MODEL_STATUS="failed"
      printf 'MODEL_CALL_FAILED\n' > "$TEXT_RESPONSE_FILE"
    else
      RAW_RESPONSE_FILE="$RAW_RESPONSE_FILE" TEXT_RESPONSE_FILE="$TEXT_RESPONSE_FILE" node <<'NODE'
const fs = require('fs');
const raw = JSON.parse(fs.readFileSync(process.env.RAW_RESPONSE_FILE, 'utf8'));
fs.writeFileSync(process.env.TEXT_RESPONSE_FILE, raw.response || '');
NODE
    fi
  else
    cli_stdout_file="$RUN_DIR/response/ollama-cli.stdout.raw"
    phase_started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    set +e
    timeout "$RUN_TIMEOUT_SECONDS" bash -lc '
      cat "$1" | ollama run --think=false --hidethinking "$2"
    ' _ "$MODEL_INPUT_FILE" "$MODEL" \
      > "$cli_stdout_file" \
      2> "$MODEL_ERROR_FILE" &
    ollama_pid="$!"
    write_status "running" "model-running" "Waiting on model response via CLI." "" "" "$phase_started_at"
    start_status_heartbeat "$ollama_pid" "running" "model-running" "Waiting on model response via CLI." "" "" "$phase_started_at"
    wait "$ollama_pid"
    ollama_exit="$?"
    set -e
    stop_status_heartbeat

    tr -d '\r' < "$cli_stdout_file" | strip_ansi_stream > "$TEXT_RESPONSE_FILE"

    if [[ "$ollama_exit" -ne 0 ]]; then
      MODEL_STATUS="failed"
    elif [[ ! -s "$TEXT_RESPONSE_FILE" ]]; then
      MODEL_STATUS="failed"
      printf 'ollama CLI returned success but no response text was captured\n' > "$MODEL_ERROR_FILE"
    else
      cp "$TEXT_RESPONSE_FILE" "$RAW_RESPONSE_FILE"
    fi

    if [[ "$MODEL_STATUS" == "failed" && ! -s "$TEXT_RESPONSE_FILE" ]]; then
      printf 'MODEL_CALL_FAILED\n' > "$TEXT_RESPONSE_FILE"
    fi
  fi
fi

MODE="$MODE" MODEL="$MODEL" MODEL_TRANSPORT="$MODEL_TRANSPORT" REPO_ROOT="$REPO_ROOT" CWD="$CWD" RECEIPT_FILE="$RECEIPT_FILE" RUN_DIR="$RUN_DIR" TRANSCRIPT_FILE="$TRANSCRIPT_FILE" RAW_RESPONSE_FILE="$RAW_RESPONSE_FILE" TEXT_RESPONSE_FILE="$TEXT_RESPONSE_FILE" READ_MANIFEST="$READ_MANIFEST" COMMAND_MANIFEST="$COMMAND_MANIFEST" REQUEST_PROMPT_FILE="$REQUEST_PROMPT_FILE" MODEL_INPUT_FILE="$MODEL_INPUT_FILE" COMMAND_COUNT="$command_count" COMMAND_FAILURES="$command_failures" RUN_TIMEOUT_SECONDS="$RUN_TIMEOUT_SECONDS" MODEL_STATUS="$MODEL_STATUS" MODEL_ERROR_FILE="$MODEL_ERROR_FILE" STARTED_AT="$STARTED_AT" node <<'NODE'
const fs = require('fs');

const mode = process.env.MODE;
const receipt = {
  mode,
  modeLabel: mode.toUpperCase().replace(/-/g, ' '),
  model: process.env.MODEL,
  modelTransport: process.env.MODEL_TRANSPORT,
  repoRoot: process.env.REPO_ROOT,
  cwd: process.env.CWD,
  runDir: process.env.RUN_DIR,
  promptSource: process.env.REQUEST_PROMPT_FILE,
  modelInput: process.env.MODEL_INPUT_FILE,
  readManifest: fs.existsSync(process.env.READ_MANIFEST) && fs.statSync(process.env.READ_MANIFEST).size > 0
    ? process.env.READ_MANIFEST
    : null,
  commandManifest: fs.existsSync(process.env.COMMAND_MANIFEST) && fs.statSync(process.env.COMMAND_MANIFEST).size > 0
    ? process.env.COMMAND_MANIFEST
    : null,
  responseRaw: process.env.RAW_RESPONSE_FILE,
  responseText: process.env.TEXT_RESPONSE_FILE,
  responseError: fs.existsSync(process.env.MODEL_ERROR_FILE) && fs.statSync(process.env.MODEL_ERROR_FILE).size > 0
    ? process.env.MODEL_ERROR_FILE
    : null,
  statusFile: process.env.STATUS_FILE || null,
  transcript: process.env.TRANSCRIPT_FILE,
  modelStatus: process.env.MODEL_STATUS,
  promptOnly: mode === 'prompt-only',
  repoReadEnabled: mode === 'repo-read' || mode === 'repo-execution',
  repoExecutionEnabled: mode === 'repo-execution',
  executionReceiptExists: mode === 'repo-execution'
    ? fs.existsSync(process.env.COMMAND_MANIFEST) && fs.statSync(process.env.COMMAND_MANIFEST).size > 0
    : false,
  commandCount: Number(process.env.COMMAND_COUNT || '0'),
  commandFailures: Number(process.env.COMMAND_FAILURES || '0'),
  timeoutSeconds: Number(process.env.RUN_TIMEOUT_SECONDS || '0'),
  startedAt: process.env.STARTED_AT,
  createdAt: new Date().toISOString(),
};

fs.writeFileSync(process.env.RECEIPT_FILE, JSON.stringify(receipt, null, 2));
NODE

if [[ "$MODEL_STATUS" == "failed" ]]; then
  write_status "failed" "completed" "Run finished with model failure."
elif [[ "$command_failures" -gt 0 ]]; then
  write_status "failed" "completed" "Run finished with command failure."
else
  write_status "completed" "completed" "Run completed successfully."
fi

{
  printf '# OSS Ollama Run\n\n'
  printf '%s\n' "- Mode: \`$MODE\`"
  printf '%s\n' "- Model: \`$MODEL\`"
  printf '%s\n' "- Receipt: \`$RECEIPT_FILE\`"
  printf '%s\n' "- Transcript dir: \`$RUN_DIR\`"
  printf '%s\n' "- Model status: \`$MODEL_STATUS\`"
  printf '\n## Assistant Response\n\n'
  cat "$TEXT_RESPONSE_FILE"
  if [[ -s "$MODEL_ERROR_FILE" ]]; then
    printf '\n## Model Error\n\n```text\n'
    cat "$MODEL_ERROR_FILE"
    printf '\n```\n'
  fi
  printf '\n'
} > "$TRANSCRIPT_FILE"

FINISHED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

SUMMARY_JSON="$(
  STARTED_AT="$STARTED_AT" FINISHED_AT="$FINISHED_AT" MODE="$MODE" RUN_DIR="$RUN_DIR" RECEIPT_FILE="$RECEIPT_FILE" TRANSCRIPT_FILE="$TRANSCRIPT_FILE" TEXT_RESPONSE_FILE="$TEXT_RESPONSE_FILE" MODEL_STATUS="$MODEL_STATUS" STATUS_FILE="$STATUS_FILE" COMMAND_FAILURES="$command_failures" node <<'NODE'
const fs = require('fs');

const summary = {
  mode: process.env.MODE,
  run_dir: process.env.RUN_DIR,
  receipt_path: process.env.RECEIPT_FILE,
  transcript_path: process.env.TRANSCRIPT_FILE,
  assistant_output_path: process.env.TEXT_RESPONSE_FILE,
  status_path: process.env.STATUS_FILE || null,
  exit_code: process.env.MODEL_STATUS === 'failed' || Number(process.env.COMMAND_FAILURES || '0') > 0 ? 1 : 0,
  model_status: process.env.MODEL_STATUS,
  started_at: process.env.STARTED_AT,
  finished_at: process.env.FINISHED_AT,
};

process.stdout.write(JSON.stringify(summary));
NODE
)"

if [[ "$JSON_SUMMARY" == "true" ]]; then
  printf '%s\n' "$SUMMARY_JSON"
else
  log "mode=${MODE}"
  log "receipt=${RECEIPT_FILE}"
  log "transcript=${TRANSCRIPT_FILE}"
  log "model_status=${MODEL_STATUS}"
  cat "$TEXT_RESPONSE_FILE"
fi

if [[ "$MODEL_STATUS" == "failed" || "$command_failures" -gt 0 ]]; then
  exit 1
fi
