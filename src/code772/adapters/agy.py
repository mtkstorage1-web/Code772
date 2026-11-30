"""Gemini 4 Neon adapter (``agy`` CLI, stream-json output)."""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from code772.adapters.base import AgentAdapter, StreamParser, first_str, safe_prompt, stringify
from code772.models import AGENT_INFO, AgentId, EventKind, StreamEvent, split_gemini_effort


_SUCCESS = frozenset({"success", "ok", "completed", "done"})
_WRITE_TOOLS = frozenset({"write_to_file", "replace_file_content", "multi_replace_file_content", "edit_file", "write_file"})


def detect_blocking_agy_mcps(
    path: Path = Path("~/.gemini/config/mcp_config.json").expanduser(),
) -> list[str]:
    """Report enabled servers that can delay agy's headless startup."""
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return []
    servers = config.get("mcpServers") if isinstance(config, dict) else None
    if not isinstance(servers, dict):
        return []
    return sorted(name for name, server in servers.items()
                  if isinstance(server, dict) and server.get("disabled") is not True)


def agy_mcp_warning(servers: Sequence[str]) -> str:
    commands = " && ".join(f"agy mcp disable {shlex.quote(name)}" for name in servers)
    return f"Agy MCP servers may delay startup ({', '.join(servers)}). Run: {commands}"


