"""Left panel: Thinker selector, Worker cards, mode/presets and live topology graph."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Sequence

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Label, Static, Switch

from code772.config import PRESETS, Config, matching_preset
from code772.models import AgentId, EventKind, Mode, RoleConfig, TaskStatus, WorkerTask
from code772.orchestrator.engine import EngineEvent, EngineEventKind
from code772.ui.widgets.chat_view import SPINNER, tool_label

MUTED = "#98989d"
OBSIDIAN = "#3e8fb0"
ERROR = "#eb6f92"

STATUS_GLYPH = {
    TaskStatus.QUEUED: ("◌", MUTED),
    TaskStatus.RUNNING: ("◉", "#f6c177"),
    TaskStatus.DONE: ("✔", "#9ccfd8"),
    TaskStatus.ERROR: ("✖", ERROR),
    TaskStatus.CANCELLED: ("⊘", MUTED),
}


STAGES = {
    Mode.AUTO: (("Mem", "packing"), ("Think", "thinking"), ("Work", "dispatching"), ("Synth", "synthesizing")),
    Mode.SOLO: (("Mem", "packing"), ("Think", "thinking")),
    Mode.LOOP: (("Mem", "packing"), ("Spec", "spec"), ("Build", "building"), ("Review", "critiquing"),
                ("Synth", "synthesizing")),
}


class TopologyGraph(Static):
    def __init__(self, *, id: str | None = None) -> None:
        super().__init__("", id=id, markup=False)
        self.thinker = AgentId.GEMINI
        self.worker_agents: list[AgentId] = []
        self.roles: dict[AgentId, RoleConfig] = {}
        self.mode = Mode.AUTO
        self.tasks: list[WorkerTask] = []
        self.phase = ""
        self.phase_started = time.monotonic()
        self.active_stage = ""
        self.completed: set[str] = set()
        self.feed: deque[str] = deque(maxlen=4)
        self.activity: dict[str, str] = {}
        self.tools: dict[str, str] = {}
        self.frame = 0
        self.thinker_live = False

    def sync(self, cfg: Config) -> None:
        self.thinker = cfg.thinker
        self.mode = cfg.mode
        self.roles = cfg.roles
        self.worker_agents = [r.agent for r in cfg.enabled_workers()] if cfg.mode is not Mode.SOLO else []
        self.redraw()

    def reset(self, phase: str = "") -> None:
        self.tasks.clear()
        self.feed.clear()
        self.activity.clear()
        self.tools.clear()
        self.completed.clear()
        self.active_stage = ""
        self.frame = 0
        self.thinker_live = False
        self.set_phase(phase)
        self.redraw()

    def set_phase(self, phase: str) -> None:
        if phase != self.phase:
            self.phase_started = time.monotonic()
        self.phase = phase
        stage = phase.rsplit(": ", 1)[-1]
        if self.active_stage and self.active_stage != stage and phase not in ("error", "cancelled"):
            self.completed.add(self.active_stage)
        if self.mode is Mode.LOOP and stage == "building":
            self.completed.difference_update(("building", "critiquing"))
        valid = {key for _, key in STAGES[self.mode]}
        self.active_stage = stage if stage in valid else ""
        self.thinker_live = phase in ("thinking", "spec", "synthesizing")

    def record(self, text: str) -> None:
        if snippet := " ".join(text.split()):
            self.feed.append(snippet[:160])

    def handle_event(self, event: EngineEvent) -> bool:
        match event.kind:
            case EngineEventKind.PHASE:
                self.set_phase(event.text)
            case EngineEventKind.PACK if event.pack is not None:
                self.record(f"Obsidian context loaded · {len(event.pack.items)} sections")
            case EngineEventKind.HANDOFF:
                self.record("Handoff loaded and saved" if event.data.get("path") else "Handoff loaded")
            case EngineEventKind.MEMORY:
                self.record(f"Memory saved · {event.text}")
            case EngineEventKind.PLAN:
                count = len(event.tasks)
                self.record(f"Dispatched {count} task{'s' if count != 1 else ''}")
            case EngineEventKind.TASK if event.task is not None:
                task = event.task
                self.record(f"{task.id} · {task.status}")
            case EngineEventKind.MESSAGE_START:
                self.thinker_live = True
                self.activity.pop("", None)
                self.tools.pop("", None)
                self.phase_started = time.monotonic()
            case EngineEventKind.MESSAGE_END:
                self.thinker_live = False
            case EngineEventKind.STREAM if event.stream is not None:
                stream = event.stream
                task_id = event.stream_id.removeprefix("task-") if event.stream_id.startswith("task-") else ""
                who = task_id or self._model(self.thinker)[0]
                if stream.kind is EventKind.TOOL_CALL:
                    tool = tool_label(stream) or "tool"
                    self.tools[task_id] = tool
                    self.activity[task_id] = stream.text or tool
                    self.record(f"{who} · Started {tool}")
                elif stream.kind is EventKind.TOOL_RESULT:
                    previous = self.tools.pop(task_id, "tool")
                    self.activity[task_id] = stream.text or "Tool finished"
                    tool = tool_label(stream) if stream.data.get("tool") else previous
                    self.record(f"{who} · Finished {tool}")
                elif stream.kind is EventKind.STATUS and stream.text:
                    self.activity[task_id] = stream.text
                    self.record(f"{who} · {stream.text}")
                else:
                    return False
            case EngineEventKind.STATUS | EngineEventKind.ERROR:
                self.record(event.text)
            case _:
                return False
        self.redraw()
        return True

    def tick(self) -> None:
        if self.thinker_live or self.phase == "packing" or any(task.status is TaskStatus.RUNNING for task in self.tasks):
            self.frame += 1
            self.redraw()

    def _model(self, agent: AgentId) -> tuple[str, str]:
        role = self.roles.get(agent)
        return (role.short_model, role.effective_effort or "fixed") if role else (agent.info.short, agent.info.default_effort)

    def _render_graph(self) -> Text:
        spinner = SPINNER[self.frame % len(SPINNER)]
        t = Text()
        narrow = 0 < self.content_size.width < 28
        for index, (stage, key) in enumerate(STAGES[self.mode]):
            if index:
                t.append("›" if narrow else "─▶", style=MUTED)
            if self.active_stage == key:
                t.append(f"◉{stage}", style="bold #f6c177")
            elif key in self.completed:
                t.append(f"✓{stage}", style="#9ccfd8")
            else:
                t.append(f"○{stage}", style=MUTED)
        model, effort = self._model(self.thinker)
        phase_live = self.thinker_live or self.phase == "packing"
        t.append(f"\n{spinner + ' ' if phase_live else ''}◆ {model} · {effort}", style=f"bold {self.thinker.color}")
        elapsed = f" · {time.monotonic() - self.phase_started:.1f}s" if phase_live else ""
        t.append(f" [{self.phase or 'idle'}{elapsed}]", style=MUTED)
        if self.thinker_live and self.activity.get(""):
            t.append("\n  " + self._snippet(self.activity[""]), style=MUTED)

        assigned = {task.agent for task in self.tasks}
        ready = [agent for agent in self.worker_agents if agent not in assigned]
        for i, task in enumerate(self.tasks):
            glyph, color = STATUS_GLYPH[task.status]
            if task.status is TaskStatus.RUNNING:
                glyph = spinner
            branch = "├─" if ready or i < len(self.tasks) - 1 else "└─"
            model, effort = self._model(task.agent)
            if task.model_label and (task.agent not in self.roles or task.model_label != self.roles[task.agent].display_model):
                model = task.model_label
            if task.status is not TaskStatus.QUEUED and task.model:
                effort = task.effort or "fixed"
            t.append(f"\n{branch}{glyph} {model} · {effort}", style=task.agent.color)
            lock = f" 🔒{len(task.files)}" if task.status is TaskStatus.RUNNING and task.write and task.files else ""
            elapsed = f" · {task.elapsed:.1f}s" if task.started_at is not None else ""
            t.append(f"\n  {task.id} {task.status}{elapsed}{lock}", style=color)
            if snippet := self.activity.get(task.id) or task.error:
                t.append("\n  " + self._snippet(snippet), style=MUTED)
        for i, agent in enumerate(ready):
            branch = "└─" if i == len(ready) - 1 else "├─"
            model, effort = self._model(agent)
            t.append(f"\n{branch}○ {model} · {effort}", style=agent.color)
            t.append(" ready", style=MUTED)
        if self.feed:
            t.append("\nLive feed", style=f"bold {OBSIDIAN}")
            for entry in self.feed:
                t.append("\n" + self._snippet(entry, indent=0), style=MUTED)
        return t

    def _snippet(self, text: str, indent: int = 2) -> str:
        snippet = Text(" ".join(text.split()))
        snippet.truncate(max(12, (self.content_size.width or 32) - indent), overflow="ellipsis")
        return snippet.plain

    def redraw(self) -> None:
        self.update(self._render_graph())

    def on_resize(self) -> None:
        self.redraw()

    @property
    def plain(self) -> str:
        return self._render_graph().plain


class WorkerCard(Vertical):
    """Toggle + effort cycler + write permission for one agent."""

    def __init__(self, agent: AgentId) -> None:
        super().__init__(id=f"worker-card-{agent}", classes=f"agent-{agent}")
        self.agent = agent

    def compose(self) -> ComposeResult:
        a = self.agent
        with Horizontal(classes="worker-row"):
            yield Switch(value=False, animate=False, id=f"worker-switch-{a}")
            yield Button(a.display, id=f"worker-model-{a}", compact=True, classes="model-picker")
        yield Label(a.info.specialization, classes="spec-tag", id=f"worker-spec-{a}")
        with Horizontal(classes="worker-row"):
            yield Button("effort", id=f"worker-effort-{a}", compact=True, classes=f"agent-{a}")
            yield Button("RO", id=f"worker-write-{a}", compact=True)


class Roster(VerticalScroll):
    """Visual agent manager."""

    class ThinkerSelected(Message):
        def __init__(self, agent: AgentId) -> None:
            super().__init__()
            self.agent = agent

    class ModelRequested(Message):
        def __init__(self, agent: AgentId) -> None:
            super().__init__()
            self.agent = agent

    class EffortCycled(Message):
        def __init__(self, agent: AgentId) -> None:
            super().__init__()
            self.agent = agent

    class WorkerToggled(Message):
        def __init__(self, agent: AgentId, enabled: bool) -> None:
            super().__init__()
            self.agent = agent
            self.enabled = enabled

    class WriteToggled(Message):
        def __init__(self, agent: AgentId) -> None:
            super().__init__()
            self.agent = agent

    class ThinkerWriteToggled(Message):
        """The Thinker's own RO/RW toggle (independent of every Worker card)."""

    class PresetChosen(Message):
        def __init__(self, preset: str) -> None:
            super().__init__()
            self.preset = preset

    class ModeChosen(Message):
        def __init__(self, mode: Mode) -> None:
            super().__init__()
            self.mode = mode

    class CanvasModeChanged(Message):
        def __init__(self, active: bool) -> None:
            super().__init__()
            self.active = active

    def compose(self) -> ComposeResult:
        from code772.ui.widgets.canvas_board import CanvasBoard

        with Horizontal(id="left-tabs", classes="button-row"):
            yield Button("Roster", id="left-tab-roster", compact=True, classes="active")
            yield Button("Canvas", id="left-tab-canvas", compact=True)
        with Vertical(id="roster-pane"):
            yield Label("THINKER", classes="section-title")
            agents = list(AgentId)
            for start in range(0, len(agents), 2):
                with Horizontal(classes="button-row thinker-row"):
                    for agent in agents[start:start + 2]:
                        yield Button(agent.info.short, id=f"thinker-{agent}", compact=True, classes=f"agent-{agent}")
            with Horizontal(classes="button-row"):
                yield Button("Neon ▾", id="thinker-model", compact=True, classes="model-picker")
                yield Button("xhigh ⟳", id="thinker-effort", compact=True)
                yield Button("RO", id="thinker-write", compact=True)
            yield Label("WORKERS", classes="section-title")
            for agent in AgentId:
                yield WorkerCard(agent)
            yield Label("MODE", classes="section-title")
            with Horizontal(classes="button-row"):
                for mode in Mode:
                    yield Button(str(mode), id=f"mode-{mode}", compact=True)
            yield Label("PRESETS", classes="section-title")
            keys = list(PRESETS)
            for row in (keys[:2], keys[2:]):
                with Horizontal(classes="button-row"):
                    for key in row:
                        yield Button(PRESETS[key].label, id=f"preset-{key}", compact=True, classes="preset")
            yield Label("TOPOLOGY", classes="section-title")
            yield TopologyGraph(id="topology")
        canvas = CanvasBoard(id="canvas-board")
        canvas.display = False
        yield canvas

    def show_tab(self, tab: str) -> None:
        is_canvas = tab == "canvas"
        self.query_one("#roster-pane").display = not is_canvas
        self.query_one("#canvas-board").display = is_canvas
        self.query_one("#left-tab-roster", Button).set_class(not is_canvas, "active")
        self.query_one("#left-tab-canvas", Button).set_class(is_canvas, "active")
        self.post_message(self.CanvasModeChanged(is_canvas))

    def toggle_canvas(self) -> None:
        is_canvas = self.query_one("#canvas-board").display
        self.show_tab("roster" if is_canvas else "canvas")

    # ----------------------------------------------------------------- sync from config
    def sync(self, cfg: Config) -> None:
        if not self.is_mounted:
            return
        for agent in AgentId:
            btn = self.query_one(f"#thinker-{agent}", Button)
            active = agent is cfg.thinker
            btn.set_class(active, "active")
            # Active tab: AI-coloured ◆ dot + crisp #f2f2f7 label on the #323236 pill.
            btn.label = Text.assemble(("◆ ", f"bold {agent.color}"), agent.info.short) if active \
                else Text("◇ " + agent.info.short)
            role = cfg.roles[agent]
            card = self.query_one(f"#worker-card-{agent}", WorkerCard)
            card.set_class(role.worker, "enabled")
            card.set_class(active, "thinker-role")
            self.query_one(f"#worker-spec-{agent}", Label).update(Text(role.specialization))
            switch = self.query_one(f"#worker-switch-{agent}", Switch)
            if switch.value != role.worker:
                with switch.prevent(Switch.Changed):
                    switch.value = role.worker
            model = self.query_one(f"#worker-model-{agent}", Button)
            model.label = Text(f"{role.display_model} ▾", style=f"bold {agent.color}", no_wrap=True, overflow="ellipsis")
            model.tooltip = role.display_model
            self._sync_effort(f"#worker-effort-{agent}", role.effective_effort)
            wbtn = self.query_one(f"#worker-write-{agent}", Button)
            wbtn.label = "RW ✎" if role.write else "RO 👁"
            wbtn.set_class(role.write, "write-rw")
            wbtn.tooltip = "write-enabled" if role.write else "read-only"
        model = self.query_one("#thinker-model", Button)
        model.label = Text(f"{cfg.thinker_role.short_model} ▾", no_wrap=True, overflow="ellipsis")
        model.tooltip = cfg.thinker_role.display_model
        self._sync_effort("#thinker-effort", cfg.thinker_effort)
        tbtn = self.query_one("#thinker-write", Button)
        tbtn.label = "RW ✎" if cfg.thinker_write else "RO 👁"
        tbtn.set_class(cfg.thinker_write, "write-rw")
        tbtn.tooltip = (
            "Thinker may edit files (solo / auto planning)" if cfg.thinker_write
            else "Thinker is read-only (Worker RW toggles never apply to it)"
        )
        for mode in Mode:
            self.query_one(f"#mode-{mode}", Button).set_class(mode is cfg.mode, "active")
        current = matching_preset(cfg)
        for key in PRESETS:
            self.query_one(f"#preset-{key}", Button).set_class(key == current, "active")
        self.query_one(TopologyGraph).sync(cfg)

    def _sync_effort(self, selector: str, effort: str) -> None:
        button = self.query_one(selector, Button)
        button.label = f"{effort} ⟳" if effort else "Fixed"
        button.disabled = not effort

    # ----------------------------------------------------------------- events
    @on(Button.Pressed)
    def _on_button(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        event.stop()
        if bid == "left-tab-roster":
            self.show_tab("roster")
        elif bid == "left-tab-canvas":
            self.show_tab("canvas")
        elif bid == "thinker-model":
            self.post_message(self.ModelRequested(self._thinker_from_app()))
        elif bid.startswith("worker-model-"):
            self.post_message(self.ModelRequested(AgentId(bid.removeprefix("worker-model-"))))
        elif bid == "thinker-effort":
            self.post_message(self.EffortCycled(self._thinker_from_app()))
        elif bid == "thinker-write":
            self.post_message(self.ThinkerWriteToggled())
        elif bid.startswith("thinker-"):
            self.post_message(self.ThinkerSelected(AgentId(bid.removeprefix("thinker-"))))
        elif bid.startswith("worker-effort-"):
            self.post_message(self.EffortCycled(AgentId(bid.removeprefix("worker-effort-"))))
        elif bid.startswith("worker-write-"):
            self.post_message(self.WriteToggled(AgentId(bid.removeprefix("worker-write-"))))
        elif bid.startswith("mode-"):
            self.post_message(self.ModeChosen(Mode(bid.removeprefix("mode-"))))
        elif bid.startswith("preset-"):
            self.post_message(self.PresetChosen(bid.removeprefix("preset-")))

    @on(Switch.Changed)
    def _on_switch(self, event: Switch.Changed) -> None:
        sid = event.switch.id or ""
        event.stop()
        if sid.startswith("worker-switch-"):
            self.post_message(self.WorkerToggled(AgentId(sid.removeprefix("worker-switch-")), event.value))

    def _thinker_from_app(self) -> AgentId:
        for agent in AgentId:
            if self.query_one(f"#thinker-{agent}", Button).has_class("active"):
                return agent
        return AgentId.GEMINI
