from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from oss_cli.paths import artifacts_root, packaged_script_path, resolve_repo_root


def find_read_target(repo_root: Path) -> str:
    git_probe = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if git_probe.returncode == 0:
        for line in git_probe.stdout.splitlines():
            if line.strip():
                return line.strip()
    for path in sorted(repo_root.rglob("*")):
        if path.is_file() and ".oss" not in path.parts:
            return str(path.relative_to(repo_root))
    raise SystemExit("[oss-verify] ERROR: could not find a file to snapshot")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify standalone OSS CLI receipts against a target repo.")
    parser.add_argument("repo_root", nargs="?", help="Target repository root. Defaults to OSS_REPO_ROOT or cwd.")
    args = parser.parse_args()

    repo_root = resolve_repo_root(args.repo_root)
    runner_path = packaged_script_path("ollama-repo-run.sh")
    read_target = find_read_target(repo_root)

    print(f"[oss-verify] target repo: {repo_root}")
    print("[oss-verify] repo-read probe")
    subprocess.run(
        [
            str(runner_path),
            "--mode",
            "repo-read",
            "--repo-root",
            str(repo_root),
            "--label",
            "verify-read",
            "--skip-model",
            "--path",
            read_target,
            "--prompt",
            "This verification run is proving repo-read receipts only.",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        cwd=str(repo_root),
        env=os.environ.copy(),
    )

    print("[oss-verify] repo-execution probe")
    subprocess.run(
        [
            str(runner_path),
            "--mode",
            "repo-execution",
            "--repo-root",
            str(repo_root),
            "--label",
            "verify-exec",
            "--skip-model",
            "--command",
            "pwd",
            "--command",
            "git rev-parse --show-toplevel || pwd",
            "--prompt",
            "This verification run is proving repo-execution receipts only.",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        cwd=str(repo_root),
        env=os.environ.copy(),
    )

    print("[oss-verify] success")
    print(f"[oss-verify] latest artifacts under {artifacts_root(repo_root) / 'runs'}")
    return 0
