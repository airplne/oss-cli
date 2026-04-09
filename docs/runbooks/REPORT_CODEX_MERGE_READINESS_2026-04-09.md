# Codex Merge Readiness Review

Date: 2026-04-09

Branch reviewed: `codex/wave-a-standalone-2026-03-28`

Commit reviewed: `2c53866e41c4a790cae7c5ec83d3c5e76f97f03f`

Verdict: `Not ready to merge`

## Scope

This review re-synced the branch from `origin`, verified the real branch state, and checked whether the previously reported checkout/bootstrap fixes were actually present in the branch.

## Branch State

The branch does match the reviewed `src/oss_cli` refactor target:

- package code lives under `src/oss_cli/`
- checkout wrappers exist at the repo root
- child flows launch `python -m oss_cli.*`

The reviewed follow-up fixes are not fully present in the real branch state.

## Findings

### 1. Checkout wrapper is only partially fixed

`oss.py` prepends `<repo>/src` to `sys.path`, which is enough for:

```bash
python3 oss.py --version
```

But child subprocesses launched from:

- `src/oss_cli/cli.py`
- `src/oss_cli/session.py`

still invoke `python -m oss_cli.*` without propagating checkout-safe import state. Fresh-checkout flows that fork into child module execution still fail with `ModuleNotFoundError`.

### 2. Fresh-checkout tests still fail

`pytest -q` from the repo root still fails during collection because there is no test bootstrap for the `src/` layout.

Missing items:

- `tests/conftest.py` or equivalent `src/` bootstrap
- regression coverage for checkout entrypoint behavior

### 3. README examples are still wrong

The README still shows:

```bash
oss-agent run-task "Review the repo"
python3 ollama-agent.py run-task "Summarize the repo"
```

But `src/oss_cli/agent.py` still requires `--approval` for both `run-task` and `run-prp`.

### 4. CI still hides the regression

The workflow still installs the package before running tests. That validates the installed-package path, but not the documented fresh-checkout path. There is no pre-install smoke step for:

```bash
python3 oss.py --version
python3 oss.py prompt --version
pytest -q
```

## Verification

### Passed

```bash
python3 oss.py --version
```

Output:

```text
0.2.0
```

### Failed

```bash
python3 oss.py prompt --version
```

Failure:

```text
/usr/bin/python3: Error while finding module specification for 'oss_cli.chat' (ModuleNotFoundError: No module named 'oss_cli')
```

```bash
python3 oss.py run-prp README.md
```

Failure:

```text
/usr/bin/python3: Error while finding module specification for 'oss_cli.agent' (ModuleNotFoundError: No module named 'oss_cli')
```

```bash
pytest -q
```

Failure:

```text
ModuleNotFoundError: No module named 'oss_cli'
```

```bash
python3 -m oss_cli --version
```

Failure in fresh-checkout context:

```text
/usr/bin/python3: No module named oss_cli
```

## Smallest Required Changes Before Merge

1. Add shared or equivalent checkout bootstrap for child `python -m oss_cli.*` subprocesses in `src/oss_cli/cli.py` and `src/oss_cli/session.py`.
2. Add test bootstrap for the `src/` layout so `pytest -q` works from a fresh checkout.
3. Add regression tests that exercise checkout entrypoint behavior.
4. Fix README examples to include required `--approval`, unless CLI behavior is changed to make the current examples valid.
5. Add pre-install fresh-checkout smoke coverage in CI.
