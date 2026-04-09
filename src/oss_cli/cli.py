#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

from oss_cli import __version__
from oss_cli.bootstrap import build_checkout_env, module_argv
from oss_cli.paths import resolve_repo_root
from oss_cli.session import OSSSessionController, SessionConfig

APP_VERSION = __version__
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "gpt-oss:20b")
DEFAULT_TIMEOUT = int(os.environ.get("OSS_TIMEOUT_SECONDS", "420"))
ALL_APPROVALS = ("read-only", "on-request", "workspace-write", "full-access")


@dataclass
class OSSConfig:
    approval: str
    model: str
    timeout: int
    plain: bool
    auto_yes: bool
    repo_root: Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Standalone OSS CLI. Agent-first by default, with explicit prompt-only compatibility mode.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """\
            Examples:
              python3 oss.py
              python3 oss.py --repo-root /path/to/repo
              python3 oss.py docs/runbooks/PRP_FILE.md
              python3 oss.py run-prp docs/runbooks/PRP_FILE.md
              python3 oss.py "Review src and tell me what is still missing"
              python3 oss.py prompt -p "Summarize prompt-only mode."
            """
        ),
    )
    parser.add_argument("target", nargs="?", help="Subcommand, PRP path, or natural agent request.")
    parser.add_argument("target_args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    parser.add_argument("--approval", choices=ALL_APPROVALS, default="read-only", help="Approval mode for agent execution.")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Model tag to use. Default: {DEFAULT_MODEL}")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"Timeout seconds. Default: {DEFAULT_TIMEOUT}")
    parser.add_argument("--repo-root", help="Target repository root. Default: current working directory or OSS_REPO_ROOT.")
    parser.add_argument("--plain", action="store_true", help="Reduce decorative output.")
    parser.add_argument("--yes", action="store_true", help="Pass through auto-confirmation for explicit prompt-mode actions.")
    parser.add_argument("--version", action="store_true", help="Show CLI version and exit.")
    return parser


def print_banner(config: OSSConfig) -> None:
    print("OSS CLI")
    print(f"mode=agent approval={config.approval} repo={config.repo_root}")
    if config.approval == "read-only":
        trust_line = "trust=agent may inspect repo and run only read-only actions"
    elif config.approval == "on-request":
        trust_line = "trust=agent may inspect repo freely and stops before mutating actions"
    elif config.approval == "workspace-write":
        trust_line = "trust=agent may edit repo files and run non-destructive local commands with receipts"
    else:
        trust_line = "trust=agent may edit allowed local files and run non-destructive local commands without per-step prompts"
    print(trust_line)
    print("examples:")
    print("  Execute docs/runbooks/PRP_FILE.md")
    print("  Review src and tell me what is still missing")
    print("  /approval")
    print("  /prompt Reply with exactly: OK")
    print("  /quit")


def normalize_prp_path(repo_root: Path, raw_path: str) -> Path | None:
    candidate = Path(raw_path)
    resolved = candidate.resolve() if candidate.is_absolute() else (repo_root / candidate).resolve()
    if not resolved.exists() or not resolved.is_file() or resolved.suffix != ".md":
        return None
    return resolved


def find_prp_target(repo_root: Path, raw_request: str) -> Path | None:
    stripped = raw_request.strip().strip("\"'")
    direct = normalize_prp_path(repo_root, stripped)
    if direct is not None:
        return direct
    try:
        tokens = shlex.split(raw_request)
    except ValueError:
        tokens = raw_request.split()
    for token in tokens:
        candidate = normalize_prp_path(repo_root, token.strip("\"'"))
        if candidate is not None:
            return candidate
    return None


def run_agent_prp(config: OSSConfig, prp_path: Path) -> int:
    argv = module_argv(
        "oss_cli.agent",
        "run-prp",
        str(prp_path),
        "--approval",
        config.approval,
        "--model",
        config.model,
        "--timeout",
        str(config.timeout),
        "--repo-root",
        str(config.repo_root),
    )
    if config.plain:
        argv.append("--plain")
    return subprocess.run(argv, cwd=str(config.repo_root), env=build_checkout_env(), check=False).returncode


def run_agent_task(config: OSSConfig, task_request: str) -> int:
    argv = module_argv(
        "oss_cli.agent",
        "run-task",
        task_request,
        "--approval",
        config.approval,
        "--model",
        config.model,
        "--timeout",
        str(config.timeout),
        "--repo-root",
        str(config.repo_root),
    )
    if config.plain:
        argv.append("--plain")
    return subprocess.run(argv, cwd=str(config.repo_root), env=build_checkout_env(), check=False).returncode


def run_prompt_compat(config: OSSConfig, forwarded_args: list[str]) -> int:
    argv = module_argv("oss_cli.chat", "--repo-root", str(config.repo_root))
    if config.plain:
        argv.append("--plain")
    if config.auto_yes:
        argv.append("--yes")
    if config.model != DEFAULT_MODEL:
        argv.extend(["--model", config.model])
    if config.timeout != DEFAULT_TIMEOUT:
        argv.extend(["--timeout", str(config.timeout)])
    argv.extend(forwarded_args)
    return subprocess.run(argv, cwd=str(config.repo_root), env=build_checkout_env(), check=False).returncode


def handle_agent_request(config: OSSConfig, raw_request: str) -> int:
    prp_path = find_prp_target(config.repo_root, raw_request)
    if prp_path is not None:
        print(f"routing=run-prp prp={prp_path}")
        return run_agent_prp(config, prp_path)
    print(f"routing=run-task task={raw_request}")
    return run_agent_task(config, raw_request)


def prompt_loop(config: OSSConfig) -> int:
    session = OSSSessionController(
        SessionConfig(
            approval=config.approval,
            model=config.model,
            timeout=config.timeout,
            plain=config.plain,
            auto_yes=config.auto_yes,
            repo_root=config.repo_root,
        )
    )
    return session.loop()


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.version:
        print(APP_VERSION)
        return 0

    repo_root = resolve_repo_root(args.repo_root)
    config = OSSConfig(
        approval=args.approval,
        model=args.model,
        timeout=args.timeout,
        plain=args.plain,
        auto_yes=args.yes,
        repo_root=repo_root,
    )

    if args.target == "run-prp":
        if not args.target_args:
            print("run-prp requires a PRP path", file=sys.stderr)
            return 2
        prp_path = normalize_prp_path(repo_root, args.target_args[0])
        if prp_path is None:
            print(f"PRP not found: {args.target_args[0]}", file=sys.stderr)
            return 1
        return run_agent_prp(config, prp_path)

    if args.target == "prompt":
        return run_prompt_compat(config, args.target_args)

    if args.target:
        request = " ".join([args.target, *args.target_args]).strip()
        return handle_agent_request(config, request)

    if not sys.stdin.isatty():
        request = sys.stdin.read().strip()
        if not request:
            return 0
        return handle_agent_request(config, request)

    return prompt_loop(config)


if __name__ == "__main__":
    raise SystemExit(main())
