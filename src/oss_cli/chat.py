#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import textwrap
import urllib.error
import urllib.request
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.prompt import Confirm, Prompt
    from rich.table import Table
except ImportError:
    class Console:  # type: ignore[override]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def print(self, value: Any) -> None:
            print(value)

        def status(self, *args: Any, **kwargs: Any):
            return nullcontext()

    class Panel(str):  # type: ignore[override]
        def __new__(cls, renderable: Any, title: str | None = None, expand: bool | None = None):
            prefix = f"[{title}]\n" if title else ""
            return str.__new__(cls, f"{prefix}{renderable}")

    class Table:  # type: ignore[override]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.rows: list[tuple[Any, ...]] = []

        def add_column(self, *args: Any, **kwargs: Any) -> None:
            return None

        def add_row(self, *args: Any) -> None:
            self.rows.append(args)

        def __str__(self) -> str:
            return "\n".join(" | ".join(str(part) for part in row) for row in self.rows)

    class Confirm:  # type: ignore[override]
        @staticmethod
        def ask(prompt: str, default: bool = False) -> bool:
            return default

    class Prompt:  # type: ignore[override]
        @staticmethod
        def ask(prompt: str, default: str | None = None) -> str:
            if not sys.stdin.isatty():
                return default or ""
            response = input(f"{prompt}: ").strip()
            return response or (default or "")

from oss_cli import __version__
from oss_cli.paths import packaged_script_path, resolve_repo_root, runtime_repo_root

APP_VERSION = __version__
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "gpt-oss:20b")
DEFAULT_TIMEOUT = int(os.environ.get("OSS_TIMEOUT_SECONDS", "420"))
DEFAULT_OLLAMA_API_URL = os.environ.get("OLLAMA_API_URL", "http://127.0.0.1:11434")
MAX_READ_BYTES = 64 * 1024
RUNNER_PATH = packaged_script_path("ollama-repo-run.sh")


@dataclass
class TurnRecord:
    timestamp: str
    mode: str
    prompt: str
    paths: list[str] = field(default_factory=list)
    command: str | None = None
    summary: dict[str, Any] | None = None


@dataclass
class ChatConfig:
    model: str = DEFAULT_MODEL
    timeout_seconds: int = DEFAULT_TIMEOUT
    plain: bool = False
    auto_yes: bool = False
    summary_file: str | None = None
    approval_context: str = "explicit-utility"
    ollama_api_url: str = DEFAULT_OLLAMA_API_URL
    repo_root: Path = field(default_factory=runtime_repo_root)


