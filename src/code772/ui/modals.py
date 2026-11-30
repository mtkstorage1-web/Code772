"""Vault settings, saved sessions, and help dialogs."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Markdown, OptionList, Static
from textual.widgets.option_list import Option

from code772.models import RoleConfig, models_for
from code772.orchestrator.sessions import NEW_SESSION, SessionSummary
from code772.ui.widgets.composer import COMMANDS


class VaultModal(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "dismiss", "Close")]

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static("Obsidian vault", classes="modal-title")
            yield Input(str(self.path), placeholder="Absolute vault path", id="vault-modal-path")
            with Horizontal(classes="button-row"):
                yield Button("Cancel", id="vault-modal-cancel")
                yield Button("Switch vault", id="vault-modal-switch", variant="primary")

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    @on(Input.Submitted)
    @on(Button.Pressed, "#vault-modal-switch")
    def _submit(self) -> None:
        path = self.query_one(Input).value.strip()
        if path:
            self.dismiss(path)

    @on(Button.Pressed, "#vault-modal-cancel")
    def _cancel(self) -> None:
        self.dismiss()


class SessionsModal(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "dismiss", "Close")]

    def __init__(self, sessions: Sequence[SessionSummary]) -> None:
        super().__init__()
        self.sessions = sessions

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static("Sessions", classes="modal-title")
            yield OptionList(
                *(Option(Text(session.label), id=session.id) for session in self.sessions),
                id="session-list",
            )
            with Horizontal(classes="button-row"):
                yield Button("Close", id="sessions-close")
                yield Button("New session", id="session-new", variant="primary")

    def on_mount(self) -> None:
        if self.sessions:
            self.query_one(OptionList).focus()
        else:
            self.query_one("#session-new", Button).focus()

    @on(OptionList.OptionSelected)
    def _select(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_id)

    @on(Button.Pressed, "#session-new")
    def _new(self) -> None:
        self.dismiss(NEW_SESSION)

    @on(Button.Pressed, "#sessions-close")
    def _close(self) -> None:
        self.dismiss()


class ModelModal(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "dismiss", "Close")]

    def __init__(self, role: RoleConfig) -> None:
        super().__init__()
        self.agent = role.agent
        self.selected = role.model_id
        catalog = models_for(role.agent)
        self.models = catalog if any(spec.id == self.selected for spec in catalog) else (*catalog, role.model_spec)

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static(f"{str(self.agent).title()} models", classes="modal-title")
            options = []
            for spec in self.models:
                selected = spec.id == self.selected
                label = Text("✓ " if selected else "  ", style=self.agent.color)
                label.append(spec.label, style="bold")
                label.append(" · " + (" / ".join(spec.efforts) or "Fixed"), style="#98989d")
                options.append(Option(label, id=spec.id))
            yield OptionList(*options, id="model-list")

    def on_mount(self) -> None:
        options = self.query_one(OptionList)
        options.highlighted = next(i for i, spec in enumerate(self.models) if spec.id == self.selected)
        options.focus()

    @on(OptionList.OptionSelected, "#model-list")
    def _select(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_id)


class HelpModal(ModalScreen[None]):
    BINDINGS = [Binding("escape", "dismiss", "Close")]
    DEFAULT_CSS = "HelpModal .modal-box { scrollbar-size-vertical: 1; }"

    def compose(self) -> ComposeResult:
        commands = "\n".join(f"- `{usage}`" for usage in COMMANDS.values())
        with VerticalScroll(classes="modal-box"):
            yield Static("Keyboard and commands", classes="modal-title")
            yield Markdown(
                "**Enter** send · **Shift+Enter / Ctrl+J** newline · **Ctrl+C** cancel turn\n\n"
                "**Ctrl+O** Obsidian · **Ctrl+R** roster · **Ctrl+S** sessions · **Ctrl+Q** quit\n\n"
                "**F1** help · **F2–F5** Neon / Opus / Codex / Solo\n\n"
                "**Tab** complete · **Ctrl+N** next suggestion · `@\"Note name#Heading\"` pin\n\n"
                "**Auto-Distill** (drawer button or `/distill on|off`): when on, model-proposed "
                "memory blocks are saved to `_ai-memory` after fully successful turns · "
                "**Thinker RO/RW** (roster button or `/thinker rw`): the Thinker's own write permission\n\n"
                + commands,
                open_links=False,
            )
            with Horizontal(classes="button-row"):
                yield Button("Close", id="help-close")

    @on(Button.Pressed)
    def _close(self) -> None:
        self.dismiss()


class NoteEditorModal(ModalScreen[dict[str, object] | None]):
    """Modal editor for a circular agent node on the CanvasBoard (agent, model, thinking, role, job)."""

    BINDINGS = [Binding("escape", "dismiss", "Close")]

    def __init__(self, note: object) -> None:
        super().__init__()
        self._note = note
        self._agent = note.agent
        self._model_name = str(getattr(note, "model_name", ""))
        self._job = str(getattr(note, "job", "worker"))
        self._level = str(getattr(note, "level", "low"))
        self._write = bool(note.write)

    def _model_options(self) -> list[Option]:
        catalog = models_for(self._agent)
        options = []
        for spec in catalog:
            selected = spec.label == self._model_name or spec.short == self._model_name or spec.id == self._model_name
            label = Text("✓ " if selected else "  ", style=self._agent.color)
            label.append(spec.label, style="bold")
            label.append(" · " + (" / ".join(spec.efforts) or "Fixed"), style="#98989d")
            options.append(Option(label, id=spec.label))
        return options

    def compose(self) -> ComposeResult:
        from code772.models import AgentId
        from code772.ui.widgets.canvas_board import LEVELS, ROLES

        with Vertical(classes="modal-box"):
            yield Static(f"Configure Agent · {self._note.id}", classes="modal-title")
            with Horizontal(classes="button-row"):
                for agent in AgentId:
                    cls = "active" if agent is self._agent else ""
                    yield Button(agent.info.short, id=f"note-agent-{agent}", compact=True, classes=cls)
                rw_label = "RW ✎" if self._write else "RO 👁"
                yield Button(rw_label, id="note-write-toggle", compact=True)
            yield OptionList(*self._model_options(), id="note-model-list")
            with Horizontal(classes="button-row"):
                for r in ROLES:
                    cls = "active" if r == self._job else ""
                    yield Button(f"role:{r}", id=f"note-job-{r}", compact=True, classes=cls)
            with Horizontal(classes="button-row"):
                for lv in LEVELS:
                    cls = "active" if lv == self._level else ""
                    yield Button(f"think:{lv}", id=f"note-lvl-{lv}", compact=True, classes=cls)
            yield Input(str(self._note.prompt), placeholder="Job prompt for this agent...", id="note-modal-prompt")
            with Horizontal(classes="button-row"):
                yield Button("Cancel", id="note-modal-cancel")
                yield Button("Save node", id="note-modal-save", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#note-modal-prompt", Input).focus()

    def _refresh_model_list(self) -> None:
        ol = self.query_one("#note-model-list", OptionList)
        ol.clear_options()
        ol.add_options(self._model_options())

    @on(OptionList.OptionSelected, "#note-model-list")
    def _on_model_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_id:
            self._model_name = str(event.option_id)
            self._refresh_model_list()

    @on(Button.Pressed)
    def _on_btn(self, event: Button.Pressed) -> None:
        from code772.models import AgentId
        from code772.ui.widgets.canvas_board import DEFAULT_MODELS, LEVELS, ROLES

        bid = event.button.id or ""
        if bid == "note-modal-cancel":
            self.dismiss(None)
        elif bid == "note-modal-save":
            self._save()
        elif bid == "note-write-toggle":
            self._write = not self._write
            event.button.label = "RW ✎" if self._write else "RO 👁"
        elif bid.startswith("note-agent-"):
            self._agent = AgentId(bid.removeprefix("note-agent-"))
            self._model_name = DEFAULT_MODELS.get(self._agent, self._agent.info.short)
            for agent in AgentId:
                self.query_one(f"#note-agent-{agent}", Button).set_class(agent is self._agent, "active")
            self._refresh_model_list()
        elif bid.startswith("note-job-"):
            self._job = bid.removeprefix("note-job-")
            for r in ROLES:
                self.query_one(f"#note-job-{r}", Button).set_class(r == self._job, "active")
        elif bid.startswith("note-lvl-"):
            self._level = bid.removeprefix("note-lvl-")
            for lv in LEVELS:
                self.query_one(f"#note-lvl-{lv}", Button).set_class(lv == self._level, "active")

    @on(Input.Submitted)
    def _save(self) -> None:
        prompt = self.query_one("#note-modal-prompt", Input).value.strip()
        if prompt:
            self.dismiss({
                "agent": self._agent,
                "model_name": self._model_name,
                "job": self._job,
                "level": self._level,
                "prompt": prompt,
                "write": self._write,
            })
