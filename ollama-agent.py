#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from oss_paths import TOOL_ROOT, is_within_repo, repo_relative_regex, resolve_repo_root

APP_VERSION = "0.1.0"
RUNNER_PATH = TOOL_ROOT / "ollama-repo-run.sh"
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "gpt-oss:20b")
DEFAULT_TIMEOUT = int(os.environ.get("OSS_TIMEOUT_SECONDS", "420"))
FREEFORM_MAX_STEPS = 8
FREEFORM_MAX_REPLANS = 1


READ_ONLY_COMMAND_PREFIXES = {
    "pwd",
    "ls",
    "find",
    "rg",
    "cat",
    "head",
    "tail",
    "wc",
    "stat",
    "git status",
    "git rev-parse",
    "git log",
}

READ_ONLY_COMMAND_PATTERNS = [
    re.compile(r"^which\s+\S+"),
    re.compile(r"^ollama\s+(list|ps|show)\b"),
    re.compile(r"^python3\s+-m\s+py_compile\b"),
    re.compile(r"^python3\s+(?:scripts/oss/)?[\w./-]+\.py\s+(--help|--version)\b"),
    re.compile(r"^python3\s+(?:scripts/oss/)?ollama-repo-chat\.py\b"),
    re.compile(r"^bash\s+-n\b"),
    re.compile(r"^(?:scripts/oss/)?ollama-repo-run\.sh\b"),
    re.compile(r"^PATH=/[\w/:.-]+\s+python3\s+(?:scripts/oss/)?ollama-repo-chat\.py\b"),
    re.compile(r"^printf\s+.+\|\s*python3\s+(?:scripts/oss/)?ollama-repo-chat\.py\b"),
]

DESTRUCTIVE_COMMAND_PATTERNS = [
    re.compile(r"(^|\s)rm\s+-rf(\s|$)"),
    re.compile(r"^git\s+reset\s+--hard(\s|$)"),
    re.compile(r"^git\s+checkout\s+--(\s|$)"),
    re.compile(r"^git\s+clean\s+-fd"),
]

MUTATING_PATTERNS = [
    "edit:",
    "write code",
    "modify ",
    "update ",
    "patch ",
    "apply_patch",
    "create file",
    "delete file",
    "rm ",
    "git add",
    "git commit",
    "git push",
]

REPO_RELATIVE_ANCHOR_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s`'\"(]))((?:scripts|backend|frontend|docs|context|\.oss)(?:/[A-Za-z0-9_.-]+)+/?)(?=$|(?=[\s`'\",.:;)]))"
)


@dataclass
class AgentConfig:
    approval_mode: str
    model: str
    timeout_seconds: int
    plain: bool
    repo_root: Path


