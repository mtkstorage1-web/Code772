"""Notepad-style blank-start dotted canvas with circular agent nodes & Q-to-connect."""

from __future__ import annotations

from dataclasses import dataclass, field

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, Label, Static

from code772.models import AgentId, TaskStatus, WorkerTask
from code772.ui.widgets.roster import STATUS_GLYPH

ROLES = ("thinker", "worker", "tester")
LEVELS = ("low", "medium", "high", "xhigh")

DEFAULT_MODELS = {
    AgentId.GEMINI: "Gemini 4 Neon",
    AgentId.CLAUDE: "Claude Sonnet 5.5",
    AgentId.CODEX: "GPT-6.2-Sol",
    AgentId.CODEX2: "GPT-6.2-Sol",
}

AGENT_TITLES = {
    AgentId.GEMINI: "Gemini",
    AgentId.CLAUDE: "Claude",
    AgentId.CODEX: "Codex",
    AgentId.CODEX2: "Codex 2",
}

CARD_W = 26
CARD_H = 5


@dataclass
class JobNote:
    """A single draggable circular agent node on the CanvasBoard."""

    id: str
    agent: AgentId = AgentId.GEMINI
    model_name: str = ""
    job: str = "thinker"  # thinker | worker | tester
    level: str = "low"    # low | medium | high | xhigh
    prompt: str = ""
    depends_on: list[str] = field(default_factory=list)
    write: bool = False
    x: int = 12
    y: int = 4
    status: TaskStatus = TaskStatus.QUEUED

    def __post_init__(self) -> None:
        if not self.model_name:
            self.model_name = DEFAULT_MODELS.get(self.agent, self.agent.info.short)
        if not self.prompt:
            self.prompt = f"{self.job.capitalize()} task for {AGENT_TITLES.get(self.agent, self.agent.info.short)}"


class CanvasBackdrop(Static):
    """Renders the Notepad dotted grid and live cyan connection wires between nodes."""

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__("", id=id, classes="canvas-backdrop")
        self._notes: dict[str, JobNote] = {}

    def redraw(self, notes: dict[str, JobNote]) -> None:
        self._notes = notes
        w = max(60, self.size.width or 110)
        h = max(24, self.size.height or 32)

        grid: list[list[tuple[str, str]]] = [
            [("·", "#252530") if (x % 4 == 0 and y % 2 == 0) else (" ", "") for x in range(w)]
            for y in range(h)
        ]

        for target in notes.values():
            for dep_id in target.depends_on:
                src = notes.get(dep_id)
                if src is None:
                    continue
                self._draw_elbow_wire(grid, w, h, src, target)

        out = Text()
        for y, row in enumerate(grid):
            for ch, style in row:
                out.append(ch, style=style)
            if y < h - 1:
                out.append("\n")
        self.update(out)

    @staticmethod
    def _draw_elbow_wire(
        grid: list[list[tuple[str, str]]],
        w: int,
        h: int,
        src: JobNote,
        target: JobNote,
    ) -> None:
        """Draw crisp orthogonal box-drawing pipes with start port ● and target arrow ▼/▲/▶/◀."""
        wire_style = "bold #7dd3fc"
        port_style = "bold #f6c177"

        def put(x: int, y: int, ch: str, style: str = wire_style) -> None:
            if 0 <= x < w and 0 <= y < h:
                grid[y][x] = (ch, style)

        sx = src.x + CARD_W // 2
        tx = target.x + CARD_W // 2
        sy_bot = src.y + CARD_H
        sy_top = src.y - 1
        ty_top = target.y - 1
        ty_bot = target.y + CARD_H

        # Vertical routing (src above target, or target above src)
        if sy_bot <= ty_top:
            sy, ty = sy_bot, ty_top
            mid_y = (sy + ty) // 2
            put(sx, sy, "●", port_style)
            for y in range(sy + 1, mid_y):
                put(sx, y, "┃")
            if sx != tx:
                put(sx, mid_y, "┗" if tx > sx else "┛")
                step = 1 if tx > sx else -1
                for x in range(sx + step, tx, step):
                    put(x, mid_y, "━")
                put(tx, mid_y, "┓" if tx > sx else "┏")
            else:
                put(sx, mid_y, "┃")
            for y in range(mid_y + 1, ty):
                put(tx, y, "┃")
            put(tx, ty, "▼", port_style)
        elif ty_bot <= sy_top:
            sy, ty = sy_top, ty_bot
            mid_y = (sy + ty) // 2
            put(sx, sy, "●", port_style)
            for y in range(sy - 1, mid_y, -1):
                put(sx, y, "┃")
            if sx != tx:
                put(sx, mid_y, "┏" if tx > sx else "┓")
                step = 1 if tx > sx else -1
                for x in range(sx + step, tx, step):
                    put(x, mid_y, "━")
                put(tx, mid_y, "┛" if tx > sx else "┗")
            else:
                put(sx, mid_y, "┃")
            for y in range(mid_y - 1, ty, -1):
                put(tx, y, "┃")
            put(tx, ty, "▲", port_style)
        else:
            # Horizontal side-by-side routing
            sy = src.y + CARD_H // 2
            ty = target.y + CARD_H // 2
            if src.x <= target.x:
                sx_e, tx_e, arrow = src.x + CARD_W, target.x - 1, "▶"
            else:
                sx_e, tx_e, arrow = src.x - 1, target.x + CARD_W, "◀"
            mid_x = (sx_e + tx_e) // 2
            put(sx_e, sy, "●", port_style)
            step = 1 if mid_x >= sx_e else -1
            for x in range(sx_e + step, mid_x, step):
                put(x, sy, "━")
            if sy != ty:
                if mid_x >= sx_e:
                    put(mid_x, sy, "┓" if ty > sy else "┛")
                    put(mid_x, ty, "┗" if ty > sy else "┏")
                else:
                    put(mid_x, sy, "┏" if ty > sy else "┗")
                    put(mid_x, ty, "┛" if ty > sy else "┓")
                ystep = 1 if ty > sy else -1
                for y in range(sy + ystep, ty, ystep):
                    put(mid_x, y, "┃")
            else:
                put(mid_x, sy, "━")
            step2 = 1 if tx_e >= mid_x else -1
            for x in range(mid_x + step2, tx_e, step2):
                put(x, ty, "━")
            put(tx_e, ty, arrow, port_style)

    def on_resize(self) -> None:
        self.redraw(self._notes)


