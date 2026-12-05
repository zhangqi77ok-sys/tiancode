"""User-configurable lifecycle hooks (PreToolUse / PostToolUse / Stop) with project trust gating."""

import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Pattern, Tuple

HOOK_EVENTS = ("PreToolUse", "PostToolUse", "Stop")
DEFAULT_HOOK_TIMEOUT = 10
MAX_HOOK_TIMEOUT = 60
MAX_HOOK_OUTPUT_CHARS = 1_000
BLOCK_EXIT_CODE = 2
HOOKS_FILENAME = "hooks.json"
_NO_WINDOW = 0x08000000


@dataclass(frozen=True)
class HookSpec:
    """One configured hook command bound to an event and optional tool-name matcher."""

    event: str
    command: str
    matcher: Optional[Pattern[str]]
    matcher_text: str
    timeout: int
    source: str

    def matches(self, tool_name: str) -> bool:
        return self.matcher is None or bool(self.matcher.fullmatch(tool_name))


@dataclass(frozen=True)
class HookOutcome:
    """Result of PreToolUse hooks: whether the call is blocked and why."""

    blocked: bool = False
    feedback: str = ""


@dataclass(frozen=True)
class _HookRun:
    exit_code: int
    output: str
    timed_out: bool


def global_hooks_path() -> Path:
    return Path.home() / ".tiancode" / HOOKS_FILENAME


def trust_store_path() -> Path:
    return Path.home() / ".tiancode" / "trusted_hooks.json"


def project_hooks_path(work_dir: Path) -> Path:
    return Path(work_dir).resolve() / ".tiancode" / HOOKS_FILENAME


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_trust_store() -> Dict[str, str]:
    path = trust_store_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_project_hooks_trusted(path: Path) -> bool:
    """Project hooks run only when their exact content hash was trusted on this machine."""
    return _load_trust_store().get(str(path.resolve())) == _digest(path)


def trust_project_hooks(work_dir: Path) -> str:
    """Record the current project hooks file hash as trusted."""
    path = project_hooks_path(work_dir)
    if not path.is_file() or path.is_symlink():
        return f"ℹ️ 未找到项目 hooks 文件: {path}"
    store = _load_trust_store()
    store[str(path.resolve())] = _digest(path)
    target = trust_store_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    return f"✅ 已信任项目 hooks: {path}（文件内容变化后需重新信任）"


def _parse_entry(event: str, entry: Any, source: str) -> Tuple[Optional[HookSpec], str]:
    """Validate one hook entry; return (spec, error)."""
    if not isinstance(entry, dict) or not isinstance(entry.get("command"), str) or not entry["command"].strip():
        return None, f"[{source}] {event} 存在缺少 command 的无效条目，已忽略。"
    matcher_text = str(entry.get("matcher", "") or "").strip()
    try:
        matcher = None if matcher_text in ("", "*") else re.compile(matcher_text)
    except re.error as exc:
        return None, f"[{source}] {event} matcher 正则无效 ({exc})，已忽略。"
    raw_timeout = entry.get("timeout", DEFAULT_HOOK_TIMEOUT)
    timeout = raw_timeout if isinstance(raw_timeout, int) and not isinstance(raw_timeout, bool) and raw_timeout > 0 else DEFAULT_HOOK_TIMEOUT
    spec = HookSpec(event, entry["command"].strip(), matcher, matcher_text or "*", min(timeout, MAX_HOOK_TIMEOUT), source)
    return spec, ""


