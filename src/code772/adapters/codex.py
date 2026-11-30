"""Codex GPT 6.2-sol adapter (``codex exec --json``)."""

from __future__ import annotations

import json
import os
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from code772.adapters.base import AgentAdapter, StreamParser, first_str, safe_prompt, stringify
from code772.models import AGENT_INFO, AgentId, EventKind, StreamEvent


class CodexParser(StreamParser):
    """Parses ``codex exec --json`` thread/turn/item events (plus legacy ``msg`` shape).

    Codex reports configuration warnings and deprecations as ``error`` *items*
    while the turn continues, so those are diagnostics (STATUS). A top-level
    ``error`` event is only terminal when the turn never completes; an explicit
    ``turn.failed`` is always terminal. Completed items are de-duplicated by id.
    """

    def __init__(self, agent: AgentId = AgentId.CODEX) -> None:
        super().__init__(agent)
        self._completed: set[str] = set()
        self._started: set[str] = set()
        self._pending_error: str | None = None
        self._turn_completed = False
        self._turn_failed = False

    def handle(self, obj: dict[str, Any]) -> list[StreamEvent]:
        if isinstance(obj.get("msg"), dict):  # legacy {"id":..,"msg":{"type":..}}
            return self._legacy(obj["msg"])
        etype = str(obj.get("type", ""))
        out: list[StreamEvent] = []
        if etype == "thread.started":
            tid = first_str(obj, "thread_id", "session_id")
            if tid:
                out.append(self.ev(EventKind.SESSION, tid))
        elif etype == "turn.started":
            self._turn_completed = False
        elif etype in ("item.started", "item.updated", "item.completed"):
            item = obj.get("item")
            if isinstance(item, dict):
                out.extend(self._item(item, phase=etype.removeprefix("item.")))
        elif etype == "turn.completed":
            self._turn_completed = True
            self._pending_error = None
            usage = obj.get("usage")
            if isinstance(usage, dict):
                out.append(self.ev(EventKind.USAGE, stringify(usage, 200), usage=usage))
        elif etype == "turn.failed":
            self._turn_failed = True
            err = obj.get("error")
            msg = first_str(err, "message") if isinstance(err, dict) else (err if isinstance(err, str) else None)
            out.append(self.ev(EventKind.ERROR, msg or self._pending_error or "codex turn failed"))
        elif etype == "error":
            msg = first_str(obj, "message") or stringify(obj.get("error")) or "codex error"
            self._pending_error = msg
            out.append(self.ev(EventKind.STATUS, f"warning: {msg}", diagnostic=True, warning=True))
        return out

    def finish(self) -> list[StreamEvent]:
        out = super().finish()
        if self._pending_error and not self._turn_completed and not self._turn_failed and self.error is None:
            out.append(self.ev(EventKind.ERROR, self._pending_error))
        return out

    def _item(self, item: dict[str, Any], phase: str) -> list[StreamEvent]:
        completed = phase == "completed"
        item_id = str(item.get("id") or "")
        if completed and item_id:
            if item_id in self._completed:
                return []
            self._completed.add(item_id)
        itype = item.get("type") or item.get("item_type")
        if itype in ("agent_message", "assistant_message"):
            text = first_str(item, "text", "message")
            return [self.ev(EventKind.TEXT, text + "\n")] if (completed and text) else []
        if itype == "reasoning":
            text = first_str(item, "text", "summary")
            return [self.ev(EventKind.THINKING, text + "\n")] if (completed and text) else []
        if itype == "command_execution":
            cmd = first_str(item, "command") or "command"
            if not completed:
                if phase != "started" or (item_id and item_id in self._started):
                    return []
                if item_id:
                    self._started.add(item_id)
                return [self.ev(EventKind.TOOL_CALL, f"$ {cmd}", tool="shell", tool_call_id=item_id or None)]
            code = item.get("exit_code")
            out = stringify(item.get("aggregated_output"), 200)
            return [self.ev(EventKind.TOOL_RESULT, f"exit {code}: {out}", tool="shell", tool_call_id=item_id or None)]
        if itype == "file_change" and completed:
            changes = item.get("changes") or []
            paths = [str(c.get("path")) for c in changes if isinstance(c, dict) and c.get("path")]
            return [self.ev(EventKind.TOOL_CALL, "edit " + ", ".join(paths), tool="file_change", files=paths, completed=True)]
        if itype in ("mcp_tool_call", "web_search") and phase in ("started", "completed"):
            tool = "mcp" if itype == "mcp_tool_call" else "web_search"
            label = (f"{item.get('server', 'mcp')}.{item.get('tool', 'tool')}" if tool == "mcp"
                     else f"search {item.get('query', '')}")
            kind = EventKind.TOOL_RESULT if completed else EventKind.TOOL_CALL
            return [self.ev(kind, label, tool=tool, tool_call_id=item_id or None)]
        if itype == "error":
            # Non-fatal: config warnings / deprecations surface as error items mid-turn.
            if not completed and phase != "started":
                return []
            msg = first_str(item, "message") or "codex item error"
            return [self.ev(EventKind.STATUS, f"warning: {msg}", diagnostic=True, warning=True)]
        return []

    def _legacy(self, msg: dict[str, Any]) -> list[StreamEvent]:
        mtype = msg.get("type")
        if mtype == "session_configured" and msg.get("session_id"):
            return [self.ev(EventKind.SESSION, str(msg["session_id"]))]
        if mtype == "agent_message" and msg.get("message"):
            return [self.ev(EventKind.TEXT, str(msg["message"]) + "\n")]
        if mtype == "agent_reasoning" and msg.get("text"):
            return [self.ev(EventKind.THINKING, str(msg["text"]) + "\n")]
        if mtype == "exec_command_begin":
            cmd = msg.get("command")
            cmd_s = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
            return [self.ev(EventKind.TOOL_CALL, f"$ {cmd_s}", tool="shell")]
        if mtype == "error":
            return [self.ev(EventKind.ERROR, str(msg.get("message", "codex error")))]
        return []


