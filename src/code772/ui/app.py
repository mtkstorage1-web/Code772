"""Textual application wiring the cockpit to the orchestration engine."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widgets import Button, Footer, Input, TextArea
from textual.worker import get_current_worker

from code772.adapters import AgentAdapter
from code772.adapters.agy import agy_mcp_warning, detect_blocking_agy_mcps
from code772.config import QUOTA_SCRIPT, Config, StorageLocationError, apply_preset, fallback_data_dir, load_config
from code772.memory import ContextPack, Indexer, IndexStats, Retriever, Vault, VaultStatus, parse_pins
from code772.memory.indexer import NoteCatalog, path_inside
from code772.memory.vault import MemoryExistsError
from code772.memory.retriever import history_tokens, split_ref
from code772.models import AgentId, ChatMessage, Mode, ModelSpec, SessionState, WorkerTask
from code772.orchestrator import Engine, EngineEvent, EngineEventKind, SessionStore
from code772.orchestrator.sessions import NEW_SESSION
from code772.telemetry import read_cached_quota, read_quota
from code772.tokens import TokenTelemetry, estimate_tokens
from code772.ui.modals import HelpModal, ModelModal, NoteEditorModal, SessionsModal, VaultModal
from code772.ui.widgets import CanvasBoard, ChatView, Composer, HeaderBar, ObsidianPanel, PromptArea, Roster, TopologyGraph
from code772.ui.widgets.composer import parse_command
from code772.ui.widgets.header_bar import HeaderState

_STORAGE_ERRORS = (OSError, ValueError, sqlite3.Error)
# Settings saves: StorageLocationError is a ValueError, listed explicitly so the guard is never missed.
_CONFIG_SAVE_ERRORS = (OSError, StorageLocationError)
_OBSIDIAN_DISABLED = "Obsidian is disabled — run /obsidian on to enable."


def apply_index_stats(status: VaultStatus, stats: IndexStats) -> VaultStatus:
    """Fold a refresh's statistics into the vault status shown in the header and drawer."""
    status.note_count = stats.total_notes
    status.denied_dirs = list(stats.denied_dirs)
    message = f"{stats.total_notes} notes"
    if status.denied_dirs:
        message += f" · {len(status.denied_dirs)} folder(s) not accessible: " + ", ".join(status.denied_dirs[:3])
        if len(status.denied_dirs) > 3:
            message += ", …"
    if stats.denied:
        message += f" · {stats.denied} unreadable note(s) removed from the index"
    status.message = message
    return status
# Actions that act on the main cockpit screen; disabled while a modal is on top.
_MAIN_SCREEN_ACTIONS = frozenset({"obsidian", "roster", "sessions", "preset", "help"})