class ChatCLI:
    def __init__(self, config: ChatConfig) -> None:
        self.config = config
        self.repo_root = config.repo_root.resolve()
        self.console = Console(no_color=config.plain, force_terminal=not config.plain)
        self.history: list[TurnRecord] = []

    def banner(self) -> None:
        repo_name = self.repo_root.name
        message = "\n".join(
            [
                f"Mode: [bold]PROMPT-ONLY[/bold]",
                f"Model: [bold]{self.config.model}[/bold]",
                f"Repo: [bold]{repo_name}[/bold] ({self.repo_root})",
                "Commands: /help  /read <path> [question]  /exec <command>  /model [tag]  /history  /quit",
                "Trust: repo reads and command execution only happen when you explicitly request them.",
            ]
        )
        self.console.print(Panel(message, title="OSS Ollama Chat CLI", expand=False))

    def prompt_loop(self) -> int:
        self.banner()
        while True:
            try:
                raw = Prompt.ask("[bold cyan][PROMPT-ONLY][/bold cyan]") if sys.stdin.isatty() else sys.stdin.readline()
                if not raw:
                    return 0
                line = raw.strip()
                if not line:
                    continue
                if line.startswith("/"):
                    result = self.handle_slash_command(line)
                    if result is not None:
                        return result
                    continue
                self.run_prompt_only(line)
            except KeyboardInterrupt:
                self.console.print("\nInterrupted. Use /quit to exit cleanly.")
                continue

    def handle_slash_command(self, line: str) -> int | None:
        try:
            parts = shlex.split(line)
        except ValueError as exc:
            self.console.print(f"[red]Command parse error:[/red] {exc}")
            return None
        if not parts:
            return None
        command = parts[0]
        args = parts[1:]
        if command == "/help":
            self.print_help()
            return None
        if command == "/quit":
            self.console.print("Exiting.")
            return 0
        if command == "/history":
            self.print_history()
            return None
        if command == "/model":
            self.handle_model(args)
            return None
        if command == "/mode":
            self.console.print("Default mode is PROMPT-ONLY. /read and /exec are explicit one-turn actions.")
            return None
        if command == "/read":
            if not args:
                self.console.print("[red]Usage:[/red] /read <path> [question]")
                return None
            path = args[0]
            prompt = " ".join(args[1:]).strip() or Prompt.ask("Question", default="Summarize the attached file briefly.")
            self.run_repo_read([path], prompt)
            return None
        if command == "/exec":
            if not args:
                self.console.print("[red]Usage:[/red] /exec <command>")
                return None
            command_text = " ".join(args).strip()
            prompt = Prompt.ask("Question", default="Summarize the command result briefly.")
            self.run_repo_exec(command_text, prompt)
            return None
        self.console.print(f"[red]Unknown command:[/red] {command}")
        return None

    def print_help(self) -> None:
        table = Table(title="Interactive Commands")
        table.add_column("Command")
        table.add_column("Purpose")
        table.add_row("/help", "Show command reference")
        table.add_row("/quit", "Exit cleanly")
        table.add_row("/mode", "Explain mode boundaries")
        table.add_row("/read <path> [question]", "Run one explicit repo-read turn")
        table.add_row("/exec <command>", "Run one explicit repo-execution turn")
        table.add_row("/model [tag]", "Show or switch model")
        table.add_row("/history", "Show current session turns")
        self.console.print(table)

    def print_history(self) -> None:
        if not self.history:
            self.console.print("No turns recorded yet.")
            return
        table = Table(title="Session History")
        table.add_column("Time")
        table.add_column("Mode")
        table.add_column("Input")
        for turn in self.history[-20:]:
            descriptor = turn.command or ", ".join(turn.paths) or turn.prompt
            table.add_row(turn.timestamp, turn.mode, descriptor[:120])
        self.console.print(table)

    def handle_model(self, args: list[str]) -> None:
        if not args:
            self.console.print(f"Current model: [bold]{self.config.model}[/bold]")
            return
        self.config.model = args[0]
        self.console.print(f"Model set to [bold]{self.config.model}[/bold]")

    def prompt_preflight_error(self) -> str | None:
        issues: list[str] = []
        if shutil.which("ollama") is None:
            issues.append("`ollama` is not installed or not on PATH")
        try:
            request = urllib.request.Request(f"{self.config.ollama_api_url}/api/tags", method="GET")
            with urllib.request.urlopen(request, timeout=2) as response:
                if response.status >= 400:
                    issues.append(f"Ollama API returned HTTP {response.status} at {self.config.ollama_api_url}")
        except urllib.error.URLError:
            issues.append(f"Ollama API is unreachable at {self.config.ollama_api_url}")
        except TimeoutError:
            issues.append(f"Ollama API timed out at {self.config.ollama_api_url}")
        if not issues:
            return None
        return (
            "Prompt utility preflight failed before runner launch.\n"
            f"- issue: {'; '.join(issues)}\n"
            "- remediation: verify Ollama is running locally\n"
            "- remediation: try `ollama ps`\n"
            "- remediation: try `ollama list`\n"
            f"- remediation: verify OLLAMA_API_URL or default {self.config.ollama_api_url}\n"
            "- remediation: retry `/prompt` after the local Ollama service is healthy"
        )

    def run_prompt_only(self, prompt: str) -> dict[str, Any]:
        self.console.print("[bold cyan]MODE: PROMPT-ONLY[/bold cyan]")
        preflight_error = self.prompt_preflight_error()
        if preflight_error is not None:
            raise SystemExit(preflight_error)
        summary = self.invoke_runner(mode="prompt-only", prompt=prompt)
        self.record_turn("prompt-only", prompt, summary=summary)
        return summary

    def run_repo_read(self, paths: list[str], prompt: str) -> dict[str, Any]:
        normalized_paths = [self.normalize_read_path(path) for path in paths]
        header = f"MODE: REPO-READ | FILES: {', '.join(normalized_paths)} | CONFIRMED: {'yes' if self.confirm_read(normalized_paths) else 'no'}"
        self.console.print(f"[bold yellow]{header}[/bold yellow]")
        if header.endswith("no"):
            self.console.print("Cancelled.")
            return {}
        summary = self.invoke_runner(mode="repo-read", prompt=prompt, paths=normalized_paths)
        self.record_turn("repo-read", prompt, paths=normalized_paths, summary=summary)
        return summary

    def run_repo_exec(self, command: str, prompt: str) -> dict[str, Any]:
        confirmed = self.confirm_exec(command)
        header = f"MODE: REPO-EXEC | CMD: {command} | CONFIRMED: {'yes' if confirmed else 'no'}"
        self.console.print(f"[bold red]{header}[/bold red]")
        if not confirmed:
            self.console.print("Cancelled.")
            return {}
        summary = self.invoke_runner(mode="repo-execution", prompt=prompt, commands=[command])
        self.record_turn("repo-execution", prompt, command=command, summary=summary)
        return summary

    def is_interactive_session(self) -> bool:
        return sys.stdin.isatty() and sys.stdout.isatty()

    def confirm_read(self, paths: list[str]) -> bool:
        if self.config.auto_yes or not self.is_interactive_session():
            return True
        return Confirm.ask(f"Read these file(s)? {', '.join(paths)}", default=False)

    def confirm_exec(self, command: str) -> bool:
        if self.config.auto_yes or not self.is_interactive_session():
            return True
        return Confirm.ask(f"Run this command? {command}", default=False)

    def normalize_read_path(self, raw_path: str) -> str:
        candidate = Path(raw_path)
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            resolved = (self.repo_root / candidate).resolve()
        if self.repo_root not in resolved.parents and resolved != self.repo_root:
            raise SystemExit(f"Read path resolves outside repo root: {raw_path}")
        if not resolved.is_file():
            raise SystemExit(f"Read path is not a file: {raw_path}")
        size = resolved.stat().st_size
        if size > MAX_READ_BYTES:
            raise SystemExit(f"Read path exceeds {MAX_READ_BYTES} bytes: {raw_path}")
        return str(resolved.relative_to(self.repo_root))

    def invoke_runner(
        self,
        *,
        mode: str,
        prompt: str,
        paths: list[str] | None = None,
        commands: list[str] | None = None,
    ) -> dict[str, Any]:
        argv = [
            str(RUNNER_PATH),
            "--mode",
            mode,
            "--model",
            self.config.model,
            "--prompt",
            prompt,
            "--repo-root",
            str(self.repo_root),
            "--runs-dir",
            str(self.repo_root / ".oss" / "runs"),
            "--json-summary",
        ]
        for path in paths or []:
            argv.extend(["--path", path])
        for command in commands or []:
            argv.extend(["--command", command])

        env = os.environ.copy()
        env["OSS_TIMEOUT_SECONDS"] = str(self.config.timeout_seconds)
        try:
            if sys.stdout.isatty() and not self.config.plain:
                with self.console.status(f"Running {mode} via canonical wrapper...", spinner="dots"):
                    proc = subprocess.run(argv, cwd=str(self.repo_root), env=env, capture_output=True, text=True)
            else:
                proc = subprocess.run(argv, cwd=str(self.repo_root), env=env, capture_output=True, text=True)
        except FileNotFoundError as exc:
            raise SystemExit(f"Runner not found: {exc}") from exc

        summary_text = proc.stdout.strip()
        if not summary_text:
            stderr_text = proc.stderr.strip()
            raise SystemExit(f"Runner returned no JSON summary. stderr={stderr_text}")
        try:
            summary = json.loads(summary_text.splitlines()[-1])
        except json.JSONDecodeError as exc:
            raise SystemExit(f"Runner summary was not valid JSON: {exc}\nRaw stdout:\n{summary_text}") from exc

        self.render_result(summary, proc.returncode)
        return summary

    def render_result(self, summary: dict[str, Any], returncode: int) -> None:
        assistant_path = Path(summary["assistant_output_path"])
        assistant_text = assistant_path.read_text(encoding="utf-8").strip()
        meta = Table(show_header=False, box=None)
        meta.add_row("Mode", str(summary["mode"]))
        meta.add_row("Model Status", str(summary["model_status"]))
        meta.add_row("Run Dir", str(summary["run_dir"]))
        meta.add_row("Receipt", str(summary["receipt_path"]))
        meta.add_row("Transcript", str(summary["transcript_path"]))
        meta.add_row("Assistant Output", str(summary["assistant_output_path"]))
        meta.add_row("Exit Code", str(summary["exit_code"]))
        self.console.print(Panel(meta, title="Turn Summary", expand=False))
        self.console.print(Panel(assistant_text or "(empty response)", title="Assistant", expand=False))
        if returncode != 0:
            self.console.print("[red]Underlying runner returned non-zero exit status.[/red]")

    def record_turn(
        self,
        mode: str,
        prompt: str,
        *,
        paths: list[str] | None = None,
        command: str | None = None,
        summary: dict[str, Any] | None = None,
    ) -> None:
        self.history.append(
            TurnRecord(
                timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S"),
                mode=mode,
                prompt=prompt,
                paths=paths or [],
                command=command,
                summary=summary,
            )
        )

    def write_turn_summary(self, route: str, summary: dict[str, Any]) -> None:
        if not self.config.summary_file:
            return
        payload = {
            "route": route,
            "status": "failed" if int(summary.get("exit_code", 0)) != 0 else "completed",
            "approval_mode": self.config.approval_context,
            "run_dir": summary.get("run_dir"),
            "receipt_path": summary.get("receipt_path"),
            "transcript_path": summary.get("transcript_path"),
            "assistant_output_path": summary.get("assistant_output_path"),
            "report_path": None,
            "blocked_reason": None,
            "failed_reason": None if int(summary.get("exit_code", 0)) == 0 else "explicit utility turn returned non-zero exit status",
            "started_at": summary.get("started_at"),
            "finished_at": summary.get("finished_at"),
        }
        Path(self.config.summary_file).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def write_failed_turn_summary(self, route: str, message: str) -> None:
        if not self.config.summary_file:
            return
        payload = {
            "route": route,
            "status": "failed",
            "approval_mode": self.config.approval_context,
            "run_dir": None,
            "receipt_path": None,
            "transcript_path": None,
            "assistant_output_path": None,
            "report_path": None,
            "blocked_reason": None,
            "failed_reason": message,
            "started_at": None,
            "finished_at": datetime.now(timezone.utc).isoformat(),
        }
        Path(self.config.summary_file).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Chat-style OSS + Ollama CLI wrapper for bounded local prompt-only, repo-read, and repo-execution turns.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """\
            Examples:
              python3 ollama-repo-chat.py
              python3 ollama-repo-chat.py --repo-root /path/to/repo
              python3 ollama-repo-chat.py -p "Summarize prompt-only mode."
              python3 ollama-repo-chat.py read --path README.md -p "Summarize this file briefly."
              python3 ollama-repo-chat.py exec -p "Summarize the command result." -- pwd
            """
        ),
    )
    parser.add_argument("-p", "--prompt", help="One-shot prompt to run and exit.")
    parser.add_argument("--plain", "--no-color", dest="plain", action="store_true", help="Disable rich terminal styling.")
    parser.add_argument("--yes", action="store_true", help="Bypass confirmations for explicit /read and /exec actions.")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Model tag to use. Default: {DEFAULT_MODEL}")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"Timeout seconds for runner calls. Default: {DEFAULT_TIMEOUT}")
    parser.add_argument("--version", action="store_true", help="Show wrapper version and exit.")
    parser.add_argument("--summary-file", help="Write a machine-readable turn summary JSON file.")
    parser.add_argument("--approval-context", default="explicit-utility", help="Approval label to write into machine-readable turn summaries.")
    parser.add_argument("--ollama-api-url", default=DEFAULT_OLLAMA_API_URL, help=f"Ollama API URL for prompt utility preflight. Default: {DEFAULT_OLLAMA_API_URL}")
    parser.add_argument("--repo-root", help="Target repository root. Default: current working directory or OSS_REPO_ROOT.")

    subparsers = parser.add_subparsers(dest="subcommand")

    read_parser = subparsers.add_parser("read", help="Run one explicit repo-read turn.")
    read_parser.add_argument("--path", action="append", required=True, help="Repo-relative or absolute file path to attach. Repeatable.")
    read_parser.add_argument("-p", "--prompt", required=True, help="Question for the attached file(s).")

    exec_parser = subparsers.add_parser("exec", help="Run one explicit repo-execution turn.")
    exec_parser.add_argument("-p", "--prompt", required=True, help="Question for the command result.")
    exec_parser.add_argument("command", nargs=argparse.REMAINDER, help="Command to execute after --")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.version:
        print(APP_VERSION)
        return 0

    config = ChatConfig(
        model=args.model,
        timeout_seconds=args.timeout,
        plain=args.plain,
        auto_yes=args.yes,
        summary_file=args.summary_file,
        approval_context=args.approval_context,
        ollama_api_url=args.ollama_api_url,
        repo_root=resolve_repo_root(args.repo_root),
    )
    app = ChatCLI(config)

    try:
        if args.subcommand == "read":
            summary = app.run_repo_read(args.path, args.prompt)
            if summary:
                app.write_turn_summary("read", summary)
            return int(summary.get("exit_code", 0)) if summary else 0

        if args.subcommand == "exec":
            command_parts = args.command
            if command_parts and command_parts[0] == "--":
                command_parts = command_parts[1:]
            if not command_parts:
                raise SystemExit("exec requires a command after --")
            summary = app.run_repo_exec(" ".join(command_parts), args.prompt)
            if summary:
                app.write_turn_summary("exec", summary)
            return int(summary.get("exit_code", 0)) if summary else 0

        if args.prompt:
            summary = app.run_prompt_only(args.prompt)
            app.write_turn_summary("prompt", summary)
            return int(summary.get("exit_code", 0))

        if not sys.stdin.isatty():
            piped_prompt = sys.stdin.read().strip()
            if piped_prompt:
                summary = app.run_prompt_only(piped_prompt)
                app.write_turn_summary("prompt", summary)
                return int(summary.get("exit_code", 0))
            return 0
    except SystemExit as exc:
        route = args.subcommand or ("prompt" if args.prompt or not sys.stdin.isatty() else "prompt")
        app.write_failed_turn_summary(route, str(exc))
        raise

    return app.prompt_loop()


if __name__ == "__main__":
    raise SystemExit(main())
