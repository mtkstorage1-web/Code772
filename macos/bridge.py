#!/usr/bin/env python3
"""NDJSON stdin/stdout bridge connecting the native SwiftUI Code772 app to the Python Engine."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import copy
import json
import os
import re
import shlex
import shutil
import tempfile
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from code772.config import Config, data_dir, fallback_data_dir, load_config  # noqa: E402
from code772.memory import Indexer, Retriever, Vault  # noqa: E402
from code772.models import AgentId, EventKind, Mode, SessionState, TaskStatus, WorkerTask, models_for  # noqa: E402
from code772.orchestrator import Engine, EngineEvent, EngineEventKind  # noqa: E402
from code772.orchestrator.sessions import SessionStore  # noqa: E402
from code772.process import background_options, create_subprocess, utf8_env  # noqa: E402


def default_emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _node_effort(node: dict[str, Any]) -> str:
    return str(node.get("effort") or node.get("thinking") or "").strip()


def quota_snapshots() -> list[dict[str, Any]]:
    home = Path.home()
    sources = {
        "gemini": Path(tempfile.gettempdir()) / "agent-widget-agy.json",
        "claude": home / ".claude" / "statusline-cache.json",
        **{agent: home / ".cache" / "agent-widget" / f"{agent}.json"
           for agent in ("codex", "codex2", "codex3")},
    }
    snapshots = []
    for agent, path in sources.items():
        used: list[float | None] = [None, None]
        resets: list[float | None] = [None, None]
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if agent == "claude":
                limits = raw.get("rate_limits", {})
                windows = [limits.get(key, {}) for key in ("five_hour", "seven_day")]
                used = [window.get("used_percentage") for window in windows]
                resets = [window.get("resets_at") for window in windows]
            else:
                data = raw.get("d", {})
                used = [data.get("h5"), data.get("d7")]
                resets = [data.get("h5_reset"), data.get("d7_reset")]
                if agent == "gemini":
                    used = [data.get("gem_h5", used[0]), data.get("gem_wk", used[1])]
                    resets[1] = data.get("gem_wk_reset", resets[1])
        except (OSError, ValueError, AttributeError):
            pass
        snapshots.append({
            "id": agent,
            "used": [value if type(value) in (int, float) and 0 <= value <= 100 else None for value in used],
            "resets": [value if type(value) in (int, float) and 0 < value < 253402300800 else None for value in resets],
        })
    return snapshots


def wezterm_executable() -> str:
    installed = shutil.which("wezterm")
    if installed:
        return installed
    candidates = [Path("/Applications/WezTerm.app/Contents/MacOS/wezterm")]
    if os.name == "nt":
        candidates = [
            Path(os.environ[key]) / "WezTerm" / "wezterm.exe"
            for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(key)
        ]
    for path in candidates:
        if path.is_file():
            return str(path)
    raise RuntimeError("WezTerm executable not found. Install WezTerm or add it to PATH.")



def sessions_payload(store: SessionStore) -> list[dict[str, Any]]:
    return [
        {
            "id": s.id,
            "title": s.title,
            "thinker": s.thinker,
            "turns": s.turns,
            "updated": s.updated,
            "preview": getattr(s, "preview", ""),
        }
        for s in store.list(limit=40)
    ]


TOOL_RESULT_PREVIEW = 1600
_IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp", "heic", "tiff", "bmp", "svg"}
_VIDEO_EXTS = {"mp4", "mov", "m4v", "avi", "mkv", "webm"}


def _human_size(size: int) -> str:
    value = float(max(size, 0))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def normalize_attachments(raw: Any) -> list[dict[str, Any]]:
    """Validate attachment metadata sent by the app; keeps only existing local paths."""
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    seen: set[str] = set()
    for item in raw:
        path_s = item.get("path") if isinstance(item, dict) else item
        if not isinstance(path_s, str) or not path_s.strip():
            continue
        path = Path(path_s).expanduser()
        key = str(path)
        if key in seen or not path.exists():
            continue
        seen.add(key)
        ext = path.suffix.lower().lstrip(".")
        if path.is_dir():
            kind = "folder"
        elif ext in _IMAGE_EXTS:
            kind = "image"
        elif ext in _VIDEO_EXTS:
            kind = "video"
        else:
            kind = "file"
        try:
            size = path.stat().st_size if path.is_file() else 0
        except OSError:
            size = 0
        out.append({"path": key, "name": path.name, "kind": kind, "size": size})
    return out


def compose_prompt(text: str, attachments: list[dict[str, Any]]) -> str:
    """Append a local-file manifest so CLI agents can read attachments straight from disk."""
    text = text.strip()
    if not attachments:
        return text
    lines = ["Attached local files (read them directly from disk):"]
    for a in attachments:
        size = f", {_human_size(int(a.get('size') or 0))}" if a.get("kind") != "folder" else ""
        lines.append(f"- [{a['kind']}{size}] {a['path']}")
    manifest = "\n".join(lines)
    return f"{text}\n\n{manifest}" if text else manifest


def tool_payload(stream_id: str | None, ev: Any) -> dict[str, Any]:
    """Rich NDJSON payload for a TOOL_CALL stream event (name, files, command)."""
    data = ev.data if isinstance(getattr(ev, "data", None), dict) else {}
    text = ev.text or str(data.get("tool", "tool"))
    payload: dict[str, Any] = {"type": "tool", "stream_id": stream_id, "text": text}
    tool = data.get("tool")
    if tool:
        payload["tool"] = str(tool)
    files = data.get("files")
    if isinstance(files, (list, tuple)) and files:
        payload["files"] = [str(f) for f in files][:20]
    return payload


def tool_result_payload(stream_id: str | None, ev: Any) -> dict[str, Any] | None:
    text = (ev.text or "").strip()
    if not text:
        return None
    if len(text) > TOOL_RESULT_PREVIEW:
        text = text[:TOOL_RESULT_PREVIEW] + "\n… (truncated)"
    return {"type": "tool_result", "stream_id": stream_id, "text": text}


def catalog_payload(
    cfg: Config,
    session: SessionState,
    store: SessionStore,
    *,
    event_type: str = "ready",
) -> dict[str, Any]:
    agents = []
    for ag in AgentId:
        role = cfg.roles[ag]
        agents.append({
            "id": ag.value,
            "name": ag.info.short,
            "display": role.display_model,
            "model": role.model or ag.info.default_model,
            "color": ag.color,
            "effort": role.effective_effort or ag.info.default_effort,
            "worker": role.worker,
            "write": role.write,
            "specialization": ag.info.specialization,
            "models": [
                {"id": m.id, "label": m.label, "short": m.short, "efforts": list(m.efforts)}
                for m in models_for(ag)
            ],
        })
    return {
        "type": event_type,
        "cwd": str(cfg.cwd),
        "thinker": cfg.thinker.value,
        "thinker_write": cfg.thinker_write,
        "mode": str(cfg.mode),
        "obsidian_enabled": cfg.obsidian_enabled,
        "session_id": session.id,
        "agents": agents,
        "sessions": sessions_payload(store),
    }


def _save_config_quiet(cfg: Config) -> None:
    with contextlib.suppress(OSError, ValueError):
        cfg.save()


_CURRENT_SESSION_ID: contextvars.ContextVar[str] = contextvars.ContextVar("code772_session_id", default="")


class BridgeController:
    """Stateful NDJSON command handler wrapping Engine, Config, and SessionStore."""

    def __init__(
        self,
        cfg: Config | None = None,
        *,
        store: SessionStore | None = None,
        engine: Engine | None = None,
        emit: Callable[[dict[str, Any]], None] = default_emit,
    ) -> None:
        self.cfg = cfg or load_config()
        if store is None:
            vault = self.cfg.storage_vault()
            data_root = fallback_data_dir(vault)
            store = SessionStore(data_root / "sessions", vault=vault)
        self.store = store
        self._raw_emit = emit
        self.session = SessionState(
            thinker=self.cfg.thinker,
            mode=self.cfg.mode,
            cwd=str(self.cfg.cwd),
        )
        self.active_turns: dict[str, asyncio.Task[None]] = {}
        # Sessions opened in this process (one per app tab), so switching back to a tab whose
        # session is unsaved or still running in the background reuses the live object.
        self.open_sessions: dict[str, SessionState] = {}
        self.engine = engine or Engine(self.cfg, store=self.store, on_event=self.on_event)

    @staticmethod
    def _memory_index(cfg: Config) -> tuple[Vault, Indexer]:
        path = cfg.resolved_vault()
        if not path.is_dir():
            raise ValueError(f"Obsidian vault directory not found: {path}")
        vault = Vault(path)
        index = Indexer(cfg.index_path, vault)
        index.refresh()
        return vault, index

    def emit(self, payload: dict[str, Any]) -> None:
        sid = _CURRENT_SESSION_ID.get()
        if sid and "session_id" not in payload:
            payload = {**payload, "session_id": sid}
        self._raw_emit(payload)

    def _emit_for(self, session_id: str, payload: dict[str, Any]) -> None:
        if session_id and "session_id" not in payload:
            payload = {**payload, "session_id": session_id}
        self._raw_emit(payload)

    def on_event(self, event: EngineEvent) -> None:
        sid = _CURRENT_SESSION_ID.get() or self.session.id
        kind = event.kind
        if kind is EngineEventKind.PHASE:
            self._emit_for(sid, {"type": "phase", "text": event.text})
        elif kind is EngineEventKind.MESSAGE_START:
            self._emit_for(sid, {
                "type": "message_start",
                "stream_id": event.stream_id,
                "agent": event.agent.value if event.agent else self.cfg.thinker.value,
            })
        elif kind is EngineEventKind.STREAM and event.stream is not None:
            st = event.stream
            if st.kind is EventKind.TEXT and st.text:
                self._emit_for(sid, {"type": "chunk", "stream_id": event.stream_id, "text": st.text})
            elif st.kind is EventKind.THINKING and st.text:
                self._emit_for(sid, {"type": "thinking", "stream_id": event.stream_id, "text": st.text})
            elif st.kind is EventKind.TOOL_CALL:
                self._emit_for(sid, tool_payload(event.stream_id, st))
            elif st.kind is EventKind.TOOL_RESULT:
                result = tool_result_payload(event.stream_id, st)
                if result is not None:
                    self._emit_for(sid, result)
            elif st.kind is EventKind.STATUS and st.text:
                self._emit_for(sid, {"type": "status", "text": st.text})
        elif kind is EngineEventKind.MESSAGE_END:
            self._emit_for(sid, {"type": "message_end", "stream_id": event.stream_id})
        elif kind is EngineEventKind.PLAN:
            self._emit_for(sid, {
                "type": "plan",
                "tasks": [
                    {
                        "id": t.id,
                        "agent": t.agent.value,
                        "status": str(t.status),
                        "role": t.role,
                        "error": t.error or "",
                    }
                    for t in event.tasks
                ],
            })
        elif kind is EngineEventKind.TASK and event.task is not None:
            t = event.task
            self._emit_for(sid, {
                "type": "task",
                "id": t.id,
                "agent": t.agent.value,
                "status": str(t.status),
                "role": t.role,
                "error": t.error or "",
            })
        elif kind is EngineEventKind.ERROR:
            self._emit_for(sid, {"type": "error", "text": event.text})
        elif kind is EngineEventKind.STATUS:
            self._emit_for(sid, {"type": "status", "text": event.text})

    def emit_ready(self) -> None:
        self.emit(catalog_payload(self.cfg, self.session, self.store, event_type="ready"))

    def emit_config(self) -> None:
        self.emit(catalog_payload(self.cfg, self.session, self.store, event_type="config_updated"))

    def _board_nodes_path(self, session_id: str) -> Path:
        return self.store.dir / f"{self.store.storage_id(session_id)}.nodes.json"

    def _save_board_nodes(self, session_id: str, nodes: list[dict[str, Any]]) -> None:
        if not session_id:
            return
        try:
            path = self._board_nodes_path(session_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(nodes), encoding="utf-8")
        except Exception:
            pass

    def _load_board_nodes(self, session_id: str) -> list[dict[str, Any]]:
        if not session_id:
            return []
        try:
            p = self._board_nodes_path(session_id)
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
        except Exception:
            pass
        return []

    def _archive_to_obsidian(self, duration_sec: float = 0.0, session: SessionState | None = None) -> None:
        """Save/update a Markdown session note in the Obsidian vault with exact date & duration."""
        session = session or self.session
        try:
            vault = self.cfg.resolved_vault()
            if vault is None or not vault.is_dir():
                return
            sessions_dir = vault / "_ai-memory" / "40-Sessions"
            sessions_dir.mkdir(parents=True, exist_ok=True)
            now = datetime.now().astimezone()
            date_str = now.strftime("%Y-%m-%d")
            created_dt = datetime.fromtimestamp(session.created).astimezone() if getattr(session, "created", 0) else now
            total_dur = max(duration_sec, time.time() - getattr(session, "created", time.time()))
            turns = sum(1 for m in session.messages if m.role == "user")
            thinker_val = session.thinker.value if hasattr(session.thinker, "value") else str(session.thinker or self.cfg.thinker.value)
            mode_val = session.mode.value if hasattr(session.mode, "value") else str(session.mode or self.cfg.mode)
            cwd_val = session.cwd or str(self.cfg.cwd)
            title_val = getattr(session, "title", "") or f"Session {session.id}"
            clean_title = re.sub(r"[^A-Za-z0-9._ -]+", "", title_val).strip()
            clean_title = re.sub(r"\s+", " ", clean_title)[:60].strip() or session.id
            stem = f"Session - {clean_title} ({date_str})"
            lines = [
                "---",
                f"session_id: {session.id}",
                f"title: {json.dumps(title_val)}",
                f"date: {now.isoformat(timespec='seconds')}",
                f"started_at: {created_dt.isoformat(timespec='seconds')}",
                f"duration_seconds: {round(total_dur, 1)}",
                f"thinker: {thinker_val}",
                f"mode: {mode_val}",
                f"cwd: {cwd_val}",
                f"turns: {turns}",
                "tags: [code772, session]",
                "---",
                "",
                f"# {title_val} ({date_str})",
                "",
                "Up: [[Hub - Sessions]]",
                "",
            ]
            for m in session.messages:
                who = "User" if m.role == "user" else (m.agent.value if m.agent else thinker_val).upper()
                lines.append(f"## {who}")
                lines.append((m.content or "").strip())
                lines.append("")
            # Keep a single canonical note per session_id so Obsidian stays cleanly synchronized
            existing_target: Path | None = None
            for old in sessions_dir.glob("*.md"):
                if old.name.endswith(f"_{session.id}.md"):
                    old.unlink(missing_ok=True)
                    continue
                try:
                    head = old.read_text(encoding="utf-8", errors="ignore")[:512]
                except OSError:
                    continue
                if f"session_id: {session.id}\n" in head:
                    existing_target = old
            target = sessions_dir / f"{stem}.md"
            if target.exists() and target != existing_target:
                target = sessions_dir / f"{stem} [{session.id[-6:]}].md"
            if existing_target is not None and existing_target != target:
                existing_target.unlink(missing_ok=True)
            target.write_text("\n".join(lines), encoding="utf-8")
            Vault(vault).update_index()
        except Exception:
            pass

    def _delete_from_obsidian(self, session_id: str) -> None:
        try:
            vault = self.cfg.resolved_vault()
            if vault is None or not vault.is_dir():
                return
            sessions_dir = vault / "_ai-memory" / "40-Sessions"
            if sessions_dir.is_dir():
                for note in sessions_dir.glob("*.md"):
                    if note.name.endswith(f"_{session_id}.md"):
                        note.unlink(missing_ok=True)
                        continue
                    try:
                        head = note.read_text(encoding="utf-8", errors="ignore")[:512]
                    except OSError:
                        continue
                    if f"session_id: {session_id}\n" in head:
                        note.unlink(missing_ok=True)
                Vault(vault).update_index()
        except Exception:
            pass

    async def _run_multi_thinker_turn(
        self,
        prompt: str,
        session: SessionState,
        thinkers: list[dict[str, Any]],
    ) -> None:
        from code772.models import ChatMessage

        t0 = time.monotonic()
        sid = session.id
        token = _CURRENT_SESSION_ID.set(sid)
        turn_cfg = copy.deepcopy(self.cfg)
        session.messages.append(ChatMessage(role="user", content=prompt))
        try:
            # Group thinkers by ranked line (1 = top/main, 2..5 = sub-thinker ranks)
            normalized: list[dict[str, Any]] = []
            for idx, raw in enumerate(thinkers):
                nid = str(raw.get("id") or f"t{idx + 1}")
                rank = int(raw.get("rank") or 1)
                normalized.append({
                    **raw,
                    "id": nid,
                    "rank": rank,
                    "depends_on": [str(d) for d in (raw.get("depends_on") or [])],
                })

            ranks = sorted({t["rank"] for t in normalized})
            top_rank = ranks[0]
            main_thinkers = [t for t in normalized if t["rank"] == top_rank]
            sub_ranks = [r for r in ranks if r > top_rank]

            async def run_node(raw: dict[str, Any], node_prompt: str, stream_prefix: str) -> tuple[str, str]:
                nid = raw["id"]
                try:
                    ag = AgentId.parse(str(raw.get("agent", turn_cfg.thinker.value)))
                except ValueError:
                    ag = turn_cfg.thinker
                stream_id = f"{stream_prefix}-{nid}"
                role = turn_cfg.roles[ag].with_overrides(
                    str(raw.get("model") or "").strip(), _node_effort(raw),
                )
                write = bool(raw.get("write", False))

                adapter = self.engine.adapters.get(ag) if hasattr(self.engine, "adapters") else None
                self._emit_for(sid, {"type": "message_start", "stream_id": stream_id, "agent": ag.value})
                if adapter is None:
                    self._emit_for(sid, {"type": "error", "text": f"No adapter for {ag.value}"})
                    self._emit_for(sid, {"type": "message_end", "stream_id": stream_id})
                    return nid, ""

                chunks: list[str] = []
                try:
                    async for ev in adapter.stream(
                        node_prompt,
                        effort=role.effective_effort,
                        model=role.model,
                        write=write,
                        cwd=turn_cfg.cwd,
                        session_id=None,
                    ):
                        if ev.kind is EventKind.TEXT and ev.text:
                            chunks.append(ev.text)
                            self._emit_for(sid, {"type": "chunk", "stream_id": stream_id, "text": ev.text})
                        elif ev.kind is EventKind.THINKING and ev.text:
                            self._emit_for(sid, {"type": "thinking", "stream_id": stream_id, "text": ev.text})
                        elif ev.kind is EventKind.TOOL_CALL:
                            self._emit_for(sid, tool_payload(stream_id, ev))
                        elif ev.kind is EventKind.TOOL_RESULT:
                            result = tool_result_payload(stream_id, ev)
                            if result is not None:
                                self._emit_for(sid, result)
                        elif ev.kind is EventKind.ERROR and ev.text:
                            self._emit_for(sid, {"type": "error", "text": f"{ag.value}: {ev.text}"})
                except Exception as exc:
                    self._emit_for(sid, {"type": "error", "text": f"{ag.value}: {exc}"})
                finally:
                    self._emit_for(sid, {"type": "message_end", "stream_id": stream_id})
                    body = "".join(chunks).strip()
                    if body:
                        session.messages.append(ChatMessage(
                            role="assistant", content=body, agent=ag, model_label=role.display_model,
                        ))
                return nid, "".join(chunks).strip()

            async def run_rank_group(
                group: list[dict[str, Any]],
                build_prompt: Callable[[dict[str, Any], dict[str, str]], str],
                stream_prefix: str,
                prior_outputs: dict[str, str],
            ) -> dict[str, str]:
                group_outputs: dict[str, str] = {}
                remaining = list(group)
                group_ids = {t["id"] for t in group}
                while remaining:
                    ready = [
                        t for t in remaining
                        if all((d not in group_ids) or (d in group_outputs) for d in t["depends_on"])
                    ]
                    if not ready:
                        ready = [remaining[0]]
                    for t in ready:
                        remaining.remove(t)
                    merged = {**prior_outputs, **group_outputs}
                    results = await asyncio.gather(*(
                        run_node(t, build_prompt(t, merged), stream_prefix) for t in ready
                    ))
                    for nid, out in results:
                        group_outputs[nid] = out
                return group_outputs

            all_outputs: dict[str, str] = {}

            if not sub_ranks:
                # All thinkers on the same top line (parallel or connected peer-to-peer)
                self._emit_for(sid, {"type": "phase", "text": f"thinking (Line {top_rank})"})

                def same_rank_prompt(node: dict[str, Any], ctx: dict[str, str]) -> str:
                    deps = [f"[Peer {d}]:\n{ctx[d]}" for d in node["depends_on"] if ctx.get(d)]
                    if deps:
                        return f"{prompt}\n\n" + "\n\n".join(deps)
                    return prompt

                all_outputs.update(await run_rank_group(main_thinkers, same_rank_prompt, f"thinker-L{top_rank}", {}))
            else:
                # 1. Main Thinker(s) on top line ask / delegate to Sub-Thinkers below
                sub_desc = ", ".join(
                    f"{t['id']} ({t.get('agent')}, Line {t['rank']})" for t in normalized if t["rank"] > top_rank
                )
                self._emit_for(sid, {"type": "phase", "text": f"Main Thinker (Line {top_rank})"})

                def main_ask_prompt(node: dict[str, Any], ctx: dict[str, str]) -> str:
                    deps = [f"[Peer {d}]:\n{ctx[d]}" for d in node["depends_on"] if ctx.get(d)]
                    base = (
                        f"[Main Thinker · Line {top_rank}]\n"
                        f"User request:\n{prompt}\n\n"
                        f"Sub-Thinkers below you: {sub_desc}.\n"
                        f"Frame the key questions, analysis angles, or sub-tasks for the Sub-Thinkers to answer."
                    )
                    return base + ("\n\n" + "\n\n".join(deps) if deps else "")

                main_outputs = await run_rank_group(main_thinkers, main_ask_prompt, f"thinker-L{top_rank}", {})
                all_outputs.update(main_outputs)

                # 2. Sub-Thinkers respond rank by rank (Line 2 -> Line 3 -> ... -> Line 5)
                for r in sub_ranks:
                    sub_group = [t for t in normalized if t["rank"] == r]
                    self._emit_for(sid, {"type": "phase", "text": f"Sub-Thinkers (Line {r})"})

                    def sub_prompt(node: dict[str, Any], ctx: dict[str, str], _r: int = r) -> str:
                        upstream = "\n\n".join(
                            f"[{k}]:\n{v}" for k, v in ctx.items() if v
                        )
                        return (
                            f"[Sub-Thinker · Line {_r}]\n"
                            f"Original user request:\n{prompt}\n\n"
                            f"Context & questions from higher-ranked Thinker(s):\n{upstream}\n\n"
                            f"Provide your concise, high-signal answer back to the Main Thinker."
                        )

                    sub_outputs = await run_rank_group(sub_group, sub_prompt, f"thinker-L{r}", all_outputs)
                    all_outputs.update(sub_outputs)

                # 3. Main Thinker(s) synthesize the final answer from all Sub-Thinker replies
                self._emit_for(sid, {"type": "phase", "text": f"Final Answer (Line {top_rank})"})
                sub_replies = "\n\n".join(
                    f"[Sub-Thinker {t['id']} ({t.get('agent')}, Line {t['rank']})]:\n{all_outputs.get(t['id'], '')}"
                    for t in normalized
                    if t["rank"] > top_rank and all_outputs.get(t["id"])
                )

                def final_prompt(node: dict[str, Any], ctx: dict[str, str]) -> str:
                    return (
                        f"[Main Thinker · Final Answer]\n"
                        f"Original user request:\n{prompt}\n\n"
                        f"Sub-Thinker answers:\n{sub_replies}\n\n"
                        f"Synthesize the final, authoritative answer for the user."
                    )

                await run_rank_group(main_thinkers, final_prompt, "thinker-final", all_outputs)

            with contextlib.suppress(Exception):
                self.store.save(session)
        except asyncio.CancelledError:
            self._emit_for(sid, {"type": "status", "text": "Turn cancelled."})
            self._emit_for(sid, {"type": "phase", "text": "cancelled"})
        except Exception as exc:
            self._emit_for(sid, {"type": "error", "text": str(exc)})
            self._emit_for(sid, {"type": "phase", "text": "error"})
        finally:
            _CURRENT_SESSION_ID.reset(token)
            self.active_turns.pop(sid, None)
            self._archive_to_obsidian(time.monotonic() - t0, session)
            self.emit({"type": "sessions_list", "sessions": sessions_payload(self.store)})
            self._emit_for(sid, {"type": "turn_done"})

    async def _run_turn(
        self, prompt: str, session: SessionState, board_nodes: list[dict[str, Any]] | None = None,
    ) -> None:
        t0 = time.monotonic()
        sid = session.id
        token = _CURRENT_SESSION_ID.set(sid)
        turn_cfg = copy.deepcopy(self.cfg)
        try:
            thinker = next((node for node in board_nodes or [] if node.get("role") == "Thinker"), None)
            if thinker:
                turn_cfg.thinker = AgentId.parse(str(thinker["agent"]))
                turn_cfg.thinker_write = thinker.get("write") is True
                current = turn_cfg.roles[turn_cfg.thinker]
                turn_cfg.roles[turn_cfg.thinker] = current.with_overrides(
                    str(thinker.get("model") or ""), _node_effort(thinker),
                )
            workers: dict[AgentId, list[dict[str, Any]]] = {}
            for node in board_nodes or []:
                if node.get("role") == "Worker":
                    workers.setdefault(AgentId.parse(str(node["agent"])), []).append(node)
            for agent, nodes in workers.items():
                current = turn_cfg.roles[agent]
                # A provider shared with the Thinker uses its Thinker model in the Engine.
                if agent != turn_cfg.thinker:
                    current = current.with_overrides(str(nodes[0].get("model") or ""), _node_effort(nodes[0]))
                    turn_cfg.roles[agent] = current
                current.worker = True
                current.write = any(node.get("write") is True for node in nodes)
            turn_engine = Engine(turn_cfg, store=self.store, on_event=self.on_event)
            if turn_cfg.obsidian_enabled:
                try:
                    vault, index = await asyncio.to_thread(self._memory_index, turn_cfg)
                except Exception as exc:
                    self._emit_for(sid, {"type": "status", "text": f"Obsidian memory unavailable: {exc}"})
                else:
                    turn_engine.vault = vault
                    turn_engine.retriever = Retriever(index, vault)
            await turn_engine.run_turn(session, prompt, ())
        except asyncio.CancelledError:
            self._emit_for(sid, {"type": "status", "text": "Turn cancelled."})
            self._emit_for(sid, {"type": "phase", "text": "cancelled"})
        except Exception as exc:
            self._emit_for(sid, {"type": "error", "text": str(exc)})
            self._emit_for(sid, {"type": "phase", "text": "error"})
        finally:
            _CURRENT_SESSION_ID.reset(token)
            self.active_turns.pop(sid, None)
            self._archive_to_obsidian(time.monotonic() - t0, session)
            self.emit({"type": "sessions_list", "sessions": sessions_payload(self.store)})
            self._emit_for(sid, {"type": "turn_done"})

    async def _install_plugin(self, plugin_id: str, url: str, name: str) -> None:
        """Clone a GitHub repo into the app data directory and run basic setup."""
        import re
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", name or url.rstrip("/").split("/")[-1].removesuffix(".git")).strip("-") or "plugin"
        plugins_dir = data_dir() / "plugins"
        plugins_dir.mkdir(parents=True, exist_ok=True)
        dest = plugins_dir / slug
        try:
            if dest.exists() and (dest / ".git").exists():
                proc = await create_subprocess(
                    "git", "-C", str(dest), "pull", "--ff-only",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    **background_options(),
                )
            else:
                if dest.exists():
                    import shutil
                    shutil.rmtree(dest, ignore_errors=True)
                proc = await create_subprocess(
                    "git", "clone", "--depth", "1", url, str(dest),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    **background_options(),
                )
            _, err = await proc.communicate()
            if proc.returncode != 0:
                msg = (err.decode("utf-8", errors="replace").strip() or f"git exited {proc.returncode}")[:240]
                self.emit({"type": "plugin_installed", "id": plugin_id, "status": "failed", "summary": msg, "local_path": ""})
                return

            notes = ["Cloned"]
            if (dest / "SKILL.md").is_file():
                skills_dir = Path("~/.agents/skills").expanduser()
                skills_dir.mkdir(parents=True, exist_ok=True)
                link = skills_dir / slug
                if not link.exists():
                    link.symlink_to(dest, target_is_directory=True)
                notes.append("linked as skill")
            elif (dest / "package.json").is_file():
                p2 = await create_subprocess(
                    "npm", "install", "--no-audit", "--no-fund",
                    cwd=str(dest), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    **background_options(),
                )
                await p2.communicate()
                notes.append("npm installed" if p2.returncode == 0 else "cloned (npm install skipped)")

            self.emit({
                "type": "plugin_installed",
                "id": plugin_id,
                "status": "installed",
                "local_path": str(dest),
                "summary": " · ".join(notes),
            })
        except Exception as exc:
            self.emit({"type": "plugin_installed", "id": plugin_id, "status": "failed", "summary": str(exc)[:240], "local_path": ""})

    async def cancel_active(self, session_id: str | None = None) -> None:
        if session_id:
            task = self.active_turns.get(session_id)
            if task and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            return
        tasks = [t for t in list(self.active_turns.values()) if not t.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _run_shell(self, command: str, session_id: str = "") -> None:
        session_id = session_id or self.session.id
        stripped = command.strip()
        if not stripped:
            return
        # Handle `cd` built-in so cwd persists across commands and AI turns
        if stripped == "cd" or stripped.startswith("cd "):
            raw_target = stripped[2:].strip()
            if not raw_target:
                target = Path.home()
            else:
                if os.name == "nt":
                    # cmd accepts literal backslashes and spaces in the cd path.
                    if raw_target.lower().startswith("/d "):
                        raw_target = raw_target[3:].lstrip()
                    arg = raw_target.removeprefix('"').removesuffix('"')
                else:
                    try:
                        parts = shlex.split(raw_target)
                        arg = parts[0] if parts else "~"
                    except ValueError:
                        arg = raw_target
                p = Path(arg).expanduser()
                target = (p if p.is_absolute() else (self.cfg.cwd / p)).resolve()
            if target.is_dir():
                self.cfg.cwd = target
                self.session.cwd = str(target)
                self._emit_for(session_id, {
                    "type": "shell_output",
                    "command": stripped,
                    "cwd": str(self.cfg.cwd),
                    "output": str(self.cfg.cwd),
                    "exit_code": 0,
                })
                self.emit_config()
            else:
                self._emit_for(session_id, {
                    "type": "shell_output",
                    "command": stripped,
                    "cwd": str(self.cfg.cwd),
                    "output": f"cd: no such directory: {target}",
                    "exit_code": 1,
                })
            return

        try:
            proc = await asyncio.create_subprocess_shell(
                f"chcp 65001 >nul & {stripped}" if os.name == "nt" else stripped,
                cwd=str(self.cfg.cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=utf8_env(os.environ.copy()),
                **background_options(),
            )
            stdout, _ = await proc.communicate()
            text = stdout.decode("utf-8", errors="replace").rstrip("\r\n")
            self._emit_for(session_id, {
                "type": "shell_output",
                "command": stripped,
                "cwd": str(self.cfg.cwd),
                "output": text,
                "exit_code": proc.returncode or 0,
            })
        except Exception as exc:
            self._emit_for(session_id, {
                "type": "shell_output",
                "command": stripped,
                "cwd": str(self.cfg.cwd),
                "output": str(exc),
                "exit_code": 1,
            })

    async def _run_board_dag(self, raw_tasks: list[dict[str, Any]], session_id: str) -> None:
        token = _CURRENT_SESSION_ID.set(session_id)
        try:
            tasks: list[WorkerTask] = []
            task_ids: set[str] = set()

            for raw in raw_tasks:
                tid = str(raw.get("id") or f"n{len(tasks) + 1}")
                if tid in task_ids:
                    raise ValueError(f"Duplicate board node ID: {tid}")
                task_ids.add(tid)
                try:
                    ag = AgentId.parse(str(raw.get("agent", "codex")))
                except ValueError:
                    ag = AgentId.CODEX
                t = WorkerTask(
                    id=tid,
                    agent=ag,
                    role=str(raw.get("role") or "Worker"),
                    prompt=str(raw.get("prompt") or "Execute task"),
                    depends_on=[str(d) for d in (raw.get("depends_on") or [])],
                    write=bool(raw.get("write", False)),
                    model=str(raw.get("model") or "").strip(),
                    effort=_node_effort(raw),
                )
                tasks.append(t)

            self.emit({
                "type": "plan",
                "tasks": [
                    {"id": t.id, "agent": t.agent.value, "status": str(t.status), "role": t.role, "error": ""}
                    for t in tasks
                ],
            })

            results: dict[str, str] = {}
            remaining = list(tasks)
            while remaining:
                ready = [t for t in remaining if all(d in results for d in t.depends_on)]
                if not ready:
                    ready = [remaining[0]]
                for t in ready:
                    remaining.remove(t)

                async def run_one(task: WorkerTask) -> None:
                    task.status = TaskStatus.RUNNING
                    self.emit({"type": "phase", "text": f"running {task.id} ({task.agent.value})"})
                    self.emit({"type": "task", "id": task.id, "agent": task.agent.value, "status": str(task.status), "role": task.role, "error": ""})
                    sid = f"board-{task.id}"
                    self.emit({"type": "message_start", "stream_id": sid, "agent": task.agent.value})

                    downstream = [
                        f"{other.id} ({other.agent.value}, {other.role}, {'RW' if other.write else 'RO'})"
                        for other in tasks
                        if task.id in other.depends_on
                    ]
                    if task.role.lower() == "thinker":
                        ds_text = ", ".join(downstream) if downstream else "none"
                        preamble = (
                            f"[code772 Multi-AI Orchestrator]\n"
                            f"You are the THINKER (lead planner & coordinator) for workspace `{self.cfg.cwd}`.\n"
                            f"Connected downstream workers who will receive your output next: {ds_text}.\n"
                            f"Produce a concise, concrete plan and clear per-worker instructions for them."
                        )
                    else:
                        up_text = ", ".join(task.depends_on) if task.depends_on else "user"
                        access = "RW (may edit files)" if task.write else "RO (read-only analysis/review)"
                        preamble = (
                            f"[code772 Multi-AI Orchestrator]\n"
                            f"You are a WORKER ({task.agent.value}, role={task.role}, {access}) for workspace `{self.cfg.cwd}`.\n"
                            f"Upstream source: {up_text}. Execute your assigned part concisely and report concrete results."
                        )

                    dep_context = "\n\n".join(
                        f"[Output from {d}]:\n{results[d]}" for d in task.depends_on if d in results and results[d]
                    )
                    parts = [preamble]
                    if dep_context:
                        parts.append(dep_context)
                    parts.append(f"[Task Instructions]:\n{task.prompt}")
                    full_prompt = "\n\n".join(parts)
                    role = self.cfg.roles[task.agent].with_overrides(task.model, task.effort)

                    adapter = self.engine.adapters.get(task.agent)
                    if adapter is None:
                        task.status = TaskStatus.ERROR
                        task.error = f"No adapter for {task.agent.value}"
                        self.emit({"type": "error", "text": task.error})
                        self.emit({"type": "task", "id": task.id, "agent": task.agent.value, "status": str(task.status), "role": task.role, "error": task.error})
                        self.emit({"type": "message_end", "stream_id": sid})
                        results[task.id] = ""
                        return

                    chunks: list[str] = []
                    try:
                        async for ev in adapter.stream(
                            full_prompt,
                            effort=role.effective_effort,
                            model=role.model,
                            write=task.write,
                            cwd=self.cfg.cwd,
                            session_id=None,
                        ):
                            if ev.kind is EventKind.TEXT and ev.text:
                                chunks.append(ev.text)
                                self.emit({"type": "chunk", "stream_id": sid, "text": ev.text})
                            elif ev.kind is EventKind.THINKING and ev.text:
                                self.emit({"type": "thinking", "stream_id": sid, "text": ev.text})
                            elif ev.kind is EventKind.TOOL_CALL:
                                self.emit(tool_payload(sid, ev))
                            elif ev.kind is EventKind.TOOL_RESULT:
                                result = tool_result_payload(sid, ev)
                                if result is not None:
                                    self.emit(result)
                            elif ev.kind is EventKind.ERROR and ev.text:
                                task.error = ev.text
                                self.emit({"type": "error", "text": f"{task.id}: {ev.text}"})
                        task.status = TaskStatus.ERROR if task.error else TaskStatus.DONE
                        results[task.id] = "".join(chunks)
                    except Exception as exc:
                        task.status = TaskStatus.ERROR
                        task.error = str(exc)
                        results[task.id] = ""
                        self.emit({"type": "error", "text": f"{task.id}: {exc}"})
                    finally:
                        self.emit({"type": "task", "id": task.id, "agent": task.agent.value, "status": str(task.status), "role": task.role, "error": task.error or ""})
                        self.emit({"type": "message_end", "stream_id": sid})

                await asyncio.gather(*(run_one(t) for t in ready))
        except asyncio.CancelledError:
            self._emit_for(session_id, {"type": "status", "text": "Workflow cancelled."})
            self._emit_for(session_id, {"type": "phase", "text": "cancelled"})
        except Exception as exc:
            self._emit_for(session_id, {"type": "error", "text": f"Workflow error: {exc}"})
            self._emit_for(session_id, {"type": "phase", "text": "error"})
        finally:
            _CURRENT_SESSION_ID.reset(token)
            self.active_turns.pop(session_id, None)
            self._emit_for(session_id, {"type": "turn_done"})

    async def _wezterm(self, msg: dict[str, Any]) -> None:
        cmd = msg["cmd"]
        try:
            executable = wezterm_executable()
        except RuntimeError:
            if cmd == "wezterm_list":
                self.emit({"type": "wezterm_panes", "panes": []})
                return
            raise

        async def call(*args: str, text: str | None = None) -> tuple[int, str]:
            process = await create_subprocess(
                executable, *args, stdin=asyncio.subprocess.PIPE if text is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **background_options(),
            )
            try:
                output, _ = await asyncio.wait_for(process.communicate(text.encode("utf-8") if text is not None else None), 8)
            except asyncio.TimeoutError:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
                raise RuntimeError("WezTerm CLI timed out.") from None
            return process.returncode or 0, output.decode("utf-8", errors="replace").strip()

        async def list_panes() -> list[Any]:
            code, output = await call("cli", "list", "--format", "json")
            return json.loads(output) if code == 0 else []

        if cmd == "wezterm_list":
            self.emit({"type": "wezterm_panes", "panes": await list_panes()})
            return
        if cmd in ("wezterm_focus", "wezterm_send"):
            pane = msg.get("pane_id")
            if type(pane) is not int or pane < 0:
                raise ValueError("Select a WezTerm pane first.")
            if cmd == "wezterm_focus":
                code, output = await call("cli", "activate-pane", "--pane-id", str(pane))
            else:
                code, output = await call("cli", "send-text", "--no-paste", "--pane-id", str(pane),
                                          text=str(msg.get("text", "")) + "\r")
            if code:
                raise RuntimeError(output or "WezTerm could not complete the request.")
            return

        cwd = str(self.cfg.cwd)
        nodes = msg.get("nodes") or []
        session_id = msg.get("id")
        session = (self.open_sessions.get(session_id) or self.store.load(session_id)) if session_id else None
        if session_id and session is None:
            raise ValueError("WezTerm session was not found.")
        if session:
            if session.cwd and Path(session.cwd).is_dir():
                cwd = session.cwd
            agents = [str(session.thinker)]
        else:
            agents = [node.get("agent") for node in sorted(
                nodes, key=lambda node: (node.get("rank", 0), node.get("x", 0)),
            )]
        if not agents:
            agents = ["gemini"]

        def agent_args(agent: str | None) -> list[str]:
            if agent in ("gemini", "neon"):
                command = ["agy"]
            elif agent in ("claude", "opus"):
                command = ["claude", "--continue"] if session else ["claude"]
            elif agent in ("codex", "codex2", "codex3"):
                command = ["codex"]
            else:
                return []
            if os.name == "nt":
                # Only fixed agent commands and account suffixes enter cmd.exe.
                prefix = f'set "CODEX_HOME=%USERPROFILE%\\.codex-account{agent[-1]}" & ' if agent in ("codex2", "codex3") else ""
                return ["--", os.environ.get("COMSPEC", "cmd.exe"), "/d", "/k", prefix + " ".join(command)]
            if agent in ("codex2", "codex3"):
                command = ["env", f"CODEX_HOME={Path.home() / ('.codex-account' + agent[-1])}", *command]
            return ["--", *command]

        code, pane = await call("cli", "spawn", "--cwd", cwd, *agent_args(agents[0]))
        if code:
            process = await create_subprocess(executable, "start", "--cwd", cwd, *agent_args(agents[0]),
                                              stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                                              stderr=asyncio.subprocess.DEVNULL)
            for _ in range(12):
                await asyncio.sleep(.25)
                panes = await list_panes()
                if panes:
                    pane = str(panes[-1]["pane_id"])
                    break
                if process.returncode not in (None, 0):
                    raise RuntimeError("WezTerm could not start.")
        for agent in agents[1:]:
            if not pane.isdigit():
                raise RuntimeError("WezTerm did not return a pane to split.")
            code, pane = await call("cli", "split-pane", "--right", "--cwd", cwd, "--pane-id", pane, *agent_args(agent))
            if code:
                raise RuntimeError(pane or "WezTerm could not split the pane.")
        self.emit({"type": "wezterm_panes", "panes": await list_panes()})

    async def handle_command(self, msg: dict[str, Any]) -> None:
        cmd = msg.get("cmd")
        if cmd == "read_quota":
            self.emit({"type": "quota", "snapshots": await asyncio.to_thread(quota_snapshots)})
        elif cmd in ("wezterm_list", "wezterm_launch", "wezterm_send", "wezterm_focus"):
            await self._wezterm(msg)
        elif cmd == "run_shell":
            command = str(msg.get("command", "")).strip()
            if command:
                asyncio.create_task(self._run_shell(command, self.session.id))
        elif cmd == "send":
            attachments = normalize_attachments(msg.get("attachments"))
            text = compose_prompt(str(msg.get("text", "")), attachments)
            sid = str(msg.get("session_id") or self.session.id).strip()
            if not text:
                self._emit_for(sid, {"type": "error", "text": "Add a prompt or an available local attachment."})
                self._emit_for(sid, {"type": "turn_done"})
                return
            target_session = self.open_sessions.get(sid) if sid and sid != self.session.id else self.session
            if target_session is None:
                target_session = self.session
            sid = target_session.id
            existing = self.active_turns.get(sid)
            if existing and not existing.done():
                self._emit_for(sid, {"type": "error", "text": "A turn is already running in this session."})
                return
            thinkers = msg.get("thinkers")
            if isinstance(thinkers, list) and len(thinkers) > 1:
                self.active_turns[sid] = asyncio.create_task(
                    self._run_multi_thinker_turn(text, target_session, thinkers)
                )
            else:
                board_nodes = msg.get("board_nodes")
                if isinstance(board_nodes, list) and all(isinstance(node, dict) for node in board_nodes):
                    turn = self._run_turn(text, target_session, board_nodes)
                else:
                    turn = self._run_turn(text, target_session)
                self.active_turns[sid] = asyncio.create_task(turn)
        elif cmd == "run_board":
            sid = str(msg.get("session_id") or self.session.id).strip()
            existing = self.active_turns.get(sid)
            if existing and not existing.done():
                self._emit_for(sid, {"type": "error", "text": "A turn is already running in this session."})
                return
            saved_nodes = self._load_board_nodes(sid)
            requested_tasks = msg.get("tasks") or msg.get("board_nodes")
            tasks = saved_nodes
            if requested_tasks:
                # Run payloads carry the current prompts, but older clients omit rank.
                saved_by_id = {str(node["id"]): node for node in saved_nodes if node.get("id")}
                tasks = []
                for task in requested_tasks:
                    node = {**saved_by_id.get(str(task.get("id")), {}), **task}
                    if "effort" in task or "thinking" in task:
                        node["effort"] = node["thinking"] = _node_effort(task)
                    tasks.append(node)
            if not tasks:
                self._emit_for(sid, {"type": "error", "text": "Workflow board has no tasks."})
                return
            if hasattr(self.engine, "adapters"):
                self.active_turns[sid] = asyncio.create_task(self._run_board_dag(tasks, sid))
            else:
                lines = ["Execute this connected agent workflow in dependency order:"]
                for t in tasks:
                    deps = t.get("depends_on") or []
                    dep_s = f" (after {', '.join(deps)})" if deps else ""
                    rw = "RW" if t.get("write") else "RO"
                    lines.append(
                        f"- [{t.get('id')}] {t.get('agent')} / {t.get('model')} "
                        f"(role={t.get('role')}, think={_node_effort(t)}, {rw}){dep_s}: {t.get('prompt')}"
                    )
                self.active_turns[sid] = asyncio.create_task(self._run_turn("\n".join(lines), self.session))
        elif cmd == "cancel":
            sid = str(msg.get("session_id") or self.session.id).strip()
            task = self.active_turns.get(sid)
            if task and not task.done():
                task.cancel()
        elif cmd in ("clear", "new_session"):
            if not msg.get("keep_running"):
                await self.cancel_active()
            self.open_sessions[self.session.id] = self.session
            self.session = SessionState(
                thinker=self.cfg.thinker,
                mode=self.cfg.mode,
                cwd=str(self.cfg.cwd),
            )
            self.emit({"type": "cleared", "session_id": self.session.id})
            self.emit_config()
        elif cmd == "set_thinker":
            if "agent" in msg and msg["agent"]:
                try:
                    ag = AgentId.parse(str(msg["agent"]))
                except ValueError as exc:
                    self.emit({"type": "error", "text": str(exc)})
                    return
                self.cfg.thinker = ag
                self.session.thinker = ag
            if "write" in msg and msg["write"] is not None:
                self.cfg.toggle_thinker_write(bool(msg["write"]))
            _save_config_quiet(self.cfg)
            self.emit_config()
        elif cmd == "set_worker":
            try:
                ag = AgentId.parse(str(msg.get("agent", "")))
            except ValueError as exc:
                self.emit({"type": "error", "text": str(exc)})
                return
            role = self.cfg.roles[ag]
            if "enabled" in msg and msg["enabled"] is not None:
                role.worker = bool(msg["enabled"])
            if "write" in msg and msg["write"] is not None:
                role.write = bool(msg["write"])
            _save_config_quiet(self.cfg)
            self.emit_config()
        elif cmd == "set_model":
            try:
                ag = AgentId.parse(str(msg.get("agent", "")))
            except ValueError as exc:
                self.emit({"type": "error", "text": str(exc)})
                return
            model_id = str(msg.get("model", "")).strip()
            if not model_id:
                self.emit({"type": "error", "text": "Model id cannot be empty."})
                return
            role = self.cfg.roles[ag]
            role.set_model(model_id)
            _save_config_quiet(self.cfg)
            self.emit_config()
        elif cmd == "set_effort":
            try:
                ag = AgentId.parse(str(msg.get("agent", "")))
            except ValueError as exc:
                self.emit({"type": "error", "text": str(exc)})
                return
            effort = str(msg.get("effort", "")).strip()
            if effort:
                self.cfg.roles[ag].effort = effort
                _save_config_quiet(self.cfg)
                self.emit_config()
        elif cmd == "set_mode":
            try:
                mode = Mode.parse(str(msg.get("mode", "")))
            except ValueError as exc:
                self.emit({"type": "error", "text": str(exc)})
                return
            self.cfg.mode = mode
            self.session.mode = mode
            _save_config_quiet(self.cfg)
            self.emit_config()
        elif cmd == "set_cwd":
            raw_path = str(msg.get("path", "")).strip()
            if not raw_path:
                return
            target = Path(raw_path).expanduser().resolve()
            if not target.is_dir():
                self.emit({"type": "error", "text": f"Directory not found: {target}"})
                return
            self.cfg.cwd = target
            self.session.cwd = str(target)
            self.emit_config()
        elif cmd == "rename_session":
            sid = str(msg.get("id", "")).strip()
            title = " ".join(str(msg.get("title", "")).split())[:80]
            if not sid or not title:
                return
            if sid == self.session.id:
                self.session.title = title
            loaded = self.store.load(sid)
            if loaded is not None:
                loaded.title = title
                self.store.save(loaded)
                self._archive_to_obsidian(0.0, loaded)
            elif sid == self.session.id and self.session.messages:
                self.store.save(self.session)
                self._archive_to_obsidian(0.0, self.session)
            self.emit({"type": "sessions_list", "sessions": sessions_payload(self.store)})
        elif cmd == "delete_session":
            sid = str(msg.get("id", "")).strip()
            self.open_sessions.pop(sid, None)
            if sid:
                with contextlib.suppress(OSError, ValueError):
                    self._board_nodes_path(sid).unlink(missing_ok=True)
                self._delete_from_obsidian(sid)
            if sid and not self.store.delete(sid):
                self.emit({"type": "error", "text": f"Could not delete session: {sid}"})
            self.emit({"type": "sessions_list", "sessions": sessions_payload(self.store)})
        elif cmd in ("save_board_nodes", "sync_nodes"):
            sid = str(msg.get("session_id") or self.session.id).strip()
            nodes = msg.get("nodes", msg.get("board_nodes"))
            if sid and isinstance(nodes, list):
                self._save_board_nodes(sid, nodes)
        elif cmd == "install_plugin":
            pid = str(msg.get("id", "")).strip()
            url = str(msg.get("url", "")).strip()
            name = str(msg.get("name", "")).strip()
            if pid and url:
                asyncio.create_task(self._install_plugin(pid, url, name))
        elif cmd == "set_obsidian":
            enabled = msg.get("enabled")
            if not isinstance(enabled, bool):
                raise ValueError("set_obsidian requires an enabled boolean.")
            self.cfg.toggle_obsidian(enabled)
            _save_config_quiet(self.cfg)
            self.emit_config()
        elif cmd == "search_vault":
            query = str(msg.get("query", "")).strip()
            event = {"type": "vault_results", "query": query, "results": []}
            try:
                if not self.cfg.obsidian_enabled:
                    raise ValueError("Enable Obsidian memory before searching.")
                if query:
                    _, index = await asyncio.to_thread(self._memory_index, self.cfg)
                    hits = await asyncio.to_thread(index.search, query, 12)
                    event["results"] = [
                        {"path": hit.path, "title": hit.title, "heading": hit.heading,
                         "preview": (hit.summary or hit.body)[:320]}
                        for hit in hits
                    ]
            except Exception as exc:
                event["error"] = str(exc)
            self.emit(event)
        elif cmd == "list_sessions":
            self.emit({"type": "sessions_list", "sessions": sessions_payload(self.store)})
        elif cmd == "load_session":
            sid = str(msg.get("id", "")).strip()
            disk_loaded = self.store.load(sid) if sid else None
            mem_loaded = self.open_sessions.get(sid) if sid else None
            if mem_loaded is not None and disk_loaded is not None:
                loaded = mem_loaded if len(mem_loaded.messages) >= len(disk_loaded.messages) else disk_loaded
            else:
                loaded = mem_loaded or disk_loaded
            if loaded is None:
                self.emit({"type": "error", "text": f"Session not found: {sid}"})
                return
            if not msg.get("keep_running"):
                await self.cancel_active()
            if self.session.id != loaded.id:
                self.open_sessions[self.session.id] = self.session
            self.session = loaded
            self.cfg.thinker = loaded.thinker
            self.cfg.mode = loaded.mode
            if loaded.cwd and Path(loaded.cwd).is_dir():
                self.cfg.cwd = Path(loaded.cwd)
            self.emit({
                "type": "session_loaded",
                "session_id": loaded.id,
                "thinker": loaded.thinker.value if hasattr(loaded.thinker, "value") else str(loaded.thinker),
                "mode": loaded.mode.value if hasattr(loaded.mode, "value") else str(loaded.mode),
                "board_nodes": self._load_board_nodes(loaded.id),
                "messages": [
                    {
                        "role": str(m.role),
                        "agent": m.agent.value if m.agent else self.cfg.thinker.value,
                        "text": str(m.content or ""),
                    }
                    for m in loaded.messages
                ],
            })
            self.emit_config()


async def main() -> None:
    reader = None
    if os.name == "nt":
        for stream in (sys.stdin, sys.stdout):
            if callable(reconfigure := getattr(stream, "reconfigure", None)):
                reconfigure(encoding="utf-8")
    controller = BridgeController()
    controller.emit_ready()

    if os.name != "nt":
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        await loop.connect_read_pipe(lambda: protocol, sys.stdin)

    try:
        while True:
            if reader is None:
                # Proactor loops cannot connect to the inherited stdin pipe.
                line = await asyncio.to_thread(sys.stdin.readline)
                if not line:
                    break
            else:
                raw = await reader.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="ignore")
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                try:
                    await controller.handle_command(msg)
                except Exception as exc:
                    controller.emit({"type": "error", "text": str(exc)})
    finally:
        await controller.cancel_active()


if __name__ == "__main__":
    asyncio.run(main())
