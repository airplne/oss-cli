#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from oss_cli import __version__
from oss_cli.bootstrap import build_checkout_env, module_argv
from oss_cli.paths import artifacts_root, runtime_repo_root

APP_VERSION = __version__
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "gpt-oss:20b")
DEFAULT_TIMEOUT = int(os.environ.get("OSS_TIMEOUT_SECONDS", "420"))


@dataclass
class SessionConfig:
    approval: str
    model: str = DEFAULT_MODEL
    timeout: int = DEFAULT_TIMEOUT
    plain: bool = False
    auto_yes: bool = False
    repo_root: Path = field(default_factory=runtime_repo_root)


class OSSSessionController:
    def __init__(self, config: SessionConfig) -> None:
        self.config = config
        self.repo_root = config.repo_root.resolve()
        self.session_id = f"s-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        self.session_dir = artifacts_root(self.repo_root) / "sessions" / self.session_id
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.turns_dir = self.session_dir / "turns"
        self.turns_dir.mkdir(parents=True, exist_ok=True)
        self.session_json_path = self.session_dir / "session.json"
        self.transcript_path = self.session_dir / "transcript.md"
        self.turns_jsonl_path = self.session_dir / "turns.jsonl"
        self.latest_path = self.session_dir / "latest.json"
        self.turn_index = 0
        self.history: list[dict[str, Any]] = []
        self.write_session_metadata()
        self.write_transcript_header()

    @staticmethod
    def now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def write_session_metadata(self) -> None:
        payload = {
            "session_id": self.session_id,
            "repo_root": str(self.repo_root),
            "started_at": self.now(),
            "approval_mode": self.config.approval,
            "model": self.config.model,
            "shell_version": APP_VERSION,
        }
        self.session_json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def update_session_metadata(self) -> None:
        payload = json.loads(self.session_json_path.read_text(encoding="utf-8"))
        payload["approval_mode"] = self.config.approval
        payload["model"] = self.config.model
        payload["updated_at"] = self.now()
        self.session_json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def write_transcript_header(self) -> None:
        self.transcript_path.write_text(
            "# OSS Session\n\n"
            f"- session_id: `{self.session_id}`\n"
            f"- repo_root: `{self.repo_root}`\n"
            f"- approval: `{self.config.approval}`\n"
            f"- model: `{self.config.model}`\n\n",
            encoding="utf-8",
        )

    def append_transcript(self, text: str) -> None:
        with self.transcript_path.open("a", encoding="utf-8") as handle:
            handle.write(text)

    def append_turn(self, payload: dict[str, Any]) -> None:
        with self.turns_jsonl_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload) + "\n")
        self.latest_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        self.history.append(payload)

    def print_banner(self) -> None:
        print("OSS CLI")
        print(f"session={self.session_id} approval={self.config.approval} model={self.config.model} repo={self.repo_root}")
        if self.config.approval == "read-only":
            trust_line = "trust=agent may inspect repo and run only read-only actions"
        elif self.config.approval == "on-request":
            trust_line = "trust=agent may inspect repo freely and stops before mutating actions"
        elif self.config.approval == "workspace-write":
            trust_line = "trust=agent may edit repo files and run non-destructive local commands with receipts"
        else:
            trust_line = "trust=agent may edit allowed local files and run non-destructive local commands without per-step prompts"
        print(trust_line)
        print("examples:")
        print("  Execute docs/runbooks/PRP_FILE.md")
        print("  Review src and tell me what is still missing")
        print("  /approval")
        print("  /approval set full-access")
        print("  /prompt Reply with exactly: OK")
        print("  /quit")

    def loop(self) -> int:
        self.print_banner()
        while True:
            try:
                raw = input("[agent] ").strip()
            except EOFError:
                return 0
            except KeyboardInterrupt:
                print()
                continue
            if not raw:
                continue
            outcome = self.handle_turn(raw)
            if outcome == "quit":
                return 0

    def handle_turn(self, raw: str) -> str | None:
        if raw in {"/quit", "quit", "exit"}:
            return "quit"
        if raw == "/help":
            self.print_help()
            return None
        if raw == "/history":
            self.print_history()
            return None
        if raw == "/status":
            self.print_status()
            return None
        if raw.startswith("/approval"):
            self.handle_approval(raw)
            return None
        if raw.startswith("/model"):
            self.handle_model(raw)
            return None

        self.turn_index += 1
        turn_id = self.turn_index
        turn_started = self.now()
        route = "run-task"
        summary: dict[str, Any]

        if raw.startswith("/run-prp "):
            route = "run-prp"
            prp_path = self.normalize_prp_path(raw.split(None, 1)[1])
            if prp_path is None:
                print(f"PRP not found: {raw.split(None, 1)[1]}", file=sys.stderr)
                return None
            summary = self.run_agent_turn("run-prp", str(prp_path), turn_id)
        elif raw.startswith("/run-task "):
            route = "run-task"
            summary = self.run_agent_turn("run-task", raw.split(None, 1)[1], turn_id)
        elif raw.startswith("/prompt "):
            route = "prompt"
            summary = self.run_chat_turn(["-p", raw.split(None, 1)[1]], route, turn_id)
        elif raw.startswith("/read "):
            route = "read"
            summary = self.handle_read_command(raw, turn_id)
        elif raw.startswith("/exec "):
            route = "exec"
            summary = self.handle_exec_command(raw, turn_id)
        else:
            prp_path = self.find_prp_target(raw)
            if prp_path is not None:
                route = "run-prp"
                summary = self.run_agent_turn("run-prp", str(prp_path), turn_id)
            else:
                route = "run-task"
                summary = self.run_agent_turn("run-task", raw, turn_id)

        record = {
            "turn_id": turn_id,
            "raw_input": raw,
            "route": route,
            "approval_mode": self.config.approval,
            "status": summary.get("status"),
            "assistant_response": summary.get("assistant_response"),
            "started_at": turn_started,
            "finished_at": self.now(),
            "run_dir": summary.get("run_dir"),
            "agent_trace_path": summary.get("agent_trace_path"),
            "receipt_path": summary.get("receipt_path"),
            "final_summary_path": summary.get("final_summary_path"),
            "report_path": summary.get("report_path"),
            "blocked_reason": summary.get("blocked_reason"),
            "failed_reason": summary.get("failed_reason"),
            "summary_path": summary.get("summary_path"),
        }
        self.append_turn(record)
        self.append_transcript(
            f"## Turn {turn_id}\n\n"
            f"- input: `{raw}`\n"
            f"- route: `{route}`\n"
            f"- status: `{summary.get('status')}`\n"
            f"- assistant_response: {summary.get('assistant_response') or '(none)'}\n"
            f"- run_dir: `{summary.get('run_dir')}`\n\n"
        )
        self.render_turn_summary(route, summary)
        return None

    def print_help(self) -> None:
        print("commands: /help  /quit  /history  /status  /approval  /approval set <mode>  /model [tag]")
        print("          /prompt <text>  /run-prp <path>  /run-task <request>  /read <path> [question]  /exec <command>")

    def print_history(self) -> None:
        if not self.history:
            print("No handled turns yet.")
            return
        for item in self.history[-20:]:
            print(f"turn={item['turn_id']} route={item['route']} status={item['status']} input={item['raw_input'][:80]}")

    def print_status(self) -> None:
        latest_status = self.history[-1]["status"] if self.history else "none"
        print(f"session={self.session_id}")
        print(f"approval={self.config.approval}")
        print(f"model={self.config.model}")
        print(f"handled_turns={len(self.history)}")
        print(f"latest_status={latest_status}")

    def handle_approval(self, raw: str) -> None:
        parts = shlex.split(raw)
        if len(parts) == 1:
            print(f"approval={self.config.approval}")
            return
        if len(parts) == 3 and parts[1] == "set":
            if parts[2] not in {"read-only", "on-request", "workspace-write", "full-access"}:
                print(f"unsupported approval mode: {parts[2]}", file=sys.stderr)
                return
            self.config.approval = parts[2]
            self.update_session_metadata()
            print(f"approval={self.config.approval}")
            return
        print("usage: /approval  or  /approval set <read-only|on-request|workspace-write|full-access>")

    def handle_model(self, raw: str) -> None:
        parts = shlex.split(raw)
        if len(parts) == 1:
            print(f"model={self.config.model}")
            return
        self.config.model = parts[1]
        self.update_session_metadata()
        print(f"model={self.config.model}")

    def normalize_prp_path(self, raw_path: str) -> Path | None:
        candidate = Path(raw_path)
        resolved = candidate.resolve() if candidate.is_absolute() else (self.repo_root / candidate).resolve()
        if not resolved.exists() or not resolved.is_file() or resolved.suffix != ".md":
            return None
        return resolved

    def find_prp_target(self, raw_request: str) -> Path | None:
        direct = self.normalize_prp_path(raw_request.strip().strip("\"'"))
        if direct is not None:
            return direct
        try:
            tokens = shlex.split(raw_request)
        except ValueError:
            tokens = raw_request.split()
        for token in tokens:
            candidate = self.normalize_prp_path(token.strip("\"'"))
            if candidate is not None:
                return candidate
        return None

    def handle_read_command(self, raw: str, turn_id: int) -> dict[str, Any]:
        parts = shlex.split(raw)
        if len(parts) < 2:
            print("usage: /read <path> [question]", file=sys.stderr)
            return self.synthetic_summary("failed", "explicit utility read command was malformed")
        path = parts[1]
        question = " ".join(parts[2:]).strip() or "Summarize the attached file briefly."
        return self.run_chat_turn(["read", "--path", path, "-p", question], "read", turn_id)

    def handle_exec_command(self, raw: str, turn_id: int) -> dict[str, Any]:
        parts = shlex.split(raw)
        if len(parts) < 2:
            print("usage: /exec <command>", file=sys.stderr)
            return self.synthetic_summary("failed", "explicit utility exec command was malformed")
        command = " ".join(parts[1:])
        prompt = "Summarize the command result briefly."
        return self.run_chat_turn(["exec", "-p", prompt, "--", *shlex.split(command)], "exec", turn_id)

    def summary_file_for_turn(self, turn_id: int) -> Path:
        return self.turns_dir / f"{turn_id:04d}-summary.json"

    def agent_trace_file_for_turn(self, turn_id: int) -> Path:
        return self.turns_dir / f"{turn_id:04d}-agent-trace.log"

    @staticmethod
    def should_surface_agent_line(line: str) -> bool:
        return line.startswith("WAIT ") or line.startswith("STALL-SUSPECTED ")

    def run_agent_turn(self, subcommand: str, payload: str, turn_id: int) -> dict[str, Any]:
        summary_file = self.summary_file_for_turn(turn_id)
        trace_file = self.agent_trace_file_for_turn(turn_id)
        argv = module_argv(
            "oss_cli.agent",
            subcommand,
            payload,
            "--approval",
            self.config.approval,
            "--model",
            self.config.model,
            "--timeout",
            str(self.config.timeout),
            "--repo-root",
            str(self.repo_root),
            "--summary-file",
            str(summary_file),
        )
        if self.config.plain:
            argv.append("--plain")
        env = build_checkout_env(extra_env={"PYTHONUNBUFFERED": "1"})
        with trace_file.open("w", encoding="utf-8") as handle:
            proc = subprocess.Popen(
                argv,
                cwd=str(self.repo_root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                handle.write(line)
                if self.should_surface_agent_line(line.rstrip()):
                    print(line.rstrip())
            proc.wait()
        if summary_file.exists():
            summary = json.loads(summary_file.read_text(encoding="utf-8"))
            summary["summary_path"] = str(summary_file)
            summary["agent_trace_path"] = str(trace_file)
            return summary
        return self.synthetic_summary(
            "failed",
            f"{subcommand} did not produce a summary file",
            summary_path=str(summary_file),
            agent_trace_path=str(trace_file),
        )

    def run_chat_turn(self, forwarded_args: list[str], route: str, turn_id: int) -> dict[str, Any]:
        summary_file = self.summary_file_for_turn(turn_id)
        argv = module_argv("oss_cli.chat", "--repo-root", str(self.repo_root))
        if self.config.plain:
            argv.append("--plain")
        if self.config.auto_yes:
            argv.append("--yes")
        if self.config.model != DEFAULT_MODEL:
            argv.extend(["--model", self.config.model])
        if self.config.timeout != DEFAULT_TIMEOUT:
            argv.extend(["--timeout", str(self.config.timeout)])
        argv.extend(["--approval-context", self.config.approval])
        argv.extend(["--summary-file", str(summary_file)])
        argv.extend(forwarded_args)
        subprocess.run(argv, cwd=str(self.repo_root), env=build_checkout_env(), check=False)
        if summary_file.exists():
            summary = json.loads(summary_file.read_text(encoding="utf-8"))
            summary["route"] = route
            summary["summary_path"] = str(summary_file)
            return summary
        return self.synthetic_summary("failed", f"{route} did not produce a summary file", summary_path=str(summary_file))

    def synthetic_summary(
        self,
        status: str,
        reason: str,
        *,
        summary_path: str | None = None,
        agent_trace_path: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "route": "unknown",
            "status": status,
            "approval_mode": self.config.approval,
            "run_dir": None,
            "receipt_path": None,
            "final_summary_path": None,
            "report_path": None,
            "blocked_reason": reason if status == "blocked" else None,
            "failed_reason": reason if status == "failed" else None,
            "assistant_response": None,
            "agent_trace_path": agent_trace_path,
            "summary_path": summary_path,
        }
        if summary_path:
            Path(summary_path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return payload

    def render_turn_summary(self, route: str, summary: dict[str, Any]) -> None:
        assistant_response = str(summary.get("assistant_response") or "").strip()
        if assistant_response:
            print(assistant_response)
        status = str(summary.get("status", "unknown")).upper()
        print(f"{status} route={route} approval={self.config.approval}")
        reason = summary.get("failed_reason") or summary.get("blocked_reason")
        if reason:
            print(f"reason={reason}")
        if summary.get("report_path"):
            print(f"report={summary['report_path']}")
        if summary.get("run_dir"):
            print(f"run={summary['run_dir']}")
        if summary.get("summary_path"):
            print(f"turn-summary={summary['summary_path']}")
        print(f"session={self.session_dir}")
        print("next: enter another request or /history")
