from __future__ import annotations

import os
import re
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parent
PACKAGE_SCRIPT_ROOT = PACKAGE_ROOT / "scripts"


def resolve_repo_root(raw_path: str | None = None) -> Path:
    candidate = Path(raw_path) if raw_path else Path(os.environ.get("OSS_REPO_ROOT", os.getcwd()))
    return candidate.expanduser().resolve()


def runtime_repo_root() -> Path:
    return resolve_repo_root()


def repo_relative_regex(repo_root: Path) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(str(repo_root))}/(.+)$")


def is_within_repo(repo_root: Path, path: Path) -> bool:
    return path == repo_root or repo_root in path.parents


def artifacts_root(repo_root: Path) -> Path:
    return repo_root / ".oss"


def packaged_script_path(script_name: str) -> Path:
    return PACKAGE_SCRIPT_ROOT / script_name
