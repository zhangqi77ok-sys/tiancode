"""Managed background shell processes (dev servers, watchers) with bounded output ring buffers."""

import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Deque, Dict, List, Optional, Tuple

from tiancode.tools.execution import (
    _decode_process_bytes,
    get_sanitized_env,
    kill_process_tree,
    shell_block_reason,
    truncate_output,
)

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

MAX_BACKGROUND_PROCESSES = 5
MAX_BUFFER_LINES = 2_000
DEFAULT_TAIL_LINES = 60
MAX_TAIL_LINES = 300
STARTUP_PEEK_SECONDS = 2.0
MAX_WAIT_SECONDS = 30
POLL_INTERVAL_SECONDS = 0.1
STOP_GRACE_SECONDS = 3
READER_DRAIN_SECONDS = 1.0
_WIN_FLAGS = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP


@dataclass
class BackgroundProcess:
    """A tracked background process and its bounded merged stdout/stderr buffer."""

    process_id: str
    command: str
    proc: subprocess.Popen
    started_at: float
    lines: Deque[str] = field(default_factory=lambda: deque(maxlen=MAX_BUFFER_LINES))
    total_lines: int = 0
    read_cursor: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    reader: Optional[threading.Thread] = None

    def drain(self) -> None:
        """After exit, let the reader thread flush the final output lines."""
        if self.proc.poll() is not None and self.reader is not None:
            self.reader.join(timeout=READER_DRAIN_SECONDS)

    def status(self) -> str:
        code = self.proc.poll()
        return "运行中" if code is None else f"已退出 (Exit {code})"

    def snapshot(self, since: int) -> Tuple[List[str], int, int]:
        """Return (lines since cursor, lines rolled out of buffer, new total) atomically."""
        with self.lock:
            available = list(self.lines)
            total = self.total_lines
        first_index = total - len(available)
        start = max(since, first_index)
        return available[start - first_index:], max(0, first_index - since), total


def _pump_output(bp: BackgroundProcess) -> None:
    """Reader thread: append decoded output lines into the ring buffer until EOF."""
    stream = bp.proc.stdout
    if stream is None:
        return
    for raw in iter(stream.readline, b""):
        text = _decode_process_bytes(raw).rstrip("\r\n")
        with bp.lock:
            bp.lines.append(text)
            bp.total_lines += 1
    stream.close()


