"""Project/global Markdown slash command templates (.tiancode/commands/*.md) expanded into task prompts."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

import yaml

COMMAND_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
MAX_TEMPLATE_BYTES = 20_000
ARGUMENTS_TOKEN = "$ARGUMENTS"


@dataclass(frozen=True)
class CustomCommand:
    """A user-defined slash command backed by a Markdown prompt template."""

    name: str
    description: str
    body: str
    source: str
    path: Path


def global_commands_dir() -> Path:
    return Path.home() / ".tiancode" / "commands"


def project_commands_dir(work_dir: Path) -> Path:
    return Path(work_dir).resolve() / ".tiancode" / "commands"


def _split_frontmatter(content: str) -> Tuple[str, str]:
    """Return (description, body) from an optional YAML frontmatter block."""
    if not content.startswith("---"):
        return "", content.strip()
    parts = content.split("---", 2)
    if len(parts) < 3:
        return "", content.strip()
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        meta = {}
    desc = str(meta.get("description", "")).strip() if isinstance(meta, dict) else ""
    return desc, parts[2].strip()


def _load_dir(directory: Path, source: str, reserved: set) -> Dict[str, CustomCommand]:
    """Load valid templates from one directory; links, oversized files, and reserved names are skipped."""
    from tiancode.core.path_safety import is_shared_hardlink

    found: Dict[str, CustomCommand] = {}
    if not directory.is_dir() or directory.is_symlink():
        return found
    for path in sorted(directory.glob("*.md")):
        stem = path.stem.lower()
        if not COMMAND_NAME_RE.match(stem) or stem in reserved:
            continue
        if path.is_symlink() or is_shared_hardlink(path) or path.stat().st_size > MAX_TEMPLATE_BYTES:
            continue
        desc, body = _split_frontmatter(path.read_text(encoding="utf-8-sig", errors="replace"))
        if body:
            found[f"/{stem}"] = CustomCommand(f"/{stem}", desc or f"自定义命令 ({source})", body, source, path)
    return found


def load_custom_commands(work_dir: Path, reserved: Iterable[str] = ()) -> Dict[str, CustomCommand]:
    """Merge global then project templates (project wins); built-in command names cannot be overridden."""
    reserved_names = {r.lstrip("/").lower() for r in reserved}
    commands = _load_dir(global_commands_dir(), "global", reserved_names)
    commands.update(_load_dir(project_commands_dir(work_dir), "project", reserved_names))
    return commands


def expand_command(command: CustomCommand, arguments: str) -> str:
    """Substitute $ARGUMENTS, or append the arguments when the template has no placeholder."""
    args = arguments.strip()
    if ARGUMENTS_TOKEN in command.body:
        return command.body.replace(ARGUMENTS_TOKEN, args)
    return f"{command.body}\n\n{args}" if args else command.body


def expand_custom_prompt(text: str, work_dir: Path, reserved: Iterable[str] = ()) -> Optional[str]:
    """Expand '/name args' into its template prompt, or None when it is not a custom command."""
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    parts = stripped.split(maxsplit=1)
    command = load_custom_commands(work_dir, reserved).get(parts[0].lower())
    if command is None:
        return None
    return expand_command(command, parts[1] if len(parts) > 1 else "")
