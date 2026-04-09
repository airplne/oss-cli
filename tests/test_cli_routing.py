from __future__ import annotations

from pathlib import Path

from oss_cli.cli import find_prp_target


def test_find_prp_target_detects_direct_markdown_path(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    prp = repo_root / "docs" / "runbooks" / "task.md"
    prp.parent.mkdir(parents=True)
    prp.write_text("# PRP\n", encoding="utf-8")
    assert find_prp_target(repo_root, "docs/runbooks/task.md") == prp.resolve()


def test_find_prp_target_scans_tokenized_request(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    prp = repo_root / "docs" / "runbooks" / "task.md"
    prp.parent.mkdir(parents=True)
    prp.write_text("# PRP\n", encoding="utf-8")
    request = 'please execute "docs/runbooks/task.md" for me'
    assert find_prp_target(repo_root, request) == prp.resolve()
