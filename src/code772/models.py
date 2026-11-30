"""Core dataclasses and enums shared across code772."""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any


class AgentId(StrEnum):
    """Agents backed by locally installed AI CLIs."""

    GEMINI = "gemini"
    CLAUDE = "claude"
    CODEX = "codex"
    CODEX2 = "codex2"
    CODEX3 = "codex3"

    @classmethod
    def parse(cls, value: str | AgentId) -> AgentId:
        """Parse an agent id, accepting common aliases (neon, opus, gpt, agy...)."""
        if isinstance(value, AgentId):
            return value
        key = str(value).strip().lower()
        alias = AGENT_ALIASES.get(key)
        if alias is None:
            raise ValueError(f"unknown agent {value!r} (expected gemini, claude, codex, codex2 or codex3)")
        return alias

    @property
    def info(self) -> AgentInfo:
        return AGENT_INFO[self]

    @property
    def display(self) -> str:
        return AGENT_INFO[self].display

    @property
    def color(self) -> str:
        return AGENT_INFO[self].color


@dataclass(frozen=True, slots=True)
class AgentInfo:
    """Static description of a backend CLI."""

    agent: AgentId
    display: str
    short: str
    cli: str
    color: str
    efforts: tuple[str, ...]
    default_effort: str
    default_model: str
    specialization: str

    def model_for(self, effort: str) -> str:
        """Return the model id to use for ``effort``."""
        if self.agent is AgentId.GEMINI:
            effort = effort if effort in self.efforts else self.default_effort
            return f"gemini-4-neon-{effort}"
        return self.default_model

    def normalize_effort(self, effort: str | None) -> str:
        if effort and effort in self.efforts:
            return effort
        return self.default_effort

    def next_effort(self, effort: str) -> str:
        """Cycle to the next effort level (wrapping)."""
        try:
            idx = self.efforts.index(effort)
        except ValueError:
            return self.default_effort
        return self.efforts[(idx + 1) % len(self.efforts)]


AGENT_INFO: dict[AgentId, AgentInfo] = {
    AgentId.GEMINI: AgentInfo(
        agent=AgentId.GEMINI,
        display="Gemini 4 Neon",
        short="Neon",
        cli="agy",
        color="#9ccfd8",
        efforts=("low", "medium", "high", "xhigh"),
        default_effort="xhigh",
        default_model="gemini-4-neon-xhigh",
        specialization="research · UI · broad context",
    ),
    AgentId.CLAUDE: AgentInfo(
        agent=AgentId.CLAUDE,
        display="Claude Opus 5.5",
        short="Opus",
        cli="claude",
        color="#c4a7e7",
        efforts=("low", "medium", "high", "xhigh", "max"),
        default_effort="medium",
        default_model="claude-opus-5-5",
        specialization="architecture · review · refactor",
    ),
    AgentId.CODEX: AgentInfo(
        agent=AgentId.CODEX,
        display="Codex GPT 6.2-sol",
        short="Codex",
        cli="codex",
        color="#f6c177",
        efforts=("low", "medium", "high", "xhigh"),
        default_effort="low",
        default_model="gpt-6.2-sol",
        specialization="implementation · tests · shell",
    ),
    AgentId.CODEX2: AgentInfo(
        agent=AgentId.CODEX2,
        display="Codex 2 GPT 6.2-sol",
        short="Codex 2",
        cli="codex",
        color="#ea9a97",
        efforts=("low", "medium", "high", "xhigh"),
        default_effort="low",
        default_model="gpt-6.2-sol",
        specialization="parallel build · tests · review",
    ),
    AgentId.CODEX3: AgentInfo(
        agent=AgentId.CODEX3,
        display="Codex 3 Business",
        short="Codex 3",
        cli="codex",
        color="#3e8fb0",
        efforts=("low", "medium", "high", "xhigh"),
        default_effort="low",
        default_model="gpt-6.2-sol",
        specialization="business · parallel build · tests",
    ),
}