class BackgroundProcessManager:
    """Starts, inspects, and terminates guarded background shell processes for one engine."""

    def __init__(self, work_dir_getter: Callable[[], Path]) -> None:
        self._work_dir_getter = work_dir_getter
        self._processes: Dict[str, BackgroundProcess] = {}
        self._counter = 0
        self._lock = threading.Lock()

    def _running_count(self) -> int:
        return sum(1 for bp in self._processes.values() if bp.proc.poll() is None)

    def _spawn(self, command: str, work_dir: Path) -> subprocess.Popen:
        return subprocess.Popen(
            command,
            cwd=str(work_dir),
            shell=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=get_sanitized_env(),
            creationflags=_WIN_FLAGS if sys.platform == "win32" else 0,
            start_new_session=(sys.platform != "win32"),
        )

    def start(self, command: str) -> str:
        """Start a guarded background command and return its id with a short startup peek."""
        work_dir = Path(self._work_dir_getter()).resolve()
        reason = shell_block_reason(command, work_dir)
        if reason:
            return f"⚠️ 安全拦截 (Security guardrail)：{reason}"
        with self._lock:
            if self._running_count() >= MAX_BACKGROUND_PROCESSES:
                return f"❌ 后台进程已达上限 ({MAX_BACKGROUND_PROCESSES} 个)，请先用 stop_background 停止不再需要的进程。"
            self._counter += 1
            process_id = f"bg-{self._counter}"
        try:
            proc = self._spawn(command, work_dir)
        except OSError as exc:
            return f"❌ 后台进程启动失败: {exc}"
        bp = BackgroundProcess(process_id=process_id, command=command, proc=proc, started_at=time.time())
        bp.reader = threading.Thread(target=_pump_output, args=(bp,), daemon=True)
        bp.reader.start()
        with self._lock:
            self._processes[process_id] = bp
        # 启动窗口内持续收集输出：既能看到 dev server 的多行启动日志，也能及时发现立即退出的命令
        deadline = time.monotonic() + STARTUP_PEEK_SECONDS
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(POLL_INTERVAL_SECONDS)
        bp.drain()
        return f"🚀 已启动后台进程 [{process_id}] (PID {proc.pid}) · {bp.status()}\n{self._render_new(bp, DEFAULT_TAIL_LINES)}"

    @staticmethod
    def _wait_for_output(bp: BackgroundProcess, seconds: float) -> None:
        """Wait until new output arrives, the process exits, or the deadline passes."""
        deadline = time.monotonic() + seconds
        baseline = bp.total_lines
        while time.monotonic() < deadline and bp.proc.poll() is None and bp.total_lines == baseline:
            time.sleep(POLL_INTERVAL_SECONDS)

    @staticmethod
    def _render_new(bp: BackgroundProcess, tail_lines: int) -> str:
        """Render output since the last read and advance the read cursor."""
        new_lines, rolled, total = bp.snapshot(bp.read_cursor)
        bp.read_cursor = total
        if not new_lines:
            return "（自上次读取后暂无新输出）"
        shown = new_lines[-tail_lines:]
        notes = []
        if rolled:
            notes.append(f"…(有 {rolled} 行已滚出缓冲区)")
        if len(new_lines) > len(shown):
            notes.append(f"…(省略较早的 {len(new_lines) - len(shown)} 行新输出)")
        return truncate_output("\n".join([*notes, *shown]))

    def _get(self, process_id: str) -> Optional[BackgroundProcess]:
        with self._lock:
            return self._processes.get(process_id.strip())

    def read(self, process_id: str, tail_lines: int = DEFAULT_TAIL_LINES, wait_seconds: int = 0) -> str:
        """Return status plus output produced since the previous read, optionally waiting for more."""
        bp = self._get(process_id)
        if bp is None:
            return f"❌ 未找到后台进程 '{process_id}'。当前进程: {self.list_ids() or '无'}"
        if wait_seconds > 0:
            self._wait_for_output(bp, min(int(wait_seconds), MAX_WAIT_SECONDS))
        bp.drain()
        safe_tail = max(1, min(int(tail_lines), MAX_TAIL_LINES))
        return f"📟 [{bp.process_id}] {bp.status()} · {bp.command[:80]}\n{self._render_new(bp, safe_tail)}"

    def stop(self, process_id: str) -> str:
        """Terminate a background process tree and report its final output."""
        bp = self._get(process_id)
        if bp is None:
            return f"❌ 未找到后台进程 '{process_id}'。当前进程: {self.list_ids() or '无'}"
        kill_process_tree(bp.proc)
        try:
            bp.proc.wait(timeout=STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            return f"⚠️ 已发送终止信号，但 [{bp.process_id}] 在 {STOP_GRACE_SECONDS}s 内未退出，请稍后用 list_background_processes 复查。"
        bp.drain()
        return f"🛑 已停止后台进程 [{bp.process_id}] · {bp.status()}\n{self._render_new(bp, 20)}"

    def list_ids(self) -> str:
        with self._lock:
            return ", ".join(self._processes)

    def describe(self) -> str:
        """List tracked background processes with status and uptime."""
        with self._lock:
            items = list(self._processes.values())
        if not items:
            return "ℹ️ 当前没有后台进程。"
        rows = [
            f"• [{bp.process_id}] PID {bp.proc.pid} · {bp.status()} · 已运行 {time.time() - bp.started_at:.0f}s · {bp.command[:80]}"
            for bp in items
        ]
        return "📋 后台进程列表：\n" + "\n".join(rows)

    def stop_all(self) -> None:
        """Kill every still-running background process (engine shutdown)."""
        with self._lock:
            items = list(self._processes.values())
        for bp in items:
            if bp.proc.poll() is None:
                kill_process_tree(bp.proc)


def create_background_tools(manager: BackgroundProcessManager) -> List["BaseTool"]:
    """Build background process tools bound to a manager."""
    from langchain_core.tools import tool

    @tool
    def shell_background(command: str) -> str:
        """在后台启动常驻命令（dev server、watch、长时间服务等）并立即返回进程 ID 与启动输出，不阻塞对话。"""
        return manager.start(command)

    @tool
    def read_background_output(process_id: str, tail_lines: int = DEFAULT_TAIL_LINES, wait_seconds: int = 0) -> str:
        """读取后台进程自上次读取以来的新输出与运行状态；wait_seconds>0 时最多等待指定秒数（上限 30）以获取新输出。"""
        return manager.read(process_id, tail_lines=tail_lines, wait_seconds=wait_seconds)

    @tool
    def stop_background(process_id: str) -> str:
        """停止由 shell_background 启动的后台进程（连同其子进程树）。"""
        return manager.stop(process_id)

    @tool
    def list_background_processes() -> str:
        """列出当前会话启动的全部后台进程及其状态。"""
        return manager.describe()

    return [shell_background, read_background_output, stop_background, list_background_processes]