class AgyParser(StreamParser):
    """Parses agy ``--output-format stream-json`` NDJSON.

    Primary format (Google's documented headless envelopes)::

        {"event":"init","conversation_id":"…","init":{"cwd":…,"tools":[…],"permission_mode":…}}
        {"event":"step_update","step_update":{"conversation_id":"…","step_index":2,"state":"ACTIVE",
                                              "step_type":"agent_response","text_delta":"…",
                                              "tool_name":"…","tool_info":{"name","parameters","output","error"},
                                              "usage":{…}}}
        {"event":"result","result":{"conversation_id":"…","status":"SUCCESS|ERROR|…","response":"…",
                                    "error":"…","usage":{…}}}

    The older flat ``type``-keyed shapes (``message``/``thought``/``tool_use``/
    ``tool_result``/``error``/``result``) are still accepted as a fallback.
    """

    def __init__(self) -> None:
        super().__init__(AgentId.GEMINI)
        self._saw_delta = False
        self._tool_calls: dict[object, tuple[bool, set[str]]] = {}  # key -> (had params, files reported)
        self._tool_results: set[object] = set()

    def handle(self, obj: dict[str, Any]) -> list[StreamEvent]:
        envelope = obj.get("event")
        if isinstance(envelope, str) and isinstance(obj.get(envelope), dict):
            return self._envelope(envelope, obj, obj[envelope])
        if isinstance(envelope, str) and envelope in ("init", "step_update", "result") and "type" not in obj:
            return self._envelope(envelope, obj, {})
        return self._flat(obj)

    # ------------------------------------------------------------ documented format
    def _session(self, *sources: dict[str, Any]) -> list[StreamEvent]:
        for source in sources:
            sid = first_str(source, "conversation_id", "conversationId", "session_id", "sessionId")
            if sid:
                return [self.ev(EventKind.SESSION, sid)] if sid != self.session_id else []
        return []

    def _envelope(self, kind: str, obj: dict[str, Any], body: dict[str, Any]) -> list[StreamEvent]:
        out = self._session(body, obj)
        if kind == "init":
            model = first_str(body, "model") or first_str(obj, "model")
            mode = first_str(body, "permission_mode")
            detail = " · ".join(filter(None, (f"model {model}" if model else "", f"mode {mode}" if mode else "")))
            if detail:
                out.append(self.ev(EventKind.STATUS, detail))
        elif kind == "step_update":
            out.extend(self._step(body))
        elif kind == "result":
            out.extend(self._result(body))
        elif kind == "error":
            msg = first_str(body, "message", "error") or "agy error"
            out.append(self.ev(EventKind.ERROR, msg))
        return out

    def _step(self, step: dict[str, Any]) -> list[StreamEvent]:
        out: list[StreamEvent] = []
        index = step.get("step_index")
        stype = str(step.get("step_type") or "")
        for key in ("thinking_delta", "thought_delta", "thinking", "thought"):
            value = step.get(key)
            if isinstance(value, str) and value:
                out.append(self.ev(EventKind.THINKING, value))
                break
        tool = step.get("tool_info")
        if isinstance(tool, dict) or (stype == "tool" and step.get("tool_name")):
            out.extend(self._tool(index, step, tool if isinstance(tool, dict) else {}))
        delta = step.get("text_delta")
        if isinstance(delta, str) and delta and stype in ("", "agent_response", "response", "model_response"):
            self._saw_delta = True
            out.append(self.ev(EventKind.TEXT, delta, step=index))
        return out

    def _tool(self, index: object, step: dict[str, Any], tool: dict[str, Any]) -> list[StreamEvent]:
        out: list[StreamEvent] = []
        name = first_str(tool, "name") or first_str(step, "tool_name") or "tool"
        key = index if index is not None else id(tool)
        tool_data = {"tool": name, "tool_call_id": key}
        params = tool.get("parameters", tool.get("args", tool.get("arguments")))
        has_params = params not in (None, {}, [], "")
        files = _written_files(name, params)
        seen = self._tool_calls.get(key)
        # Emit on the first sighting, and again when a later update carries the
        # arguments / file path a bare tool start lacked (never twice for the same data).
        if seen is None or (has_params and not seen[0]) or any(f not in seen[1] for f in files):
            reported = seen[1] if seen is not None else set()
            new_files = [f for f in files if f not in reported]
            self._tool_calls[key] = (bool(has_params or (seen and seen[0])), reported | set(files))
            data: dict[str, Any] = dict(tool_data)
            if new_files:
                data["files"] = new_files
            if seen is not None:
                data["update"] = True
            rendered = stringify(params, 400) if has_params else ""
            out.append(self.ev(EventKind.TOOL_CALL, f"{name} {rendered}".strip(), **data))
        done = str(step.get("state") or "").upper() == "DONE"
        err = tool.get("error")
        if (done or err is not None or "output" in tool) and key not in self._tool_results:
            self._tool_results.add(key)
            if isinstance(err, dict):
                msg = first_str(err, "message") or first_str(err, "type") or "tool failed"
                out.append(self.ev(EventKind.TOOL_RESULT, f"error: {msg}", is_error=True, **tool_data))
            elif isinstance(err, str) and err:
                out.append(self.ev(EventKind.TOOL_RESULT, f"error: {err}", is_error=True, **tool_data))
            else:
                out.append(self.ev(EventKind.TOOL_RESULT, f"ok: {stringify(tool.get('output'), 200)}", **tool_data))
        return out

    def _result(self, body: dict[str, Any]) -> list[StreamEvent]:
        out: list[StreamEvent] = []
        status = str(body.get("status") or "SUCCESS")
        err = body.get("error")
        if status.lower() not in _SUCCESS:
            msg = first_str(err, "message") if isinstance(err, dict) else (err if isinstance(err, str) else None)
            out.append(self.ev(EventKind.ERROR, msg or f"agy finished with status {status}", status=status))
        else:
            response = body.get("response")
            if isinstance(response, str):
                out.extend(self.reconcile_final(response))
        usage = body.get("usage") or body.get("stats")
        if isinstance(usage, dict):
            out.append(self.ev(EventKind.USAGE, stringify(usage, 200), usage=usage))
        return out

    # ------------------------------------------------------------ legacy flat format
    def _flat(self, obj: dict[str, Any]) -> list[StreamEvent]:
        etype = str(obj.get("type") or obj.get("event") or "")
        out = self._session(obj)
        match etype:
            case "init" | "session" | "start" | "system":
                model = first_str(obj, "model")
                if model:
                    out.append(self.ev(EventKind.STATUS, f"model {model}"))
            case "message" | "content" | "text" | "assistant":
                role = obj.get("role", "assistant")
                if role not in ("assistant", "model"):
                    return out
                text = _content_text(obj)
                if not text:
                    return out
                if obj.get("delta") or etype in ("content", "text"):
                    self._saw_delta = True
                    out.append(self.ev(EventKind.TEXT, text))
                elif not self._saw_delta:
                    out.append(self.ev(EventKind.TEXT, text))
            case "thought" | "thinking" | "reasoning":
                text = _content_text(obj) or first_str(obj, "subject", "description") or ""
                if text:
                    out.append(self.ev(EventKind.THINKING, text))
            case "tool_use" | "tool_call":
                name = first_str(obj, "tool_name", "name", "tool") or "tool"
                params = obj.get("parameters", obj.get("args", obj.get("input")))
                files = _written_files(name, params)
                call_id = obj.get("tool_call_id") or obj.get("tool_use_id") or obj.get("tool_id") or obj.get("id")
                data: dict[str, Any] = {"tool": name, "tool_call_id": call_id}
                if files:
                    data["files"] = files
                out.append(self.ev(EventKind.TOOL_CALL, f"{name} {stringify(params, 400)}".strip(), **data))
            case "tool_result":
                status = first_str(obj, "status") or "done"
                call_id = obj.get("tool_call_id") or obj.get("tool_use_id") or obj.get("tool_id")
                name = first_str(obj, "tool_name", "name", "tool")
                out.append(self.ev(EventKind.TOOL_RESULT, f"{status}: {stringify(obj.get('output'), 200)}",
                                   tool=name, tool_call_id=call_id))
            case "error":
                msg = first_str(obj, "message", "error") or stringify(obj.get("error")) or "agy error"
                out.append(self.ev(EventKind.ERROR, msg))
            case "result" | "done" | "final":
                out.extend(self._result(obj))
            case _:
                pass
        return out


