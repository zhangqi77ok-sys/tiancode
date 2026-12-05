"""Core LangGraph-powered orchestration engine for TianCode."""

import http.client
import logging
import re
import signal
import ssl
import time
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Union
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import tools_condition

from tiancode.config.settings import Settings
from tiancode.core.git_store import GitSnapshotStore
from tiancode.core.history import InMemorySnapshotStore
from tiancode.core.llm_adapter import ReasonerChatOpenAI, ThinkTagStreamSplitter
from tiancode.core.llm_interrupt import abort_blocking_llm_reads
from tiancode.core.permissions import ApprovalPromptFn, PermissionGuard, PermissionMode
from tiancode.core.prompts import TIANCODE_SYSTEM_PROMPT
from tiancode.core.state import prune_messages
from tiancode.core.stream_events import (
    close_pending_tool_calls,
    iter_message_events,
    persist_engine_session,
    repair_pending_tool_calls,
    resume_engine_session,
)
from tiancode.core.tool_dispatcher import SafeToolDispatcher
from tiancode.domain.interfaces import SnapshotStore
from tiancode.tools.execution import create_execution_tools
from tiancode.tools.file_ops import create_file_tools


DEFAULT_RECURSION_LIMIT = 100
MAX_AUTO_STEP_CONTINUATIONS = 5

_TRANSIENT_CLASS_MARKERS = (
    "transporterror",
    "networkerror",
    "protocolerror",
    "timeoutexception",
    "connecterror",
    "writeerror",
    "proxyerror",
    "pooltimeout",
    "timeout",
    "ratelimit",
    "apiconnection",
    "remoteprotocol",
    "readerror",
    "internalservererror",
)
_TRANSIENT_MSG_MARKERS = (
    "timed out",
    "connection reset",
    "connection aborted",
    "eof occurred in violation of protocol",
    "incomplete chunked read",
    "peer closed connection",
    "server disconnected",
)


def _is_single_transient_error(exc: BaseException) -> bool:
    """Inspect one exception object (without chaining) for transient network/gateway markers."""
    if isinstance(exc, (TimeoutError, ConnectionError, BrokenPipeError, ssl.SSLError, http.client.IncompleteRead)):
        return True
    if getattr(exc, "status_code", None) in (408, 429, 500, 502, 503, 504):
        return True
    mro_names = " ".join(cls.__name__.lower() for cls in type(exc).__mro__)
    if any(marker in mro_names for marker in _TRANSIENT_CLASS_MARKERS):
        return True
    msg = str(exc).lower()
    return bool(re.search(r"\b(?:429|502|503|504)\b", msg)) or any(k in msg for k in _TRANSIENT_MSG_MARKERS)


def is_transient_llm_error(exc: Exception) -> bool:
    """Walk __cause__/__context__ chain (up to 6 levels) for transient transport, gateway, or rate-limit errors."""
    current: Optional[BaseException] = exc
    seen: set[int] = set()
    for _ in range(6):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        if _is_single_transient_error(current):
            return True
        current = current.__cause__ or current.__context__
    return False