class Code772App(App[None]):
    CSS_PATH = "theme.tcss"
    CSS = """
    #chat-row { height: 1fr; }
    ObsidianPanel.-overlay { dock: right; layer: overlay; max-width: 100%; }
    Roster.-overlay { dock: left; layer: overlay; max-width: 100%; }
    PromptArea { scrollbar-size-vertical: 1; }
    """
    BINDINGS = [
        Binding("ctrl+o", "obsidian", "Obsidian", priority=True),
        Binding("f6", "canvas", "Workflow", priority=True),
        Binding("ctrl+b", "canvas", "Workflow", priority=True, show=False),
        Binding("ctrl+s", "sessions", "Sessions", priority=True),
        Binding("ctrl+c", "cancel_turn", "Cancel", priority=True, show=False),
        Binding("ctrl+q", "request_quit", "Quit", priority=True),
        Binding("f1", "help", "Help"),
        Binding("f2", "preset('neon')", "Neon", show=False),
        Binding("f3", "preset('opus')", "Opus", show=False),
        Binding("f4", "preset('codex')", "Codex", show=False),
        Binding("f5", "preset('solo')", "Solo", show=False),
    ]

    class EngineUpdate(Message):
        def __init__(self, event: EngineEvent) -> None:
            super().__init__()
            self.event = event

    class TurnFinished(Message):
        pass

    def __init__(
        self, config: Config | None = None, *, adapters: dict[AgentId, AgentAdapter] | None = None,
        persist_config: bool = True,
    ) -> None:
        # Native ANSI colour: ansi_default surfaces emit SGR 49 (ColorType.DEFAULT), so
        # WezTerm's translucent, blurred window backdrop shows through the whole cockpit.
        super().__init__(ansi_color=True)
        self.config = config if config is not None else load_config()
        self.persist_config = persist_config
        self.store: SessionStore | None = None
        self._storage_warning = ""
        self._guard_storage(self.config.vault)
        self.session = self._new_session()
        self.vault = Vault(self.config.resolved_vault()) if self.config.obsidian_enabled else None
        self.vault_status = VaultStatus(self.vault.path) if self.vault is not None else None
        self.telemetry = TokenTelemetry()
        self.indexer: Indexer | None = None
        self.engine = Engine(
            self.config, adapters,
            vault=self.vault, store=self.store,
            on_event=lambda event: self.post_message(self.EngineUpdate(event)),
        )
        self.pins: list[str] = []
        self.pack = ContextPack(budget=self.config.budgets.thinker)
        self.phase = ""
        self.quota = ""
        self.tasks: dict[str, WorkerTask] = {}
        self._busy = False
        self._indexing = False
        self._roster_visible: bool | None = None
        self._turn: asyncio.Task[None] | None = None
        self._vault_worker = None
        self._preview_timer: Timer | None = None
        self._refresh_task: asyncio.Future[Any] | None = None
        self._catalog: NoteCatalog | None = None  # in-memory @note completion data (no SQLite on keypress)

    def _new_session(self) -> SessionState:
        return SessionState(
            thinker=self.config.thinker, mode=self.config.mode, cwd=str(self.config.cwd),
        )

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-corner-bar"):
            yield Button("⬡ Workflow", id="btn-workflow-canvas", compact=True)
        with Horizontal(id="body"):
            with Vertical(id="center"):
                # Clean terminal chat + bottom topology
                with Horizontal(id="chat-row"):
                    yield ChatView(id="chat")
                    yield ObsidianPanel(id="obsidian")
                yield Composer(self.note_matches, thinker=lambda: self.config.thinker, id="composer")
                yield TopologyGraph(id="topology")
            canvas = CanvasBoard(id="canvas-board")
            canvas.display = False
            yield canvas
        yield Footer()

    def on_mount(self) -> None:
        self.canvas_board = self.query_one(CanvasBoard)
        self.graph = self.query_one(TopologyGraph)
        self.chat = self.query_one(ChatView)
        self.composer = self.query_one(Composer)
        self.panel = self.query_one(ObsidianPanel)
        self._sync_config()
        self._resize_layout(self.size.width)
        self.composer.prompt.focus()
        if self.vault is not None:
            self._start_vault(self.vault)
        if self._storage_warning:
            self.notify(self._storage_warning, severity="warning")
        blockers = set(detect_blocking_agy_mcps())
        known = [name for name in ("xcode", "blender") if name in blockers]
        if known:
            self.notify(agy_mcp_warning(known), severity="warning")
        self.run_worker(self._read_quota, group="quota", exit_on_error=False)
        self.set_interval(0.12, self._tick_topology)

    def on_resize(self, event: events.Resize) -> None:
        if hasattr(self, "panel"):
            self._resize_layout(event.size.width)

    def _resize_layout(self, width: int) -> None:
        self.panel.set_class(width < 118, "-overlay")
        # Overlay drawer never wider than the chat row minus a sliver of chat.
        self.panel.styles.max_width = max(24, width - 8) if width < 118 else None

    # ------------------------------------------------------------------ storage guards
    def _guard_storage(self, vault: Path | None) -> None:
        """Keep sessions (and the index) out of the vault.

        When the configured location is inside the vault — including a
        ``CODE772_DATA_DIR`` that points into it — fall back to a data directory
        that is *guaranteed* to lie outside it (never the rejected one again).
        """
        candidate = SessionStore(self.config.sessions_dir)
        store: SessionStore | None = candidate
        try:
            candidate.set_vault(vault)
        except StorageLocationError as exc:
            try:
                fallback = fallback_data_dir(vault) / "sessions"
                candidate.dir = fallback
                candidate.set_vault(vault)
                self._storage_warning = f"{exc}; using {fallback}"
            except StorageLocationError as again:
                # No location outside the vault: disable session persistence entirely rather
                # than keep a store bound to a previous vault.
                store = None
                self._storage_warning = f"{exc}; {again}; session saving disabled"
        self.store = store
        if hasattr(self, "engine"):
            self.engine.store = store
        if vault is not None and path_inside(self.config.index_path, vault):
            with contextlib.suppress(StorageLocationError):
                self.config.index_path = fallback_data_dir(vault) / "index.sqlite"

    # ------------------------------------------------------------------ modals
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "cancel_turn":
            return self._busy
        if action in _MAIN_SCREEN_ACTIONS and isinstance(self.screen, ModalScreen):
            return False
        return super().check_action(action, parameters)

    def _push_modal(self, screen: Screen[Any], callback: Callable[[Any], Any] | None = None) -> None:
        """Push a modal and restore the originating focus when it closes."""
        origin = self.focused

        async def done(result: Any) -> None:
            if origin is not None and origin.is_attached and origin.screen is self.screen:
                origin.focus()
            elif hasattr(self, "composer"):
                self.composer.prompt.focus()
            if callback is not None:
                outcome = callback(result)
                if inspect.isawaitable(outcome):
                    await outcome

        self.push_screen(screen, done)

    def _codex_model_specs(self) -> tuple[ModelSpec, ...]:
        return tuple(self.config.roles[agent].model_spec for agent in (AgentId.CODEX, AgentId.CODEX2))

    def _tick_topology(self) -> None:
        if self._codex_model_specs() != self._last_codex_model_specs:
            self._sync_config()
        if self._busy:
            self.graph.tick()

    async def _read_quota(self) -> None:
        script = self.config.quota_path
        if script is None or script.expanduser() == QUOTA_SCRIPT:
            info = read_cached_quota()
        else:
            info = await read_quota(script.expanduser())
        if info:
            self.quota = info.summary()
            self._update_header()

    def _update_header(self) -> None:
        pass

    def _sync_config(self, *, save: bool = False) -> None:
        if save:
            self.tasks.clear()
            self.phase = ""
            self.graph.reset()
        self._last_codex_model_specs = self._codex_model_specs()
        self.graph.sync(self.config)
        self.panel.show_auto_distill(self.config.distill_memory)
        self._update_header()
        title = f"code772 · {self.config.thinker_role.short_model} · {self.config.mode} · {self.config.cwd.name or '/'}"
        if title != self.title:
            self.title = title
            if not self.is_headless and self._driver is not None:
                safe = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", title)
                self._driver.write(f"\x1b]2;{safe}\x1b\\")
        if save and self.persist_config:
            try:
                self.config.save()
            except _CONFIG_SAVE_ERRORS as exc:
                self.notify(f"Could not save settings: {exc}", severity="error")

    def _available(self) -> bool:
        if self._busy:
            self.notify("Wait for the turn to finish or cancel it.", severity="warning")
        return not self._busy

    def _start_vault(self, vault: Vault) -> None:
        self._indexing = True
        self._update_header()
        self._vault_worker = self.run_worker(self._connect_vault(vault), group="vault", exit_on_error=False)

    @staticmethod
    def _load_vault(vault: Vault, index_path: Path) -> tuple[VaultStatus, Indexer | None, NoteCatalog | None]:
        status = vault.status()
        if not status.ok:
            return status, None, None
        try:
            indexer = Indexer(index_path, vault)
            apply_index_stats(status, indexer.refresh())
            catalog = indexer.catalog()
        except _STORAGE_ERRORS as exc:
            status.message = f"Index unavailable: {exc}"
            return status, None, None
        return status, indexer, catalog

    async def _connect_vault(self, vault: Vault) -> None:
        worker = get_current_worker()
        if worker is not self._vault_worker:
            return
        self._guard_storage(vault.path)
        status, indexer, catalog = await asyncio.to_thread(self._load_vault, vault, self.config.index_path)
        if worker is not self._vault_worker:
            return
        if self._storage_warning:
            self.notify(self._storage_warning, severity="warning")
            self._storage_warning = ""
        self.vault_status, self.indexer = status, indexer
        self._catalog = catalog
        self.vault = self.engine.vault = vault
        self.engine.retriever = Retriever(indexer, vault, self.telemetry) if indexer else None
        self._indexing = False
        self.panel.set_status(status)
        self._update_header()
        self.composer.update_hint()
        self._refresh_search()

    def _switch_vault(self, value: str | None) -> None:
        if not self.config.obsidian_enabled or not value or not self._available():
            return
        if self._indexing:
            self.notify("Vault indexing is in progress.", severity="warning")
            return
        path = Path(value.strip()).expanduser()
        if not path.is_absolute():
            path = self.config.cwd / path
        self.config.vault = path
        self.pins.clear()
        self.pack = ContextPack(budget=self.config.budgets.thinker)
        self.panel.show_pins(self.pins)
        self.panel.show_results([], [])
        self.panel.show_pack(self.pack, self.telemetry, preview=True)
        self._sync_config(save=True)
        self._start_vault(Vault(path))

    async def _set_obsidian(self, enabled: bool) -> None:
        if enabled == self.config.obsidian_enabled:
            self._sync_config(save=True)
            return
        if enabled:
            vault = Vault(self.config.resolved_vault())
            self.config.toggle_obsidian(True)
            self.vault = self.engine.vault = vault
            self.vault_status = VaultStatus(vault.path)
            self._start_vault(vault)
        else:
            # Let accepted saves finish before detaching the engine's vault.
            await asyncio.gather(
                *(worker.wait() for worker in self.workers if worker.group in ("remember", "save-handoff")),
                return_exceptions=True,
            )
            self.config.toggle_obsidian(False)
            self.vault = self.engine.vault = None
            self.indexer = self.engine.retriever = self._catalog = None
            self.vault_status = None
            self._vault_worker = self._refresh_task = None
            self._indexing = False
            self.pins.clear()
            self.pack = ContextPack(budget=self.config.budgets.thinker)
            self.telemetry = TokenTelemetry()
            self._close_obsidian()
            self.composer.update_hint()
        self._sync_config(save=True)

    def note_matches(self, fragment: str) -> list[str]:
        """``@note`` completion from the in-memory catalog — never a SQLite query on the keyboard path."""
        catalog = self._catalog
        if catalog is None:
            return []
        name, mark, heading = fragment.partition("#")
        if mark:
            path = catalog.resolve(name)
            if not path:
                return []
            return [f"{path}#{h}" for h in catalog.headings(path)
                    if h.casefold().startswith(heading.strip().casefold())][:8]
        return catalog.matches(name, limit=8)

    def _reload_catalog(self) -> None:
        """Rebuild the completion catalog off the event loop (after a refresh or memory write)."""
        indexer = self.indexer
        if indexer is None:
            self._catalog = None
            return

        async def load() -> None:
            try:
                catalog = await asyncio.to_thread(indexer.catalog)
            except _STORAGE_ERRORS:
                return
            if indexer is self.indexer:
                self._catalog = catalog

        self.run_worker(load(), group="catalog", exclusive=True, exit_on_error=False)

    def _refresh_search(self) -> None:
        """Schedule a drawer search off the event loop (latest request wins)."""
        if not self.panel.has_class("open") or self.indexer is None or self._indexing:
            self.panel.show_results([], self.pins)
            return
        value = self.panel.query_one("#vault-search", Input).value.strip()
        self.run_worker(self._search_worker(self.indexer, value), group="search", exclusive=True,
                        exit_on_error=False)

    async def _search_worker(self, indexer: Indexer, value: str) -> None:
        try:
            refs = await asyncio.to_thread(self._search_refs, indexer, value)
        except _STORAGE_ERRORS as exc:
            self.notify(f"Obsidian search failed: {exc}", severity="error")
            refs = []
        if indexer is self.indexer:
            self.panel.show_results(refs, self.pins)

    @staticmethod
    def _search_refs(indexer: Indexer, value: str) -> list[tuple[str, str]]:
        name, heading = split_ref(value)
        refs: dict[str, str] = {}
        if heading or "#" in value:
            paths = indexer.note_paths(name, limit=8)
            if exact := indexer.resolve_note(name):
                paths = list(dict.fromkeys([exact, *paths]))
            for path in paths:
                for title in indexer.headings(path):
                    if not heading or heading.casefold() in title.casefold():
                        refs[f"{path}#{title}"] = f"{path} › {title}"
        else:
            for path in indexer.note_paths(value, limit=10):
                refs[path] = path
            for hit in indexer.search(value, limit=15):
                refs.setdefault(hit.path, hit.path)
                if hit.heading:
                    refs[f"{hit.path}#{hit.heading}"] = f"{hit.path} › {hit.heading}"
        return list(refs.items())[:24]

    def _preview(self) -> None:
        """Schedule a Context Pack preview off the event loop (latest request wins)."""
        retriever = self.engine.retriever
        if retriever is None or self._indexing:
            return
        draft = self.composer.prompt.text
        pins = [*self.pins, *parse_pins(draft)]
        history = history_tokens(self.session.messages)
        self.run_worker(self._preview_worker(retriever, draft, pins, history), group="preview", exclusive=True,
                        exit_on_error=False)

    async def _preview_worker(self, retriever: Retriever, draft: str, pins: list[str], history: int) -> None:
        try:
            pack = await asyncio.to_thread(
                retriever.build, draft, self.config.budgets.thinker, pins,
                project=self.config.project, history_tokens=history, record=False,
            )
        except _STORAGE_ERRORS as exc:
            self.notify(f"Could not build preview: {exc}", severity="error")
            return
        if retriever is self.engine.retriever:
            self.panel.show_pack(pack, self.telemetry, preview=True)

    @on(TextArea.Changed, "#prompt")
    def _draft_changed(self) -> None:
        if self._preview_timer:
            self._preview_timer.stop()
        if self.panel.has_class("open") and self.composer.prompt.text:
            self._preview_timer = self.set_timer(0.18, self._preview)

    def action_obsidian(self) -> None:
        if not self.config.obsidian_enabled:
            self.notify(_OBSIDIAN_DISABLED)
        elif self.panel.has_class("open"):
            self._close_obsidian()
        else:
            self.panel.add_class("open")
            self._refresh_search()
            self.panel.show_pins(self.pins)
            if self.pins or self.composer.prompt.text:
                self._preview()
            else:
                self.panel.show_pack(self.pack, self.telemetry, preview=not self.telemetry.turns)
            self.panel.query_one("#vault-search", Input).focus()

    def _close_obsidian(self) -> None:
        self.panel.remove_class("open")
        self.composer.prompt.focus()

    def action_roster(self) -> None:
        self.action_canvas()

    @on(ObsidianPanel.CloseRequested)
    def _close_drawer(self) -> None:
        self._close_obsidian()

    @on(ObsidianPanel.SearchRequested)
    def _drawer_search(self) -> None:
        self._refresh_search()

    @on(ObsidianPanel.VaultRequested)
    def _drawer_vault(self, message: ObsidianPanel.VaultRequested) -> None:
        self._switch_vault(message.path)

    @on(ObsidianPanel.PinToggled)
    def _drawer_pin(self, message: ObsidianPanel.PinToggled) -> None:
        if not self.config.obsidian_enabled:
            return
        if message.ref in self.pins:
            self.pins.remove(message.ref)
        else:
            self.pins.append(message.ref)
        self.panel.show_pins(self.pins)
        self._refresh_search()
        self._preview()

    @on(ObsidianPanel.DistillRequested)
    def _drawer_distill(self) -> None:
        # Never await vault IO inside a message handler: the save runs as a worker so
        # key bindings (Ctrl+O, typing…) keep flowing while it completes.
        if self._available():
            self._background(self._save_handoff(), "save-handoff")

    @on(ObsidianPanel.AutoDistillToggled)
    def _drawer_auto_distill(self) -> None:
        if self._available():
            enabled = self.config.toggle_distill()
            self._sync_config(save=True)
            self.notify(f"Auto-Distill {'on' if enabled else 'off'}")

    def _background(self, work: Any, name: str) -> None:
        self.run_worker(work, group=name, name=name, exit_on_error=False)

    async def _save_handoff(self) -> None:
        if not self.config.obsidian_enabled:
            await self._notice(_OBSIDIAN_DISABLED)
            return
        if not self.session.messages:
            await self._notice("Start a conversation before saving its handoff.")
            return
        if self._indexing:
            await self._notice("Vault indexing is in progress.", error=True)
            return
        try:
            path = await asyncio.to_thread(self.engine.distill_session, self.session)
            if self.store is not None:
                await asyncio.to_thread(self.store.save, self.session)
        except _STORAGE_ERRORS as exc:
            await self._notice(f"Could not save handoff: {exc}", error=True)
            return
        if path:
            await self._memory_saved(path)
        else:
            await self._notice("No vault configured; the handoff was not saved.", error=True)

    async def _memory_saved(self, path: Path) -> None:
        if self.vault is None or self.vault_status is None:
            return
        self.vault_status.initialized = True
        self.vault_status.writable = True
        if self.indexer:
            with contextlib.suppress(*_STORAGE_ERRORS):
                self.vault_status.note_count = await asyncio.to_thread(self.indexer.note_count)
            self.vault_status.message = f"{self.vault_status.note_count} notes"
            self._reload_catalog()
        self.panel.set_status(self.vault_status)
        self._update_header()
        self._refresh_search()
        self.graph.record(f"Memory saved · {path.stem}")
        self.graph.redraw()
        await self._notice(f"Saved {self.vault.rel(path)}")

    @on(Roster.ThinkerSelected)
    def _thinker(self, message: Roster.ThinkerSelected) -> None:
        if self._available():
            self.config.set_thinker(message.agent)
            self._sync_config(save=True)

    @on(Roster.ModelRequested)
    def _choose_model(self, message: Roster.ModelRequested) -> None:
        if self._available():
            self._open_model(message.agent)

    def _open_model(self, agent: AgentId) -> None:
        def selected(model_id: str | None) -> None:
            if model_id and model_id != self.config.roles[agent].model_id and self._available():
                self.config.set_model(agent, model_id)
                self._sync_config(save=True)

        self._push_modal(ModelModal(self.config.roles[agent]), selected)

    @on(Roster.WorkerToggled)
    def _worker(self, message: Roster.WorkerToggled) -> None:
        if self._available():
            self.config.toggle_worker(message.agent, message.enabled)
        self._sync_config(save=not self._busy)

    @on(Roster.EffortCycled)
    def _effort(self, message: Roster.EffortCycled) -> None:
        if self._available():
            self.config.cycle_effort(message.agent)
            self._sync_config(save=True)

    @on(Roster.WriteToggled)
    def _write(self, message: Roster.WriteToggled) -> None:
        if self._available():
            self.config.toggle_write(message.agent)
            self._sync_config(save=True)

    @on(Roster.ThinkerWriteToggled)
    def _thinker_write(self) -> None:
        if self._available():
            self.config.toggle_thinker_write()
            self._sync_config(save=True)

    @on(Roster.ModeChosen)
    def _mode(self, message: Roster.ModeChosen) -> None:
        if self._available():
            self.config.mode = message.mode
            self._sync_config(save=True)

    @on(Roster.PresetChosen)
    def _preset(self, message: Roster.PresetChosen) -> None:
        self.action_preset(message.preset)

    def action_preset(self, name: str) -> None:
        if self._available():
            apply_preset(self.config, name)
            self._sync_config(save=True)

    def action_help(self) -> None:
        if not isinstance(self.screen, ModalScreen):
            self._push_modal(HelpModal())

    def action_sessions(self) -> None:
        if self._available() and not isinstance(self.screen, ModalScreen):
            if self.store is None:
                self.notify("Session storage is disabled (no location outside the vault).", severity="warning")
                return
            self._push_modal(SessionsModal(self.store.list()), self._select_session)

    async def _select_session(self, choice: str | None) -> None:
        if not choice or not self._available():
            return
        store = self.store
        if choice == NEW_SESSION:
            session = self._new_session()
        else:
            session = await asyncio.to_thread(store.load, choice) if store is not None else None
        if session is None:
            await self._notice("Saved session could not be found or read.", error=True)
            return
        self.session = session
        self.config.thinker, self.config.mode = session.thinker, session.mode
        # CLI conversation IDs are tied to the workspace in which they were created.
        if session.cwd and Path(session.cwd) != self.config.cwd:
            session.agent_sessions.clear()
        self.phase = ""
        self.tasks.clear()
        self.graph.reset()
        self.pins.clear()
        self.pack = ContextPack(budget=self.config.budgets.thinker)
        self.panel.show_pins(self.pins)
        self.panel.show_pack(self.pack, self.telemetry, preview=True)
        await self.chat.restore(session.messages)
        self._sync_config()
        self.composer.prompt.focus()

    @on(PromptArea.Submitted)
    async def _submit(self, message: PromptArea.Submitted) -> None:
        draft = message.text
        text = draft.strip()
        if not text:
            return
        command, arg = parse_command(text)
        if command == "/help":
            self.composer.prompt.clear()
            self.action_help()
            return
        if not self._available():
            return
        if command is not None:
            # Registered commands run from a cleared composer; rejected ones restore the draft.
            self.composer.prompt.clear()
            if not await self._command(command, arg, draft):
                self.composer.prompt.load_text(draft)
                self.composer.prompt.move_cursor(self.composer.prompt.document.end)
            return
        self.composer.prompt.clear()
        pins = tuple(self.pins)
        self.pins.clear()
        self.panel.show_pins(self.pins)
        self._busy = True
        self.composer.set_busy(True)
        self.phase = "packing"
        self.tasks.clear()
        self._sync_config()
        self.graph.reset(self.phase)
        self._update_header()
        self.chat.start_turn()
        await self.chat.add_message(ChatMessage("user", text))
        self.composer.prompt.focus()
        self._turn = asyncio.create_task(self._run_turn(text, pins))
        self._turn.add_done_callback(self._turn_done)

    def _start_refresh(self) -> asyncio.Future[Any] | None:
        """Start (or join) an incremental index refresh running independently of any turn."""
        if self.indexer is None:
            return None
        if self._refresh_task is None or self._refresh_task.done():
            self._indexing = True
            self._refresh_task = asyncio.ensure_future(asyncio.to_thread(self.indexer.refresh))
            self._refresh_task.add_done_callback(self._refresh_done)
        return self._refresh_task

    def _refresh_done(self, task: asyncio.Future[Any]) -> None:
        error = None if task.cancelled() else task.exception()
        if task is not self._refresh_task:
            return
        self._indexing = False
        self._refresh_task = None
        if error is not None:
            self.post_message(self.EngineUpdate(EngineEvent(EngineEventKind.ERROR, text=str(error))))
        elif not task.cancelled() and isinstance(task.result(), IndexStats) and self.vault_status is not None:
            # Newly denied folders / purged notes must show up in the vault status.
            apply_index_stats(self.vault_status, task.result())
            with contextlib.suppress(Exception):
                self.panel.set_status(self.vault_status)
            self._reload_catalog()
        with contextlib.suppress(Exception):
            self._update_header()

    async def _run_turn(self, text: str, pins: tuple[str, ...]) -> None:
        try:
            if self._vault_worker and not self._vault_worker.is_finished:
                await self._vault_worker.wait()
            refresh = self._start_refresh()
            if refresh is not None:
                # Shielded: cancelling the turn releases the composer at once while the
                # refresh finishes on its own (its callback clears the indexing state).
                with contextlib.suppress(*_STORAGE_ERRORS):
                    await asyncio.shield(refresh)
            await self.engine.run_turn(self.session, text, pins)
        except Exception as exc:
            self.post_message(self.EngineUpdate(EngineEvent(EngineEventKind.ERROR, text=str(exc))))
            self.post_message(self.EngineUpdate(EngineEvent(EngineEventKind.PHASE, text="error")))

    def _turn_done(self, turn: asyncio.Task[None]) -> None:
        if turn.cancelled():
            self.post_message(self.EngineUpdate(EngineEvent(EngineEventKind.STATUS, text="Turn cancelled.")))
            self.post_message(self.EngineUpdate(EngineEvent(EngineEventKind.PHASE, text="cancelled")))
        self.post_message(self.TurnFinished())

    @on(EngineUpdate)
    async def _engine_event(self, update: EngineUpdate) -> None:
        event = update.event
        if event.kind is EngineEventKind.PHASE:
            self.phase = event.text
            self._update_header()
        elif event.kind is EngineEventKind.PACK and event.pack:
            self.pack = event.pack
            self.panel.show_pack(self.pack, self.telemetry)
            self._update_header()
        elif event.kind is EngineEventKind.HANDOFF:
            await self._notice(f"Handoff loaded · {event.data['tokens']} estimated tokens")
            if event.data.get("path"):
                self._reload_catalog()  # the automatic handoff save re-indexed SQLite
        elif event.kind is EngineEventKind.MEMORY and self.vault_status is not None:
            self._reload_catalog()  # auto-distilled notes must be @-completable at once
            self.vault_status.initialized = True
            self.panel.set_status(self.vault_status)
            self._update_header()
        if event.kind in (EngineEventKind.PLAN, EngineEventKind.TASK):
            for task in event.tasks if event.kind is EngineEventKind.PLAN else [event.task]:
                if task:
                    self.tasks[task.id] = task
            self.graph.tasks = list(self.tasks.values())
        self.graph.handle_event(event)
        await self.chat.handle_event(event)

    @on(TurnFinished)
    async def _finish_turn(self) -> None:
        await self.chat.flush_streams()
        self.chat.stop_live()
        self.graph.thinker_live = False
        self.graph.redraw()
        self._busy = False
        self._turn = None
        self.composer.set_busy(False)
        self._refresh_search()

    @on(Composer.Cancel)
    def action_cancel_turn(self) -> None:
        if self._turn and not self._turn.done() and not self._turn.cancelling():
            self.phase = "cancelling"
            self._update_header()
            self._turn.cancel()

    async def action_request_quit(self) -> None:
        await self._stop_turn()
        self.exit()

    async def _stop_turn(self) -> None:
        turn = self._turn
        self.action_cancel_turn()
        if turn:
            with contextlib.suppress(asyncio.CancelledError):
                await turn

    async def on_unmount(self) -> None:
        turn = self._turn
        if turn and not turn.done():
            if not turn.cancelling():
                turn.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await turn

    async def _notice(self, text: str, *, error: bool = False) -> None:
        await self.chat.add_message(ChatMessage("error" if error else "orchestrator", text))

    async def _remember(self, job: tuple[str, str, str | None], overwrite: bool, draft: str = "") -> None:
        """Background ``/remember`` save (runs as a worker, never inside a message handler)."""
        try:
            path = await asyncio.to_thread(self.engine.remember, *job, overwrite=overwrite)
        except MemoryExistsError as exc:
            await self._notice(f"{exc}. Use /remember --overwrite … to replace it.", error=True)
            self._restore_draft(draft)
            return
        except (*_STORAGE_ERRORS, RuntimeError) as exc:
            await self._notice(str(exc), error=True)
            self._restore_draft(draft)
            return
        await self._memory_saved(path)

    def _restore_draft(self, draft: str) -> None:
        if draft and not self.composer.prompt.text:
            self.composer.prompt.load_text(draft)
            self.composer.prompt.move_cursor(self.composer.prompt.document.end)

    async def _command(self, command: str, arg: str, draft: str = "") -> bool:
        """Run a registered slash command. Returns False when it was rejected."""
        if command.startswith("?"):
            await self._notice(f"Unknown command {command[1:]}. Use /help for the command list.", error=True)
            return False
        if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in "\"'" and command == "/vault":
            arg = arg[1:-1]
        cfg = self.config
        if not cfg.obsidian_enabled and command in ("/mem", "/vault", "/remember"):
            await self._notice(_OBSIDIAN_DISABLED)
            return False
        changed = False
        try:
            match command:
                case "/thinker":
                    words = arg.lower().split()
                    if len(words) > 2 or (len(words) == 2 and words[1] not in ("ro", "rw")):
                        raise ValueError("Usage: /thinker [gemini|claude|codex|codex2] [ro|rw]")
                    for word in words:
                        if word in ("ro", "rw"):
                            cfg.toggle_thinker_write(word == "rw")
                        else:
                            cfg.set_thinker(word)
                        changed = True
                    permission = "RW" if cfg.thinker_write else "RO"
                    await self._notice(f"Thinker · {cfg.thinker_role.display_model} · {cfg.thinker_effort or 'fixed'} · {permission}")
                case "/worker":
                    changed = await self._worker_command(arg)
                case "/model":
                    changed = await self._model_command(arg)
                case "/effort":
                    changed = await self._effort_command(arg)
                case "/mode":
                    if arg:
                        cfg.mode = Mode.parse(arg)
                        changed = True
                    await self._notice(f"Mode · {cfg.mode}")
                case "/preset":
                    if arg:
                        preset = apply_preset(cfg, arg)
                        changed = True
                        await self._notice(f"Preset · {preset.label}")
                    else:
                        await self._notice("Presets · neon, opus, codex, solo")
                case "/obsidian":
                    value = arg.strip().lower()
                    if value not in ("", "on", "off"):
                        raise ValueError("Usage: /obsidian [on|off]")
                    if value:
                        await self._set_obsidian(value == "on")
                    await self._notice(f"Obsidian · {'on' if cfg.obsidian_enabled else 'off'}")
                case "/vault":
                    if arg:
                        self._switch_vault(arg)
                    elif self.vault is not None:
                        self._push_modal(VaultModal(self.vault.path), self._switch_vault)
                case "/mem":
                    if not self.panel.has_class("open"):
                        self.action_obsidian()
                    if arg:
                        self.panel.query_one("#vault-search", Input).value = arg
                    self._preview()
                case "/remember":
                    overwrite = False
                    first, _, rest = arg.partition(" ")
                    if first == "--overwrite":  # the exact token only; "--overwrite-x" is ordinary text
                        overwrite, arg = True, rest.strip()
                    if not arg:
                        raise ValueError("Usage: /remember [--overwrite] <fact> or /remember <kind> <title> | <body>")
                    if self._indexing:
                        raise ValueError("Vault indexing is in progress.")
                    title, sep, body = arg.partition("|")
                    kind, _, name = title.strip().partition(" ")
                    if sep and kind.lower() in ("fact", "decision", "project", "session"):
                        if not name.strip() or not body.strip():
                            raise ValueError("Provide a title and body for the memory note.")
                        job = (body.strip(), kind.lower(), name.strip())
                    else:
                        job = (arg, "fact", None)
                    self._background(self._remember(job, overwrite, draft), "remember")
                case "/distill":
                    words = arg.lower().split()
                    if len(words) > 1 or (words and words[0] not in ("on", "off")):
                        raise ValueError("Usage: /distill [on|off]")
                    if words:
                        cfg.toggle_distill(words[0] == "on")
                        changed = True
                    state = "on" if cfg.distill_memory else "off"
                    await self._notice(
                        f"Auto-Distill · {state} (model-proposed memory blocks are "
                        f"{'saved to _ai-memory after successful turns' if cfg.distill_memory else 'ignored'})"
                    )
                case "/mcp":
                    value = arg.strip().lower()
                    if value not in ("", "on", "off"):
                        raise ValueError("Usage: /mcp [on|off]")
                    self.engine.set_mcp(value == "on" if value else not cfg.allow_mcp)
                    changed = True
                    state = "on" if cfg.allow_mcp else "off"
                    await self._notice(f"Claude and Codex MCP · {state}")
                case "/handoff":
                    if arg == "save":
                        self._background(self._save_handoff(), "save-handoff")
                    elif arg:
                        raise ValueError("Usage: /handoff [save]")
                    elif self.session.messages:
                        # Preview only: nothing is written to the vault until `/handoff save`.
                        handoff = self.engine.make_handoff(self.session)
                        await self._notice(
                            f"Handoff preview · {estimate_tokens(handoff)} estimated tokens "
                            f"(not saved — use /handoff save)\n\n{handoff}"
                        )
                    else:
                        await self._notice("Start a conversation before generating a handoff.")
                case "/sessions":
                    if arg:
                        await self._select_session(NEW_SESSION if arg.lower() == "new" else arg)
                    else:
                        self.action_sessions()
                case "/clear":
                    await self._select_session(NEW_SESSION)
                case "/help":
                    self.action_help()
                case _:
                    raise ValueError(f"Unknown command {command}. Use /help for the command list.")
        except (*_STORAGE_ERRORS, RuntimeError) as exc:
            await self._notice(str(exc), error=True)
            return False
        if changed:
            self._sync_config(save=True)
        return True

    async def _worker_command(self, arg: str) -> bool:
        cfg = self.config
        words = arg.split()
        if not words:
            await self._notice("Workers · " + ", ".join(str(r.agent) for r in cfg.enabled_workers()))
            return False
        if len(words) > 2 or (len(words) == 2 and words[1] not in ("on", "off", "ro", "rw")):
            raise ValueError("Usage: /worker <agent> [on|off|ro|rw]")
        agent = AgentId.parse(words[0])
        setting = words[1] if len(words) == 2 else ""
        if setting in ("ro", "rw"):
            cfg.toggle_write(agent, setting == "rw")
        else:
            cfg.toggle_worker(agent, setting == "on" if setting else None)
        role = cfg.roles[agent]
        status = "on" if role.worker else "off"
        permission = "RW" if role.write else "RO"
        await self._notice(f"{role.display_model} worker · {status} · {role.effective_effort or 'fixed'} · {permission}")
        return True

    async def _model_command(self, arg: str) -> bool:
        words = arg.split()
        agent = self.config.thinker
        if len(words) > 2:
            raise ValueError("Usage /model [agent] [model-id]")
        if len(words) == 2:
            agent = AgentId.parse(words.pop(0))
        elif words:
            try:
                agent = AgentId.parse(words[0])
            except ValueError:
                pass
            else:
                words.clear()
        if not words:
            self._open_model(agent)
            return False
        self.config.set_model(agent, words[0])
        role = self.config.roles[agent]
        await self._notice(f"{role.display_model} · {role.effective_effort or 'fixed'}")
        return True

    async def _effort_command(self, arg: str) -> bool:
        cfg = self.config
        words = arg.lower().split()
        agent = cfg.thinker
        if not words:
            effort = cfg.cycle_effort(agent)
        elif len(words) == 1 and words[0] in cfg.roles[agent].efforts:
            effort = cfg.set_effort(agent, words[0])
        elif len(words) == 1:
            agent = AgentId.parse(words[0])
            effort = cfg.cycle_effort(agent)
        elif len(words) == 2:
            agent = AgentId.parse(words[0])
            effort = cfg.set_effort(agent, words[1])
        else:
            raise ValueError("Usage: /effort [agent] [level]")
        await self._notice(f"{cfg.roles[agent].display_model} effort · {effort or 'fixed'}")
        return True

    # ------------------------------------------------------------------ Canva-style CanvasBoard
    def _apply_canvas_fullscreen(self, active: bool) -> None:
        self.canvas_board.display = active
        center = self.query("#center")
        if center:
            center.first().display = not active
        if active:
            self.panel.remove_class("open")
            self.canvas_board.focus()
        else:
            self.composer.prompt.focus()
        btn = self.query_one("#btn-workflow-canvas", Button)
        btn.label = "← Chat" if active else "⬡ Workflow"
        btn.set_class(active, "active")

    @on(Button.Pressed, "#btn-workflow-canvas")
    def _on_workflow_btn(self) -> None:
        self.action_canvas()

    def action_canvas(self) -> None:
        self._apply_canvas_fullscreen(not self.canvas_board.display)

    @on(CanvasBoard.EditNoteRequested)
    def _on_canvas_edit_note(self, event: CanvasBoard.EditNoteRequested) -> None:
        note = event.note

        def apply(result: dict[str, object] | None) -> None:
            if not result:
                return
            note.agent = result["agent"]  # type: ignore[assignment]
            note.model_name = str(result.get("model_name", note.model_name))
            note.job = str(result.get("job", note.job))
            note.level = str(result.get("level", note.level))
            note.prompt = str(result["prompt"])
            note.write = bool(result["write"])
            self.canvas_board.update_note(note)

        self._push_modal(NoteEditorModal(note), apply)

    @on(CanvasBoard.RunBoardRequested)
    async def _on_canvas_run_board(self, event: CanvasBoard.RunBoardRequested) -> None:
        if self._busy:
            await self._notice("Wait for the current turn to finish before running the board.")
            return
        self._apply_canvas_fullscreen(False)
        lines = ["Execute this connected agent job board in dependency order:"]
        for t in event.tasks:
            deps = f" (after {', '.join(t.depends_on)})" if t.depends_on else ""
            rw = "RW" if t.write else "RO"
            lines.append(f"- [{t.id}] {t.agent.value} ({rw}){deps}: {t.prompt}")
        await self._submit(PromptArea.Submitted("\n".join(lines)))
