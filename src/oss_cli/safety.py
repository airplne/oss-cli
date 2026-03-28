from __future__ import annotations

import re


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


def classify_command(command: str) -> str:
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
