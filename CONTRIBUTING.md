# Contributing

## Local setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
pip install -e ".[dev]"
```

If you are working in a restricted environment where build isolation cannot fetch tooling, use:

```bash
pip install --no-build-isolation -e .
```

If that is still blocked, use the compatibility fallback:

```bash
python setup.py develop
```

For the richer interactive shell experience during local development:

```bash
pip install -e ".[rich,dev]"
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
python -m oss_cli --version
oss --version
oss --help
oss-verify tests/fixtures/sample-target-repo
```
