"""LLM-backed structured history summarizer and turn-start automatic context compaction."""

import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage

AUTO_COMPACT_RATIO = 0.75
AUTO_COMPACT_TARGET_RATIO = 0.5
AUTO_COMPACT_MIN_MESSAGES = 6
AUTO_COMPACT_RECENT_TOOLS = 10
AUTO_COMPACT_TOOL_CHARS = 4_000
MAX_SUMMARY_INPUT_CHARS = 24_000
MAX_PER_MESSAGE_CHARS = 2_000
MAX_TOOL_ARGS_CHARS = 200
MAX_SUMMARY_OUTPUT_CHARS = 2_400
LLM_CARD_TITLE = "📋 【上下文智能折叠摘要 · LLM】"
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)

SUMMARY_PROMPT = (
    "你是编程智能体的上下文压缩器。下面是即将从对话中折叠移除的早期记录。"
    "请输出一份让智能体能无缝继续工作的结构化中文摘要，严格使用以下小节标题，每节使用精炼短句，"
    "总长不超过 800 字；只写记录中真实出现的信息，严禁编造：\n"
    "## 任务目标\n## 关键决策与约束\n## 已修改/关注的文件\n## 报错与修复经验\n## 当前进度\n## 待办下一步"
)

WarningFn = Callable[[str], None]
Summarizer = Callable[[List[BaseMessage]], Optional[SystemMessage]]


def _default_warning(message: str) -> None:
    """Surface summarizer degradation visibly in the terminal instead of hiding it."""
    from tiancode.cli.formatter import TerminalFormatter

    TerminalFormatter.print_warning(message)


def _format_tool_calls(msg: BaseMessage) -> str:
    """Render tool calls as compact name(args) fragments for the summarizer input."""
    parts: List[str] = []
    for tc in getattr(msg, "tool_calls", None) or []:
        if not isinstance(tc, dict):
            continue
        args = json.dumps(tc.get("args", {}), ensure_ascii=False, default=str)[:MAX_TOOL_ARGS_CHARS]
        parts.append(f"{tc.get('name', 'tool')}({args})")
    return ", ".join(parts)


def _render_message(msg: BaseMessage) -> str:
    """Render one message as a single labelled transcript entry with per-message truncation."""
    content = msg.content if isinstance(msg.content, str) else str(msg.content)
    text = content.strip()
    if len(text) > MAX_PER_MESSAGE_CHARS:
        text = text[:MAX_PER_MESSAGE_CHARS] + " …[截断]"
    role = type(msg).__name__.replace("Message", "") or "Message"
    if isinstance(msg, ToolMessage):
        role = f"Tool:{getattr(msg, 'name', '') or 'tool'}"
    calls = _format_tool_calls(msg)
    if calls:
        text = f"{text}\n[调用工具] {calls}".strip()
    return f"[{role}] {text}"


def render_transcript(messages: List[BaseMessage]) -> str:
    """Render dropped history within budget, always keeping the first entry and the newest tail."""
    lines = [_render_message(m) for m in messages]
    if sum(len(line) + 1 for line in lines) <= MAX_SUMMARY_INPUT_CHARS:
        return "\n".join(lines)
    head = lines[0][:MAX_PER_MESSAGE_CHARS]
    budget = MAX_SUMMARY_INPUT_CHARS - len(head) - 64
    tail: List[str] = []
    for line in reversed(lines[1:]):
        if budget - len(line) - 1 < 0:
            break
        tail.append(line)
        budget -= len(line) + 1
    return "\n".join([head, "…[中间更早记录超出摘要输入预算，已省略]", *reversed(tail)])


def _extract_summary_text(response: Any) -> str:
    """Return the visible summary text, stripping inline <think> reasoning blocks."""
    content = getattr(response, "content", None)
    if not isinstance(content, str):
        return ""
    text = _THINK_BLOCK.sub("", content).strip()
    if len(text) > MAX_SUMMARY_OUTPUT_CHARS:
        text = text[:MAX_SUMMARY_OUTPUT_CHARS].rstrip() + " …"
    return text


