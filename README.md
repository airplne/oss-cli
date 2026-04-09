# oss-cli

`oss-cli` is a portable standalone coding-agent CLI that runs against arbitrary local repositories while preserving bounded execution, approval-aware behavior, and auditable artifacts.

This repository is the standalone extraction baseline for OSS CLI v2. The current focus is:

1. standalone installability and portability
2. repo-scoped receipts and artifacts
3. truthful safety enforcement that Wave B can build on

## Guarantees

- Approval modes remain explicit: `read-only`, `on-request`, `workspace-write`, `full-access`
- Destructive commands are blocked rather than silently broadened
- Artifacts stay rooted under the target repo’s `.oss/`
- Prompt-only, repo-read, repo-execution, PRP, and freeform task flows report `completed`, `partial`, `blocked`, or `failed` truthfully
- Session transcripts, command receipts, and file snapshots are preserved

## Install

```bash
git clone https://github.com/airplne/oss-cli.git
cd oss-cli
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Restricted or offline environment fallback:

```bash
pip install --no-build-isolation -e .
```

If build isolation is still unavailable locally, use the compatibility fallback:

```bash
python setup.py develop
```

Recommended install with richer terminal rendering:

```bash
pip install -e ".[rich]"
```

Runtime requirements:

- Python 3.10+
- `git`
- `node`
- `ollama` for live model-backed turns

## Standalone Model

The tool repo and the target repo are intentionally separate.

- Tool repo: the `oss-cli` checkout or installed package
- Target repo: the repository you want OSS CLI to inspect or edit

Repo-root resolution:

- `--repo-root /path/to/repo`
- `OSS_REPO_ROOT=/path/to/repo`
- fallback: current working directory

Artifacts are always written into the target repo:

- `.oss/runs/`
- `.oss/agent-runs/`
- `.oss/sessions/`

## Entrypoints

Primary entrypoint:

```bash
oss --repo-root /path/to/repo
python -m oss_cli --repo-root /path/to/repo
```

Additional installed helpers:

```bash
oss-chat --repo-root /path/to/repo
oss-agent run-task --approval read-only "Review the repo"
oss-verify /path/to/repo
```

Compatibility wrappers remain at the repo root for checkout-based use:

```bash
python3 oss.py --repo-root /path/to/repo
python3 ollama-repo-chat.py --repo-root /path/to/repo
python3 ollama-agent.py run-task --approval read-only "Summarize the repo"
./verify-ollama-repo-connection.sh /path/to/repo
```

From a fresh checkout you can run the CLI directly with `python3 oss.py ...`.
The wrapper bootstraps `src/` for local execution, so you do not need
`pip install -e .` just to exercise checkout-based developer flows.

Fresh checkout smoke commands:

```bash
python3 oss.py --version
python3 oss.py prompt --version
pytest -q
```

## Examples

```bash
oss --repo-root /path/to/repo --version
oss --repo-root /path/to/repo --help
oss --repo-root /path/to/repo
oss --repo-root /path/to/repo docs/runbooks/PRP_FILE.md
oss --repo-root /path/to/repo "Review src and tell me what is still missing"
oss --repo-root /path/to/repo prompt -p "Summarize prompt-only mode."
```

## Verification

Run the standalone verification helper against any local repo:

```bash
oss-verify /path/to/repo
```

Or from a checkout:

```bash
./verify-ollama-repo-connection.sh /path/to/repo
```

This performs receipt-only probes using `--skip-model` and proves that artifacts land under the target repo’s `.oss/runs/`.

## Repo Layout

- `src/oss_cli/`: installable Python package
- `src/oss_cli/scripts/`: packaged runner shell scripts used at runtime
- `tests/`: standalone and safety-critical unit tests
- `docs/runbooks/`: execution reports and operator notes
- `docs/evidence/`: evidence bundles captured during verification

## Packaging Notes

- `pyproject.toml` is the primary packaging source of truth
- `setup.py` is retained only as an offline-compatible fallback for editable installs in restricted environments

## Current Limitations

- Natural-language turns in the shell still route through the current agent/session path rather than a unified conversation engine
- Streaming collaborative turns are Wave B work
- Ollama must be available locally for live prompt-backed flows