def _configured_mcp_servers(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as config:
            servers = tomllib.load(config).get("mcp_servers")
    except (OSError, ValueError, RecursionError):
        return {}
    return servers if isinstance(servers, dict) else {}


class CodexAdapter(AgentAdapter):
    agent = AgentId.CODEX
    binary = "codex"

    def __init__(
        self, *args: Any, allow_mcp: bool = True, codex_home: Path | None = None, **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.allow_mcp = allow_mcp
        self.codex_home = codex_home

    def _env(self) -> dict[str, str] | None:
        env = super()._env()
        if self.codex_home is None:
            return env
        if env is None:
            env = dict(os.environ)
        env["CODEX_HOME"] = str(self.codex_home)
        return env

    def _mcp_overrides(self, cwd: Path) -> list[str]:
        env = self._env()
        codex_home = Path((os.environ if env is None else env).get("CODEX_HOME") or "~/.codex").expanduser()
        root = cwd.resolve()
        bootstrap = {} if os.name == "nt" else _configured_mcp_servers(Path("/etc/codex/config.toml"))
        bootstrap.update(_configured_mcp_servers(root / codex_home / "config.toml"))
        project = {}
        for directory in (*reversed(root.parents), root):
            project.update(_configured_mcp_servers(directory / ".codex" / "config.toml"))

        # Codex merges an empty table with the configured servers. Disable each
        # server explicitly, and prevent plugins from adding their own servers.
        entries = []
        for name in sorted(bootstrap.keys() | project.keys()):
            transport = ""
            if name not in bootstrap:
                # Codex validates CLI overrides during bootstrap, before loading
                # project config. A disabled project-only entry still needs a
                # transport at that stage.
                server = project[name]
                transport = (',url="http://127.0.0.1"' if isinstance(server, dict) and "url" in server
                             else ',command=' + json.dumps(sys.executable if os.name == 'nt' else '/usr/bin/false'))
            entries.append(f'{json.dumps(name, ensure_ascii=False)}={{enabled=false{transport}}}')
        options = ["--disable", "plugins"]
        if entries:
            options += ["-c", "mcp_servers={" + ",".join(entries) + "}"]
        return options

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
        common = ["-m", model or info.model_for(effort), "--json", "--skip-git-repo-check"]
        if allow_mcp is None:
            allow_mcp = self.allow_mcp
        if not allow_mcp:
            common += self._mcp_overrides(cwd)
        if effort:
            effort = effort if model is not None else info.normalize_effort(effort)
            common += ["-c", f'model_reasoning_effort="{effort}"']
        # Sandbox, working root and extra dirs are exec-level options: they must precede
        # ``resume`` or a resumed thread inherits the effective (possibly writable) policy.
        scope = ["-C", str(cwd), "-s", "workspace-write" if write else "read-only"]
        for d in add_dirs:
            scope += ["--add-dir", str(d)]
        if session_id:
            return [self.binary, "exec", *scope, "resume", session_id, *common, safe_prompt(prompt)]
        return [self.binary, "exec", *common, *scope, safe_prompt(prompt)]

    def new_parser(self) -> StreamParser:
        return CodexParser(self.agent)


class Codex2Adapter(CodexAdapter):
    agent = AgentId.CODEX2

    def __init__(self, *args: Any, codex_home: Path | None = None, **kwargs: Any) -> None:
        super().__init__(*args, codex_home=codex_home or Path("~/.codex-account2").expanduser(), **kwargs)


class Codex3Adapter(CodexAdapter):
    agent = AgentId.CODEX3

    def __init__(self, *args: Any, codex_home: Path | None = None, **kwargs: Any) -> None:
        super().__init__(*args, codex_home=codex_home or Path("~/.codex-account3").expanduser(), **kwargs)
