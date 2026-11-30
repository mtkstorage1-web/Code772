"""Textual Pilot regressions for critique round 1 (defects 12, 16–21). Fake adapters only."""

import asyncio
import json
import threading

import pytest
from textual.widgets import Button, Input, OptionList

from code772.config import Config
from code772.models import AgentId, EventKind, SessionState, StreamEvent
from code772.orchestrator import SessionStore
from code772.ui.app import Code772App
from code772.ui.modals import HelpModal, SessionsModal
from code772.ui.widgets import MessageBubble, PromptArea
from code772.ui.widgets.composer import parse_command
from code772.ui.widgets.header_bar import render_header


class FakeAgent:
    def __init__(self, agent):
        self.agent = agent
        self.calls = []

    async def stream(self, prompt, **options):
        self.calls.append((prompt, options))
        yield StreamEvent(EventKind.TEXT, self.agent, f"Reply from {self.agent}")
        yield StreamEvent(EventKind.SESSION, self.agent, f"{self.agent}-s")

    async def cancel(self):
        pass


@pytest.fixture
def cockpit(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE772_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CODE772_DATA_DIR", str(tmp_path / "data"))
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Roadmap.md").write_text("# Review\n" + "Schedule a verification checkpoint. " * 12)
    (vault / "Project Notes.md").write_text("# Milestones\nLaunch the search index after review.")
    cfg = Config(cwd=tmp_path, vault=vault, obsidian_enabled=True, quota_path=None,
                 index_path=tmp_path / "data" / "index.sqlite", sessions_dir=tmp_path / "data" / "sessions")
    fakes = {agent: FakeAgent(agent) for agent in AgentId}
    return Code772App(cfg, adapters=fakes, persist_config=False), fakes


async def until(pilot, predicate, timeout=3):
    async with asyncio.timeout(timeout):
        while not predicate():
            await pilot.pause(0.01)


async def submit(pilot, text):
    prompt = pilot.app.query_one(PromptArea)
    prompt.focus()
    prompt.load_text(text)
    await pilot.press("enter")
    await pilot.pause()


def notices(app):
    return [b.message.content for b in app.chat.query(MessageBubble)]


# ----------------------------------------------------------------------------- 12 handoff preview vs save
@pytest.mark.asyncio
async def test_handoff_preview_writes_nothing_and_save_refreshes_moc_and_sqlite(cockpit):
    app, _ = cockpit
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        await submit(pilot, "Plan the pelican migration")
        await until(pilot, lambda: not app._busy and len(app.session.messages) == 2)
        await submit(pilot, "/handoff")
        await until(pilot, lambda: any("Handoff preview" in n for n in notices(app)))
        assert not app.vault.memory_dir.exists()
        await submit(pilot, "/handoff save")
        note = app.vault.memory_dir / "40-Sessions" / f"Session {app.session.id}.md"
        await until(pilot, lambda: note.exists())
        await until(pilot, lambda: any(n.startswith("Saved") for n in notices(app)))
        assert f"[[Session {app.session.id}]]" in app.vault.index_note.read_text()
        assert any(h.path.startswith("_ai-memory/40-Sessions") for h in app.indexer.search("pelican"))


# ----------------------------------------------------------------------------- 16 off-loop Obsidian IO
@pytest.mark.asyncio
async def test_obsidian_io_runs_off_the_event_loop(cockpit):
    app, _ = cockpit
    loop_thread = threading.get_ident()
    seen = {}
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        real_remember = app.engine.remember

        def remember(*args, **kwargs):
            seen["remember"] = threading.get_ident()
            return real_remember(*args, **kwargs)

        app.engine.remember = remember
        real_build = app.engine.retriever.build

        def build(*args, **kwargs):
            seen["preview"] = threading.get_ident()
            return real_build(*args, **kwargs)

        app.engine.retriever.build = build
        await submit(pilot, "/remember Pelicans prefer coastal routes")
        await until(pilot, lambda: "remember" in seen and any(n.startswith("Saved") for n in notices(app)))
        await pilot.press("ctrl+o")
        prompt = app.query_one(PromptArea)
        prompt.load_text("pelicans")
        await until(pilot, lambda: "preview" in seen)
        assert seen["remember"] != loop_thread and seen["preview"] != loop_thread


@pytest.mark.asyncio
async def test_cancel_during_index_refresh_releases_composer_immediately(cockpit):
    app, agents = cockpit
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        gate, entered = threading.Event(), threading.Event()
        real_refresh = app.indexer.refresh

        def slow_refresh():
            entered.set()
            gate.wait(5)
            return real_refresh()

        app.indexer.refresh = slow_refresh
        try:
            await submit(pilot, "Hello")
            await until(pilot, entered.is_set)
            assert app._busy and app._indexing
            assert app.graph.phase == "packing"
            frame = app.graph.frame
            await until(pilot, lambda: app.graph.frame > frame)
            assert "packing · " in app.graph.plain
            app.action_cancel_turn()
            await until(pilot, lambda: not app._busy, timeout=2)
            assert not app.query_one("#send", Button).disabled
            assert app._indexing  # refresh still finishing on its own
            assert not agents[AgentId.GEMINI].calls
        finally:
            gate.set()
        await until(pilot, lambda: not app._indexing)


# ----------------------------------------------------------------------------- 17 layout
@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(100, 30), (160, 45)])
async def test_drawer_never_covers_turn_controls_and_header_fits(cockpit, size):
    app, _ = cockpit
    async with app.run_test(size=size) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        app.quota = "Opus 12% · Codex 40% · Neon 3%"
        app.phase = "synthesizing"
        app.telemetry.record(123_456, 3_210)
        app.config.cwd = app.config.cwd / "a" / "deeply" / "nested" / "workspace" / "path" / "for" / "testing"
        app._update_header()
        await pilot.press("ctrl+o")
        await pilot.pause()
        assert app.panel.has_class("open")
        drawer = app.panel.region
        screen = app.screen.region
        for button_id in ("#send", "#cancel"):
            region = app.query_one(button_id, Button).region
            assert region.area > 0 and screen.contains_region(region), button_id
            assert not drawer.overlaps(region), button_id
        header = app.header
        assert 0 < header.size.width <= size[0]
        text = render_header(header.state, header.size.width)
        assert text.cell_len <= header.size.width
        assert app.header.plain == text.plain
        assert "✦" in text.plain and "⬢" in text.plain  # thinker badge and vault pill always survive
        if size[0] >= 160:
            assert "Obsidian" in text.plain and "saved" in text.plain