def build_llm_summarizer(
    llm: Any,
    *,
    usage_tracker: Any = None,
    model_name: str = "",
    on_warning: Optional[WarningFn] = None,
) -> Summarizer:
    """Create a summarizer that turns dropped history into a structured LLM compaction card."""
    warn = on_warning or _default_warning

    def summarize(dropped: List[BaseMessage]) -> Optional[SystemMessage]:
        if not dropped:
            return None
        prompt = [SystemMessage(content=SUMMARY_PROMPT), HumanMessage(content=render_transcript(dropped))]
        try:
            response = llm.invoke(prompt)
        except Exception as exc:
            # 摘要失败必须显式告知用户，再由调用方改用规则卡片
            warn(f"LLM 上下文摘要失败 ({type(exc).__name__}: {exc})，已改用规则摘要卡片。")
            return None
        usage = getattr(response, "usage_metadata", None)
        if usage_tracker is not None and isinstance(usage, dict):
            usage_tracker.record_turn(model=model_name, usage_metadata=usage)
        text = _extract_summary_text(response)
        if not text:
            warn("LLM 上下文摘要返回为空，已改用规则摘要卡片。")
            return None
        return SystemMessage(
            content=(
                f"{LLM_CARD_TITLE}\n已折叠前期 {len(dropped)} 条交互记录（以下为语义摘要）：\n{text}\n"
                "• 注意事项: 请基于本摘要与当前工作区真实文件继续推进后续任务。"
            )
        )

    return summarize


def _int_setting(settings: Any, name: str, default: int) -> int:
    """Read a positive int setting tolerating mocks and invalid values."""
    value = getattr(settings, name, default)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else default


def _needs_auto_compact(messages: List[BaseMessage], max_chars: int) -> bool:
    """Trigger only when history is long enough and above the budget ratio."""
    if len(messages) <= AUTO_COMPACT_MIN_MESSAGES:
        return False
    total = sum(len(str(getattr(m, "content", ""))) for m in messages)
    return total > int(max_chars * AUTO_COMPACT_RATIO)


def _compact_and_install(engine: Any, config: Dict[str, Any], messages: List[BaseMessage], max_chars: int) -> Optional[str]:
    """Compact persisted history with the LLM summarizer and install it into the checkpoint."""
    from tiancode.core.compactor import ContextCompactor
    from tiancode.core.stream_events import install_thread_messages

    settings = getattr(engine, "settings", None)
    summarizer = build_llm_summarizer(
        engine.llm,
        usage_tracker=getattr(engine, "usage_tracker", None),
        model_name=str(getattr(settings, "model", "") or ""),
    )
    compactor = ContextCompactor(
        max_retained_messages=_int_setting(settings, "max_history_messages", 40),
        active_recent_tools=AUTO_COMPACT_RECENT_TOOLS,
        max_tool_output_chars=AUTO_COMPACT_TOOL_CHARS,
        max_context_chars=int(max_chars * AUTO_COMPACT_TARGET_RATIO),
        summarizer=summarizer,
    )
    result = compactor.compact_with_stats(messages)
    if result.compacted_chars >= result.original_chars and len(result.messages) >= len(messages):
        return None
    install_thread_messages(engine.graph, config, result.messages)
    return (
        f"🗜️ 上下文已自动智能压缩：折叠 {result.folded_count} 条消息，"
        f"{result.original_chars:,} → {result.compacted_chars:,} 字符。"
    )


def auto_compact_thread(engine: Any, config: Dict[str, Any]) -> Optional[str]:
    """Compact the thread at turn start when history exceeds the budget ratio; return a UI notice."""
    graph = getattr(engine, "graph", None)
    get_state = getattr(graph, "get_state", None)
    if not callable(get_state) or not callable(getattr(graph, "update_state", None)) or getattr(engine, "llm", None) is None:
        return None
    max_chars = _int_setting(getattr(engine, "settings", None), "max_context_chars", 60_000)
    try:
        values = getattr(get_state(config), "values", None) or {}
        messages = list(values.get("messages") or [])
        if not _needs_auto_compact(messages, max_chars):
            return None
        return _compact_and_install(engine, config, messages, max_chars)
    except Exception as exc:
        # 自动压缩失败不能静默吞掉：记录日志并向用户返回可见警告，本轮继续使用按请求裁剪
        logging.getLogger("tiancode.compact").warning(f"自动上下文压缩失败: {exc}")
        return f"⚠️ 自动上下文压缩失败 ({type(exc).__name__}: {exc})，本轮继续使用按请求裁剪。"