def parse_hooks_file(path: Path, source: str) -> Tuple[List[HookSpec], List[str]]:
    """Parse a hooks.json supporting both {"hooks": {...}} and top-level event maps."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return [], [f"[{source}] hooks 配置读取失败: {exc}"]
    events = data.get("hooks", data) if isinstance(data, dict) else {}
    specs: List[HookSpec] = []
    errors: List[str] = []
    for event in HOOK_EVENTS:
        for entry in events.get(event, []) if isinstance(events.get(event), list) else []:
            spec, err = _parse_entry(event, entry, source)
            if spec:
                specs.append(spec)
            if err:
                errors.append(err)
    return specs, errors


def _run_hook(spec: HookSpec, payload: Dict[str, Any], work_dir: Path, env_extra: Dict[str, str]) -> _HookRun:
    """Run a hook command with JSON payload on stdin, sanitized env, and process-tree timeout kill."""
    from tiancode.tools.execution import _decode_process_bytes, get_sanitized_env, kill_process_tree

    env = {**get_sanitized_env(), **env_extra, "TIANCODE_HOOK_EVENT": spec.event, "TIANCODE_PROJECT_DIR": str(work_dir)}
    try:
        proc = subprocess.Popen(
            spec.command, shell=True, cwd=str(work_dir), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW if sys.platform == "win32" else 0,
            start_new_session=(sys.platform != "win32"),
        )
    except OSError as exc:
        return _HookRun(-1, f"Hook 启动失败: {exc}", False)
    data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    try:
        out, err = proc.communicate(input=data, timeout=spec.timeout)
    except subprocess.TimeoutExpired:
        kill_process_tree(proc)
        proc.communicate()
        return _HookRun(-1, f"Hook 超时（>{spec.timeout}s）已终止", True)
    text = "\n".join(t for t in (_decode_process_bytes(out).strip(), _decode_process_bytes(err).strip()) if t)
    return _HookRun(proc.returncode, text[:MAX_HOOK_OUTPUT_CHARS], False)


class HookRunner:
    """Loads global + trusted project hooks and executes them around tool calls and turn end."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = Path(work_dir).resolve()
        self.specs: List[HookSpec] = []
        self.pending_warnings: List[str] = []
        self.reload(self.work_dir)

    def reload(self, work_dir: Optional[Path] = None) -> None:
        """(Re)load hooks; untrusted project hooks are skipped with a visible warning."""
        if work_dir is not None:
            self.work_dir = Path(work_dir).resolve()
        specs: List[HookSpec] = []
        warnings: List[str] = []
        gpath = global_hooks_path()
        if gpath.is_file():
            g_specs, g_err = parse_hooks_file(gpath, "global")
            specs.extend(g_specs)
            warnings.extend(g_err)
        ppath = project_hooks_path(self.work_dir)
        if ppath.is_file() and not ppath.is_symlink():
            if is_project_hooks_trusted(ppath):
                p_specs, p_err = parse_hooks_file(ppath, "project")
                specs.extend(p_specs)
                warnings.extend(p_err)
            else:
                warnings.append(f"检测到未信任的项目 hooks ({ppath})，出于安全未启用；确认内容后执行 /hooks trust 启用。")
        self.specs = specs
        self.pending_warnings = warnings

    def drain_warnings(self) -> List[str]:
        items, self.pending_warnings = self.pending_warnings, []
        return items

    def _matching(self, event: str, tool_name: str = "") -> List[HookSpec]:
        return [s for s in self.specs if s.event == event and (event == "Stop" or s.matches(tool_name))]

    def pre_tool_use(self, tool_name: str, tool_input: Any) -> HookOutcome:
        """Exit code 2 or timeout blocks the call (fail-closed); other failures only warn."""
        notes: List[str] = []
        for spec in self._matching("PreToolUse", tool_name):
            run = _run_hook(spec, {"event": spec.event, "tool_name": tool_name, "tool_input": tool_input}, self.work_dir, {"TIANCODE_TOOL_NAME": tool_name})
            if run.exit_code == BLOCK_EXIT_CODE or run.timed_out:
                return HookOutcome(True, f"⛔ 【Hook 拦截】PreToolUse ({spec.matcher_text}) 阻止了 '{tool_name}'：{run.output or '无说明'}")
            if run.exit_code != 0:
                notes.append(f"PreToolUse ({spec.matcher_text}) 返回 Exit {run.exit_code}: {run.output}")
        return HookOutcome(False, "\n".join(notes))

    def post_tool_use(self, tool_name: str, tool_input: Any, tool_output: str) -> str:
        """Return feedback to append to the tool result for the model."""
        parts: List[str] = []
        for spec in self._matching("PostToolUse", tool_name):
            payload = {"event": spec.event, "tool_name": tool_name, "tool_input": tool_input, "tool_output": tool_output[:MAX_HOOK_OUTPUT_CHARS]}
            run = _run_hook(spec, payload, self.work_dir, {"TIANCODE_TOOL_NAME": tool_name})
            if run.exit_code == BLOCK_EXIT_CODE:
                parts.append(f"⚠️ [Hook 要求处理] PostToolUse ({spec.matcher_text}): {run.output or '无说明'}")
            elif run.exit_code != 0 or run.output:
                parts.append(f"[Hook 反馈] PostToolUse ({spec.matcher_text}, Exit {run.exit_code}): {run.output}")
        return "\n".join(parts)

    def stop(self, session_id: str) -> List[str]:
        """Run Stop hooks at turn end; outputs are shown to the user only."""
        notices: List[str] = []
        for spec in self._matching("Stop"):
            run = _run_hook(spec, {"event": spec.event, "session_id": session_id}, self.work_dir, {"TIANCODE_SESSION_ID": session_id})
            if run.exit_code != 0 or run.output:
                notices.append(f"🪝 Stop Hook (Exit {run.exit_code}): {run.output or '无输出'}")
        return notices

    def describe(self) -> str:
        if not self.specs:
            return f"ℹ️ 当前未启用任何 hooks。全局配置: {global_hooks_path()} · 项目配置: {project_hooks_path(self.work_dir)}"
        rows = [f"• [{s.source}] {s.event} · matcher={s.matcher_text} · timeout={s.timeout}s · {s.command[:80]}" for s in self.specs]
        return "🪝 已启用 hooks：\n" + "\n".join(rows)
