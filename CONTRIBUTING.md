# Contributing

## Local setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
pip install pytest
```

## Development rules

- Keep artifacts rooted in the target repo, never in the tool repo unless the tool repo is the target
- Do not weaken approval behavior or destructive-command blocking
- Prefer additive refactors that preserve current CLI behavior while improving module seams for Wave B
- Add tests for repo-root handling, artifact-root handling, and command-safety classification when behavior changes

## Verification

```bash
pytest
python3 -m compileall src oss.py ollama-agent.py ollama-repo-chat.py
oss --version
oss --help
oss-verify tests/fixtures/sample-target-repo
```
