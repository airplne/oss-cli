from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from oss_cli.bootstrap import SRC_ROOT, build_checkout_env


REPO_ROOT = Path(__file__).resolve().parents[1]


def checkout_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    return env


def run_checkout(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "oss.py", *args],
        cwd=REPO_ROOT,
        env=checkout_env(),
        text=True,
        capture_output=True,
    )


def test_checkout_wrapper_bootstraps_src_for_direct_version() -> None:
    completed = run_checkout("--version")
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "0.2.0"


def test_checkout_wrapper_bootstraps_src_for_prompt_subprocess() -> None:
    completed = run_checkout("prompt", "--version")
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert "ModuleNotFoundError" not in output
    assert "No module named 'oss_cli'" not in output
    assert completed.stdout.strip() == "0.2.0"


def test_checkout_wrapper_bootstraps_src_for_run_prp_subprocess() -> None:
    completed = run_checkout("run-prp", "README.md")
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert "ModuleNotFoundError" not in output
    assert "No module named 'oss_cli'" not in output
    assert "PRP not found" not in output


def test_checkout_env_prepends_src_path() -> None:
    env = build_checkout_env({})
    assert env["PYTHONPATH"].split(os.pathsep)[0] == str(SRC_ROOT)
