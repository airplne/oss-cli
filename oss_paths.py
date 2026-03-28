from __future__ import annotations

import os
import re
from pathlib import Path


TOOL_ROOT = Path(__file__).resolve().parent


def resolve_repo_root(raw_path: str | None = None) -> Path:
    candidate = Path(raw_path) if raw_path else Path(os.environ.get("OSS_REPO_ROOT", os.getcwd()))
    return candidate.expanduser().resolve()


def repo_relative_regex(repo_root: Path) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(str(repo_root))}/(.+)$")


def is_within_repo(repo_root: Path, path: Path) -> bool:
    return path == repo_root or repo_root in path.parents
