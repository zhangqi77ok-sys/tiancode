"""Safe tool dispatcher with parallel read-only execution and Doom-Loop circuit breaking."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
from typing import Any, Deque, Dict, FrozenSet, List, Optional, Sequence, Tuple
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool

from tiancode.core.permissions import PermissionGuard
from tiancode.tools.execution import truncate_output

READ_ONLY_TOOLS: FrozenSet[str] = frozenset({
    "grep_search",
    "read_file",
    "read_skill",
    "list_files",
    "get_repo_map",
    "web_fetch",
    "web_search",
    "git_status",
    "git_diff",
    "invoke_subagent",
    "read_background_output",
    "list_background_processes",
})

# 轮询类工具以相同参数重复调用是正常行为（如反复查看 dev server 日志），不计入死循环熔断
LOOP_EXEMPT_TOOLS: FrozenSet[str] = frozenset({
    "read_background_output",
    "list_background_processes",
})

DEFAULT_MAX_WORKERS = 4
DEFAULT_MAX_LOOP_REPEATS = 3
DEFAULT_MAX_TOOL_OUTPUT_CHARS = 32_000


class DoomLoopDetector:
    """Detects consecutive and alternating ping-pong tool call loops to protect token budget."""

    def __init__(self, max_repeats: int = DEFAULT_MAX_LOOP_REPEATS) -> None:
        self.max_repeats = max(2, max_repeats)
        self._last_signature: Optional[str] = None
        self._repeat_count: int = 0
        self._history: Deque[str] = deque(maxlen=8)

    @staticmethod
    def _build_signature(name: str, args: Any) -> str:
        try:
            args_canon = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
        except Exception:
            args_canon = str(args)
        return f"{name}|{args_canon}"

    def _next_repeat_count(self, signature: str) -> int:
        if signature == self._last_signature:
            return self._repeat_count + 1
        return 1

    @staticmethod
    def _ping_pong(history: Sequence[str]) -> bool:
        if len(history) < 5:
            return False
        first, second, third, fourth, fifth = history[-5:]
        return first == third == fifth and second == fourth and first != second

    def would_block(self, name: str, args: Any) -> bool:
        """Return True if executing this call would trip the loop breaker.

        Does not record the call. Permission denials must not advance the
        counter, or a user who keeps saying no is reported as a doom loop.
        """
        signature = self._build_signature(name, args)
        if self._next_repeat_count(signature) >= self.max_repeats:
            return True
        return self._ping_pong([*self._history, signature])

    def record(self, name: str, args: Any) -> None:
        """Remember a call that was actually dispatched."""
        signature = self._build_signature(name, args)
        self._history.append(signature)
        if signature == self._last_signature:
            self._repeat_count += 1
        else:
            self._last_signature = signature
            self._repeat_count = 1

    def should_block(self, name: str, args: Any) -> bool:
        """Record the call and return True when it hits the loop threshold."""
        blocked = self.would_block(name, args)
        self.record(name, args)
        return blocked

    def reset(self) -> None:
        """Clear loop tracking state on session reset or switch."""
        self._last_signature = None
        self._repeat_count = 0
        self._history.clear()


class SafeToolDispatcher:
    """LangGraph tool node executing pure read-only batches concurrently and mutating batches serially."""

    def __init__(
        self,
        tools: Sequence[BaseTool],
        *,
        max_loop_repeats: int = DEFAULT_MAX_LOOP_REPEATS,
        max_workers: int = DEFAULT_MAX_WORKERS,
        max_tool_output_chars: int = DEFAULT_MAX_TOOL_OUTPUT_CHARS,
        permission_guard: Optional[PermissionGuard] = None,
        hook_runner: Optional[Any] = None,
    ) -> None:
        self._tool_map: Dict[str, BaseTool] = {t.name: t for t in tools}
        self._loop_detector = DoomLoopDetector(max_repeats=max_loop_repeats)
        self._max_workers = max(1, max_workers)
        self._max_tool_output_chars = max(0, max_tool_output_chars)
        self._permission_guard = permission_guard
        self._hook_runner = hook_runner

    def reset_loop_guard(self) -> None:
        """Reset underlying Doom-Loop detection counters."""
        self._loop_detector.reset()

    @staticmethod
    def _extract_tool_calls(state: Dict[str, Any]) -> List[Dict[str, Any]]:
        messages = state.get("messages", [])
        if not messages:
            return []
        last_msg = messages[-1]
        return list(getattr(last_msg, "tool_calls", None) or [])

    def _build_loop_breaker_msg(self, tc: Dict[str, Any]) -> ToolMessage:
        name = str(tc.get("name", "unknown"))
        call_id = str(tc.get("id", ""))
        content = (
            f"🛑 【死循环熔断拦截 (Doom-Loop Guard)】\n"
            f"检测到连续 {self._loop_detector.max_repeats} 次使用完全相同的参数重复调用 '{name}'。\n"
            f"已阻断本次重复执行以保护推理预算。请立即调整思路：检查报错原因、改用 grep_search / read_file 重新核实源码，或调用 rollback_turn 安全回滚。"
        )
        return ToolMessage(content=content, tool_call_id=call_id, name=name)

    @staticmethod
    def _build_permission_denied_msg(tc: Dict[str, Any], reason: str) -> ToolMessage:
        name = str(tc.get("name", "unknown"))
        call_id = str(tc.get("id", ""))
        return ToolMessage(content=reason, tool_call_id=call_id, name=name)

    @staticmethod
    def _parse_args(raw_args: Any) -> Any:
        if raw_args is None:
            return {}
        parsed = raw_args
        if isinstance(raw_args, str):
            try:
                parsed = json.loads(raw_args)
            except Exception:
                return raw_args
        if isinstance(parsed, dict):
            return {k: SafeToolDispatcher._coerce_json_value(v) for k, v in parsed.items()}
        return parsed

    @staticmethod
    def _coerce_json_value(val: Any) -> Any:
        """Unpack a JSON-stringified list/dict argument value into native Python data."""
        if not isinstance(val, str):
            return val
        stripped = val.strip()
        if not ((stripped.startswith("[") and stripped.endswith("]")) or (stripped.startswith("{") and stripped.endswith("}"))):
            return val
        try:
            decoded = json.loads(stripped)
        except Exception:
            return val
        return decoded if isinstance(decoded, (list, dict)) else val

    @staticmethod
    def _format_schema_hint(tool_obj: Any) -> str:
        """Extract concise expected parameter hints from a tool's args_schema."""
        schema = getattr(tool_obj, "args_schema", None)
        fields = getattr(schema, "model_fields", None) or getattr(schema, "__fields__", None)
        if not isinstance(fields, dict) or not fields:
            return ""
        parts = []
        for fname, finfo in list(fields.items())[:8]:
            ann = getattr(finfo, "annotation", None)
            type_name = getattr(ann, "__name__", str(ann)) if ann is not None else "any"
            parts.append(f"{fname}:{type_name}")
        return f" | 期望参数: ({', '.join(parts)})"

    def _execute_single(self, tc: Dict[str, Any]) -> ToolMessage:
        name = str(tc.get("name", "unknown"))
        call_id = str(tc.get("id", ""))
        args = self._parse_args(tc.get("args"))

        tool_obj = self._tool_map.get(name)
        if tool_obj is None:
            avail = sorted(self._tool_map.keys())
            msg = f"❌ 工具调用失败：未注册的工具 '{name}'。可用工具: {avail}"
            return ToolMessage(content=msg, tool_call_id=call_id, name=name)

        try:
            raw = tool_obj.invoke(args)
            text = raw if isinstance(raw, str) else str(raw)
            if self._hook_runner is not None:
                # PostToolUse 钩子反馈拼接进工具结果，让模型看到格式化/校验等外部反馈
                feedback = self._hook_runner.post_tool_use(name, args, text)
                text = f"{text}\n{feedback}" if feedback else text
            if self._max_tool_output_chars > 0 and len(text) > self._max_tool_output_chars:
                text = truncate_output(text, max_length=self._max_tool_output_chars)
            return ToolMessage(content=text, tool_call_id=call_id, name=name)
        except Exception as exc:
            hint = self._format_schema_hint(tool_obj)
            msg = f"❌ 工具 '{name}' 参数或执行异常: {exc}{hint}"
            return ToolMessage(content=msg, tool_call_id=call_id, name=name)

    def _precheck(
        self, tool_calls: List[Dict[str, Any]],
    ) -> Tuple[Dict[int, ToolMessage], List[Tuple[int, Dict[str, Any]]], Dict[int, str]]:
        """Sequentially apply loop breaker, permissions, and PreToolUse hooks on the coordinator thread."""
        results_by_idx: Dict[int, ToolMessage] = {}
        allowed: List[Tuple[int, Dict[str, Any]]] = []
        pre_notes: Dict[int, str] = {}
        for idx, tc in enumerate(tool_calls):
            name = str(tc.get("name", "unknown"))
            args = self._parse_args(tc.get("args"))
            loop_exempt = name in LOOP_EXEMPT_TOOLS
            if not loop_exempt and self._loop_detector.would_block(name, args):
                results_by_idx[idx] = self._build_loop_breaker_msg(tc)
                continue
            denial = self._gate_reason(name, args, pre_notes, idx)
            if denial:
                results_by_idx[idx] = self._build_permission_denied_msg(tc, denial)
                continue
            if not loop_exempt:
                self._loop_detector.record(name, args)
            allowed.append((idx, tc))
        return results_by_idx, allowed, pre_notes

    def _gate_reason(self, name: str, args: Any, pre_notes: Dict[int, str], idx: int) -> str:
        """Return a denial reason from permissions or PreToolUse hooks; record non-blocking hook notes."""
        if self._permission_guard is not None:
            check_res = self._permission_guard.check(name, args)
            if not check_res.allowed:
                return check_res.reason
        if self._hook_runner is None:
            return ""
        outcome = self._hook_runner.pre_tool_use(name, args)
        if outcome.blocked:
            return outcome.feedback
        if outcome.feedback:
            pre_notes[idx] = f"[Hook 提示] {outcome.feedback}"
        return ""

    def _defer_batch_verification(self, allowed: List[Tuple[int, Dict[str, Any]]]) -> None:
        """Defer post-edit verification to the final mutating call in a batch."""
        mutating = [i for i, (_, tc) in enumerate(allowed) if str(tc.get("name", "")) in ("edit_file", "multi_edit", "write_file")]
        for pos in mutating[:-1]:
            idx, tc = allowed[pos]
            parsed = self._parse_args(tc.get("args"))
            if isinstance(parsed, dict) and "skip_verify" not in parsed:
                allowed[pos] = (idx, {**tc, "args": {**parsed, "skip_verify": True}})

    def __call__(self, state: Dict[str, Any]) -> Dict[str, List[ToolMessage]]:
        """Dispatch tool_calls safely with Doom-Loop blocking, hooks, and read-only parallelism."""
        tool_calls = self._extract_tool_calls(state)
        if not tool_calls:
            return {"messages": []}

        results_by_idx, allowed, pre_notes = self._precheck(tool_calls)
        if allowed:
            self._defer_batch_verification(allowed)
            is_pure_read_only = len(allowed) > 1 and all(
                str(tc.get("name", "")) in READ_ONLY_TOOLS for _, tc in allowed
            )
            if is_pure_read_only:
                workers = min(self._max_workers, len(allowed))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [(idx, pool.submit(self._execute_single, tc)) for idx, tc in allowed]
                    for idx, fut in futures:
                        results_by_idx[idx] = fut.result()
            else:
                for idx, tc in allowed:
                    results_by_idx[idx] = self._execute_single(tc)

        for idx, note in pre_notes.items():
            msg = results_by_idx[idx]
            results_by_idx[idx] = ToolMessage(content=f"{note}\n{msg.content}", tool_call_id=msg.tool_call_id, name=msg.name)
        ordered = [results_by_idx[i] for i in range(len(tool_calls))]
        return {"messages": ordered}