AGENT_ALIASES: dict[str, AgentId] = {
    "gemini": AgentId.GEMINI,
    "neon": AgentId.GEMINI,
    "agy": AgentId.GEMINI,
    "g": AgentId.GEMINI,
    "claude": AgentId.CLAUDE,
    "opus": AgentId.CLAUDE,
    "c": AgentId.CLAUDE,
    "codex": AgentId.CODEX,
    "gpt": AgentId.CODEX,
    "sol": AgentId.CODEX,
    "x": AgentId.CODEX,
    "codex2": AgentId.CODEX2,
    "gpt2": AgentId.CODEX2,
    "sol2": AgentId.CODEX2,
    "x2": AgentId.CODEX2,
    "codex-2": AgentId.CODEX2,
    "account2": AgentId.CODEX2,
    "codex3": AgentId.CODEX3,
    "gpt3": AgentId.CODEX3,
    "sol3": AgentId.CODEX3,
    "x3": AgentId.CODEX3,
    "codex-3": AgentId.CODEX3,
    "account3": AgentId.CODEX3,
}

@dataclass(frozen=True, slots=True)
class ModelSpec:
    id: str
    label: str
    short: str
    efforts: tuple[str, ...]
    default_effort: str
    effort_suffix: bool = False
    fixed_effort: bool = False

    def normalize_effort(self, effort: str) -> str:
        return effort if effort in self.efforts else self.default_effort


_STANDARD_EFFORTS = ("low", "medium", "high")
_EXTENDED_EFFORTS = (*_STANDARD_EFFORTS, "xhigh")
_CLAUDE_EFFORTS = (*_EXTENDED_EFFORTS, "max")
_CODEX_EFFORTS = (*_CLAUDE_EFFORTS, "ultra")

GEMINI_MODELS = (
    ModelSpec("gemini-4-neon", "Gemini 4 Neon", "Neon", _EXTENDED_EFFORTS, "xhigh", effort_suffix=True),
    ModelSpec("gemini-4-carbon", "Gemini 4 Carbon", "Carbon", _STANDARD_EFFORTS, "high", effort_suffix=True),
    ModelSpec("gemini-4-argon", "Gemini 4 Argon", "Argon", _STANDARD_EFFORTS, "high", effort_suffix=True),
    ModelSpec("gemini-4-hydrogen", "Gemini 4 Hydrogen", "Hydrogen", _EXTENDED_EFFORTS, "high", effort_suffix=True),
    ModelSpec("gemini-3.8-flash", "Gemini 3.8 Flash", "3.8 Flash", _STANDARD_EFFORTS, "medium", effort_suffix=True),
    ModelSpec("gemini-pro-orchestrator-neon", "Orchestrator Neon", "Orch Neon", (), "", fixed_effort=True),
    ModelSpec("gemini-pro-orchestrator", "Orchestrator Carbon", "Orch Carbon", (), "", fixed_effort=True),
    ModelSpec("gemini-pro-orchestrator-argon", "Orchestrator Argon", "Orch Argon", (), "", fixed_effort=True),
)

CLAUDE_MODELS = (
    ModelSpec("claude-opus-5-5", "Claude Opus 5.5", "Opus 5.5", _CLAUDE_EFFORTS, "medium"),
    ModelSpec("claude-sonnet-5-5", "Claude Sonnet 5.5", "Sonnet 5.5", _CLAUDE_EFFORTS, "medium"),
    ModelSpec("fable", "Claude Fable", "Fable", _CLAUDE_EFFORTS, "medium"),
)

