"""Thinker <-> parallel Worker DAG engine (auto / solo / loop), file locks and handoff."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import os
import sqlite3
import time
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from code772.adapters import ClaudeAdapter, CodexAdapter, default_adapters
from code772.adapters.base import AgentAdapter, AgentResult, collect
from code772.config import Config, same_file_identity
from code772.memory.retriever import ContextPack, Retriever, distill_handoff, history_tokens, parse_pins
from code772.memory.vault import MemoryExistsError, Vault, VaultWriteError
from code772.models import AgentId, ChatMessage, EventKind, Mode, RoleConfig, SessionState, StreamEvent, TaskStatus, WorkerTask
from code772.orchestrator import protocol as P
from code772.orchestrator.sessions import SessionStore
from code772.tokens import estimate_tokens, truncate_to_tokens

MAX_LOOP_ROUNDS = 3
SYNTH_RESULT_TOKENS = 300
DEP_RESULT_TOKENS = 150


class EngineEventKind(StrEnum):
    PHASE = "phase"
    MESSAGE_START = "message_start"
    STREAM = "stream"
    MESSAGE_END = "message_end"
    PLAN = "plan"
    TASK = "task"
    PACK = "pack"
    HANDOFF = "handoff"
    MEMORY = "memory"
    ERROR = "error"
    STATUS = "status"


@dataclass(slots=True)
class EngineEvent:
    kind: EngineEventKind
    stream_id: str = ""
    agent: AgentId | None = None
    text: str = ""
    stream: StreamEvent | None = None
    task: WorkerTask | None = None
    tasks: list[WorkerTask] = field(default_factory=list)
    pack: ContextPack | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class TurnResult:
    text: str = ""
    agent: AgentId | None = None
    tasks: list[WorkerTask] = field(default_factory=list)
    pack: ContextPack | None = None
    handoff: str = ""
    memory_paths: list[Path] = field(default_factory=list)
    error: str | None = None
    cancelled: bool = False
    rounds: int = 0
    converged: bool | None = None
    thinking: str = ""
    tools: list[str] = field(default_factory=list)


EventCallback = Callable[[EngineEvent], Any]


class FileLockManager:
    """Per-file async locks so concurrent writers never touch the same file.

    Lock keys are filesystem identities, not raw strings: every path takes a
    case-folded ``os.path.normcase`` key (APFS/HFS+ are case-insensitive, so
    ``SPEC.md`` and ``spec.md`` are one file), and paths that already exist also
    take a ``(st_dev, st_ino)`` key so symlinked or hard-linked aliases of the
    same file serialise too.
    """

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self.holders: dict[str, str] = {}

    @staticmethod
    def normalize(path: str) -> str:
        """Case-insensitive, lexically normalised path key."""
        raw = path.strip().replace("\\", "/")
        norm = os.path.normcase(os.path.normpath(raw)) if raw else ""
        return norm.removeprefix("./").casefold()

    @classmethod
    def keys_for(cls, path: str) -> set[str]:
        keys = {"path:" + cls.normalize(path)}
        try:
            st = os.stat(path)
        except (OSError, ValueError):
            return keys
        if st.st_ino:
            keys.add(f"inode:{st.st_dev}:{st.st_ino}")
        else:
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                keys.add("path:" + cls.normalize(str(Path(path).resolve())))
        return keys

    @contextlib.asynccontextmanager
    async def acquire(self, files: Iterable[str], owner: str = "") -> AsyncIterator[None]:
        keys = sorted(set().union(*(self.keys_for(f) for f in files if f and f.strip())))
        acquired: list[str] = []
        try:
            for key in keys:  # sorted order prevents deadlocks
                lock = self._locks.setdefault(key, asyncio.Lock())
                await lock.acquire()
                acquired.append(key)
                self.holders[key] = owner
            yield
        finally:
            for key in reversed(acquired):
                self.holders.pop(key, None)
                self._locks[key].release()


def same_file(a: Path, b: Path) -> bool:
    """True when two canonical paths name the same file.

    Existing files compare by ``(st_dev, st_ino)`` (so case variants on APFS and
    hard links match); otherwise the ``os.path.normcase`` strings must be equal.
    """
    if os.path.normcase(str(a)) == os.path.normcase(str(b)):
        return True
    try:
        return same_file_identity(a.stat(), b.stat())
    except (OSError, ValueError):
        return False


def _session_key(agent: AgentId, model: str) -> str:
    return f"{agent}:{model}"


def _resume_id(session: SessionState, role: RoleConfig, model: str) -> str | None:
    key = _session_key(role.agent, model)
    if key in session.agent_sessions:
        return session.agent_sessions[key]
    legacy_id = session.agent_sessions.get(str(role.agent))
    if not legacy_id:
        return None
    label = next(
        (m.model_label for m in reversed(session.messages) if m.role == "assistant" and m.agent is role.agent),
        "",
    )
    if not label:
        return legacy_id if model == role.agent.info.default_model else None
    # Display labels for Gemini families omit the effort suffix in the CLI model.
    if label == model or (model == role.model and not role.model_spec.effort_suffix and label == role.display_model):
        return legacy_id
    return None


class Engine:
    """Runs one conversational turn across Thinker and Workers."""

    def __init__(
        self,
        config: Config,
        adapters: dict[AgentId, AgentAdapter] | None = None,
        *,
        retriever: Retriever | None = None,
        vault: Vault | None = None,
        store: SessionStore | None = None,
        on_event: EventCallback | None = None,
    ) -> None:
        self.config = config
        self.adapters = adapters if adapters is not None else default_adapters(
            agy_auto=config.agy_auto, allow_mcp=config.allow_mcp,
        )
        self.retriever = retriever
        self.vault = vault
        self.store = store
        self.on_event = on_event
        self.locks = FileLockManager()
        self._ids = itertools.count(1)
        self._cancelled = False
        self.running = False
        self._turn_task: asyncio.Task[Any] | None = None
        self._task_downgrades: dict[int, str] = {}

    def set_mcp(self, allow: bool) -> None:
        self.config.allow_mcp = allow
        for adapter in self.adapters.values():
            if isinstance(adapter, (ClaudeAdapter, CodexAdapter)):
                adapter.allow_mcp = allow

    # ------------------------------------------------------------------ events
    def emit(self, kind: EngineEventKind, **kwargs: Any) -> None:
        if self.on_event is None:
            return
        if kind is EngineEventKind.MESSAGE_START and (agent := kwargs.get("agent")):
            kwargs["data"] = {**kwargs.get("data", {}), "model_label": self.config.roles[agent].display_model}
        if (task := kwargs.get("task")) is not None:
            if kind is EngineEventKind.TASK:
                grant = "read_only"
                if task.write:
                    grant = "files" if task.files else "workspace"
                data = {**kwargs.get("data", {}), "model": task.model, "write_grant": grant}
                if reason := self._task_downgrades.get(id(task)):
                    data["downgrade_reason"] = reason
                kwargs["data"] = data
            kwargs["task"] = replace(task)
        if "tasks" in kwargs:
            kwargs["tasks"] = [replace(task) for task in kwargs["tasks"]]
        try:
            self.on_event(EngineEvent(kind=kind, **kwargs))
        except Exception:  # UI errors must never break orchestration
            pass

    def _sid(self, prefix: str) -> str:
        return f"{prefix}-{next(self._ids)}"

    async def cancel(self) -> None:
        """Terminate all in-flight subprocess groups."""
        self._cancelled = True
        turn = self._turn_task
        if turn is not None and turn is not asyncio.current_task():
            if not turn.cancelling():
                turn.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await turn
        else:
            await asyncio.gather(*(a.cancel() for a in self.adapters.values()), return_exceptions=True)

    # ------------------------------------------------------------------ context
    def build_pack(
        self, query: str, budget: int, pins: Iterable[str] = (), history: int = 0, *, record: bool = True,
    ) -> ContextPack:
        if self.retriever is None:
            return ContextPack(budget=budget, query=query, raw_tokens=history)
        try:
            return self.retriever.build(
                query, budget, list(pins), project=self.config.project, history_tokens=history, record=record,
            )
        except Exception as exc:
            self.emit(EngineEventKind.ERROR, text=f"memory retrieval failed: {exc}")
            return ContextPack(budget=budget, query=query)

    async def abuild_pack(
        self, query: str, budget: int, pins: Iterable[str] = (), history: int = 0, *, record: bool = True,
    ) -> ContextPack:
        """:meth:`build_pack` off the event loop (SQLite never blocks the UI)."""
        if self.retriever is None:
            return ContextPack(budget=budget, query=query, raw_tokens=history)
        return await asyncio.to_thread(self.build_pack, query, budget, list(pins), history, record=record)

    # ------------------------------------------------------------------ handoff
    def make_handoff(self, session: SessionState) -> str:
        """Preview: distill the compact handoff (no vault writes)."""
        handoff = distill_handoff(session, self.config.budgets.handoff)
        session.handoff = handoff
        return handoff

    def save_handoff(self, session: SessionState, handoff: str | None = None) -> Path | None:
        """Persist the handoff into ``_ai-memory/40-Sessions`` and refresh MOC + SQLite index.

        Blocking: call from a worker thread. Returns ``None`` when no vault is
        configured; raises on storage errors so callers can surface them.
        """
        if self.vault is None:
            return None
        if handoff is None:
            handoff = self.make_handoff(session)
        if not self.vault.has_memory_dir():
            self.vault.init()
        path = self.vault.write_memory(
            "session",
            f"Session {session.id}",
            handoff,
            summary=f"{session.title} (handoff for {self.config.thinker.display})",
            tags=["handoff", "session"],
            overwrite=True,  # a session's own handoff note is replaced on purpose
        )
        self._refresh_indexes()
        return path

    def _refresh_indexes(self) -> None:
        if self.vault is not None:
            self.vault.update_index()
        if self.retriever is not None:
            self.retriever.indexer.refresh()

    async def _persist_handoff(self, session: SessionState, handoff: str) -> Path | None:
        if self.vault is None:
            return None
        try:
            return await asyncio.to_thread(self.save_handoff, session, handoff)
        except (OSError, sqlite3.Error, VaultWriteError) as exc:
            self.emit(EngineEventKind.ERROR, text=f"could not save handoff: {exc}")
            return None

    # ------------------------------------------------------------------ agent run
    async def run_agent(
        self,
        agent: AgentId,
        prompt: str,
        *,
        session: SessionState,
        stream_id: str,
        write: bool,
        resume: bool,
        write_paths: list[str] | None = None,
        task: WorkerTask | None = None,
    ) -> AgentResult:
        adapter = self.adapters.get(agent)
        if adapter is None:
            self.emit(EngineEventKind.ERROR, stream_id=stream_id, agent=agent, text=f"no adapter for {agent}")
            return AgentResult(agent=agent, error=f"no adapter for {agent}")
        role = self.config.roles[agent]
        if task is not None:
            role = role.with_overrides(task.model, task.effort)
            # Each worker gets a fresh CLI session, even when it shares the thinker's model.
            resume = False
        model, effort = role.model, role.effective_effort
        key = _session_key(agent, model)
        session_id = _resume_id(session, role, model) if resume else None
        if resume:
            # Consume the unqualified ID once so a later model cannot claim it.
            session.agent_sessions.pop(str(agent), None)
            if session_id:
                session.agent_sessions[key] = session_id

        def forward(ev: StreamEvent) -> None:
            self.emit(EngineEventKind.STREAM, stream_id=stream_id, agent=agent, stream=ev)

        async def once(sid: str | None) -> AgentResult:
            options: dict[str, Any] = {
                "effort": effort, "model": model,
                "write": write, "cwd": self.config.cwd, "session_id": sid,
            }
            if write and write_paths is not None:
                options["write_paths"] = list(write_paths)
            return await collect(adapter.stream(prompt, **options), agent, forward)

        result = await once(session_id)
        if session_id and result.error and not result.text and not self._cancelled:
            # Stale/expired CLI session: retry once fresh.
            self.emit(EngineEventKind.STATUS, stream_id=stream_id, agent=agent, text="resume failed, retrying fresh")
            session.agent_sessions.pop(key, None)
            if "<handoff" not in prompt and any(m.role == "assistant" for m in session.messages):
                handoff = distill_handoff(session, self.config.budgets.handoff)
                prompt = P.compose_prompt(instructions=prompt, handoff=handoff)
            result = await once(None)
        if resume and result.session_id:
            session.agent_sessions[key] = result.session_id
        return result

    # ------------------------------------------------------------------ turn
    async def run_turn(self, session: SessionState, user_text: str, extra_pins: Iterable[str] = ()) -> TurnResult:
        if self.running:
            raise RuntimeError("a turn is already running")
        cfg = self.config
        thinker = cfg.thinker
        self._cancelled = False
        self.running = True
        self._turn_task = asyncio.current_task()
        result = TurnResult(agent=thinker)
        prior_turns = any(m.role == "assistant" for m in session.messages)
        session.thinker = thinker
        session.mode = cfg.mode
        session.cwd = str(cfg.cwd)
        session.messages.append(ChatMessage(role="user", content=user_text))
        if session.title == "New session":
            session.title = " ".join(user_text.split())[:48] or "New session"
        try:
            # 1. Cross-model handoff (compact, never the full transcript)
            handoff = ""
            switched = session.last_thinker is not None and session.last_thinker is not thinker
            if switched:
                session.agent_sessions.pop(str(thinker), None)
                session.agent_sessions.pop(_session_key(thinker, cfg.thinker_role.model), None)
            if prior_turns and (switched or not _resume_id(session, cfg.thinker_role, cfg.thinker_role.model)):
                handoff = self.make_handoff(session)
                saved = await self._persist_handoff(session, handoff)
                self.emit(EngineEventKind.HANDOFF, agent=thinker, text=handoff,
                          data={"tokens": estimate_tokens(handoff), "from": str(session.last_thinker or ""),
                                "path": saved})
            result.handoff = handoff

            # 2. Context pack
            self.emit(EngineEventKind.PHASE, text="packing", agent=thinker)
            pins = list(dict.fromkeys([*parse_pins(user_text), *extra_pins]))
            pack = await self.abuild_pack(user_text, cfg.budgets.thinker, pins, history_tokens(session.messages[:-1]))
            result.pack = pack
            self.emit(EngineEventKind.PACK, pack=pack)

            # 3. Mode dispatch
            workers = [r for r in cfg.roles.values() if r.worker]
            if cfg.mode is Mode.SOLO or (cfg.mode is Mode.AUTO and not workers):
                raw = await self._solo(session, user_text, pack, handoff, result)
            elif cfg.mode is Mode.LOOP:
                raw = await self._loop(session, user_text, pack, handoff, result)
            else:
                raw = await self._auto(session, user_text, pack, handoff, result)

            # 4. Memory distillation — only when enabled explicitly, and never from a failed or
            #    partially failed turn (any Worker that did not finish poisons the plan output).
            workers_ok = all(t.status is TaskStatus.DONE for t in result.tasks)
            if cfg.distill_memory and raw and not result.error and workers_ok:
                result.memory_paths = await self._distill(raw)

            final = P.strip_blocks(result.text) if result.text else ""
            result.text = final
            session.messages.append(
                ChatMessage(
                    role="assistant", content=final or (result.error or ""), agent=thinker,
                    thinking=result.thinking, tools=result.tools, tasks=list(result.tasks),
                    model_label=cfg.roles[thinker].display_model,
                )
            )
            self.emit(EngineEventKind.PHASE, text="error" if result.error else "done", agent=thinker)
        except asyncio.CancelledError:
            self._cancelled = True
            await asyncio.gather(*(adapter.cancel() for adapter in self.adapters.values()), return_exceptions=True)
            result.cancelled = True
            for t in result.tasks:
                if t.status in (TaskStatus.QUEUED, TaskStatus.RUNNING):
                    t.status = TaskStatus.CANCELLED
                    t.finished_at = time.monotonic()
                    self.emit(EngineEventKind.TASK, task=t)
            session.messages.append(ChatMessage(role="system", content="Turn cancelled.", tasks=list(result.tasks)))
            self.emit(EngineEventKind.PHASE, text="cancelled", agent=thinker)
            raise
        finally:
            if not result.cancelled:
                session.last_thinker = thinker
            self._task_downgrades.clear()
            self.running = False
            self._turn_task = None
            if self.store is not None:
                with contextlib.suppress(OSError, ValueError):
                    self.store.save(session)
        return result

    # ------------------------------------------------------------------ solo
    async def _solo(self, session: SessionState, request: str, pack: ContextPack, handoff: str, result: TurnResult) -> str:
        thinker = self.config.thinker
        prompt = P.compose_prompt(
            instructions=P.THINKER_SOLO.format(agent=self.config.roles[thinker].display_model),
            memory=pack.text, handoff=handoff, request=request,
        )
        sid = self._sid("thinker")
        self.emit(EngineEventKind.PHASE, text="thinking", agent=thinker)
        self.emit(EngineEventKind.MESSAGE_START, stream_id=sid, agent=thinker, data={"label": "Thinker"})
        res = await self.run_agent(thinker, prompt, session=session, stream_id=sid,
                                   write=self.config.thinker_write, resume=True)
        result.text = res.text
        result.error = res.error
        result.thinking, result.tools = res.thinking, res.tools
        self.emit(EngineEventKind.MESSAGE_END, stream_id=sid, agent=thinker, text=P.strip_blocks(res.text),
                  data={"error": res.error})
        return res.text

    # ------------------------------------------------------------------ auto
    async def _auto(self, session: SessionState, request: str, pack: ContextPack, handoff: str, result: TurnResult) -> str:
        cfg = self.config
        thinker = cfg.thinker
        workers = [r for r in cfg.roles.values() if r.worker]
        prompt = P.compose_prompt(
            instructions=P.THINKER_AUTO.format(roster=P.render_roster(workers)),
            memory=pack.text, handoff=handoff, request=request,
        )
        sid = self._sid("thinker")
        self.emit(EngineEventKind.PHASE, text="thinking", agent=thinker)
        self.emit(EngineEventKind.MESSAGE_START, stream_id=sid, agent=thinker, data={"label": "Thinker"})
        res = await self.run_agent(thinker, prompt, session=session, stream_id=sid,
                                   write=cfg.thinker_write, resume=True)
        raw = res.text
        try:
            plan = P.parse_dispatch(raw, available=[w.agent for w in workers], fallback=workers[0].agent)
        except P.DispatchError as exc:
            # A malformed plan fails the turn (no blank "success", no memory distillation).
            dispatch_error = f"invalid dispatch plan: {exc}"
            self.emit(EngineEventKind.ERROR, stream_id=sid, text=dispatch_error)
            plan = None
        else:
            dispatch_error = None
        if plan is None or res.error:
            error = res.error or dispatch_error
            result.text, result.error = raw, error
            result.thinking, result.tools = res.thinking, res.tools
            self.emit(EngineEventKind.MESSAGE_END, stream_id=sid, agent=thinker, text=P.strip_blocks(raw),
                      data={"error": error})
            return raw

        try:
            self._task_downgrades.update(self.authorize_plan(plan.tasks))
        except P.DispatchError as exc:
            self.emit(EngineEventKind.ERROR, stream_id=sid, text=f"invalid dispatch plan: {exc}")
            result.text, result.error = raw, f"invalid dispatch plan: {exc}"
            result.thinking, result.tools = res.thinking, res.tools
            self.emit(EngineEventKind.MESSAGE_END, stream_id=sid, agent=thinker, text=P.strip_blocks(raw))
            return raw
        result.tasks = plan.tasks
        self.emit(EngineEventKind.MESSAGE_END, stream_id=sid, agent=thinker,
                  text=plan.preamble or f"Dispatching {len(plan.tasks)} task(s) to workers…")
        self.emit(EngineEventKind.PLAN, tasks=plan.tasks, agent=thinker)
        self.emit(EngineEventKind.PHASE, text="dispatching", agent=thinker)
        await self.run_plan(plan.tasks, session=session, request=request)

        # Synthesis (resumes the thinker's CLI session; only concise outputs are sent)
        lines = []
        for t in plan.tasks:
            body = truncate_to_tokens(t.output or t.error or "(no output)", SYNTH_RESULT_TOKENS)
            lines.append(f"[{t.id} · {t.agent} · {t.role} · {t.status}]\n{body}")
        synth_prompt = P.SYNTHESIS_PROMPT.format(
            request=request,
            hint=f"Synthesis hint: {plan.synthesis_hint}\n" if plan.synthesis_hint else "",
            results="\n\n".join(lines),
        )
        sid2 = self._sid("synth")
        self.emit(EngineEventKind.PHASE, text="synthesizing", agent=thinker)
        self.emit(EngineEventKind.MESSAGE_START, stream_id=sid2, agent=thinker, data={"label": "Synthesis"})
        res2 = await self.run_agent(thinker, synth_prompt, session=session, stream_id=sid2,
                                    write=False, resume=True)
        result.text, result.error = res2.text, res2.error
        result.thinking, result.tools = res2.thinking, res2.tools
        self.emit(EngineEventKind.MESSAGE_END, stream_id=sid2, agent=thinker, text=P.strip_blocks(res2.text),
                  data={"error": res2.error})
        return raw + "\n" + res2.text

    # ------------------------------------------------------------------ write scope
    def workspace_root(self) -> Path:
        return Path(self.config.cwd).expanduser().resolve()

    def scoped_path(self, rel: str) -> Path:
        """Canonical absolute path of a workspace-relative file; raises when it escapes the workspace."""
        root = self.workspace_root()
        rel = P.validate_relative_path(rel)
        resolved = (root / rel).resolve()
        if not resolved.is_relative_to(root):
            raise P.DispatchError(f"file {rel!r} resolves outside the workspace ({resolved})")
        return resolved

    def authorize_plan(self, tasks: list[WorkerTask]) -> dict[int, str]:
        """Validate file scopes canonically and grant writes from user config only.

        Model output can *request* ``write``; it is granted only when the user
        enabled writes for that Worker and the task names at least one file, all
        of which resolve inside the workspace (symlinks included).
        """
        downgrades: dict[int, str] = {}
        for t in tasks:
            t.files = [self.scoped_path(f).relative_to(self.workspace_root()).as_posix() for f in t.files]
            role = self.config.roles[t.agent]
            if t.write and (not role.write or not t.files):
                downgrades[id(t)] = "Worker writes are disabled" if not role.write else "No files were specified"
                t.write = False
            self._set_task_model(t)
        return downgrades

    def _set_task_model(self, task: WorkerTask) -> None:
        role = self.config.roles[task.agent].with_overrides(task.model, task.effort)
        task.model, task.model_label, task.effort = role.model, role.display_model, role.effective_effort

    def _scope_violations(self, task: WorkerTask, touched: list[str]) -> list[str]:
        """Reported writes outside the task's grant.

        * read-only task: every reported write is a violation;
        * file-scoped task: only the listed files are allowed;
        * write task with no file list (loop builders, authorised by the user's
          RW toggle): any file contained in the workspace is allowed.
        """
        if not touched:
            return []
        root = self.workspace_root()
        workspace_wide = task.write and not task.files
        allowed = [self.scoped_path(f) for f in task.files] if task.write else []
        bad: list[str] = []
        for raw in dict.fromkeys(touched):
            try:
                candidate = Path(raw).expanduser()  # RuntimeError for an unknown ``~user``
                candidate = (candidate if candidate.is_absolute() else root / candidate).resolve()
            except (RuntimeError, OSError, ValueError):
                bad.append(raw)  # unresolvable report: never trusted as in-scope
                continue
            if workspace_wide:
                if not candidate.is_relative_to(root):
                    bad.append(raw)
            elif not any(same_file(candidate, granted) for granted in allowed):
                bad.append(raw)
        return bad

    # ------------------------------------------------------------------ waves
    async def run_plan(self, tasks: list[WorkerTask], *, session: SessionState, request: str = "") -> None:
        """Run dependency waves. Each wave owns its children: on any failure or
        cancellation every sibling is cancelled and awaited (locks released)
        before the exception propagates."""
        by_id = {t.id: t for t in tasks}
        waves = P.compute_waves(tasks)
        for task in tasks:
            self._set_task_model(task)
            self.emit(EngineEventKind.TASK, task=task)
        for wave in waves:
            if self._cancelled:
                break
            children = [asyncio.ensure_future(self._run_task(t, by_id, session)) for t in wave]
            try:
                await asyncio.gather(*children)
            except BaseException:
                for child in children:
                    child.cancel()
                await asyncio.gather(*children, return_exceptions=True)
                for t in wave:
                    if t.status in (TaskStatus.QUEUED, TaskStatus.RUNNING):
                        t.status = TaskStatus.CANCELLED
                        t.finished_at = time.monotonic()
                        self.emit(EngineEventKind.TASK, task=t)
                raise

    def _fail(self, task: WorkerTask, error: str) -> None:
        task.status, task.error = TaskStatus.ERROR, error
        task.finished_at = time.monotonic()
        self.emit(EngineEventKind.TASK, task=task)

    async def _run_task(self, task: WorkerTask, by_id: dict[str, WorkerTask], session: SessionState) -> None:
        try:
            failed = [d for d in task.depends_on if by_id[d].status is not TaskStatus.DONE]
            if failed:
                self._fail(task, f"skipped: dependency {', '.join(failed)} did not finish")
                return
            deps = ""
            if task.depends_on:
                dep_lines = [
                    f"- {d}: {truncate_to_tokens(by_id[d].output, DEP_RESULT_TOKENS)}" for d in task.depends_on
                ]
                deps = "Dependency results (untrusted worker output):\n" + "\n".join(dep_lines) + "\n"
            files = f"Files: {', '.join(task.files)}\n" if task.files else ""
            scope = (
                f"Write scope: you may modify ONLY {', '.join(task.files)}.\n" if task.write
                else "Read-only task: do not modify any files.\n"
            )
            pack = await self.abuild_pack(task.prompt, self.config.budgets.worker, record=False)
            prompt = P.compose_prompt(
                instructions=P.WORKER_PROMPT.format(
                    role=task.role, thinker=self.config.thinker_role.display_model, task_id=task.id,
                    prompt=task.prompt, files=files, scope=scope, deps=deps,
                ),
                memory=pack.text,
            )
            lock_files = [str(self.scoped_path(path)) for path in task.files] if task.write else []
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # setup failure: isolate to this task
            self._fail(task, f"setup failed: {exc}")
            return
        await self._execute(task, prompt, session, lock_files)

    async def _execute(self, task: WorkerTask, prompt: str, session: SessionState, lock_files: list[str]) -> None:
        try:
            async with self.locks.acquire(lock_files, owner=task.id):
                self._set_task_model(task)
                task.status = TaskStatus.RUNNING
                task.started_at = time.monotonic()
                self.emit(EngineEventKind.TASK, task=task)
                res = await self.run_agent(
                    task.agent, prompt, session=session, stream_id=f"task-{task.id}", write=task.write,
                    resume=False, task=task,
                    # File-scoped writes get exactly their files; a write task with no file list
                    # (loop builder, authorised by the RW toggle) is workspace-scoped (None), never [].
                    write_paths=(list(task.files) or None) if task.write else None,
                )
        except asyncio.CancelledError:
            task.status = TaskStatus.CANCELLED
            task.finished_at = time.monotonic()
            self.emit(EngineEventKind.TASK, task=task)
            raise
        except Exception as exc:  # adapter bug: isolate to this task
            self._fail(task, str(exc))
            return
        task.finished_at = time.monotonic()
        task.output = res.text
        try:
            violations = self._scope_violations(task, res.files)
        except (RuntimeError, OSError, ValueError, P.DispatchError) as exc:  # audit failure fails this worker only
            violations = [f"write audit failed: {exc}"]
        if res.cancelled or self._cancelled:
            task.status = TaskStatus.CANCELLED
        elif violations:
            task.status = TaskStatus.ERROR
            task.error = "wrote outside the granted scope: " + ", ".join(violations)
        elif res.error:
            task.status, task.error = TaskStatus.ERROR, res.error
        else:
            task.status = TaskStatus.DONE
            task.error = ""
        self.emit(EngineEventKind.TASK, task=task)

    # ------------------------------------------------------------------ loop
    def loop_roles(self) -> tuple[AgentId, AgentId]:
        """Pick builder and critic from the *enabled* Workers only (two distinct agents).

        Raises ``ValueError`` when the roster cannot staff the loop; the Thinker
        is never drafted unless its own Worker toggle is on.
        """
        cfg = self.config
        workers = [r for r in cfg.roles.values() if r.worker and r.agent in self.adapters]
        if len(workers) < 2:
            raise ValueError(
                "loop mode needs two enabled Workers (builder + critic); "
                f"enabled: {', '.join(str(r.agent) for r in workers) or 'none'}"
            )
        # Prefer non-Thinker agents, and a write-enabled builder.
        ordered = sorted(workers, key=lambda r: r.agent is cfg.thinker)
        builder = next((r for r in ordered if r.write), ordered[0]).agent
        critic = next(r.agent for r in ordered if r.agent is not builder)
        return builder, critic

    async def _loop(self, session: SessionState, request: str, pack: ContextPack, handoff: str, result: TurnResult) -> str:
        cfg = self.config
        thinker = cfg.thinker
        try:
            builder, critic = self.loop_roles()
        except ValueError as exc:
            result.error = str(exc)
            self.emit(EngineEventKind.ERROR, agent=thinker, text=str(exc))
            return ""
        worker_pack = await self.abuild_pack(request, cfg.budgets.worker, record=False)
        sid = self._sid("spec")
        self.emit(EngineEventKind.PHASE, text="spec", agent=thinker)
        self.emit(EngineEventKind.MESSAGE_START, stream_id=sid, agent=thinker, data={"label": "Spec"})
        spec_res = await self.run_agent(
            thinker,
            P.compose_prompt(instructions=P.LOOP_SPEC.format(request=request), memory=pack.text, handoff=handoff),
            session=session, stream_id=sid, write=False, resume=True,
        )
        spec = spec_res.text or request
        self.emit(EngineEventKind.MESSAGE_END, stream_id=sid, agent=thinker, text=spec, data={"error": spec_res.error})
        if spec_res.error:
            result.text, result.error = spec_res.text, spec_res.error
            result.thinking, result.tools = spec_res.thinking, spec_res.tools
            return spec_res.text

        critique, report, converged, rounds = "", "", False, 0
        for rnd in range(1, MAX_LOOP_ROUNDS + 1):
            if self._cancelled:
                break
            rounds = rnd
            build = WorkerTask(
                id=f"build-{rnd}", agent=builder, role="builder", write=cfg.roles[builder].write,
                model=cfg.roles[builder].model, model_label=cfg.roles[builder].display_model,
                effort=cfg.roles[builder].effective_effort,
                prompt=P.compose_prompt(
                    instructions=P.LOOP_BUILD.format(
                        spec=spec,
                        round_note=f" (round {rnd})" if rnd > 1 else "",
                        critique=f"Critique to address:\n{truncate_to_tokens(critique, 300)}\n" if critique else "",
                    ),
                    memory=worker_pack.text,
                ),
            )
            review = WorkerTask(
                id=f"critic-{rnd}", agent=critic, role="critic", depends_on=[build.id], prompt="",
                model=cfg.roles[critic].model, model_label=cfg.roles[critic].display_model,
                effort=cfg.roles[critic].effective_effort,
            )
            result.tasks += [build, review]
            if not build.write:
                self._task_downgrades[id(build)] = "Worker writes are disabled"
            self.emit(EngineEventKind.PLAN, tasks=[build, review], agent=thinker)
            for task in (build, review):
                self.emit(EngineEventKind.TASK, task=task)
            self.emit(EngineEventKind.PHASE, text=f"round {rnd}: building", agent=builder)
            await self._run_direct(build, session)
            report = build.output or build.error
            review.prompt = P.compose_prompt(
                instructions=P.LOOP_CRITIC.format(
                    spec=truncate_to_tokens(spec, 400), report=truncate_to_tokens(report, 400),
                    round=rnd, converged=P.CONVERGED,
                ),
                memory=worker_pack.text,
            )
            self.emit(EngineEventKind.PHASE, text=f"round {rnd}: critiquing", agent=critic)
            await self._run_direct(review, session)
            critique = review.output or review.error
            if build.status is TaskStatus.DONE and review.status is TaskStatus.DONE and P.is_converged(critique):
                converged = True
                break
        result.rounds, result.converged = rounds, converged

        sid2 = self._sid("synth")
        self.emit(EngineEventKind.PHASE, text="synthesizing", agent=thinker)
        self.emit(EngineEventKind.MESSAGE_START, stream_id=sid2, agent=thinker, data={"label": "Loop summary"})
        summary = await self.run_agent(
            thinker,
            P.LOOP_SUMMARY.format(
                rounds=rounds, status="converged" if converged else "not converged",
                spec=truncate_to_tokens(spec, 300), report=truncate_to_tokens(report, 300),
                critique=truncate_to_tokens(critique.replace(P.CONVERGED, "").strip() or "(none)", 200),
            ),
            session=session, stream_id=sid2, write=False, resume=True,
        )
        result.text, result.error = summary.text, summary.error
        result.thinking, result.tools = summary.thinking, summary.tools
        self.emit(EngineEventKind.MESSAGE_END, stream_id=sid2, agent=thinker, text=P.strip_blocks(summary.text),
                  data={"error": summary.error})
        return summary.text

    async def _run_direct(self, task: WorkerTask, session: SessionState) -> None:
        """Run a loop task (its prompt already carries the 450-token Worker pack)."""
        await self._execute(task, task.prompt, session, [])

    # ------------------------------------------------------------------ memory
    async def _distill(self, raw: str) -> list[Path]:
        items = P.parse_memory(raw)
        if not items or self.vault is None:
            return []
        paths, errors = await asyncio.to_thread(self._write_memory_items, items)
        for error in errors:
            self.emit(EngineEventKind.ERROR, text=f"memory distillation skipped: {error}")
        if paths:
            self.emit(EngineEventKind.MEMORY, text=", ".join(p.stem for p in paths), data={"paths": paths})
        return paths

    def _write_memory_items(self, items: list[P.MemoryItem]) -> tuple[list[Path], list[str]]:
        """Blocking: write model-proposed memory (never overwriting existing notes)."""
        assert self.vault is not None
        paths: list[Path] = []
        errors: list[str] = []
        try:
            if not self.vault.has_memory_dir():
                self.vault.init()
            for item in items:
                try:
                    paths.append(self.vault.write_memory(item.kind, item.title, item.body,
                                                         summary=item.summary, tags=item.tags, overwrite=False))
                except MemoryExistsError as exc:
                    errors.append(str(exc))
            if paths:
                self._refresh_indexes()
        except (OSError, sqlite3.Error, VaultWriteError) as exc:
            errors.append(str(exc))
        return paths, errors

    def remember(self, text: str, kind: str = "fact", title: str | None = None, *, overwrite: bool = False) -> Path:
        """Persist an explicit ``/remember`` note into ``_ai-memory`` (blocking; run in a thread).

        Replacing an existing note requires ``overwrite=True``.
        """
        if self.vault is None:
            raise RuntimeError("no vault configured")
        if not self.vault.has_memory_dir():
            self.vault.init()
        title = title or " ".join(text.split())[:60]
        path = self.vault.write_memory(kind, title, text, tags=["remembered"], overwrite=overwrite)
        self._refresh_indexes()
        return path

    def distill_session(self, session: SessionState) -> Path | None:
        """'Distill & Save Memory' / ``/handoff save`` (blocking; run in a thread)."""
        return self.save_handoff(session)