# ----------------------------------------------------------------------------- 18 sessions
def test_session_store_uses_storage_ids_and_skips_corrupt_files(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    one = SessionState(id="dup", title="First copy")
    store.save(one)
    data = json.loads((store.dir / "dup.json").read_text())
    data["title"] = "Second copy"
    (store.dir / "copy-2.json").write_text(json.dumps(data))  # same embedded id, different file
    (store.dir / "bad-time.json").write_text(json.dumps({"id": "x", "updated": "yesterday", "messages": []}))
    (store.dir / "bad-msgs.json").write_text(json.dumps({"id": "y", "messages": {"not": "a list"}}))
    (store.dir / "huge-time.json").write_text(json.dumps({"id": "z", "updated": 1e300, "messages": []}))
    (store.dir / "garbage.json").write_text("{nope")
    (store.dir / "bad-agent.json").write_text(json.dumps({"id": "w", "messages": [], "thinker": "hal9000"}))
    ids = sorted(s.id for s in store.list())
    # Listing validates exactly like loading: an unknown thinker is never offered.
    assert ids == ["copy-2", "dup"]
    assert store.load("bad-agent") is None
    assert store.load("copy-2").title == "Second copy" and store.load("copy-2").id == "copy-2"
    assert store.load("dup").title == "First copy"
    assert store.load("bad-agent") is None and store.load("garbage") is None


@pytest.mark.asyncio
async def test_sessions_modal_with_duplicate_embedded_ids_loads_selected_file(cockpit):
    app, _ = cockpit
    store = app.store
    store.save(SessionState(id="same", title="Alpha session"))
    data = json.loads((store.dir / "same.json").read_text())
    data["title"], data["updated"] = "Beta session", data["updated"] + 100
    (store.dir / "beta.json").write_text(json.dumps(data))
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        await pilot.press("ctrl+s")
        assert isinstance(app.screen, SessionsModal)
        listing = app.screen.query_one(OptionList)
        assert [listing.get_option_at_index(i).id for i in range(listing.option_count)] == ["beta", "same"]
        await pilot.press("enter")
        await until(pilot, lambda: app.session.title == "Beta session")
        assert app.session.id == "beta"


# ----------------------------------------------------------------------------- 19 modal scoping
@pytest.mark.asyncio
async def test_modal_hotkeys_do_not_touch_background_and_focus_restores(cockpit):
    app, _ = cockpit
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        prompt = app.query_one(PromptArea)
        prompt.focus()
        await pilot.press("f1")
        assert isinstance(app.screen, HelpModal)
        roster_display = app.roster.display
        for key in ("ctrl+o", "ctrl+r", "ctrl+s", "f2"):
            await pilot.press(key)
            assert isinstance(app.screen, HelpModal), key
        assert not app.panel.has_class("open")
        assert app.roster.display == roster_display
        assert app.config.thinker is AgentId.GEMINI and str(app.config.mode) == "auto"
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, HelpModal))
        assert app.focused is prompt