CODEX_MODELS = (
    ModelSpec("gpt-6.2-sol", "GPT-6.2-Sol", "6.2 Sol", _CODEX_EFFORTS, "low"),
    ModelSpec("gpt-6.2-astra", "GPT-6.2-Astra", "6.2 Astra", _CODEX_EFFORTS, "low"),
    ModelSpec("gpt-6.1-terra", "GPT-6.1 Terra", "6.1 Terra", _CODEX_EFFORTS, "low"),
    ModelSpec("gpt-6.1-sol", "GPT-6.1-Sol", "6.1 Sol", _CODEX_EFFORTS, "low"),
    ModelSpec("gpt-6-astra", "GPT-6-Astra", "6 Astra", _CODEX_EFFORTS, "low"),
    ModelSpec("gpt-6-sol", "GPT-6-Sol", "6 Sol", _CODEX_EFFORTS, "medium"),
    ModelSpec("gpt-6-luna", "GPT-6-Luna", "6 Luna", _CLAUDE_EFFORTS, "medium"),
    ModelSpec("gpt-reserve", "GPT-Reserve", "Reserve", _CLAUDE_EFFORTS, "medium"),
    ModelSpec("gpt-5.6-sol", "GPT-5.6-Sol", "5.6 Sol", _CODEX_EFFORTS, "low"),
    ModelSpec("gpt-5.6-terra", "GPT-5.6-Terra", "5.6 Terra", _CODEX_EFFORTS, "medium"),
    ModelSpec("gpt-5.6-luna", "GPT-5.6-Luna", "5.6 Luna", _CLAUDE_EFFORTS, "medium"),
    ModelSpec("codex-auto-review", "Codex Auto Review", "Auto Review", _CLAUDE_EFFORTS, "medium"),
)


def split_gemini_effort(model_id: str) -> tuple[str, str]:
    """Separate an explicit Gemini effort suffix from the model ID."""
    base, _, effort = model_id.rpartition("-")
    if base.startswith("gemini-") and effort in _CODEX_EFFORTS:
        return base, effort
    return model_id, ""


def load_codex_models(path: Path | None = None) -> tuple[ModelSpec, ...]:
    try:
        if path is None:
            codex_home = os.environ.get("CODEX_HOME")
            directory = Path(codex_home).expanduser() if codex_home else Path.home() / ".codex"
            path = directory / "models_cache.json"
        stat = path.stat()
        return _read_codex_models(path, stat.st_mtime_ns, stat.st_size, stat.st_ino)
    except (OSError, ValueError, RuntimeError):
        return CODEX_MODELS


@lru_cache(maxsize=8)
def _read_codex_models(path: Path, mtime: int, size: int, inode: int) -> tuple[ModelSpec, ...]:
    # Metadata in the cache key lets Codex refresh its catalog while the app is open.
    payload = json.loads(path.read_text(encoding="utf-8"))
    entries = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return CODEX_MODELS
    curated = {spec.id: spec for spec in CODEX_MODELS}
    models: dict[str, ModelSpec] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        slug = entry.get("slug")
        levels = entry.get("supported_reasoning_levels")
        if not isinstance(slug, str) or not slug or not isinstance(levels, list):
            continue
        offered = [level.get("effort") if isinstance(level, dict) else level for level in levels]
        efforts = tuple(level for level in _CODEX_EFFORTS if level in offered)
        if levels and not efforts:
            continue
        default = entry.get("default_reasoning_level")
        if default not in efforts:
            default = efforts[0] if efforts else ""
        name = entry.get("display_name")
        label = name.strip() if isinstance(name, str) and name.strip() else slug
        short = curated[slug].short if slug in curated else label
        models.setdefault(slug, ModelSpec(slug, label, short, efforts, default, fixed_effort=not efforts))
    return tuple(models.values()) or CODEX_MODELS


def models_for(agent: AgentId) -> tuple[ModelSpec, ...]:
    if agent is AgentId.GEMINI:
        return GEMINI_MODELS
    if agent is AgentId.CLAUDE:
        return CLAUDE_MODELS
    if agent is AgentId.CODEX2:
        return load_codex_models(Path.home() / ".codex-account2" / "models_cache.json")
    if agent is AgentId.CODEX3:
        return load_codex_models(Path.home() / ".codex-account3" / "models_cache.json")
    return load_codex_models()