class TianCodeEngine:
    """Orchestrates LLM, Tools, and LangGraph state machine."""

    def __init__(
        self,
        settings: Settings,
        snapshot_store: Optional[SnapshotStore] = None,
        permission_mode: Optional[Union[PermissionMode, str]] = None,
        permission_prompt_fn: Optional[ApprovalPromptFn] = None,
    ) -> None:
        self.settings = settings
        self._custom_snapshot_store = snapshot_store is not None
        initial_mode = (
            PermissionMode.from_value(permission_mode)
            if permission_mode is not None
            else (PermissionMode.ASK if permission_prompt_fn is not None else PermissionMode.AUTO)
        )
        self.permission_guard = PermissionGuard(mode=initial_mode, prompt_fn=permission_prompt_fn)

        # Adaptive store selection: Use GitSnapshotStore if inside git repo, else fallback to InMemorySnapshotStore
        self.snapshot_store = snapshot_store if snapshot_store is not None else self._select_snapshot_store(settings.work_dir)

        # 2. Session Store, Cognitive Memory, Usage Tracker & Subagent Runner
        from tiancode.core.cognitive_memory import CognitiveMemoryStore
        from tiancode.core.planner import TaskPlanner
        from tiancode.core.session_store import SessionStore
        from tiancode.core.subagent import SubagentRunner
        from tiancode.core.usage_meter import TokenUsageTracker

        self.session_store = SessionStore()
        self.memory_store = CognitiveMemoryStore()
        self.usage_tracker = TokenUsageTracker()
        self.active_session_id: str = "tiancode_repl"
        self.last_persist_error: Optional[str] = None

        self.planner = TaskPlanner()
        self.subagent_runner = SubagentRunner(
            work_dir=settings.work_dir,
            llm_client=None,
            usage_tracker=self.usage_tracker,
            model_name=settings.model,
        )
        self.bg_processes, self.hook_runner = self._create_runtime_extensions(settings)

        # 3. Dynamic Skills & Project Rules Extension
        from tiancode.core.project_rules import ProjectRulesLoader
        from tiancode.skills.loader import SkillLoader
        self.skill_loader = SkillLoader(workspace_dir=settings.work_dir)
        self.rules_loader = ProjectRulesLoader()

        # 4. Assemble LangGraph Workflow
        self.memory = InMemorySaver()
        from tiancode.core.mcp_service import McpService
        self.mcp = McpService(work_dir=settings.work_dir)
        self.mcp_manager = self.mcp.manager  # 兼容旧访问；新代码优先用 self.mcp
        self.reload_llm()

        # Track config file modification time for JIT dynamic sync
        self._last_config_mtime: float = 0.0
        self._init_config_mtime()
        # Per-task immutable system prompt snapshot to preserve provider KV Prompt Cache
        self._task_system_prompt: Optional[str] = None

    def _select_snapshot_store(self, work_dir: Path) -> SnapshotStore:
        git_store = GitSnapshotStore(work_dir=work_dir)
        return git_store if git_store.is_git_repo() else InMemorySnapshotStore(work_dir=work_dir)

    def _create_runtime_extensions(self, settings: Settings) -> tuple[Any, Any]:
        """Background process manager (follows workspace switches) and hooks (project hooks need /hooks trust)."""
        from tiancode.core.hooks import HookRunner
        from tiancode.tools.bg_process import BackgroundProcessManager

        return BackgroundProcessManager(lambda: self.settings.work_dir), HookRunner(settings.work_dir)

    def switch_workspace(
        self,
        target_dir: Union[Path, str],
        *,
        discard_snapshots: bool = True,
        session_id: Optional[str] = None,
    ) -> Path:
        """Validate and re-anchor sandbox, snapshot store, subagent, skills, and tools.

        ``discard_snapshots`` drops the undo set when the directory actually
        changes. Resume passes False so a failed checkpoint write can still
        roll the previous undo set back with the previous directory.
        """
        target_path = Path(target_dir).expanduser().resolve()
        if not target_path.exists() or not target_path.is_dir():
            raise ValueError(f"目标工作区目录不存在或不是有效目录: {target_dir}")

        try:
            previous = Path(self.settings.work_dir).expanduser().resolve()
        except OSError:
            previous = Path(self.settings.work_dir)
        moved = previous != target_path
        self.settings.work_dir = target_path
        if moved and discard_snapshots and not getattr(self, "_custom_snapshot_store", False):
            self.snapshot_store = self._select_snapshot_store(target_path)
        elif hasattr(self.snapshot_store, "work_dir"):
            self.snapshot_store.work_dir = target_path
            if moved and discard_snapshots and hasattr(self.snapshot_store, "clear"):
                self.snapshot_store.clear()
        self.subagent_runner.work_dir = target_path
        self.skill_loader.workspace_dir = target_path
        self._task_system_prompt = None
        if hasattr(self, "hook_runner"):
            self.hook_runner.reload(target_path)
        self.reload_llm()
        if hasattr(self, "memory_store"):
            self.memory_store.touch_workspace(
                target_path,
                session_id=session_id or self.active_session_id,
            )
        return target_path

    def _get_config_path(self, config_path: Optional[Path] = None) -> Path:
        from tiancode.config.settings import get_default_config_path
        return config_path or get_default_config_path()

    def _init_config_mtime(self, config_path: Optional[Path] = None) -> None:
        cfg = self._get_config_path(config_path)
        if cfg.exists():
            try:
                self._last_config_mtime = cfg.stat().st_mtime
            except Exception:
                self._last_config_mtime = 0.0

    def _register_tools(self) -> None:
        """Rebuild all engine tool closures from current settings."""
        from tiancode.skills.loader import create_skill_tools
        from tiancode.tools.bg_process import create_background_tools
        from tiancode.tools.git_ops import create_git_tools
        from tiancode.tools.memory_ops import create_memory_tools
        from tiancode.tools.plan_ops import create_plan_tools
        from tiancode.tools.subagent_ops import create_subagent_tools
        from tiancode.tools.web_ops import create_web_tools

        raw_timeout = getattr(self.settings, "timeout_seconds", 15)
        timeout_sec = raw_timeout if isinstance(raw_timeout, int) and not isinstance(raw_timeout, bool) and raw_timeout > 0 else 15
        verify_timeout = min(60, max(20, timeout_sec * 2))

        self.tools = [
            *create_file_tools(
                self.snapshot_store,
                self.settings.work_dir,
                auto_heal=self.settings.auto_heal,
                verify_timeout=verify_timeout,
            ),
            *create_skill_tools(self.skill_loader),
            *create_git_tools(self.settings.work_dir),
            *create_execution_tools(self.settings.work_dir, self.settings.timeout_seconds),
            *create_background_tools(self.bg_processes),
            *create_plan_tools(self.planner),
            *create_subagent_tools(self.subagent_runner),
            *create_memory_tools(self),
            *create_web_tools(),
            *self.mcp.as_langchain_tools(self.settings.work_dir),
        ]
        self.mcp_manager = self.mcp.manager

    def sync_config_if_changed(self, config_path: Optional[Path] = None) -> bool:
        """Inspect config file on disk; if modified, hot-reload settings and LLM immediately."""
        cfg_file = self._get_config_path(config_path)
        from tiancode.core.path_safety import is_shared_hardlink

        if cfg_file.is_symlink() or is_shared_hardlink(cfg_file) or not cfg_file.exists():
            return False

        try:
            current_mtime = cfg_file.stat().st_mtime
        except Exception:
            return False

        if current_mtime <= self._last_config_mtime:
            return False

        from tiancode.config.settings import load_user_config
        new_cfg = load_user_config(cfg_file)
        candidate: Dict[str, Any] = {
            "api_key": new_cfg.get("api_key", ""),
            "base_url": new_cfg.get("base_url", "https://api.deepseek.com"),
            "model": new_cfg.get("model", "deepseek-chat"),
        }
        for key in ("timeout_seconds", "max_history_messages", "max_context_chars"):
            val = new_cfg.get(key)
            candidate[key] = val if (isinstance(val, int) and not isinstance(val, bool) and val > 0) else getattr(self.settings, key)
        auto_heal_val = new_cfg.get("auto_heal")
        candidate["auto_heal"] = auto_heal_val if isinstance(auto_heal_val, bool) else self.settings.auto_heal

        differs = any(getattr(self.settings, k) != v for k, v in candidate.items())
        self._last_config_mtime = current_mtime

        if differs:
            for k, v in candidate.items():
                setattr(self.settings, k, v)
            self.reload_llm()
            return True

        return False

    def reload_llm(self) -> None:
        """Re-initialize LLM client, tool closures, and state machine when settings update."""
        self._register_tools()
        llm_timeout = max(120.0, float(self.settings.timeout_seconds) * 4)
        self.llm = ReasonerChatOpenAI(
            model=self.settings.model,
            api_key=self.settings.api_key or "sk-dummy",
            base_url=self.settings.base_url,
            temperature=self.settings.temperature,
            timeout=llm_timeout,
            max_retries=0,
            stream_usage=True,
        )
        self.subagent_runner.llm = self.llm
        self.subagent_runner.model_name = self.settings.model
        self.llm_with_tools = self.llm.bind_tools(self.tools)
        self.graph = self._build_graph()

    def _build_static_system_prompt(self) -> str:
        """Build the task-scoped static SystemMessage prefix (rules, skills, priming memory)."""
        skills_catalog = self.skill_loader.format_prompt_catalog()
        rules_context = self.rules_loader.format_prompt_rules(self.settings.work_dir) if hasattr(self, "rules_loader") else ""
        memory_context = self.memory_store.format_priming_context(self.settings.work_dir, max_chars=1200) if hasattr(self, "memory_store") else ""
        return (
            TIANCODE_SYSTEM_PROMPT
            + (f"\n{rules_context}" if rules_context else "")
            + (f"\n{skills_catalog}" if skills_catalog else "")
            + (f"\n{memory_context}" if memory_context else "")
        )

    def _build_graph(self):
        def brain_node(state: MessagesState) -> Dict[str, Any]:
            max_chars = getattr(self.settings, "max_context_chars", 40000)
            if not isinstance(max_chars, int):
                max_chars = 40000
            trimmed = close_pending_tool_calls(
                prune_messages(
                    state["messages"],
                    max_retained=self.settings.max_history_messages,
                    max_context_chars=max_chars,
                )
            )
            static_prompt = getattr(self, "_task_system_prompt", None) or self._build_static_system_prompt()
            sys_msg = SystemMessage(content=static_prompt)

            invoke_messages: List[Any] = [sys_msg, *trimmed]
            invoke_messages = self._attach_active_plan(invoke_messages)

            response = self.llm_with_tools.invoke(invoke_messages)
            if hasattr(self, "usage_tracker") and getattr(response, "usage_metadata", None):
                self.usage_tracker.record_turn(model=self.settings.model, usage_metadata=response.usage_metadata)
            return {"messages": [response]}

        self.tool_dispatcher = SafeToolDispatcher(
            self.tools, permission_guard=self.permission_guard, hook_runner=getattr(self, "hook_runner", None),
        )
        builder = StateGraph(MessagesState)
        builder.add_node("brain", brain_node)
        builder.add_node("tools", lambda s: self.tool_dispatcher(s))

        builder.add_edge(START, "brain")
        builder.add_conditional_edges("brain", tools_condition)
        builder.add_edge("tools", "brain")

        return builder.compile(checkpointer=self.memory)

    def _persist_session_state(self, thread_id: str, config: Dict[str, Any]) -> None:
        persist_engine_session(self, thread_id, config)

    def _iter_message_events(self, chunk: Any, meta: Any, seen_tools: set, splitter: ThinkTagStreamSplitter) -> Generator[Dict[str, Any], None, None]:
        yield from iter_message_events(chunk, meta, seen_tools, splitter)

    def stream_task(self, prompt: str, thread_id: str = "tiancode_default") -> Generator[Dict[str, Any], None, None]:
        """Stream real-time thinking, tokens, tool lifecycle events, and turn usage telemetry."""
        self.active_session_id = thread_id
        self.last_persist_error = None
        if self.sync_config_if_changed():
            yield {"type": "notice", "content": f"检测到外部配置文件已更新，已自动动态重载连接 ({self.settings.model})！"}

        config = {"configurable": {"thread_id": thread_id}, "recursion_limit": DEFAULT_RECURSION_LIMIT}
        repair_pending_tool_calls(self, config)
        yield from self._turn_start_notices(config)
        hook_runner = getattr(self, "hook_runner", None)
        # Snapshot static prompt once per task to eliminate per-step disk scans and preserve KV cache
        self._task_system_prompt = self._build_static_system_prompt()
        seen_tools: set = set()
        splitter = ThinkTagStreamSplitter()
        before_tokens = self.usage_tracker.get_session_stats()[0].total_tokens if hasattr(self, "usage_tracker") else 0
        sigint_installed, previous_sigint = self._install_sigint_handler()

        try:
            yield from self._stream_graph_with_retry(prompt, config, seen_tools, splitter)
            for kind, piece in splitter.flush():
                yield {"type": kind, "content": piece}

            if hasattr(self, "usage_tracker"):
                tokens, cost = self.usage_tracker.get_session_stats()
                turn_tokens = max(0, tokens.total_tokens - before_tokens)
                if turn_tokens > 0:
                    yield {"type": "usage_summary", "turn_tokens": turn_tokens, "session_tokens": tokens.total_tokens, "session_cost": cost.total_cost}
            # Stop 钩子只在本轮正常结束后执行，输出仅展示给用户
            for stop_notice in hook_runner.stop(thread_id) if hook_runner is not None else []:
                yield {"type": "notice", "content": stop_notice}
        finally:
            if sigint_installed:
                signal.signal(signal.SIGINT, previous_sigint)
            try:
                repair_pending_tool_calls(self, config)
            except Exception as exc:
                logging.getLogger("tiancode.engine").warning(f"中断工具调用补全失败 [{thread_id}]: {exc}")
            self._persist_session_state(thread_id, config)

    def _turn_start_notices(self, config: Dict[str, Any]) -> Generator[Dict[str, Any], None, None]:
        """Turn-start LLM auto compaction (after tool calls are closed) and pending hook warnings."""
        from tiancode.core.llm_compactor import auto_compact_thread

        compact_notice = auto_compact_thread(self, config)
        if compact_notice:
            yield {"type": "notice", "content": compact_notice}
        hook_runner = getattr(self, "hook_runner", None)
        for warning in hook_runner.drain_warnings() if hook_runner is not None else []:
            yield {"type": "notice", "content": f"⚠️ {warning}"}

    def _install_sigint_handler(self) -> tuple[bool, Any]:
        """Install a SIGINT handler that unblocks in-flight LLM socket reads; return (installed, previous)."""
        previous_sigint = signal.getsignal(signal.SIGINT)

        def _on_sigint(signum: int, frame: Any) -> None:
            abort_blocking_llm_reads(self.llm)
            raise KeyboardInterrupt

        try:
            signal.signal(signal.SIGINT, _on_sigint)
            return True, previous_sigint
        except ValueError:
            return False, previous_sigint

    @staticmethod
    def _append_note_to_message(msg: Any, note: str) -> Any:
        """Return a shallow copy of msg with note appended to its text content."""
        content = getattr(msg, "content", "")
        if isinstance(content, list):
            updated_content: Any = [*content, {"type": "text", "text": f"\n\n{note}"}]
        else:
            prefix = f"{content}\n\n" if content else ""
            updated_content = f"{prefix}{note}"
        if hasattr(msg, "model_copy"):
            return msg.model_copy(update={"content": updated_content})
        return type(msg)(content=updated_content)

    def _attach_active_plan(self, invoke_messages: List[Any]) -> List[Any]:
        """Attach active TaskPlan state onto tail Tool/Human message without altering role alternation."""
        if not (self.planner.active_plan and not self.planner.active_plan.is_finished):
            return invoke_messages
        plan_context = self.planner.format_worker_prompt_context(self.planner.active_plan)
        note = f"[当前任务计划状态]\n{plan_context}"
        if invoke_messages and isinstance(invoke_messages[-1], (ToolMessage, HumanMessage)):
            return [*invoke_messages[:-1], self._append_note_to_message(invoke_messages[-1], note)]
        for idx in range(len(invoke_messages) - 1, -1, -1):
            if isinstance(invoke_messages[idx], HumanMessage):
                updated = list(invoke_messages)
                updated[idx] = self._append_note_to_message(updated[idx], note)
                return updated
        return [*invoke_messages, HumanMessage(content=note)]

    _is_transient_stream_error = staticmethod(is_transient_llm_error)

    def _authorize_step_continuation(self, continuation_round: int, config: Dict[str, Any]) -> tuple[bool, str]:
        """Authorize continuing from checkpoint after hitting DEFAULT_RECURSION_LIMIT."""
        get_state = getattr(getattr(self, "graph", None), "get_state", None)
        if not callable(get_state):
            return False, f"\n\n⚠️ [已达阶段推理步数上限 ({DEFAULT_RECURSION_LIMIT} 步)，已保存当前分析进度；可继续追问或拆分子任务推进]\n"
        try:
            snap = get_state(config)
            if not getattr(snap, "values", None):
                return False, f"\n\n⚠️ [已达阶段推理步数上限 ({DEFAULT_RECURSION_LIMIT} 步)，未发现可续跑断点，已安全停止]\n"
        except Exception:
            return False, f"\n\n⚠️ [已达阶段推理步数上限 ({DEFAULT_RECURSION_LIMIT} 步)，已保存当前分析进度；可继续追问推进]\n"

        guard = getattr(self, "permission_guard", None)
        if guard is None:
            return False, f"\n\n⚠️ [已达阶段推理步数上限 ({DEFAULT_RECURSION_LIMIT} 步)，已停止]\n"
        if guard.mode is PermissionMode.AUTO and continuation_round > MAX_AUTO_STEP_CONTINUATIONS:
            return False, (
                f"\n\n⚠️ [Auto 模式已达阶段步数上限且已连续自动续接 {MAX_AUTO_STEP_CONTINUATIONS} 次，"
                "为防失控已暂停并保存进度；可输入“继续”接着推进]\n"
            )
        res = guard.confirm_step_continuation(DEFAULT_RECURSION_LIMIT, continuation_round)
        if res.allowed:
            if guard.mode is PermissionMode.AUTO:
                note = f"\n\n⚡ [Auto 模式：已达阶段步数上限 ({DEFAULT_RECURSION_LIMIT} 步)，自动续接推进 (第 {continuation_round}/{MAX_AUTO_STEP_CONTINUATIONS} 次)...]\n"
            else:
                note = f"\n\n▶ [已确认继续执行下一阶段 ({DEFAULT_RECURSION_LIMIT} 步)...]\n"
            return True, note
        detail = res.reason or "用户取消继续执行，已保存当前分析进度。"
        if "步数上限" not in detail:
            detail = f"已达阶段推理步数上限 ({DEFAULT_RECURSION_LIMIT} 步) · {detail}"
        return False, f"\n\n⚠️ [{detail}]\n"

    def _stream_graph_with_retry(
        self,
        prompt: str,
        config: Dict[str, Any],
        seen_tools: set,
        splitter: ThinkTagStreamSplitter,
    ) -> Generator[Dict[str, Any], None, None]:
        """Stream LangGraph execution with HITL/Auto step continuation and transient retry."""
        from langgraph.errors import GraphRecursionError

        max_retries = 2
        transient_retries = 0
        step_continuations = 0
        stream_input: Any = {"messages": [HumanMessage(content=prompt)]}
        while True:
            try:
                for item in self.graph.stream(stream_input, config=config, stream_mode="messages"):
                    if isinstance(item, tuple) and len(item) == 2:
                        yield from self._iter_message_events(item[0], item[1], seen_tools, splitter)
                    elif isinstance(item, dict):
                        yield item
                return
            except GraphRecursionError:
                for kind, piece in splitter.flush():
                    yield {"type": kind, "content": piece}
                yield {"type": "pause_live"}
                step_continuations += 1
                allowed, note = self._authorize_step_continuation(step_continuations, config)
                yield {"type": "token", "content": note}
                if not allowed:
                    return
                transient_retries = 0
                stream_input = None
            except Exception as exc:
                if transient_retries >= max_retries or not self._is_transient_stream_error(exc):
                    raise
                transient_retries += 1
                for kind, piece in splitter.flush():
                    yield {"type": kind, "content": piece}
                stream_input = self._prepare_stream_resume_input(prompt, config)
                time.sleep(1.0 * (2 ** (transient_retries - 1)))
                yield {
                    "type": "token",
                    "content": f"\n\n⚠️ [网络/网关瞬断 ({type(exc).__name__})，正在第 {transient_retries}/{max_retries} 次重连续跑...]\n",
                }

    def _prepare_stream_resume_input(self, prompt: str, config: Dict[str, Any]) -> Any:
        """Repair interrupted tool calls and pick resume input (None if checkpoint has messages)."""
        get_state = getattr(getattr(self, "graph", None), "get_state", None)
        if not callable(get_state):
            return None
        try:
            repair_pending_tool_calls(self, config)
            snap = get_state(config)
            values = getattr(snap, "values", None) or {}
            if values.get("messages"):
                return None
        except Exception as repair_exc:
            logging.getLogger("tiancode.engine").warning(f"流式瞬断状态检查/补全失败: {repair_exc}")
        return {"messages": [HumanMessage(content=prompt)]}

    def resume_session(self, session_id: str) -> bool:
        """Resume a saved session from disk and restore messages, TaskPlan, and file snapshots."""
        return resume_engine_session(self, session_id)

    def set_permission_mode(self, mode: Union[PermissionMode, str], prompt_fn: Optional[ApprovalPromptFn] = None) -> PermissionMode:
        """Dynamically switch execution permission mode (ask / auto / read_only)."""
        return self.permission_guard.set_mode(mode, prompt_fn=prompt_fn)

    def reset_session(self) -> None:
        """Clear conversation memory, recorded file snapshots, active plan, and usage metrics."""
        self.memory.storage.clear()
        self.snapshot_store.clear()
        self.planner.active_plan = None
        self.permission_guard.clear_session_approvals()
        if hasattr(self, "usage_tracker"):
            self.usage_tracker.reset()
        if hasattr(self, "tool_dispatcher"):
            self.tool_dispatcher.reset_loop_guard()

    def close(self) -> None:
        """Release external transports, background processes, and managed child processes."""
        if hasattr(self, "bg_processes"):
            self.bg_processes.stop_all()
        self.mcp.close()

    def generate_commit_message(self, task_description: str, diff_text: str) -> str:
        """Use LLM to generate a conventional commit message based on task and diff."""
        prompt = (
            "请根据以下任务说明与代码变更，生成一条符合 Conventional Commits 规范的简短单行 Git Commit 消息（例如：feat: add login）。"
            f"直接输出单行 Commit 文本，严禁包含引号或 markdown。\n\n任务说明：{task_description}\n代码差异：\n{diff_text[:2000]}"
        )
        try:
            return self.llm.invoke(prompt).content.strip().splitlines()[0].strip("`'\" ")
        except Exception:
            return f"feat: {task_description[:40]}"

