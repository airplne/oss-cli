# REPORT_CODEX_CLEAN_UP_OSS_CLI_WAVE_A_STANDALONE_FOLLOWUPS_2026-03-28

## 1. Outcome

This follow-up cleanup pass was completed as a narrow Wave A hardening PR. No Wave B collaborative-terminal work was started.

The standalone base is cleaner in four important ways:

- runtime repo-root defaults no longer depend on package layout assumptions
- `python -m oss_cli` now works
- Python support claims and CI are aligned on 3.10 and 3.11
- `rich` now has an explicit optional install path instead of being silently absent

## 2. Which Wave A Follow-Up Issues Were Fixed

1. `TOOL_ROOT` latent installed-use footgun
   Removed as a runtime default dependency. `SessionConfig` and `ChatConfig` now use `runtime_repo_root()` so default repo resolution comes from `OSS_REPO_ROOT` or current working directory.
2. Missing `__main__.py`
   Added `src/oss_cli/__main__.py` delegating to the canonical CLI entrypoint.
3. Python version / CI mismatch
   Kept `requires-python = ">=3.10"` and expanded CI to Python 3.10 and 3.11.
4. `rich` install story
   Added optional dependency groups for `rich` and `dev`, while keeping plain fallback behavior.
5. Packaging authority ambiguity
   Documented `pyproject.toml` as primary source of truth and marked `setup.py` as compatibility-only for restricted environments.
6. Monorepo-style diagnostics path
   Moved evidence bundles from `backend/diagnostics/` to `docs/evidence/`.

## 3. What Was Intentionally Deferred

- conversation engine work
- streaming turns
- renderer overhaul
- approval or artifact architecture extraction
- any Wave B refactor beyond preserving clean seams

## 4. Packaging/Runtime Decisions

- Primary packaging authority remains `pyproject.toml`
- `setup.py` is retained only as a compatibility fallback for restricted editable installs
- Runtime repo-root defaults now come from the normal repo-root resolution path, not package install location
- The canonical packaged shell runner remains under `src/oss_cli/scripts/`

## 5. Python Version / CI Decision

Decision: keep Python 3.10 support.

Reason:

- the current code works on Python 3.10
- broadening CI to 3.10 and 3.11 was smaller and lower risk than raising the minimum version

## 6. Dependency/Install Decision For `rich`

Decision: keep `rich` optional.

Reason:

- minimal installs should still work in restricted environments
- recommended installs should surface the richer terminal UX explicitly

Implemented shape:

- base dependency set remains minimal
- optional extras:
  - `rich`
  - `dev`

## 7. Diagnostics/Evidence-Path Decision

Decision: move to `docs/evidence/` now.

Reason:

- it is a standalone-friendly convention
- the move was small and low risk
- it removes the lingering monorepo-style `backend/diagnostics/` naming from the public repo surface

Current locations:

- prior Wave A evidence: `docs/evidence/oss-cli-standalone-wave-a-20260328/`
- follow-up evidence: `docs/evidence/oss-cli-wave-a-followups-20260328/`

## 8. Verification Steps Run

Evidence bundle:

- `docs/evidence/oss-cli-wave-a-followups-20260328/`

Verified:

- `python -m oss_cli --version`
- `oss --version`
- `oss --help`
- `oss-chat --help`
- shell launch with explicit `--repo-root`
- shell launch from inside the target repo without explicit `--repo-root`
- `oss-verify` with explicit repo root
- `oss-verify` from inside the target repo
- destructive-block smoke check
- approval-gating smoke check
- unit tests: `10 passed`

Sandbox limitation captured in evidence:

- `pip install -e .` and `pip install --no-build-isolation -e .` both still failed in this environment because local `wheel` was unavailable
- compatibility install via `python setup.py develop` succeeded and is documented explicitly
- optional `rich` runtime was smoke-tested via a system-site-packages environment where `rich` was available

## 9. Remaining Limitations

- this sandbox could not fully prove `pip install -e .` or `pip install -e ".[rich]"` because local wheel-building support was absent
- `setup.py develop` remains deprecated in the general Python ecosystem, even though it is intentionally retained here as a compatibility fallback
- the shell is still the current standalone Wave A architecture, not the Wave B conversation-first architecture

## 10. Final Verdict

This cleanup wave achieved its purpose. The standalone base is cleaner, less surprising in installed use, more explicit about optional UX dependencies, aligned on Python support, and no less safe. It is a better foundation for starting Wave B without mixing Wave B work into this PR.