ORCHESTRATOR_COLOR = "#3e8fb0"
USER_COLOR = "#e0def4"


class Mode(StrEnum):
    AUTO = "auto"
    SOLO = "solo"
    LOOP = "loop"

    @classmethod
    def parse(cls, value: str | Mode) -> Mode:
        if isinstance(value, Mode):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError as exc:
            raise ValueError(f"unknown mode {value!r} (expected auto, solo or loop)") from exc


@dataclass(slots=True)
class RoleConfig:
    """Per-agent role configuration (worker toggle, effort, write permission)."""

    agent: AgentId
    effort: str
    worker: bool = True
    write: bool = False
    specialization: str = ""
    model_id: str = ""

    def __post_init__(self) -> None:
        self.agent = AgentId.parse(self.agent)
        if not self.model_id:
            catalog = models_for(self.agent)
            default = self.agent.info.default_model if self.agent is not AgentId.GEMINI else GEMINI_MODELS[0].id
            self.model_id = next((spec.id for spec in catalog if spec.id == default), catalog[0].id)
        self.set_model(self.model_id)
        if not self.specialization:
            self.specialization = self.agent.info.specialization

    def set_model(self, model_id: str) -> None:
        explicit_effort = ""
        if self.agent is AgentId.GEMINI:
            model_id, explicit_effort = split_gemini_effort(model_id)
        self.model_id = model_id
        self.effort = self.model_spec.normalize_effort(explicit_effort or self.effort)

    def with_overrides(self, model: str = "", effort: str = "") -> RoleConfig:
        """Resolve per-invocation settings against the selected model's catalog."""
        if not model and not effort:
            return self
        role = replace(self, model_id=model or self.model_id)
        if effort:
            role.effort = role.model_spec.normalize_effort(effort)
        return role

    @property
    def effective_effort(self) -> str:
        return self.model_spec.normalize_effort(self.effort)

    @property
    def model_spec(self) -> ModelSpec:
        for spec in models_for(self.agent):
            if spec.id == self.model_id:
                return spec
        info = self.agent.info
        return ModelSpec(self.model_id, self.model_id, self.model_id, info.efforts, info.default_effort)

    @property
    def efforts(self) -> tuple[str, ...]:
        return self.model_spec.efforts

    @property
    def display_model(self) -> str:
        return self.model_spec.label

    @property
    def short_model(self) -> str:
        return self.model_spec.short

    @property
    def model(self) -> str:
        spec = self.model_spec
        return f"{spec.id}-{spec.normalize_effort(self.effort)}" if spec.effort_suffix else spec.id

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent": str(self.agent),
            "effort": self.effort,
            "model_id": self.model_id,
            "worker": self.worker,
            "write": self.write,
            "specialization": self.specialization,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RoleConfig:
        return cls(
            agent=AgentId.parse(data["agent"]),
            effort=str(data.get("effort", "")),
            model_id=str(data.get("model_id") or ""),
            worker=bool(data.get("worker", True)),
            write=bool(data.get("write", False)),
            specialization=str(data.get("specialization", "")),
        )


class EventKind(StrEnum):
    TEXT = "text"
    THINKING = "thinking"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    SESSION = "session"
    STATUS = "status"
    USAGE = "usage"
    ERROR = "error"
    DONE = "done"


