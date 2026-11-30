"""Claude Opus 5.5 adapter (``claude`` CLI, stream-json with partial messages)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from code772.adapters.base import AgentAdapter, StreamParser, first_str, safe_prompt, stringify
from code772.models import AGENT_INFO, AgentId, EventKind, StreamEvent


_WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})


@dataclass(slots=True)
class _Block:
    """Reconciliation state for one content block of one assistant message."""

    type: str
    text: str = ""
    tool_id: str = ""
    tool_name: str = ""
    tool_input: Any = None
    partial_json: list[str] = field(default_factory=list)


class ClaudeParser(StreamParser):
    """Parses ``claude -p --output-format stream-json --include-partial-messages``.

    Partial ``stream_event`` deltas are reconciled per ``(message_id, block_index)``
    against block-start content and the full ``assistant`` snapshots, so a second
    (non-streamed) message is never dropped and nothing is emitted twice. Tool
    calls are emitted once, with their complete input (assembled from
    ``input_json_delta`` fragments or taken from the snapshot).
    """

    def __init__(self) -> None:
        super().__init__(AgentId.CLAUDE)
        self._message_id = ""
        self._anon = 0
        self._blocks: dict[tuple[str, int, str], _Block] = {}
        self._order: dict[str, list[int]] = {}        # block indices per message, in stream order
        self._snap_cursor: dict[str, int] = {}        # next position in _order for single-block snapshots
        self._tools_emitted: set[str] = set()

    def handle(self, obj: dict[str, Any]) -> list[StreamEvent]:
        etype = obj.get("type")
        out: list[StreamEvent] = []
        sid = first_str(obj, "session_id")
        if sid and sid != self.session_id:
            out.append(self.ev(EventKind.SESSION, sid))
        if etype == "system":
            if obj.get("subtype") == "init" and obj.get("model"):
                out.append(self.ev(EventKind.STATUS, f"model {obj['model']}"))
            return out
        if etype == "stream_event":
            event = obj.get("event")
            out.extend(self._stream_event(event if isinstance(event, dict) else {}))
            return out
        if etype == "assistant":
            message = obj.get("message")
            out.extend(self._assistant(message if isinstance(message, dict) else {}))
            return out
        if etype == "user":
            content = (obj.get("message") or {}).get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        prefix = "error" if block.get("is_error") else "ok"
                        out.append(self.ev(EventKind.TOOL_RESULT, f"{prefix}: {stringify(block.get('content'), 200)}",
                                           tool_call_id=block.get("tool_use_id") or None))
            return out
        if etype == "result":
            if obj.get("is_error") or (obj.get("subtype") not in (None, "success")):
                msg = first_str(obj, "result", "error") or f"claude error ({obj.get('subtype')})"
                out.append(self.ev(EventKind.ERROR, msg))
            elif isinstance(obj.get("result"), str):
                out.extend(self.reconcile_final(obj["result"]))
            usage = obj.get("usage")
            if isinstance(usage, dict):
                out.append(self.ev(EventKind.USAGE, stringify(usage, 200), usage=usage, cost=obj.get("total_cost_usd")))
            return out
        if etype == "error":
            err = obj.get("error")
            msg = first_str(err, "message") if isinstance(err, dict) else first_str(obj, "message", "error")
            out.append(self.ev(EventKind.ERROR, msg or "claude error"))
        return out

    # ------------------------------------------------------------ partial stream
    def _current_message(self) -> str:
        if not self._message_id:
            self._anon += 1
            self._message_id = f"anon-{self._anon}"
        return self._message_id

    def _stream_event(self, event: dict[str, Any]) -> list[StreamEvent]:
        etype = event.get("type")
        if etype == "message_start":
            message = event.get("message") if isinstance(event.get("message"), dict) else {}
            self._anon += 1
            self._message_id = str(message.get("id") or f"anon-{self._anon}")
            return []
        if etype == "message_stop":
            self._message_id = ""
            return []
        mid = self._current_message()
        explicit = event.get("index")
        explicit = explicit if isinstance(explicit, int) and not isinstance(explicit, bool) else None
        if etype == "content_block_start":
            block = event.get("content_block") or {}
            btype = str(block.get("type") or "")
            index = explicit if explicit is not None else self._implicit_index(mid, btype, start=True)
            state = self._blocks[(mid, index, _kind(btype))] = _Block(type=btype)
            order = self._order.setdefault(mid, [])
            if index not in order:
                order.append(index)
            if btype == "text":
                return self._append(state, EventKind.TEXT, block.get("text"))
            if btype == "thinking":
                return self._append(state, EventKind.THINKING, block.get("thinking"))
            if btype in ("tool_use", "server_tool_use"):
                state.tool_id = str(block.get("id") or "")
                state.tool_name = str(block.get("name") or "tool")
                state.tool_input = block.get("input")
            return []
        if etype == "content_block_delta":
            delta = event.get("delta") or {}
            dtype = delta.get("type")
            btype = {"thinking_delta": "thinking", "input_json_delta": "tool_use"}.get(str(dtype), "text")
            index = explicit if explicit is not None else self._implicit_index(mid, btype)
            state = self._blocks.get((mid, index, _kind(btype))) or self._register(mid, index, btype)
            if dtype == "text_delta":
                return self._append(state, EventKind.TEXT, delta.get("text"))
            if dtype == "thinking_delta":
                return self._append(state, EventKind.THINKING, delta.get("thinking"))
            if dtype == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                state.partial_json.append(delta["partial_json"])
            return []
        if etype == "content_block_stop":
            order = self._order.get(mid, [])
            index = explicit if explicit is not None else (order[-1] if order else 0)
            state = self._blocks.get((mid, index, "tool"))
            if state and state.tool_id and state.partial_json:
                try:
                    state.tool_input = json.loads("".join(state.partial_json))
                except ValueError:
                    state.tool_input = "".join(state.partial_json)
            if state and state.tool_name:
                return self._tool(state.tool_id, state.tool_name, state.tool_input)
        return []

    def _implicit_index(self, mid: str, btype: str, *, start: bool = False) -> int:
        """Block index for a (non-standard) stream event without ``index``: continue the
        last block when it has the same kind, otherwise open the next block."""
        order = self._order.get(mid, [])
        if order and not start and (mid, order[-1], _kind(btype)) in self._blocks:
            return order[-1]
        return (max(order) + 1) if order else 0

    def _append(self, state: _Block, kind: EventKind, text: Any) -> list[StreamEvent]:
        if not isinstance(text, str) or not text:
            return []
        state.text += text
        return [self.ev(kind, text)]

    def _tool(self, tool_id: str, name: str, tool_input: Any) -> list[StreamEvent]:
        if tool_id and tool_id in self._tools_emitted:
            return []
        if tool_id:
            self._tools_emitted.add(tool_id)
        data: dict[str, Any] = {"tool": name, "input": tool_input, "tool_call_id": tool_id or None}
        if name in _WRITE_TOOLS and isinstance(tool_input, dict):
            target = tool_input.get("file_path") or tool_input.get("notebook_path")
            if isinstance(target, str) and target:
                data["files"] = [target]
        rendered = stringify(tool_input, 400) if tool_input not in (None, {}) else ""
        return [self.ev(EventKind.TOOL_CALL, f"{name} {rendered}".strip(), **data)]

    # ------------------------------------------------------------ full snapshots
    def _assistant(self, message: dict[str, Any]) -> list[StreamEvent]:
        """Reconcile an ``assistant`` snapshot strictly by ``(message_id, block_index)``.

        A snapshot with several blocks is cumulative (list position == block
        index). Claude Code also emits one single-block snapshot per finished
        block; those map, in order, onto the message's next unreconciled block.
        Text is never used to decide which block a snapshot belongs to, so two
        blocks with identical text are both kept.
        """
        out: list[StreamEvent] = []
        content = message.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list):
            return out
        blocks = [b for b in content if isinstance(b, dict)]
        mid = str(message.get("id") or self._message_id or "") or self._current_message()
        cumulative = len(blocks) > 1
        ordinals: dict[str, int] = {}
        for position, block in enumerate(blocks):
            btype = str(block.get("type") or "")
            ordinal = ordinals.get(_kind(btype), 0)
            ordinals[_kind(btype)] = ordinal + 1
            if cumulative:
                index = self._cumulative_index(mid, position, btype, ordinal, block)
            else:
                index = self._next_snapshot_index(mid, btype, block)
            if cumulative:
                self._snap_cursor[mid] = max(self._snap_cursor.get(mid, 0), position + 1)
            if btype in ("text", "thinking"):
                field_name = "text" if btype == "text" else "thinking"
                full = block.get(field_name)
                if not isinstance(full, str) or not full:
                    continue
                kind = EventKind.TEXT if btype == "text" else EventKind.THINKING
                state = self._blocks.get((mid, index, btype))
                if state is None:
                    state = self._register(mid, index, btype)
                if full.startswith(state.text):
                    out.extend(self._append(state, kind, full[len(state.text):]))
                # else: the stream already holds this block (or diverged); the final
                # ``result`` reconciliation replaces the answer if it differs.
            elif btype in ("tool_use", "server_tool_use"):
                self._register(mid, index, btype)
                out.extend(self._tool(str(block.get("id") or ""), str(block.get("name") or "tool"), block.get("input")))
        return out

    def _register(self, mid: str, index: int, btype: str) -> _Block:
        key = (mid, index, _kind(btype))
        state = self._blocks.get(key)
        if state is None:
            state = self._blocks[key] = _Block(type=btype)
            order = self._order.setdefault(mid, [])
            if index not in order:
                order.append(index)
        return state

    def _cumulative_index(self, mid: str, position: int, btype: str, ordinal: int, block: dict[str, Any]) -> int:
        """Block index for one block of a cumulative snapshot.

        The list position *is* the block index when the stream knows that block
        with the same kind; otherwise (a stream without indices) it is the
        ``ordinal``-th streamed block of that kind. Tool blocks match by id.
        """
        kind = _kind(btype)
        if kind == "tool" and block.get("id"):
            for idx in self._order.get(mid, []):
                state = self._blocks.get((mid, idx, "tool"))
                if state is not None and state.tool_id == str(block["id"]):
                    return idx
        if (mid, position, kind) in self._blocks:
            return position
        same_kind = [idx for idx in self._order.get(mid, []) if (mid, idx, kind) in self._blocks]
        if ordinal < len(same_kind):
            return same_kind[ordinal]
        taken = set(self._order.get(mid, []))
        return position if position not in taken else max(taken) + 1

    def _next_snapshot_index(self, mid: str, btype: str, block: dict[str, Any]) -> int:
        """Block index for a single-block snapshot: the next streamed block of the same kind."""
        order = self._order.get(mid, [])
        if btype in ("tool_use", "server_tool_use") and block.get("id"):
            for idx in order:
                state = self._blocks.get((mid, idx, "tool"))
                if state is not None and state.tool_id == str(block["id"]):
                    self._snap_cursor[mid] = max(self._snap_cursor.get(mid, 0), order.index(idx) + 1)
                    return idx
        cursor = self._snap_cursor.get(mid, 0)
        while cursor < len(order):
            idx = order[cursor]
            cursor += 1
            if (mid, idx, _kind(btype)) in self._blocks:
                self._snap_cursor[mid] = cursor
                return idx
        # Never streamed: a new block after everything known for this message.
        index = (max(order) + 1) if order else 0
        self._register(mid, index, btype)
        self._snap_cursor[mid] = len(self._order[mid])
        return index


# Characters that would break the ``Tool(rule)`` syntax or the CLI's list splitting
# (``--allowedTools`` accepts comma/space separated values) cannot be escaped reliably.
_UNSAFE_RULE_CHARS = frozenset("()\"',\\`$")
# gitignore-style glob metacharacters are escaped so a file named ``a[1].py`` or
# ``*.md`` matches only itself.
_GLOB_CHARS = frozenset("*?[]{}!#")


def permission_path(path: str) -> str | None:
    """Render a validated workspace-relative path as a literal Claude permission pattern.

    Returns ``./``-anchored, glob-escaped text (cwd-relative per Claude's
    permission rules), or ``None`` when the path contains characters that cannot
    be represented safely (whitespace, quotes, parentheses, commas, backslashes,
    control characters) — the caller then grants nothing for it.
    """
    if not path or path.startswith(("/", "~")) or any(c.isspace() or ord(c) < 32 for c in path):
        return None
    if any(c in _UNSAFE_RULE_CHARS for c in path):
        return None
    if any(part in ("", ".", "..") for part in path.split("/")):
        return None
    escaped = "".join("\\" + c if c in _GLOB_CHARS else c for c in path)
    return "./" + escaped


def _kind(btype: str) -> str:
    return "tool" if btype in ("tool_use", "server_tool_use") else btype


class ClaudeAdapter(AgentAdapter):
    agent = AgentId.CLAUDE
    binary = "claude"

    def __init__(self, *args: Any, allow_mcp: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.allow_mcp = allow_mcp

    def build_argv(
        self,
        prompt: str,
        *,
        effort: str,
        model: str | None = None,
        write: bool,
        cwd: Path,
        session_id: str | None = None,
        add_dirs: Sequence[Path | str] = (),
        write_paths: Sequence[str] | None = None,
        allow_mcp: bool | None = None,
    ) -> list[str]:
        info = AGENT_INFO[self.agent]
        argv = [
            self.binary,
            "-p",
            safe_prompt(prompt),
            "--model",
            model or info.model_for(effort),
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
        ]
        if allow_mcp is None:
            allow_mcp = self.allow_mcp
        if not allow_mcp:
            argv += ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
        if effort:
            argv += ["--effort", effort if model is not None else info.normalize_effort(effort)]
        if session_id:
            argv += ["--resume", session_id]
        for d in add_dirs:
            argv += ["--add-dir", str(d)]
        if write and write_paths is not None:
            # File-scoped Worker: edits are allowed only for the granted files
            # (cwd-relative permission rules); everything else stays gated.
            # Paths that cannot be expressed as an unambiguous rule get no rule
            # at all, so the CLI denies those edits (fail closed).
            rules = ["Read", "Grep", "Glob", "LS"]
            for path in write_paths:
                pattern = permission_path(path)
                if pattern is not None:
                    rules += [f"Edit({pattern})", f"Write({pattern})", f"MultiEdit({pattern})"]
            argv += ["--permission-mode", "default", "--allowedTools", *rules]
        elif write:
            argv.append("--dangerously-skip-permissions")
        else:
            argv += ["--permission-mode", "plan"]
        return argv

    def new_parser(self) -> StreamParser:
        return ClaudeParser()
