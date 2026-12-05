"""Post-edit static diagnostics (lint / type-check / vet) using locally installed tools only."""

import importlib.util
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

LINT_TIMEOUT_CAP = 20
MAX_DIAG_LINES = 15
MAX_DIAG_CHARS = 1_500
_JS_EXTS = frozenset({".js", ".jsx", ".mjs", ".cjs"})
_TS_EXTS = frozenset({".ts", ".tsx"})
_KNOWN_LANG_EXTS = frozenset({".py", ".go"}) | _JS_EXTS | _TS_EXTS
_BATCH_UNSAFE_CHARS = frozenset('&|<>^%"')


@dataclass(frozen=True)
class LintSpec:
    """One concrete diagnostic command and how to interpret its result."""

    label: str
    argv: List[str]
    issue_exit_codes: Tuple[int, ...] = (1,)
    filter_to_file: bool = False


def _relative_target(work_dir: Path, filename: str) -> Optional[str]:
    """Resolve the edited file to a workspace-relative POSIX path, or None when outside."""
    root = work_dir.resolve()
    target = Path(filename)
    resolved = (target if target.is_absolute() else root / target).resolve()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return None


def _local_node_bin(work_dir: Path, name: str, rel: str) -> Optional[str]:
    """Locate a project-local node binary; never trigger npx downloads."""
    candidates = (f"{name}.cmd", name) if sys.platform == "win32" else (name,)
    for cand in candidates:
        path = work_dir / "node_modules" / ".bin" / cand
        if path.is_file():
            # Windows 批处理参数存在注入风险：文件名含元字符时不经 .cmd 执行
            if cand.endswith(".cmd") and any(ch in rel for ch in _BATCH_UNSAFE_CHARS):
                return None
            return str(path)
    return None


def _python_spec(rel: str) -> Optional[LintSpec]:
    """Prefer ruff (binary, then module), then pyflakes."""
    ruff = shutil.which("ruff")
    ruff_args = ["check", "--output-format", "concise", "--no-fix", "--quiet", rel]
    if ruff:
        return LintSpec("ruff", [ruff, *ruff_args])
    if importlib.util.find_spec("ruff"):
        return LintSpec("ruff", [sys.executable, "-m", "ruff", *ruff_args])
    if importlib.util.find_spec("pyflakes"):
        return LintSpec("pyflakes", [sys.executable, "-m", "pyflakes", rel])
    return None


def _node_spec(work_dir: Path, rel: str, ext: str) -> Optional[LintSpec]:
    """TS files prefer project tsc type-check; JS/TS fall back to project-local eslint."""
    if ext in _TS_EXTS and (work_dir / "tsconfig.json").is_file():
        tsc = _local_node_bin(work_dir, "tsc", rel)
        if tsc:
            return LintSpec("tsc", [tsc, "--noEmit", "--pretty", "false", "-p", "tsconfig.json"], (1, 2), True)
    eslint = _local_node_bin(work_dir, "eslint", rel)
    if eslint:
        return LintSpec("eslint", [eslint, "--format", "unix", rel])
    return None


def resolve_lint_spec(work_dir: Path, rel: str) -> Optional[LintSpec]:
    """Pick the diagnostic command for a file extension based on locally available tools."""
    ext = Path(rel).suffix.lower()
    if ext == ".py":
        return _python_spec(rel)
    if ext in _JS_EXTS or ext in _TS_EXTS:
        return _node_spec(work_dir, rel, ext)
    if ext == ".go":
        go = shutil.which("go")
        pkg = Path(rel).parent.as_posix()
        return LintSpec("go vet", [go, "vet", f"./{pkg}" if pkg != "." else "."]) if go else None
    return None


def _issue_lines(output: str, rel: str, filter_to_file: bool) -> List[str]:
    """Extract non-empty diagnostic lines, optionally only those mentioning the edited file."""
    lines = [ln.rstrip() for ln in output.splitlines() if ln.strip()]
    if filter_to_file:
        lines = [ln for ln in lines if rel in ln.replace("\\", "/")]
    return lines


def _format_issues(label: str, lines: List[str]) -> str:
    """Render bounded diagnostic lines for the model to fix."""
    shown, used = [], 0
    for ln in lines[:MAX_DIAG_LINES]:
        if used + len(ln) > MAX_DIAG_CHARS:
            break
        shown.append(f"  {ln}")
        used += len(ln) + 1
    more = f"\n  …(另有 {len(lines) - len(shown)} 条未显示)" if len(lines) > len(shown) else ""
    return f"🔎 静态诊断 ({label}) 发现 {len(lines)} 处问题，请修复：\n" + "\n".join(shown) + more


def run_post_edit_diagnostics(work_dir: Path, filename: str, timeout: int = LINT_TIMEOUT_CAP) -> Optional[str]:
    """Run the matching local linter on an edited file and return a concise feedback line."""
    rel = _relative_target(work_dir, filename)
    if rel is None or Path(rel).suffix.lower() not in _KNOWN_LANG_EXTS:
        return None
    spec = resolve_lint_spec(work_dir, rel)
    if spec is None:
        return "🔎 静态诊断已跳过：本机未检测到该语言可用的 lint 工具。"
    from tiancode.tools.execution import _run_managed_process

    effective = max(1, min(int(timeout), LINT_TIMEOUT_CAP))
    res = _run_managed_process(spec.argv, work_dir, use_shell=False, timeout=effective)
    if res.timed_out:
        return f"🔎 静态诊断 ({spec.label}) 超时（超过 {effective} 秒），已终止。"
    if res.exit_code == 0:
        return f"🔎 静态诊断 ({spec.label}) 通过。"
    if res.exit_code in spec.issue_exit_codes:
        lines = _issue_lines(f"{res.stdout}\n{res.stderr}", rel, spec.filter_to_file)
        return _format_issues(spec.label, lines) if lines else f"🔎 静态诊断 ({spec.label}) 当前文件未发现问题。"
    detail = (res.stderr.strip() or res.stdout.strip()).splitlines()
    return f"🔎 静态诊断 ({spec.label}) 执行异常 (Exit {res.exit_code}): {detail[0][:200] if detail else '无输出'}"