@dataclass(slots=True)
class StreamEvent:
    """A normalized streaming event emitted by any adapter."""

    kind: EventKind
    agent: AgentId
    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class WorkerTask:
    """Dispatched work with optional model and effort overrides."""

    id: str
    agent: AgentId
    prompt: str
    role: str = "worker"
    files: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    write: bool = False
    status: TaskStatus = TaskStatus.QUEUED
    output: str = ""
    error: str = ""
    started_at: float | None = None
    finished_at: float | None = None
    model: str = ""
    duration: float = 0.0
    model_label: str = ""
    effort: str = ""

    @property
    def elapsed(self) -> float:
        if self.started_at is None:
            return self.duration
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return max(0.0, end - self.started_at)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["agent"] = str(self.agent)
        data["status"] = str(self.status)
        data.pop("started_at", None)
        data.pop("finished_at", None)
        data["duration"] = self.elapsed
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkerTask:
        return cls(
            id=str(data.get("id", "t")),
            agent=AgentId.parse(data.get("agent", "codex")),
            prompt=str(data.get("prompt", "")),
            role=str(data.get("role", "worker")),
            files=[str(f) for f in data.get("files", [])],
            depends_on=[str(d) for d in data.get("depends_on", [])],
            write=bool(data.get("write", False)),
            status=TaskStatus(data.get("status", "queued")),
            output=str(data.get("output", "")),
            error=str(data.get("error", "")),
            model=str(data.get("model") or ""),
            duration=float(data.get("duration") or 0),
            model_label=str(data.get("model_label", "")),
            effort=str(data.get("effort") or ""),
        )


@dataclass(slots=True)
class ChatMessage:
    """A chat message in the transcript."""

    role: str  # "user" | "assistant" | "orchestrator" | "system"
    content: str
    agent: AgentId | None = None
    thinking: str = ""
    tools: list[str] = field(default_factory=list)
    tasks: list[WorkerTask] = field(default_factory=list)
    ts: float = field(default_factory=time.time)
    model_label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "content": self.content,
            "agent": str(self.agent) if self.agent else None,
            "thinking": self.thinking,
            "tools": list(self.tools),
            "tasks": [t.to_dict() for t in self.tasks],
            "ts": self.ts,
            "model_label": self.model_label,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChatMessage:
        agent = data.get("agent")
        return cls(
            role=str(data.get("role", "system")),
            content=str(data.get("content", "")),
            agent=AgentId.parse(agent) if agent else None,
            thinking=str(data.get("thinking", "")),
            tools=[str(t) for t in data.get("tools", [])],
            tasks=[WorkerTask.from_dict(t) for t in data.get("tasks", [])],
            ts=float(data.get("ts", time.time())),
            model_label=str(data.get("model_label", "")),
        )


def new_session_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


@dataclass(slots=True)
class SessionState:
    """A persisted code772 conversation."""

    id: str = field(default_factory=new_session_id)
    title: str = "New session"
    thinker: AgentId = AgentId.GEMINI
    mode: Mode = Mode.AUTO
    cwd: str = ""
    messages: list[ChatMessage] = field(default_factory=list)
    agent_sessions: dict[str, str] = field(default_factory=dict)
    handoff: str = ""
    last_thinker: AgentId | None = None
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "thinker": str(self.thinker),
            "mode": str(self.mode),
            "cwd": self.cwd,
            "messages": [m.to_dict() for m in self.messages],
            "agent_sessions": dict(self.agent_sessions),
            "handoff": self.handoff,
            "last_thinker": str(self.last_thinker) if self.last_thinker else None,
            "created": self.created,
            "updated": self.updated,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SessionState:
        last = data.get("last_thinker")
        agent_sessions = {str(k): str(v) for k, v in (data.get("agent_sessions") or {}).items()}
        if data.get("codex_account") == 2 and "codex" in agent_sessions:
            agent_sessions.setdefault("codex2", agent_sessions.pop("codex"))
        return cls(
            id=str(data.get("id") or new_session_id()),
            title=str(data.get("title", "New session")),
            thinker=AgentId.parse(data.get("thinker", "gemini")),
            mode=Mode.parse(data.get("mode", "auto")),
            cwd=str(data.get("cwd", "")),
            messages=[ChatMessage.from_dict(m) for m in data.get("messages", [])],
            agent_sessions=agent_sessions,
            handoff=str(data.get("handoff", "")),
            last_thinker=AgentId.parse(last) if last else None,
            created=float(data.get("created", time.time())),
            updated=float(data.get("updated", time.time())),
        )
