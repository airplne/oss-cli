#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_REPO="${1:-${OSS_REPO_ROOT:-$(pwd)}}"
TARGET_REPO="$(cd "$TARGET_REPO" && pwd)"
READ_TARGET="$(git -C "$TARGET_REPO" ls-files 2>/dev/null | head -n 1 || true)"
if [[ -z "$READ_TARGET" ]]; then
  READ_TARGET="$(find "$TARGET_REPO" -maxdepth 2 -type f | head -n 1 | sed "s#^$TARGET_REPO/##")"
fi
[[ -n "$READ_TARGET" ]] || { printf '[oss-verify] ERROR: could not find a file to snapshot\n' >&2; exit 1; }

cd "$TARGET_REPO"

printf '[oss-verify] target repo: %s\n' "$TARGET_REPO"
printf '[oss-verify] repo-read probe\n'
"$SCRIPT_DIR/ollama-repo-run.sh" \
  --mode repo-read \
  --repo-root "$TARGET_REPO" \
  --label verify-read \
  --skip-model \
  --path "$READ_TARGET" \
  --prompt "This verification run is proving repo-read receipts only." >/tmp/oss-verify-read.out

printf '[oss-verify] repo-execution probe\n'
"$SCRIPT_DIR/ollama-repo-run.sh" \
  --mode repo-execution \
  --repo-root "$TARGET_REPO" \
  --label verify-exec \
  --skip-model \
  --command "pwd" \
  --command "git rev-parse --show-toplevel || pwd" \
  --prompt "This verification run is proving repo-execution receipts only." >/tmp/oss-verify-exec.out

printf '[oss-verify] success\n'
printf '[oss-verify] latest artifacts under %s/.oss/runs\n' "$TARGET_REPO"