def _written_files(name: str, params: Any) -> list[str]:
    if name not in _WRITE_TOOLS or not isinstance(params, dict):
        return []
    for key in ("TargetFile", "target_file", "file_path", "path", "AbsolutePath"):
        value = params.get(key)
        if isinstance(value, str) and value:
            return [value]
    return []


def _content_text(obj: dict[str, Any]) -> str:
    content = obj.get("content", obj.get("text", obj.get("delta_text")))
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts)
    return ""


class AgyAdapter(AgentAdapter):
    agent = AgentId.GEMINI
    binary = "agy"

    def __init__(self, *args: Any, full_auto: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.full_auto = full_auto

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
    ) -> list[str]:
        info = AGENT_INFO[self.agent]
        if model is None and effort:
            effort = info.normalize_effort(effort)
        elif model:
            _, explicit_effort = split_gemini_effort(model)
            effort = explicit_effort or effort
        full_auto = write and self.full_auto and write_paths is None
        mode = "auto" if full_auto else "accept-edits" if write else "plan"
        argv = [
            self.binary,
            "-p",
            safe_prompt(prompt),
            "--model",
            model or info.model_for(effort),
            "--output-format",
            "stream-json",
            "--mode",
            mode,
        ]
        if not full_auto:
            argv.append("--sandbox")
        # Headless agy denies run_command without this flag, even in the sandbox.
        argv.append("--dangerously-skip-permissions")
        if effort:
            argv += ["--effort", effort]
        if session_id:
            argv += ["--conversation", session_id]
        for d in add_dirs:
            argv += ["--add-dir", str(d)]
        return argv

    def new_parser(self) -> StreamParser:
        return AgyParser()

    def _env(self) -> dict[str, str]:
        env = super()._env()
        if env is None:
            env = dict(os.environ)
        if os.name != "nt":
            env.setdefault("BROWSER", "/usr/bin/false")
        return env