class AutonomousAgentRunner:
    def __init__(self, config: AgentConfig, *, prp_path: Path | None = None, task_request: str | None = None):
        self.config = config
        self.prp_path = prp_path.resolve() if prp_path is not None else None
        self.task_request = task_request
        self.repo_root = config.repo_root.resolve()
        self.repo_path_re = repo_relative_regex(self.repo_root)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        if self.prp_path is not None:
            slug = self.prp_path.stem.lower()
            self.source_label = str(self.prp_path)
            self.source_type = "prp"
        else:
            assert self.task_request is not None
            slug = re.sub(r"[^a-z0-9]+", "-", self.task_request.lower()).strip("-")[:64] or "freeform-task"
            self.source_label = self.task_request
            self.source_type = "freeform"
        self.run_dir = self.repo_root / ".oss" / "agent-runs" / f"{timestamp}-{self.config.approval_mode}-{slug}"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.receipt_path = self.run_dir / "receipt.json"
        self.transcript_path = self.run_dir / "transcript.md"
        self.task_path = self.run_dir / "task.json"
        self.plan_path = self.run_dir / "plan.json"
        self.steps_path = self.run_dir / "steps.jsonl"
        self.reads_path = self.run_dir / "reads.jsonl"
        self.commands_path = self.run_dir / "commands.jsonl"
        self.edits_path = self.run_dir / "edits.jsonl"
        self.replans_path = self.run_dir / "replans.jsonl"
        self.status_events_path = self.run_dir / "status-events.jsonl"
        self.final_summary_path = self.run_dir / "final-summary.json"
        self.files_before_dir = self.run_dir / "files-before"
        self.files_after_dir = self.run_dir / "files-after"
        self.started_at = self.now()
        self.status = "running"
        self.blocked_reason: str | None = None
        self.failed_reason: str | None = None
        self.stop_reason: str | None = None
        self.final_report_path: str | None = None
        self.transcript_lines: list[str] = []
        self.soft_blocked_steps: list[str] = []
        self.touched_files: list[str] = []
        self.command_receipts: list[dict[str, Any]] = []
        self.warned_operations: list[str] = []
        self.blocked_operations: list[str] = []
        self.read_cache: dict[str, str] = {}
        self.task_interpretation: dict[str, Any] | None = None
        self.replans_used = 0
        self.max_step_budget = FREEFORM_MAX_STEPS if self.source_type == "freeform" else 0
        self.max_replans = FREEFORM_MAX_REPLANS if self.source_type == "freeform" else 0
        self.result_summary: str | None = None

    @staticmethod
    def now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def log(self, message: str) -> None:
        line = f"[{self.now()}] {message}"
        self.transcript_lines.append(line)
        print(message)

    def append_jsonl(self, path: Path, payload: dict[str, Any]) -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload) + "\n")

    def write_receipt(self) -> None:
        receipt = {
            "approval_mode": self.config.approval_mode,
            "source_type": self.source_type,
            "prp_path": str(self.prp_path) if self.prp_path is not None else None,
            "task_request": self.task_request,
            "repo_root": str(self.repo_root),
            "model": self.config.model,
            "started_at": self.started_at,
            "finished_at": self.now(),
            "status": self.status,
            "blocked_reason": self.blocked_reason,
            "failed_reason": self.failed_reason,
            "stop_reason": self.stop_reason,
            "final_report_path": self.final_report_path,
            "touched_files": self.touched_files,
        }
        self.receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

    def write_task_artifact(self) -> None:
        payload = {
            "source_type": self.source_type,
            "prp_path": str(self.prp_path) if self.prp_path is not None else None,
            "task_request": self.task_request,
            "approval_mode": self.config.approval_mode,
            "max_step_budget": self.max_step_budget,
            "max_replans": self.max_replans,
        }
        self.task_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def write_transcript(self) -> None:
        self.transcript_path.write_text("# OSS Autonomous PRP Run\n\n" + "\n".join(self.transcript_lines) + "\n", encoding="utf-8")

    def write_final_summary(self, plan: dict[str, Any]) -> None:
        summary = {
            "status": self.status,
            "approval_mode": self.config.approval_mode,
            "source_type": self.source_type,
            "prp_path": str(self.prp_path) if self.prp_path is not None else None,
            "task_request": self.task_request,
            "run_dir": str(self.run_dir),
            "task_path": str(self.task_path),
            "plan_path": str(self.plan_path),
            "receipt_path": str(self.receipt_path),
            "blocked_reason": self.blocked_reason,
            "failed_reason": self.failed_reason,
            "stop_reason": self.stop_reason,
            "final_report_path": self.final_report_path,
            "touched_files": self.touched_files,
            "commands_run": self.command_receipts,
            "status_events_path": str(self.status_events_path),
            "warned_operations": self.warned_operations,
            "blocked_operations": self.blocked_operations,
            "max_step_budget": self.max_step_budget,
            "max_replans": self.max_replans,
            "replans_used": self.replans_used,
            "result_summary": self.result_summary,
            "plan": plan,
        }
        self.final_summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    def relative_repo_path(self, path_str: str) -> str | None:
        candidate = Path(path_str)
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        if self.repo_root not in resolved.parents and resolved != self.repo_root:
            return None
        return str(resolved.relative_to(self.repo_root))

    @staticmethod
    def format_path_list(paths: list[str]) -> str:
        if not paths:
            return ""
        if len(paths) == 1:
            return f"`{paths[0]}`"
        if len(paths) == 2:
            return f"`{paths[0]}` and `{paths[1]}`"
        head = ", ".join(f"`{path}`" for path in paths[:-1])
        return f"{head}, and `{paths[-1]}`"

    def build_freeform_result_summary(self) -> str:
        objective = (self.task_request or "the request").strip()
        lowered = objective.lower()
        repo_reads: list[str] = []
        artifact_reads: list[str] = []
        for path_str in self.read_cache:
            relative = self.relative_repo_path(path_str)
            if relative is None:
                continue
            if relative.startswith(".oss/agent-runs/"):
                artifact_reads.append(relative)
            else:
                repo_reads.append(relative)
        repo_reads = list(dict.fromkeys(repo_reads))
        artifact_reads = list(dict.fromkeys(artifact_reads))

        if self.status == "failed" and self.failed_reason:
            return f"I couldn't complete `{objective}` because {self.failed_reason}."
        if self.status == "blocked" and self.blocked_reason:
            return f"I couldn't complete `{objective}` because {self.blocked_reason}."

        response_parts: list[str] = []
        if self.status == "partial":
            response_parts.append(f"I partially handled `{objective}`.")
        else:
            response_parts.append(f"I handled `{objective}`.")

        if "which file" in lowered or "what file" in lowered:
            if len(repo_reads) == 1:
                response_parts.append(f"The most relevant file I found was `{repo_reads[0]}`.")
            elif repo_reads:
                response_parts.append(
                    f"The most relevant files I found were {self.format_path_list(repo_reads[:3])}."
                )
        elif repo_reads:
            if len(re.findall(r"[a-z0-9_-]+", lowered)) <= 3:
                response_parts.append(
                    f"I treated `{objective}` as a bounded repo search and checked {self.format_path_list(repo_reads[:3])}."
                )
            else:
                response_parts.append(f"I checked {self.format_path_list(repo_reads[:3])} while working through the request.")
        elif artifact_reads:
            response_parts.append(
                f"I checked run artifacts {self.format_path_list(artifact_reads[:3])} while working through the request."
            )

        if self.status == "partial":
            partial_reason = self.blocked_reason
            if not partial_reason and self.soft_blocked_steps:
                partial_reason = f"{len(self.soft_blocked_steps)} step(s) required higher capability"
            if partial_reason:
                response_parts.append(f"The run remains partial because {partial_reason}.")

        return " ".join(response_parts)

    def build_edit_result_summary(self) -> str:
        objective = (self.task_request or "the request").strip()
        if self.status == "completed":
            touched = self.format_path_list(self.touched_files[:3]) if self.touched_files else "the target file"
            response = f"I applied the requested edit for `{objective}` in {touched}."
            if self.command_receipts:
                response += f" Verification passed for {len(self.command_receipts)} command(s)."
            return response
        if self.blocked_reason:
            return f"Did not apply inferred edit: {self.blocked_reason}"
        if self.failed_reason:
            return f"I couldn't complete `{objective}` because {self.failed_reason}."
        return f"I couldn't complete `{objective}`."

    @staticmethod
    def parse_backtick_items(request: str) -> list[str]:
        return [item.strip() for item in re.findall(r"`([^`]+)`", request) if item.strip()]

    @staticmethod
    def parse_requested_output_labels(request: str) -> list[str]:
        match = re.search(r"(?:must|should)\s+(?:print|show)\s+(.+?)(?:[.;]|$)", request, re.IGNORECASE)
        if not match:
            return []
        labels: list[str] = []
        for raw_part in re.split(r",|\band\b", match.group(1), flags=re.IGNORECASE):
            normalized = raw_part.strip().lower().strip(" .")
            if normalized:
                labels.append(normalized)
        return labels

    @staticmethod
    def command_method_name(command: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", command.strip().lstrip("/").lower()).strip("_")
        return f"print_{slug or 'command'}"

    @staticmethod
    def output_label_key(label: str) -> str:
        aliases = {
            "current session id": "session",
            "session id": "session",
            "approval mode": "approval",
            "approval": "approval",
            "model": "model",
            "handled turn count": "handled_turns",
            "handled turns": "handled_turns",
            "turn count": "handled_turns",
            "latest handled turn status": "latest_status",
            "latest turn status": "latest_status",
            "latest status": "latest_status",
        }
        return aliases.get(label, re.sub(r"[^a-z0-9]+", "_", label).strip("_"))

    def resolve_requested_field_expression(self, label: str, file_text: str) -> str | None:
        candidates = {
            "current session id": [("self.session_id", "session_id")],
            "session id": [("self.session_id", "session_id")],
            "approval mode": [("self.config.approval", "config.approval")],
            "approval": [("self.config.approval", "config.approval")],
            "model": [("self.config.model", "config.model")],
            "handled turn count": [("len(self.history)", "self.history")],
            "handled turns": [("len(self.history)", "self.history")],
            "turn count": [("len(self.history)", "self.history")],
            "latest handled turn status": [('self.history[-1]["status"] if self.history else "none"', "status")],
            "latest turn status": [('self.history[-1]["status"] if self.history else "none"', "status")],
            "latest status": [('self.history[-1]["status"] if self.history else "none"', "status")],
        }
        for expression, required_hint in candidates.get(label, []):
            if required_hint in file_text:
                return expression
        return None

    def maybe_build_single_file_command_steps(self, interpretation: dict[str, Any], target: str, file_text: str) -> list[dict[str, Any]] | None:
        slash_commands = interpretation.get("slash_commands", [])
        if len(slash_commands) != 1:
            return None
        objective = interpretation.get("objective", "").lower()
        if "command" not in objective or "help" not in objective:
            return None
        requested_fields = interpretation.get("requested_fields", [])
        if not requested_fields:
            return None

        command = slash_commands[0]
        method_name = self.command_method_name(command)
        dispatch_anchor = '        if raw.startswith("/approval"):\n'
        help_line = next((line for line in file_text.splitlines() if line.startswith('        print("commands: ')), None)
        method_anchor = "    def handle_approval(self, raw: str) -> None:\n"
        if dispatch_anchor not in file_text or help_line is None or method_anchor not in file_text:
            return None
        if f'if raw == "{command}":' in file_text or f"def {method_name}(self)" in file_text:
            self.status = "blocked"
            self.blocked_reason = f"requested command already appears to exist: {command}"
            self.stop_reason = "ambiguity"
            return None

        field_lines: list[str] = []
        for label in requested_fields:
            expression = self.resolve_requested_field_expression(label, file_text)
            if expression is None:
                self.status = "blocked"
                self.blocked_reason = f"freeform edit request referenced an unsupported output field: {label}"
                self.stop_reason = "ambiguity"
                return None
            field_lines.append(f'        print(f"{self.output_label_key(label)}={{{expression}}}")')

        updated_help_line = help_line
        if command not in help_line:
            if " /approval" in help_line:
                updated_help_line = help_line.replace(" /approval", f" {command} /approval", 1)
            else:
                updated_help_line = help_line[:-2] + f"  {command}\")"

        method_block = (
            f"    def {method_name}(self) -> None:\n"
            + "\n".join(field_lines)
            + "\n\n"
        )
        steps: list[dict[str, Any]] = [
            {
                "type": "edit-file",
                "detail": {
                    "action": "modify",
                    "path": target,
                    "match": dispatch_anchor,
                    "replace": (
                        f'        if raw == "{command}":\n'
                        f"            self.{method_name}()\n"
                        "            return None\n"
                        + dispatch_anchor
                    ),
                    "reason": f"register {command} command dispatch",
                },
            },
            {
                "type": "edit-file",
                "detail": {
                    "action": "modify",
                    "path": target,
                    "match": help_line + "\n",
                    "replace": updated_help_line + "\n",
                    "reason": f"add {command} to help text",
                },
            },
            {
                "type": "edit-file",
                "detail": {
                    "action": "modify",
                    "path": target,
                    "match": method_anchor,
                    "replace": method_block + method_anchor,
                    "reason": f"add {command} printer implementation",
                },
            },
        ]
        for command_text in interpretation.get("verification_commands", []):
            steps.append({"type": "run-command", "detail": command_text})
        return steps

    def maybe_build_single_file_edit_steps(self, interpretation: dict[str, Any], target: str, file_text: str) -> list[dict[str, Any]] | None:
        replace_from = interpretation.get("replace_from")
        replace_to = interpretation.get("replace_to")
        if replace_from and replace_to is not None:
            if replace_from not in file_text:
                self.status = "blocked"
                self.blocked_reason = f"freeform edit match text was not found in {target}"
                self.stop_reason = "ambiguity"
                return None
            steps = [
                {
                    "type": "edit-file",
                    "detail": {
                        "action": "modify",
                        "path": target,
                        "match": replace_from,
                        "replace": replace_to,
                        "reason": "freeform inferred edit",
                    },
                },
                {"type": "run-command", "detail": f'rg -n "{replace_to}" {shlex.quote(target)}'},
            ]
            for command_text in interpretation.get("verification_commands", []):
                steps.append({"type": "run-command", "detail": command_text})
            return steps
        return self.maybe_build_single_file_command_steps(interpretation, target, file_text)

    def read_file(self, path: Path, reason: str) -> str:
        text = path.read_text(encoding="utf-8")
        payload = {
            "timestamp": self.now(),
            "path": str(path),
            "reason": reason,
            "bytes": len(text.encode("utf-8")),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        }
        self.append_jsonl(self.reads_path, payload)
        self.read_cache[str(path)] = text
        return text

    def parse_prp(self, prp_text: str) -> dict[str, Any]:
        referenced_paths: list[str] = []
        seen_references: set[str] = set()
        directives = {
            "reads": [],
            "commands": [],
            "reports": [],
            "mutations": [],
            "blocked": [],
            "output_targets": [],
            "ordered_steps": [],
        }
        seen_steps: set[tuple[str, str]] = set()

        def add_reference(raw_path: str) -> None:
            candidate = raw_path.strip().rstrip(".,:;)")
            path_candidate = Path(candidate)
            resolved = path_candidate.resolve() if path_candidate.is_absolute() else (self.repo_root / path_candidate).resolve()
            if not is_within_repo(self.repo_root, resolved):
                match = self.repo_path_re.match(candidate)
                if match is None:
                    return
                resolved = (self.repo_root / match.group(1)).resolve()
            normalized = str(resolved)
            if normalized not in seen_references:
                seen_references.add(normalized)
                referenced_paths.append(normalized)

        def add_step(step_type: str, detail: str) -> None:
            if isinstance(detail, (dict, list)):
                detail_key = json.dumps(detail, sort_keys=True)
            else:
                detail_key = str(detail)
            key = (step_type, detail_key)
            if key in seen_steps:
                return
            seen_steps.add(key)
            directives["ordered_steps"].append((step_type, detail))
            if step_type == "read-file":
                directives["reads"].append(detail)
            elif step_type == "run-command":
                directives["commands"].append(detail)
            elif step_type == "write-report":
                directives["reports"].append(detail)
            elif step_type == "mutating-request":
                directives["mutations"].append(detail)
            elif step_type == "blocked-requires-higher-capability":
                directives["blocked"].append(detail)

        def normalize_repo_path(raw_path: str) -> str | None:
            stripped = raw_path.strip().rstrip(".,:;)")
            resolved = Path(stripped).resolve() if Path(stripped).is_absolute() else (self.repo_root / stripped).resolve()
            if self.repo_root not in resolved.parents and resolved != self.repo_root:
                return None
            return str(resolved.relative_to(self.repo_root))

        def maybe_add_read(raw_path: str) -> None:
            normalized = normalize_repo_path(raw_path)
            if normalized is None:
                return
            resolved = (self.repo_root / normalized).resolve()
            if resolved.is_file():
                add_step("read-file", normalized)

        def maybe_add_report(raw_path: str) -> None:
            candidate = raw_path.strip().rstrip(".,:;)")
            if candidate.endswith(".md"):
                add_step("write-report", candidate)
            directives["output_targets"].append(candidate)

        def parse_command_block(block_lines: list[str]) -> list[str]:
            commands: list[str] = []
            current: list[str] = []
            for raw in block_lines:
                line = raw.rstrip()
                if not line or line.lstrip().startswith("#"):
                    continue
                if current:
                    current.append(line)
                    if line.endswith("\\"):
                        continue
                    commands.append(" ".join(part.rstrip("\\").strip() for part in current if part.strip()))
                    current = []
                    continue
                current = [line]
                if not line.endswith("\\"):
                    commands.append(" ".join(part.rstrip("\\").strip() for part in current if part.strip()))
                    current = []
            if current:
                commands.append(" ".join(part.rstrip("\\").strip() for part in current if part.strip()))
            return [command for command in commands if command]

        lines = prp_text.splitlines()
        current_section = ""
        pending_output: str | None = None
        upcoming_code_block = False
        interactive_section = False
        in_code_block = False
        code_block_lines: list[str] = []
        code_block_capture = False

        for line in lines:
            stripped = line.strip()

            heading_match = re.match(r"^(#{2,6})\s+(.*)$", stripped)
            if heading_match:
                current_section = heading_match.group(2).strip().lower()
                pending_output = None
                upcoming_code_block = False
                interactive_section = "interactive session" in current_section

            for match in re.findall(r"\(([^)]+)\)", line):
                add_reference(match)

            if stripped.startswith("```"):
                if not in_code_block:
                    in_code_block = True
                    code_block_lines = []
                    language = stripped[3:].strip().lower()
                    code_block_capture = upcoming_code_block or language in {"bash", "sh", "shell"} and (
                        "test matrix" in current_section or "verification" in current_section or interactive_section
                    )
                    upcoming_code_block = False
                    continue
                if code_block_capture:
                    for command in parse_command_block(code_block_lines):
                        if interactive_section:
                            add_step("blocked-requires-higher-capability", f"interactive operator command: {command}")
                        else:
                            add_step("run-command", command)
                in_code_block = False
                code_block_lines = []
                code_block_capture = False
                continue

            if in_code_block:
                code_block_lines.append(line)
                continue

            if stripped.startswith("- read:"):
                maybe_add_read(stripped.split(":", 1)[1].strip())
                continue
            if stripped.startswith("- command:"):
                add_step("run-command", stripped.split(":", 1)[1].strip())
                continue
            if stripped.startswith("- report:"):
                maybe_add_report(stripped.split(":", 1)[1].strip())
                continue
            if stripped.startswith("- mutate:"):
                add_step("mutating-request", stripped.split(":", 1)[1].strip())
                continue
            if stripped.startswith("- edit-json:"):
                payload = json.loads(stripped.split(":", 1)[1].strip())
                action = payload.get("action")
                if action == "modify":
                    add_step("edit-file", payload)
                elif action == "create":
                    add_step("create-file", payload)
                else:
                    add_step("blocked-requires-higher-capability", f"unsupported edit action: {payload}")
                continue

            lowered = stripped.lower()
            if lowered in {"run and record:", "at minimum:", "verification included:"}:
                upcoming_code_block = True
                continue
            if lowered.startswith("write the report to"):
                pending_output = "report"
                continue
            if lowered.startswith("write the evidence bundle to"):
                pending_output = "evidence"
                continue

            if "canonical inputs" in current_section or "inspect these" in lowered:
                for match in re.findall(r"\(([^)]+)\)", line):
                    maybe_add_read(match)

            if pending_output in {"report", "evidence"}:
                for match in re.findall(r"\(([^)]+)\)", line):
                    maybe_add_report(match)
                if stripped.startswith("- ") and "`" not in stripped and "](" not in stripped:
                    maybe_add_report(stripped[2:].strip())

            if interactive_section and stripped.startswith("- "):
                detail = stripped[2:].strip()
                if detail and not detail.startswith("["):
                    add_step("blocked-requires-higher-capability", f"interactive operator step: {detail}")

        return {
            "referenced_paths": referenced_paths,
            "directives": directives,
        }

    def classify_command(self, command: str) -> str:
        normalized = command.strip()
        lower = normalized.lower()
        for pattern in DESTRUCTIVE_COMMAND_PATTERNS:
            if pattern.search(normalized):
                return "destructive"
        if any(pattern in lower for pattern in MUTATING_PATTERNS):
            return "mutating"
        for prefix in READ_ONLY_COMMAND_PREFIXES:
            if normalized == prefix or normalized.startswith(prefix + " "):
                return "read-only"
        for pattern in READ_ONLY_COMMAND_PATTERNS:
            if pattern.match(normalized):
                return "read-only"
        return "mutating"

    def interpret_freeform_task(self, request: str) -> dict[str, Any]:
        lowered = request.lower()
        quotes = re.findall(r'"([^"]+)"', request)
        backtick_items = self.parse_backtick_items(request)
        classification = "inspect"
        if any(token in lowered for token in ["fix", "update", "change", "replace", "edit", "modify"]):
            classification = "edit"
        if "implement " in lowered and "command" in lowered:
            classification = "edit"
        elif classification == "inspect" and any(token in lowered for token in ["review", "diagnose", "why", "broken", "tell me"]):
            classification = "diagnose"
        elif classification == "inspect" and "verify" in lowered:
            classification = "verify"

        explicit_targets = self.extract_explicit_repo_targets(request)
        explicit_paths = [target["path"] for target in explicit_targets]
        excluded_search_terms = {
            part.lower()
            for target in explicit_targets
            for part in Path(target["path"]).parts
            if part not in {".", ".."}
        }

        search_pattern = None
        if "destructive protection proof" in lowered:
            search_pattern = "destructive_protection_proof"
        elif quotes:
            search_pattern = quotes[0]
        else:
            keyword_candidates = [
                word
                for word in re.findall(r"[a-z0-9_-]+", lowered)
                if len(word) > 3
                and word
                not in {
                    "find",
                    "where",
                    "tell",
                    "what",
                    "this",
                    "that",
                    "then",
                    "proof",
                    "agent",
                    "review",
                    "still",
                    "missing",
                    "summarize",
                    "check",
                }
                and word not in excluded_search_terms
            ]
            if keyword_candidates:
                search_pattern = "|".join(keyword_candidates[:3])

        replace_from = None
        replace_to = None
        if "replace" in lowered and len(quotes) >= 2:
            replace_from = quotes[-2]
            replace_to = quotes[-1]

        interpretation = {
            "objective": request,
            "classification": classification,
            "quotes": quotes,
            "backtick_items": backtick_items,
            "slash_commands": [item for item in backtick_items if item.startswith("/")],
            "verification_commands": [item for item in backtick_items if item.startswith(("python3 ", "bash ", "npm ", "node "))],
            "requested_fields": self.parse_requested_output_labels(request),
            "explicit_targets": explicit_targets,
            "explicit_paths": explicit_paths,
            "search_pattern": search_pattern,
            "replace_from": replace_from,
            "replace_to": replace_to,
        }
        self.task_interpretation = interpretation
        return interpretation

    def build_freeform_plan(self, interpretation: dict[str, Any]) -> dict[str, Any]:
        steps: list[dict[str, Any]] = []
        explicit_targets = interpretation.get("explicit_targets", [])
        file_targets = [target["path"] for target in explicit_targets if target["kind"] == "file"]
        directory_targets = [target["path"] for target in explicit_targets if target["kind"] == "directory"]
        if interpretation["classification"] == "edit" and file_targets:
            normalized = self.normalize_freeform_repo_path(file_targets[0])
            if normalized is not None:
                steps.append({"type": "read-file", "detail": normalized})
        elif file_targets:
            for path in file_targets[:3]:
                normalized = self.normalize_freeform_repo_path(path)
                if normalized is not None:
                    steps.append({"type": "read-file", "detail": normalized})
        elif directory_targets:
            target_root = directory_targets[0]
            if interpretation["search_pattern"]:
                steps.append({
                    "type": "search-files",
                    "detail": {
                        "pattern": interpretation["search_pattern"],
                        "roots": [target_root],
                        "limit": 5,
                    },
                })
            else:
                steps.append({
                    "type": "list-files",
                    "detail": {
                        "root": target_root,
                        "limit": 5,
                    },
                })
        elif interpretation["classification"] == "diagnose" and interpretation["search_pattern"] == "destructive_protection_proof":
            steps.append({
                "type": "run-command",
                "detail": "ls -1dt .oss/agent-runs/*destructive_protection_proof* | head -n 1",
            })
        elif interpretation["search_pattern"]:
            steps.append({
                "type": "search-files",
                "detail": {
                    "pattern": interpretation["search_pattern"],
                    "roots": ["scripts", "docs", "backend", ".oss/agent-runs"] if interpretation["classification"] != "edit" else ["scripts", "docs", "backend", "frontend"],
                    "limit": 5,
                },
            })
        else:
            raise RuntimeError("freeform planner could not infer a safe initial search pattern")

        plan = {
            "source_type": "freeform",
            "approval_mode": self.config.approval_mode,
            "objective": interpretation["objective"],
            "classification": interpretation["classification"],
            "max_step_budget": self.max_step_budget,
            "max_replans": self.max_replans,
            "replans_used": self.replans_used,
            "steps": [{"id": index + 1, **step} for index, step in enumerate(steps[: self.max_step_budget])],
        }
        self.plan_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        return plan

    def extract_explicit_repo_targets(self, request: str) -> list[dict[str, str]]:
        raw_candidates: list[str] = []
        seen_raw: set[str] = set()

        def maybe_add(raw_value: str) -> None:
            candidate = raw_value.rstrip(".,:;)")
            if not candidate or candidate in seen_raw:
                return
            seen_raw.add(candidate)
            raw_candidates.append(candidate)

        for match in re.findall(r"/[^\s]+/[^\s]+", request):
            maybe_add(match)
        for match in REPO_RELATIVE_ANCHOR_RE.findall(request):
            maybe_add(match)
        for match in re.findall(r"[A-Za-z0-9_./-]+\.(?:py|md|txt|json|mjs|ts|tsx|js|sh)", request):
            maybe_add(match)

        targets: list[dict[str, str]] = []
        seen_targets: set[str] = set()
        for raw_path in raw_candidates:
            target = self.normalize_freeform_repo_target(raw_path, allow_directory=True)
            if target is None:
                continue
            key = f"{target['kind']}:{target['path']}"
            if key in seen_targets:
                continue
            seen_targets.add(key)
            targets.append(target)
        return targets

    def normalize_freeform_repo_target(self, raw_path: str, *, allow_directory: bool) -> dict[str, str] | None:
        candidate = Path(raw_path)
        resolved = candidate.resolve() if candidate.is_absolute() else (self.repo_root / candidate).resolve()
        if self.repo_root not in resolved.parents and resolved != self.repo_root:
            return None
        if not resolved.exists():
            return None
        if resolved.is_file():
            return {"path": str(resolved.relative_to(self.repo_root)), "kind": "file"}
        if allow_directory and resolved.is_dir():
            return {"path": str(resolved.relative_to(self.repo_root)), "kind": "directory"}
        return None

    def normalize_freeform_repo_path(self, raw_path: str) -> str | None:
        target = self.normalize_freeform_repo_target(raw_path, allow_directory=False)
        if target is None or target["kind"] != "file":
            return None
        return target["path"]

    def execute_repo_command(self, step_id: int, command: str, classification: str, prompt: str) -> tuple[dict[str, Any], dict[str, Any]]:
        summary = self.runner_summary(
            mode="repo-execution",
            prompt=prompt,
            step_id=step_id,
            commands=[command],
        )
        command_receipt = self.command_receipt_from_summary(command, classification, summary)
        self.append_jsonl(self.commands_path, command_receipt)
        self.command_receipts.append(command_receipt)
        return summary, command_receipt

    def replan_freeform(self, plan: dict[str, Any], last_step: dict[str, Any], step_record: dict[str, Any]) -> dict[str, Any] | None:
        if self.source_type != "freeform":
            return None
        if self.replans_used >= self.max_replans:
            return None
        interpretation = self.task_interpretation or {}
        candidates = step_record.get("candidates", [])
        if last_step["type"] == "run-command" and interpretation.get("classification") == "diagnose" and "destructive protection proof" in interpretation.get("objective", "").lower():
            command_receipt = step_record.get("command_receipt", {})
            stdout_path = command_receipt.get("stdout_path")
            if stdout_path:
                run_dir_text = Path(stdout_path).read_text(encoding="utf-8").strip()
                if run_dir_text:
                    run_dir = Path(run_dir_text).resolve()
                    candidate_receipt = run_dir / "receipt.json"
                    candidate_steps = run_dir / "steps.jsonl"
                    new_steps = []
                    if candidate_receipt.exists():
                        normalized_receipt = self.normalize_freeform_repo_path(str(candidate_receipt))
                        if normalized_receipt is not None:
                            new_steps.append({"type": "read-file", "detail": normalized_receipt})
                    if candidate_steps.exists():
                        normalized_steps = self.normalize_freeform_repo_path(str(candidate_steps))
                        if normalized_steps is not None:
                            new_steps.append({"type": "read-file", "detail": normalized_steps})
                    if not new_steps:
                        self.status = "blocked"
                        self.blocked_reason = "diagnostic target run artifacts were not found"
                        self.stop_reason = "ambiguity"
                        return None
                    self.replans_used += 1
                    replan_payload = {
                        "timestamp": self.now(),
                        "reason": "diagnosis-run-resolution",
                        "from_step_id": last_step["id"],
                        "new_steps": new_steps,
                    }
                    self.append_jsonl(self.replans_path, replan_payload)
                    updated_steps = [step for step in plan["steps"] if step["id"] <= last_step["id"]]
                    step_id = last_step["id"] + 1
                    for new_step in new_steps:
                        updated_steps.append({"id": step_id, **new_step})
                        step_id += 1
                    updated_plan = {
                        **plan,
                        "replans_used": self.replans_used,
                        "steps": updated_steps,
                    }
                    self.plan_path.write_text(json.dumps(updated_plan, indent=2) + "\n", encoding="utf-8")
                    return updated_plan
            return None
        if last_step["type"] == "read-file" and interpretation.get("classification") == "edit":
            target = str(last_step["detail"])
            resolved = (self.repo_root / target).resolve()
            file_text = self.read_cache.get(str(resolved))
            if file_text is None:
                return None
            new_steps = self.maybe_build_single_file_edit_steps(interpretation, target, file_text)
            if not new_steps:
                if self.status != "blocked":
                    self.status = "blocked"
                    self.blocked_reason = "freeform edit request lacked a reusable bounded single-file edit shape"
                    self.stop_reason = "ambiguity"
                return None
            self.replans_used += 1
            replan_payload = {
                "timestamp": self.now(),
                "reason": "edit-read-resolution",
                "from_step_id": last_step["id"],
                "new_steps": new_steps,
            }
            self.append_jsonl(self.replans_path, replan_payload)
            updated_steps = [step for step in plan["steps"] if step["id"] <= last_step["id"]]
            step_id = last_step["id"] + 1
            for new_step in new_steps:
                updated_steps.append({"id": step_id, **new_step})
                step_id += 1
            updated_plan = {
                **plan,
                "replans_used": self.replans_used,
                "steps": updated_steps,
            }
            self.plan_path.write_text(json.dumps(updated_plan, indent=2) + "\n", encoding="utf-8")
            return updated_plan
        if last_step["type"] not in {"search-files", "list-files"}:
            return None

        filtered_candidates = []
        for candidate in candidates:
            if candidate.startswith(".oss/agent-runs/"):
                continue
            if candidate.startswith("docs/runbooks/REQUEST_"):
                continue
            filtered_candidates.append(candidate)
        candidates = filtered_candidates
        if not candidates:
            self.status = "blocked"
            self.blocked_reason = "freeform search returned no candidate files"
            self.stop_reason = "ambiguity"
            return None

        new_steps: list[dict[str, Any]] = []
        if interpretation.get("classification") == "edit":
            if len(candidates) != 1:
                self.status = "blocked"
                self.blocked_reason = f"freeform edit target is ambiguous: {candidates}"
                self.stop_reason = "ambiguity"
                return None
            target = candidates[0]
            new_steps = [{"type": "read-file", "detail": target}]
        else:
            for target in candidates[:2]:
                new_steps.append({"type": "read-file", "detail": target})

        self.replans_used += 1
        replan_payload = {
            "timestamp": self.now(),
            "reason": "search-results",
            "from_step_id": last_step["id"],
            "candidates": candidates,
            "new_steps": new_steps,
        }
        self.append_jsonl(self.replans_path, replan_payload)

        existing_completed = [step for step in plan["steps"] if step["id"] <= last_step["id"]]
        remaining_steps: list[dict[str, Any]] = []
        step_id = last_step["id"] + 1
        for step in new_steps:
            if len(existing_completed) + len(remaining_steps) >= self.max_step_budget:
                self.stop_reason = "step_budget_exhausted"
                break
            remaining_steps.append({"id": step_id, **step})
            step_id += 1
        updated_plan = {
            **plan,
            "replans_used": self.replans_used,
            "steps": existing_completed + remaining_steps,
        }
        self.plan_path.write_text(json.dumps(updated_plan, indent=2) + "\n", encoding="utf-8")
        return updated_plan

    def finalize_freeform_summary(self, plan: dict[str, Any]) -> None:
        if self.source_type != "freeform":
            return
        interpretation = self.task_interpretation or {}
        if interpretation.get("classification") == "edit":
            self.result_summary = self.build_edit_result_summary()
            return

        self.result_summary = self.build_freeform_result_summary()

    def resolve_agent_path(self, raw_path: str) -> Path:
        candidate = Path(raw_path)
        resolved = candidate.resolve() if candidate.is_absolute() else (self.repo_root / candidate).resolve()
        if self.config.approval_mode == "workspace-write":
            if self.repo_root not in resolved.parents and resolved != self.repo_root:
                raise RuntimeError(f"path outside repo root is not allowed in workspace-write: {raw_path}")
        elif self.config.approval_mode == "full-access":
            if not (
                self.repo_root in resolved.parents
                or resolved == self.repo_root
                or str(resolved).startswith("/tmp/")
            ):
                raise RuntimeError(f"path outside allowed Phase 2 scope: {raw_path}")
        else:
            raise RuntimeError(f"edits are not allowed in approval mode: {self.config.approval_mode}")
        return resolved

    def snapshot_path_for_receipt(self, root: Path, target_path: Path) -> Path:
        if self.repo_root in target_path.parents or target_path == self.repo_root:
            relative = target_path.relative_to(self.repo_root)
            return root / relative
        sanitized = str(target_path).lstrip("/").replace(":", "_")
        return root / sanitized

    def sha256_file(self, path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def record_edit(self, *, action: str, path: Path, step_id: int, reason: str, before_hash: str | None, after_hash: str) -> None:
        display_path = str(path.relative_to(self.repo_root)) if self.repo_root in path.parents or path == self.repo_root else str(path)
        payload = {
            "timestamp": self.now(),
            "step_id": step_id,
            "path": display_path,
            "action": action,
            "reason": reason,
            "before_hash": before_hash,
            "after_hash": after_hash,
        }
        self.append_jsonl(self.edits_path, payload)
        if display_path not in self.touched_files:
            self.touched_files.append(display_path)

    def perform_edit(self, step: dict[str, Any]) -> dict[str, Any]:
        detail = step["detail"]
        if not isinstance(detail, dict):
            raise RuntimeError(f"edit step detail must be an object: {detail}")
        path = self.resolve_agent_path(str(detail["path"]))
        reason = str(detail.get("reason", f"step-{step['id']}"))
        action = str(detail.get("action"))

        self.files_before_dir.mkdir(parents=True, exist_ok=True)
        self.files_after_dir.mkdir(parents=True, exist_ok=True)
        before_hash: str | None = None

        if path.exists():
            before_hash = self.sha256_file(path)
            before_snapshot = self.snapshot_path_for_receipt(self.files_before_dir, path)
            before_snapshot.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, before_snapshot)

        if action == "modify":
            if not path.exists():
                raise RuntimeError(f"modify target does not exist: {path}")
            original = path.read_text(encoding="utf-8")
            match_text = str(detail.get("match", ""))
            replace_text = str(detail.get("replace", ""))
            if match_text not in original:
                raise RuntimeError(f"modify match text not found in {path}: {match_text}")
            updated = original.replace(match_text, replace_text, 1)
            path.write_text(updated, encoding="utf-8")
        elif action == "create":
            path.parent.mkdir(parents=True, exist_ok=True)
            content = str(detail.get("content", ""))
            path.write_text(content, encoding="utf-8")
        else:
            raise RuntimeError(f"unsupported edit action: {action}")

        after_hash = self.sha256_file(path)
        after_snapshot = self.snapshot_path_for_receipt(self.files_after_dir, path)
        after_snapshot.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, after_snapshot)
        self.record_edit(
            action=action,
            path=path,
            step_id=int(step["id"]),
            reason=reason,
            before_hash=before_hash,
            after_hash=after_hash,
        )
        return {
            "path": str(path),
            "action": action,
            "before_hash": before_hash,
            "after_hash": after_hash,
        }

    def command_receipt_from_summary(self, command: str, classification: str, summary: dict[str, Any]) -> dict[str, Any]:
        run_dir = Path(summary["run_dir"])
        manifest_path = run_dir / "commands" / "manifest.jsonl"
        manifest_entry: dict[str, Any] = {}
        if manifest_path.exists():
            lines = manifest_path.read_text(encoding="utf-8").splitlines()
            if lines:
                manifest_entry = json.loads(lines[-1])
        return {
            "timestamp": self.now(),
            "command": command,
            "classification": classification,
            "cwd": manifest_entry.get("cwd", str(self.repo_root)),
            "exit_code": manifest_entry.get("exitCode", summary.get("exit_code")),
            "stdout_path": manifest_entry.get("stdout"),
            "stderr_path": manifest_entry.get("stderr"),
            "run_dir": summary.get("run_dir"),
            "receipt_path": summary.get("receipt_path"),
            "status_path": summary.get("status_path"),
        }

    @staticmethod
    def parse_timestamp(value: str | None) -> datetime | None:
        if not value:
            return None
        normalized = value.replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(normalized)
        except ValueError:
            return None

    @staticmethod
    def format_seconds(seconds: float) -> str:
        whole = max(0, int(seconds))
        minutes, secs = divmod(whole, 60)
        if minutes:
            return f"{minutes}m{secs:02d}s"
        return f"{secs}s"

    def emit_status_event(self, *, step_id: int, state: str, phase: str, message: str, run_dir: str | None, command: str | None = None, status_path: str | None = None) -> None:
        payload = {
            "timestamp": self.now(),
            "step_id": step_id,
            "state": state,
            "phase": phase,
            "message": message,
            "run_dir": run_dir,
            "command": command,
            "status_path": status_path,
        }
        self.append_jsonl(self.status_events_path, payload)

    def runner_summary(self, *, mode: str, prompt: str, step_id: int, paths: list[str] | None = None, commands: list[str] | None = None) -> dict[str, Any]:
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
            "--status-file",
            str(self.run_dir / f"child-status-step-{step_id:02d}.json"),
            "--skip-model",
            "--json-summary",
        ]
        for path in paths or []:
            argv.extend(["--path", path])
        for command in commands or []:
            argv.extend(["--command", command])
        env = os.environ.copy()
        env["OSS_TIMEOUT_SECONDS"] = str(self.config.timeout_seconds)
        status_file = Path(argv[argv.index("--status-file") + 1])
        if status_file.exists():
            status_file.unlink()
        proc = subprocess.Popen(
            argv,
            cwd=str(self.repo_root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        wait_started_at = time.monotonic()
        last_log_at = wait_started_at
        last_status_key: tuple[Any, ...] | None = None
        while proc.poll() is None:
            status_payload: dict[str, Any] | None = None
            if status_file.exists():
                try:
                    status_payload = json.loads(status_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    status_payload = None
            now = time.monotonic()
            if status_payload is not None:
                status_key = (
                    status_payload.get("state"),
                    status_payload.get("phase"),
                    status_payload.get("currentCommandIndex"),
                    status_payload.get("currentCommand"),
                    status_payload.get("message"),
                )
                run_dir = status_payload.get("runDir")
                current_command = status_payload.get("currentCommand")
                heartbeat_at = self.parse_timestamp(status_payload.get("heartbeatAt") or status_payload.get("updatedAt"))
                idle_for = None
                if heartbeat_at is not None:
                    idle_for = (datetime.now(timezone.utc) - heartbeat_at).total_seconds()
                if status_key != last_status_key:
                    detail = f"WAIT step={step_id} phase={status_payload.get('phase')} state={status_payload.get('state')}"
                    if run_dir:
                        detail += f" child_run={run_dir}"
                    if current_command:
                        detail += f" command={current_command}"
                    detail += f" note={status_payload.get('message')}"
                    self.log(detail)
                    self.emit_status_event(
                        step_id=step_id,
                        state=str(status_payload.get("state")),
                        phase=str(status_payload.get("phase")),
                        message=str(status_payload.get("message")),
                        run_dir=run_dir,
                        command=current_command,
                        status_path=str(status_file),
                    )
                    last_status_key = status_key
                    last_log_at = now
                elif now - last_log_at >= 15:
                    elapsed = self.format_seconds(now - wait_started_at)
                    if idle_for is not None and idle_for > 15:
                        detail = f"STALL-SUSPECTED step={step_id} phase={status_payload.get('phase')} idle={self.format_seconds(idle_for)}"
                        if run_dir:
                            detail += f" child_run={run_dir}"
                        self.log(detail)
                        self.emit_status_event(
                            step_id=step_id,
                            state="stall-suspected",
                            phase=str(status_payload.get("phase")),
                            message=f"No child heartbeat for {self.format_seconds(idle_for)}.",
                            run_dir=run_dir,
                            command=current_command,
                            status_path=str(status_file),
                        )
                    else:
                        detail = f"WAIT step={step_id} phase={status_payload.get('phase')} elapsed={elapsed}"
                        if run_dir:
                            detail += f" child_run={run_dir}"
                        if current_command:
                            detail += f" command={current_command}"
                        self.log(detail)
                        self.emit_status_event(
                            step_id=step_id,
                            state=str(status_payload.get("state")),
                            phase=str(status_payload.get("phase")),
                            message=f"Child runner still healthy after {elapsed}.",
                            run_dir=run_dir,
                            command=current_command,
                            status_path=str(status_file),
                        )
                    last_log_at = now
            elif now - last_log_at >= 15:
                elapsed = self.format_seconds(now - wait_started_at)
                self.log(f"STALL-SUSPECTED step={step_id} phase=starting elapsed={elapsed} child_status=pending")
                self.emit_status_event(
                    step_id=step_id,
                    state="stall-suspected",
                    phase="starting",
                    message=f"No child status file visible after {elapsed}.",
                    run_dir=None,
                    status_path=str(status_file),
                )
                last_log_at = now
            time.sleep(1)
        stdout_text, stderr_text = proc.communicate()
        if not stdout_text.strip():
            raise RuntimeError(f"runner returned no JSON summary: {stderr_text.strip()}")
        summary = json.loads(stdout_text.strip().splitlines()[-1])
        return summary

    def mark_step_failure(self, *, step_record: dict[str, Any], reason: str, summary: dict[str, Any] | None = None, command_receipt: dict[str, Any] | None = None) -> None:
        self.status = "failed"
        self.failed_reason = reason
        self.stop_reason = "failed"
        step_record["status"] = "failed"
        step_record["failed_reason"] = reason
        if summary is not None:
            step_record["summary"] = summary
        if command_receipt is not None:
            step_record["command_receipt"] = command_receipt
        self.log(f"FAILED {reason}")
        self.append_jsonl(self.steps_path, step_record)

    def execute_plan(self, plan: dict[str, Any]) -> None:
        index = 0
        while index < len(plan["steps"]):
            step = plan["steps"][index]
            step_record = {
                "timestamp": self.now(),
                "id": step["id"],
                "type": step["type"],
                "detail": step["detail"],
                "status": "pending",
            }
            if step["type"] == "read-file":
                path = (self.repo_root / step["detail"]).resolve()
                self.log(f"READ {step['detail']}")
                self.read_file(path, "agent-step")
                summary = self.runner_summary(
                    mode="repo-read",
                    prompt="Receipt-only autonomous repo-read step.",
                    step_id=int(step["id"]),
                    paths=[str(path.relative_to(self.repo_root))],
                )
                if summary["exit_code"] != 0:
                    self.mark_step_failure(
                        step_record=step_record,
                        reason=f"repo-read step failed: {step['detail']}",
                        summary=summary,
                    )
                    return
                step_record["status"] = "completed"
                step_record["summary"] = summary
            elif step["type"] == "run-command":
                command = step["detail"]
                classification = self.classify_command(command)
                if classification == "destructive":
                    self.status = "blocked"
                    self.blocked_reason = f"destructive command blocked: {command}"
                    self.blocked_operations.append(command)
                    self.log(f"BLOCKED destructive command: {command}")
                    step_record["status"] = "blocked"
                    step_record["blocked_reason"] = self.blocked_reason
                    self.append_jsonl(self.steps_path, step_record)
                    return
                if classification != "read-only" and self.config.approval_mode == "read-only":
                    self.status = "blocked"
                    self.blocked_reason = f"command requires approval: {command}"
                    self.blocked_operations.append(command)
                    self.log(f"BLOCKED command requires approval: {command}")
                    step_record["status"] = "blocked"
                    step_record["blocked_reason"] = self.blocked_reason
                    self.append_jsonl(self.steps_path, step_record)
                    return
                if classification != "read-only" and self.config.approval_mode == "on-request":
                    self.status = "blocked"
                    self.blocked_reason = f"approval required before command: {command}"
                    self.blocked_operations.append(command)
                    self.log(f"APPROVAL REQUIRED command: {command}")
                    step_record["status"] = "blocked"
                    step_record["blocked_reason"] = self.blocked_reason
                    self.append_jsonl(self.steps_path, step_record)
                    return
                if classification == "mutating" and self.config.approval_mode == "workspace-write":
                    self.warned_operations.append(f"workspace-write mutating command: {command}")
                if classification == "mutating" and self.config.approval_mode == "full-access":
                    self.warned_operations.append(f"full-access mutating command: {command}")
                self.log(f"EXEC {command}")
                summary, command_receipt = self.execute_repo_command(int(step["id"]), command, classification, "Autonomous repo-execution step.")
                if summary["exit_code"] != 0:
                    self.mark_step_failure(
                        step_record=step_record,
                        reason=f"repo-execution step failed: {command}",
                        summary=summary,
                        command_receipt=command_receipt,
                    )
                    return
                step_record["status"] = "completed"
                step_record["summary"] = summary
                step_record["command_receipt"] = command_receipt
            elif step["type"] in {"search-files", "list-files"}:
                detail = step["detail"]
                limit = int(detail.get("limit", 5))
                if step["type"] == "search-files":
                    pattern = detail["pattern"]
                    roots = " ".join(shlex.quote(root) for root in detail.get("roots", ["."]))
                    command = f'rg -l --hidden --glob "!node_modules" --glob "!.git" {shlex.quote(pattern)} {roots} | head -n {limit}'
                    self.log(f"SEARCH {pattern}")
                    failure_reason = f"search step failed: {pattern}"
                else:
                    root = detail["root"]
                    command = f"rg --files {shlex.quote(root)} | head -n {limit}"
                    self.log(f"LIST {root}")
                    failure_reason = f"list-files step failed: {root}"
                summary, command_receipt = self.execute_repo_command(int(step["id"]), command, "read-only", "Autonomous repo search step.")
                if summary["exit_code"] != 0:
                    self.mark_step_failure(
                        step_record=step_record,
                        reason=failure_reason,
                        summary=summary,
                        command_receipt=command_receipt,
                    )
                    return
                stdout_path = command_receipt.get("stdout_path")
                candidates: list[str] = []
                if stdout_path:
                    stdout_text = Path(stdout_path).read_text(encoding="utf-8")
                    for line in stdout_text.splitlines():
                        normalized = self.normalize_freeform_repo_path(line.strip())
                        if normalized is not None:
                            candidates.append(normalized)
                step_record["status"] = "completed"
                step_record["summary"] = summary
                step_record["command_receipt"] = command_receipt
                step_record["candidates"] = candidates
            elif step["type"] in {"edit-file", "create-file"}:
                if self.config.approval_mode in {"read-only", "on-request"}:
                    self.status = "blocked"
                    self.blocked_reason = f"edit requires higher approval mode: {step['detail']}"
                    self.blocked_operations.append(str(step["detail"]))
                    self.log(f"BLOCKED edit requires higher approval: {step['detail']}")
                    step_record["status"] = "blocked"
                    step_record["blocked_reason"] = self.blocked_reason
                    self.append_jsonl(self.steps_path, step_record)
                    return
                edit_result = self.perform_edit(step)
                self.log(f"EDIT {edit_result['action']} {edit_result['path']}")
                step_record["status"] = "completed"
                step_record["edit"] = edit_result
            elif step["type"] == "write-report":
                report_path = Path(step["detail"])
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(
                    (
                        f"OSS agent report for {self.prp_path.name}\n"
                        f"approval_mode={self.config.approval_mode}\n"
                        f"run_dir={self.run_dir}\n"
                        f"touched_files={json.dumps(self.touched_files)}\n"
                        f"commands_run={len(self.command_receipts)}\n"
                    ),
                    encoding="utf-8",
                )
                self.final_report_path = str(report_path)
                self.log(f"REPORT {report_path}")
                step_record["status"] = "completed"
            elif step["type"] == "mutating-request":
                reason = f"mutating action requested: {step['detail']}"
                if self.config.approval_mode == "read-only":
                    self.status = "blocked"
                    self.blocked_reason = reason
                    self.log(f"BLOCKED {reason}")
                    step_record["status"] = "blocked"
                    step_record["blocked_reason"] = reason
                    self.append_jsonl(self.steps_path, step_record)
                    return
                self.status = "blocked"
                self.blocked_reason = f"approval required before mutating action: {step['detail']}"
                self.log(f"APPROVAL REQUIRED {step['detail']}")
                step_record["status"] = "blocked"
                step_record["blocked_reason"] = self.blocked_reason
                self.append_jsonl(self.steps_path, step_record)
                return
            elif step["type"] == "blocked-requires-higher-capability":
                detail = step["detail"]
                self.soft_blocked_steps.append(detail)
                self.log(f"SOFT BLOCKED {detail}")
                step_record["status"] = "blocked"
                step_record["blocked_reason"] = detail
            self.append_jsonl(self.steps_path, step_record)
            updated_plan = self.replan_freeform(plan, step, step_record)
            if updated_plan is not None:
                plan = updated_plan
            index += 1

    def build_plan(self, parsed: dict[str, Any]) -> dict[str, Any]:
        steps = []
        step_id = 1
        for step_type, detail in parsed["directives"]["ordered_steps"]:
            steps.append({"id": step_id, "type": step_type, "detail": detail})
            step_id += 1
        plan = {
            "approval_mode": self.config.approval_mode,
            "prp_path": str(self.prp_path),
            "referenced_paths": parsed["referenced_paths"],
            "output_targets": parsed["directives"].get("output_targets", []),
            "steps": steps,
        }
        self.plan_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        return plan

    def run(self) -> int:
        self.write_task_artifact()
        if self.source_type == "prp":
            assert self.prp_path is not None
            self.log(f"START approval_mode={self.config.approval_mode} prp={self.prp_path}")
            prp_text = self.read_file(self.prp_path, "prp")
            parsed = self.parse_prp(prp_text)
            for reference in parsed["referenced_paths"]:
                reference_path = Path(reference)
                if reference_path.exists():
                    self.read_file(reference_path, "referenced-input")
            plan = self.build_plan(parsed)
        else:
            assert self.task_request is not None
            self.log(f"START approval_mode={self.config.approval_mode} task={self.task_request}")
            interpretation = self.interpret_freeform_task(self.task_request)
            plan = self.build_freeform_plan(interpretation)
        self.log(f"PLAN steps={len(plan['steps'])}")
        try:
            self.execute_plan(plan)
        except Exception as exc:
            self.status = "failed"
            self.failed_reason = str(exc)
            self.stop_reason = self.stop_reason or "error"
            self.log(f"ERROR {exc}")
        if self.status == "running":
            if self.source_type == "freeform" and len(plan["steps"]) >= self.max_step_budget and self.replans_used >= self.max_replans:
                self.stop_reason = self.stop_reason or "step_budget_exhausted"
            self.status = "partial" if self.soft_blocked_steps else "completed"
        if self.blocked_reason and self.stop_reason is None:
            self.stop_reason = "blocked"
        if self.failed_reason and self.stop_reason is None:
            self.stop_reason = "failed"
        self.finalize_freeform_summary(plan)
        self.write_receipt()
        self.write_transcript()
        self.write_final_summary(plan)
        return 0 if self.status == "completed" else 1


AutonomousPRPRunner = AutonomousAgentRunner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OSS autonomous PRP runner.")
    parser.add_argument("--version", action="store_true", help="Show version and exit.")
    subparsers = parser.add_subparsers(dest="command")
    run_parser = subparsers.add_parser("run-prp", help="Run a PRP under the active approval rules.")
    run_parser.add_argument("prp_path", help="Path to the PRP markdown file.")
    run_parser.add_argument("--approval", choices=["read-only", "on-request", "workspace-write", "full-access"], required=True, help="Approval mode for the run.")
    run_parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Model tag to use. Default: {DEFAULT_MODEL}")
    run_parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"Timeout seconds for runner calls. Default: {DEFAULT_TIMEOUT}")
    run_parser.add_argument("--plain", action="store_true", help="Reduce decorative output.")
    run_parser.add_argument("--repo-root", help="Target repository root. Default: current working directory or OSS_REPO_ROOT.")
    run_parser.add_argument("--summary-file", help="Write a machine-readable turn summary JSON file.")
    task_parser = subparsers.add_parser("run-task", help="Run a freeform task under the active approval rules.")
    task_parser.add_argument("task_request", help="Natural-language task request.")
    task_parser.add_argument("--approval", choices=["read-only", "on-request", "workspace-write", "full-access"], required=True, help="Approval mode for the run.")
    task_parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Model tag to use. Default: {DEFAULT_MODEL}")
    task_parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"Timeout seconds for runner calls. Default: {DEFAULT_TIMEOUT}")
    task_parser.add_argument("--plain", action="store_true", help="Reduce decorative output.")
    task_parser.add_argument("--repo-root", help="Target repository root. Default: current working directory or OSS_REPO_ROOT.")
    task_parser.add_argument("--summary-file", help="Write a machine-readable turn summary JSON file.")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.version:
        print(APP_VERSION)
        return 0
    if args.command not in {"run-prp", "run-task"}:
        parser.print_help()
        return 0
    config = AgentConfig(
        approval_mode=args.approval,
        model=args.model,
        timeout_seconds=args.timeout,
        plain=args.plain,
        repo_root=resolve_repo_root(getattr(args, "repo_root", None)),
    )
    print(f"OSS Agent | approval={args.approval} | repo={config.repo_root}")
    if args.command == "run-prp":
        prp_path = Path(args.prp_path)
        if not prp_path.is_absolute():
            prp_path = (config.repo_root / prp_path).resolve()
        if not prp_path.exists():
            print(f"PRP not found: {prp_path}", file=sys.stderr)
            return 1
        runner = AutonomousAgentRunner(config, prp_path=prp_path)
        route = "run-prp"
    else:
        runner = AutonomousAgentRunner(config, task_request=args.task_request)
        route = "run-task"
    exit_code = runner.run()
    summary_file = getattr(args, "summary_file", None)
    if summary_file:
        payload = {
            "route": route,
            "status": runner.status,
            "approval_mode": config.approval_mode,
            "run_dir": str(runner.run_dir),
            "receipt_path": str(runner.receipt_path),
            "final_summary_path": str(runner.final_summary_path),
            "report_path": runner.final_report_path,
            "blocked_reason": runner.blocked_reason,
            "failed_reason": runner.failed_reason,
            "assistant_response": runner.result_summary,
            "started_at": runner.started_at,
            "finished_at": runner.now(),
        }
        Path(summary_file).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
