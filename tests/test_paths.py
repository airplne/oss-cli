from __future__ import annotations

from pathlib import Path

from oss_cli.paths import artifacts_root, is_within_repo, resolve_repo_root


def test_resolve_repo_root_prefers_argument(tmp_path: Path) -> None:
    target = tmp_path / "repo"
    target.mkdir()
    assert resolve_repo_root(str(target)) == target.resolve()


def test_artifacts_root_stays_under_target_repo(tmp_path: Path) -> None:
    repo_root = tmp_path / "target"
    repo_root.mkdir()
    assert artifacts_root(repo_root) == repo_root / ".oss"


def test_is_within_repo_handles_nested_paths(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    nested = repo_root / "src" / "app.py"
    nested.parent.mkdir(parents=True)
    nested.write_text("print('ok')\n", encoding="utf-8")
    assert is_within_repo(repo_root, nested)
    assert not is_within_repo(repo_root, tmp_path / "other.txt")
