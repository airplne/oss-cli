# oss-cli

Standalone bounded local OSS + Ollama CLI.

`oss-cli` is extracted from the CatalogBridge OSS tooling and is intended to run against arbitrary local repositories instead of being hard-wired to `cb-mono`.

## What it includes

- agent-first main CLI
- persistent interactive shell
- prompt/read/exec compatibility utilities
- bounded freeform task handling
- PRP execution
- receipts, summaries, and artifacts under `.oss/`
- approval modes:
  - `read-only`
  - `on-request`
  - `workspace-write`
  - `full-access`
- truthful `completed` / `partial` / `blocked` / `failed` outcomes

## Install

```bash
git clone https://github.com/airplne/oss-cli.git
cd oss-cli
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Dependencies:

- Python 3.11+
- `node`
- `git`
- `ollama`

## Target repo model

The tool repo and the target repo are separate.

- tool repo: this `oss-cli` checkout
- target repo: the repository you want OSS to inspect or edit

By default, the target repo is the current working directory.
You can override it with:

- `--repo-root /path/to/repo`
- `OSS_REPO_ROOT=/path/to/repo`

## Main CLI

From inside the target repo:

```bash
python3 /path/to/oss-cli/oss.py
```

Or with the installed entrypoint:

```bash
oss --repo-root /path/to/repo
```

Examples:

```bash
oss --repo-root /path/to/repo
oss --repo-root /path/to/repo docs/runbooks/PRP_FILE.md
oss --repo-root /path/to/repo "Review src and tell me what is still missing"
oss --repo-root /path/to/repo prompt -p "Summarize prompt-only mode."
```

## Verification helper

Run receipt-only verification against a target repo:

```bash
./verify-ollama-repo-connection.sh /path/to/repo
```

## Artifacts

All receipts and session data are written into the target repo:

- `.oss/runs/...`
- `.oss/agent-runs/...`
- `.oss/sessions/...`

## Safety posture

This is a bounded local tool, not an unbounded autonomous agent.

- no silent approval broadening
- no silent destructive commands
- blocked/manual/higher-capability work stays blocked or partial
- child failures remain truthful
