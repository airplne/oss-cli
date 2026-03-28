from __future__ import annotations

from oss_cli.safety import classify_command


def test_destructive_command_is_blocked() -> None:
    assert classify_command("rm -rf build") == "destructive"


def test_read_only_command_is_detected() -> None:
    assert classify_command("git status --short") == "read-only"
    assert classify_command("pwd") == "read-only"


def test_unknown_command_defaults_to_mutating() -> None:
    assert classify_command("python3 manage.py migrate") == "mutating"
