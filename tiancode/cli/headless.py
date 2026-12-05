"""Headless non-interactive task runner emitting plain text, JSON, or stream-JSON for scripts and CI."""

import contextlib
import json
import sys
import time
from typing import Any, Dict, List, Optional, TextIO

OUTPUT_FORMATS = ("text", "json", "stream-json")
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_INTERRUPTED = 130
MAX_TOOL_RESULT_PREVIEW = 500
_INTERNAL_EVENTS = frozenset({"pause_live"})


def _emit(out: TextIO, payload: Dict[str, Any]) -> None:
    """Write one JSON object per line and flush immediately for streaming consumers."""
    out.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    out.flush()


class _ResultCollector:
    """Accumulate stream events into a final machine-readable result."""

    def __init__(self) -> None:
        self.text_parts: List[str] = []
        self.tool_calls: List[Dict[str, Any]] = []
        self.notices: List[str] = []
        self.usage: Optional[Dict[str, Any]] = None

    def consume(self, event: Dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "token":
            self.text_parts.append(str(event.get("content", "")))
        elif kind == "tool_start":
            self.tool_calls.append({"name": event.get("name"), "args": event.get("args"), "result": None})
        elif kind == "tool_end":
            self._attach_tool_result(str(event.get("name", "")), str(event.get("content", "")))
        elif kind == "notice":
            self.notices.append(str(event.get("content", "")))
        elif kind == "usage_summary":
            self.usage = {k: event.get(k) for k in ("turn_tokens", "session_tokens", "session_cost")}

    def _attach_tool_result(self, name: str, content: str) -> None:
        """Bind a tool result to the earliest pending call with the same name."""
        for call in self.tool_calls:
            if call["result"] is None and call["name"] == name:
                call["result"] = content[:MAX_TOOL_RESULT_PREVIEW]
                return

    def build(self, *, status: str, session_id: str, started: float, error: Optional[str], persist_error: Any) -> Dict[str, Any]:
        return {
            "type": "result",
            "status": status,
            "session_id": session_id,
            "result": "".join(self.text_parts).strip(),
            "tool_calls": self.tool_calls,
            "notices": self.notices,
            "usage": self.usage,
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "error": error,
            "persist_error": persist_error,
        }


def _stream_events(engine: Any, prompt: str, thread_id: str, collector: _ResultCollector, stream_out: Optional[TextIO]) -> None:
    """Drive the engine stream, collecting results and optionally echoing each event as JSON."""
    events = engine.stream_task(prompt, thread_id=thread_id)
    try:
        for event in events:
            if not isinstance(event, dict) or event.get("type") in _INTERNAL_EVENTS:
                continue
            collector.consume(event)
            if stream_out is not None:
                _emit(stream_out, event)
    finally:
        closer = getattr(events, "close", None)
        if callable(closer):
            closer()


def run_headless_task(engine: Any, prompt: str, thread_id: str, output_format: str, out: Optional[TextIO] = None) -> int:
    """Run one task without TTY interaction; stdout carries only the requested machine output."""
    real_out = out or sys.stdout
    collector = _ResultCollector()
    started = time.perf_counter()
    status, error, code = "success", None, EXIT_OK
    stream_out = real_out if output_format == "stream-json" else None
    try:
        # 运行期所有 Rich/print 输出改道 stderr，保证 stdout 只包含结构化结果
        with contextlib.redirect_stdout(sys.stderr):
            _stream_events(engine, prompt, thread_id, collector, stream_out)
    except KeyboardInterrupt:
        status, error, code = "interrupted", "用户中断", EXIT_INTERRUPTED
    except Exception as exc:
        status, error, code = "error", f"{type(exc).__name__}: {exc}", EXIT_ERROR
    result = collector.build(
        status=status, session_id=thread_id, started=started, error=error,
        persist_error=getattr(engine, "last_persist_error", None),
    )
    if output_format == "text":
        if result["result"]:
            real_out.write(result["result"] + "\n")
            real_out.flush()
        if error:
            sys.stderr.write(f"❌ {error}\n")
    else:
        _emit(real_out, result)
    return code