class DraggableNoteCard(Static):
    """Circular/rounded draggable agent node showing Agent -> Model -> Level."""

    class Selected(Message):
        def __init__(self, note_id: str) -> None:
            super().__init__()
            self.note_id = note_id

    class Moved(Message):
        def __init__(self, note_id: str, x: int, y: int) -> None:
            super().__init__()
            self.note_id = note_id
            self.x = x
            self.y = y

    class Tapped(Message):
        def __init__(self, note_id: str) -> None:
            super().__init__()
            self.note_id = note_id

    def __init__(self, note: JobNote) -> None:
        super().__init__("", id=f"note-card-{note.id}", classes="note-card")
        self.note = note
        self._dragging = False
        self._drag_origin = (0, 0)
        self._start_pos = (note.x, note.y)
        self._did_drag = False

    def on_mount(self) -> None:
        self.styles.offset = (self.note.x, self.note.y)
        self.refresh_content()

    def refresh_content(self) -> None:
        n = self.note
        for ag in AgentId:
            self.set_class(ag is n.agent, f"agent-{ag}")
        glyph, glyph_color = STATUS_GLYPH.get(n.status, ("◌", "#98989d"))
        agent_title = AGENT_TITLES.get(n.agent, n.agent.info.short)
        model_label = n.model_name or DEFAULT_MODELS.get(n.agent, n.agent.info.short)
        text = Text(justify="center")
        text.append(f"{glyph} ", style=f"bold {glyph_color}")
        text.append(f"{agent_title}", style="bold #e5e5ea")
        text.append(f" · {n.job}\n", style="#9ccfd8")
        text.append(f"{model_label}\n", style=f"bold {n.agent.color}")
        if self.has_class("linking"):
            text.append("⚡ click target to link", style="bold #f6c177")
        else:
            text.append(f"think: {n.level}", style="#98989d")
        self.update(text)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        event.stop()
        self._dragging = True
        self._did_drag = False
        self._drag_origin = (event.screen_x, event.screen_y)
        self._start_pos = (self.note.x, self.note.y)
        self.capture_mouse()
        self.post_message(self.Selected(self.note.id))

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if not self._dragging:
            return
        event.stop()
        dx = event.screen_x - self._drag_origin[0]
        dy = event.screen_y - self._drag_origin[1]
        if dx != 0 or dy != 0:
            self._did_drag = True
        new_x = max(0, self._start_pos[0] + dx)
        new_y = max(0, self._start_pos[1] + dy)
        self.note.x = new_x
        self.note.y = new_y
        self.styles.offset = (new_x, new_y)
        self.post_message(self.Moved(self.note.id, new_x, new_y))

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if not self._dragging:
            return
        event.stop()
        self._dragging = False
        self.release_mouse()
        if self._did_drag:
            self.post_message(self.Moved(self.note.id, self.note.x, self.note.y))
        else:
            self.post_message(self.Tapped(self.note.id))