# ----------------------------------------------------------------------------- 20/21 slash + @note
def test_slash_command_registry_classification():
    assert parse_command("/mode loop") == ("/mode", "loop")
    assert parse_command("/HELP") == ("/help", "")
    assert parse_command("/Users/me/app.py explain this") == (None, "/Users/me/app.py explain this")
    assert parse_command("/tmp/x") == (None, "/tmp/x")
    assert parse_command("/bogus arg") == ("?/bogus", "arg")
    assert parse_command("hello /mode") == (None, "hello /mode")


@pytest.mark.asyncio
async def test_absolute_path_prompt_is_sent_and_rejected_command_keeps_draft(cockpit):
    app, agents = cockpit
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        await submit(pilot, "/Users/me/app.py explain this file")
        await until(pilot, lambda: bool(agents[AgentId.GEMINI].calls) and not app._busy)
        assert "/Users/me/app.py explain this file" in agents[AgentId.GEMINI].calls[0][0]
        await submit(pilot, "/bogus do things")
        await until(pilot, lambda: any("Unknown command /bogus" in n for n in notices(app)))
        assert app.query_one(PromptArea).text == "/bogus do things"
        await submit(pilot, "/effort gemini ultra")
        await until(pilot, lambda: any("invalid effort" in n for n in notices(app)))
        assert app.query_one(PromptArea).text == "/effort gemini ultra"
        await submit(pilot, "/mode solo")
        await until(pilot, lambda: str(app.config.mode) == "solo")
        assert app.query_one(PromptArea).text == ""


@pytest.mark.asyncio
async def test_completion_replaces_the_whole_token_under_the_cursor(cockpit):
    app, _ = cockpit
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        prompt = app.query_one(PromptArea)
        prompt.focus()
        prompt.load_text("check @roadmap please")
        prompt.move_cursor((0, len("check @road")))
        await pilot.press("tab")
        assert prompt.text == 'check @"Roadmap.md" please'
        prompt.load_text('see @"Project No')
        prompt.move_cursor((0, len('see @"Proj')))
        await pilot.press("tab")
        assert prompt.text == 'see @"Project Notes.md" '
        prompt.load_text("mail me@roadmap")
        prompt.move_cursor((0, len("mail me@road")))
        await pilot.press("tab")
        assert prompt.text == "mail me@roadmap"  # email addresses are not references