class CanvasBoard(Vertical):
    """Blank-start Notepad-style canvas: add 4 agents, tap Q to connect, assign thinker/worker/tester."""

    can_focus = True

    class EditNoteRequested(Message):
        def __init__(self, note: JobNote) -> None:
            super().__init__()
            self.note = note

    class RunBoardRequested(Message):
        def __init__(self, tasks: list[WorkerTask]) -> None:
            super().__init__()
            self.tasks = tasks

    def __init__(self, *, id: str | None = None, starter_notes: bool = False) -> None:
        super().__init__(id=id, classes="canvas-board")
        self.notes: dict[str, JobNote] = {}
        self.selected_id: str | None = None
        self.link_source_id: str | None = None
        self._counter = 0
        if starter_notes:
            n1 = self.add_note(AgentId.GEMINI, "Coordinate squad", job="thinker", level="low", x=36, y=2)
            self.add_note(AgentId.CLAUDE, "Design & review", job="worker", level="low", depends_on=[n1.id], x=18, y=12)
            self.selected_id = n1.id

    def compose(self) -> ComposeResult:
        with Horizontal(classes="canvas-toolbar"):
            yield Button("+ Gemini", id="canvas-add-gemini", compact=True)
            yield Button("+ Claude", id="canvas-add-claude", compact=True)
            yield Button("+ Codex", id="canvas-add-codex", compact=True)
            yield Button("+ Codex 2", id="canvas-add-codex2", compact=True)
            yield Button("Edit", id="canvas-edit", compact=True)
            yield Button("Connect (Q)", id="canvas-link", compact=True)
            yield Button("Del", id="canvas-del", compact=True)
            yield Button("▶ Run", id="canvas-run", compact=True, classes="canvas-run-btn")
            yield Static("", id="canvas-wires", classes="canvas-wires")
        with Container(id="canvas-stage", classes="canvas-stage"):
            yield CanvasBackdrop(id="canvas-backdrop")
            for note in self.notes.values():
                yield DraggableNoteCard(note)
        yield Label("Tap any agent card to edit model/thinking/role · Drag to move · Q to connect · F6 Chat", id="canvas-hint", classes="canvas-hint")

    def on_mount(self) -> None:
        self.select_note(self.selected_id)
        self._refresh_wires()

    def on_key(self, event: events.Key) -> None:
        if event.key == "q":
            event.stop()
            self.toggle_connect_mode()

    def toggle_connect_mode(self) -> None:
        if self.selected_id and self.selected_id in self.notes:
            self.link_source_id = None if self.link_source_id == self.selected_id else self.selected_id
            self.select_note(self.selected_id)
            self._refresh_wires()

    def add_note(
        self,
        agent: AgentId = AgentId.GEMINI,
        prompt: str = "",
        *,
        job: str | None = None,
        level: str = "low",
        write: bool = False,
        depends_on: list[str] | None = None,
        x: int | None = None,
        y: int | None = None,
    ) -> JobNote:
        self._counter += 1
        nid = f"n{self._counter}"
        idx = len(self.notes)
        default_job = "thinker" if idx == 0 else "worker"
        note = JobNote(
            id=nid,
            agent=agent,
            model_name=DEFAULT_MODELS.get(agent, agent.info.short),
            job=job or default_job,
            level=level,
            prompt=prompt,
            depends_on=list(depends_on or []),
            write=write,
            x=(10 + (idx % 3) * 28) if x is None else x,
            y=(3 + (idx // 3) * 10) if y is None else y,
        )
        self.notes[nid] = note
        if self.is_mounted:
            stage = self.query_one("#canvas-stage", Container)
            stage.mount(DraggableNoteCard(note))
            self._refresh_wires()
        return note

    def update_note(self, note: JobNote) -> None:
        if not note.model_name:
            note.model_name = DEFAULT_MODELS.get(note.agent, note.agent.info.short)
        self.notes[note.id] = note
        if self.is_mounted:
            cards = self.query(f"#note-card-{note.id}")
            if cards:
                card = cards.first(DraggableNoteCard)
                card.note = note
                card.refresh_content()
            self._refresh_wires()

    def delete_note(self, note_id: str) -> None:
        if note_id not in self.notes:
            return
        del self.notes[note_id]
        for other in self.notes.values():
            if note_id in other.depends_on:
                other.depends_on.remove(note_id)
        if self.selected_id == note_id:
            self.selected_id = next(iter(self.notes), None)
        if self.link_source_id == note_id:
            self.link_source_id = None
        if self.is_mounted:
            for card in self.query(f"#note-card-{note_id}"):
                card.remove()
            for card in self.query(DraggableNoteCard):
                card.refresh_content()
            self._refresh_wires()

    def _creates_cycle(self, source_id: str, target_id: str) -> bool:
        if source_id == target_id:
            return True
        visited: set[str] = set()
        stack = [source_id]
        while stack:
            cur = stack.pop()
            if cur == target_id:
                return True
            if cur in visited:
                continue
            visited.add(cur)
            note = self.notes.get(cur)
            if note:
                stack.extend(note.depends_on)
        return False

    def toggle_link(self, source_id: str, target_id: str) -> bool:
        if source_id not in self.notes or target_id not in self.notes or source_id == target_id:
            return False
        target = self.notes[target_id]
        if source_id in target.depends_on:
            target.depends_on.remove(source_id)
            linked = False
        else:
            if self._creates_cycle(source_id, target_id):
                return False
            target.depends_on.append(source_id)
            linked = True
        if self.is_mounted:
            for card in self.query(DraggableNoteCard):
                card.refresh_content()
            self._refresh_wires()
        return linked

    def select_note(self, note_id: str | None) -> None:
        self.selected_id = note_id
        if not self.is_mounted:
            return
        for card in self.query(DraggableNoteCard):
            card.set_class(card.note.id == note_id, "selected")
            card.set_class(card.note.id == self.link_source_id, "linking")
            card.refresh_content()

    def set_task_status(self, note_id: str, status: TaskStatus) -> None:
        if note_id not in self.notes:
            return
        self.notes[note_id].status = status
        if self.is_mounted:
            cards = self.query(f"#note-card-{note_id}")
            if cards:
                cards.first(DraggableNoteCard).refresh_content()

    def compile_tasks(self) -> list[WorkerTask]:
        ordered: list[JobNote] = []
        visited: set[str] = set()

        def visit(nid: str) -> None:
            if nid in visited or nid not in self.notes:
                return
            visited.add(nid)
            for dep in self.notes[nid].depends_on:
                visit(dep)
            ordered.append(self.notes[nid])

        for nid in self.notes:
            visit(nid)

        return [
            WorkerTask(
                id=n.id,
                agent=n.agent,
                role=f"{n.job} ({n.level})",
                prompt=n.prompt,
                depends_on=[d for d in n.depends_on if d in self.notes],
                write=n.write,
            )
            for n in ordered
        ]

    def _refresh_wires(self) -> None:
        if not self.is_mounted:
            return
        self.query_one("#canvas-backdrop", CanvasBackdrop).redraw(self.notes)
        counts = {r: sum(1 for n in self.notes.values() if n.job == r) for r in ROLES}
        summary = " · ".join(f"{c} {r}" for r, c in counts.items() if c > 0) or "Blank canvas"
        if self.link_source_id:
            text = f"  [Q] Connecting from {self.link_source_id} → click target node..."
        else:
            text = f"  {summary}"
        self.query_one("#canvas-wires", Static).update(text)

    @on(DraggableNoteCard.Moved)
    def _on_card_moved(self, _event: DraggableNoteCard.Moved) -> None:
        self._refresh_wires()

    @on(DraggableNoteCard.Tapped)
    def _on_card_tapped(self, event: DraggableNoteCard.Tapped) -> None:
        if self.link_source_id is not None:
            return
        note = self.notes.get(event.note_id)
        if note is not None:
            self.post_message(self.EditNoteRequested(note))

    @on(DraggableNoteCard.Selected)
    def _on_card_selected(self, event: DraggableNoteCard.Selected) -> None:
        self.focus()
        if self.link_source_id is not None:
            if event.note_id != self.link_source_id:
                self.toggle_link(self.link_source_id, event.note_id)
            self.link_source_id = None
            self.select_note(event.note_id)
            self._refresh_wires()
            return
        self.select_note(event.note_id)

    @on(Button.Pressed)
    def _on_button(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if not bid.startswith("canvas-"):
            return
        event.stop()
        if bid.startswith("canvas-add-"):
            agent = AgentId(bid.removeprefix("canvas-add-"))
            note = self.add_note(agent)
            self.select_note(note.id)
            self.focus()
        elif bid == "canvas-edit":
            if self.selected_id and self.selected_id in self.notes:
                self.post_message(self.EditNoteRequested(self.notes[self.selected_id]))
        elif bid == "canvas-link":
            self.toggle_connect_mode()
            self.focus()
        elif bid == "canvas-del":
            if self.selected_id:
                self.delete_note(self.selected_id)
        elif bid == "canvas-run":
            tasks = self.compile_tasks()
            if tasks:
                self.post_message(self.RunBoardRequested(tasks))
