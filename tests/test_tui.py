import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from textual.widgets import Button, Input, OptionList, Switch

from code772 import cli
from code772.config import Config
from code772.models import AgentId, EventKind, Mode, StreamEvent, TaskStatus
from code772.ui.app import Code772App
from code772.ui.modals import HelpModal, SessionsModal, VaultModal
from code772.ui.widgets import MessageBubble, PromptArea, TaskCard


class FakeAgent:
    def __init__(self, agent):
        self.agent = agent
        self.calls = []
        self.response = f"**Reply from {agent}**"
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = asyncio.Event()
        self.block = False

    async def stream(self, prompt, **options):
        self.calls.append((prompt, options))
        self.started.set()
        try:
            yield StreamEvent(EventKind.THINKING, self.agent, "Plan the response")
            yield StreamEvent(EventKind.TOOL_CALL, self.agent, "read file.md")
            yield StreamEvent(EventKind.TOOL_RESULT, self.agent, "returned content")
            yield StreamEvent(EventKind.TEXT, self.agent, "Streaming ")
            if self.block:
                await self.release.wait()
            yield StreamEvent(EventKind.TEXT, self.agent, self.response)
            yield StreamEvent(EventKind.SESSION, self.agent, f"{self.agent}-test")
        finally:
            self.closed.set()

    async def cancel(self):
        pass


@pytest.fixture
def cockpit(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE772_CONFIG_DIR", str(tmp_path / "config"))
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Project Notes.md").write_text(
        "# Milestones\n" + "Launch the search index after review. " * 20 +
        "\n# Private\nOther research. "
    )
    (vault / "Roadmap.md").write_text("# Review\n" + "Schedule a verification checkpoint. " * 12)
    cfg = Config(cwd=tmp_path, vault=vault, obsidian_enabled=True, quota_path=None,
                 index_path=tmp_path / "index.sqlite", sessions_dir=tmp_path / "sessions")
    fakes = {agent: FakeAgent(agent) for agent in AgentId}
    return Code772App(cfg, adapters=fakes), fakes


async def until(pilot, predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await pilot.pause(0.01)


async def submit(pilot, text):
    app = pilot.app
    prompt = app.query_one(PromptArea)
    prompt.focus()
    prompt.load_text(text)
    app.screen.set_focus(prompt)
    await pilot.press("enter")
    await pilot.pause()


def transcript(app):
    return [bubble.message.content for bubble in app.chat.query(MessageBubble)]


@pytest.mark.asyncio
async def test_preset_buttons_hotkeys_manual_roles_and_slash_settings(cockpit):
    app, _ = cockpit
    async with app.run_test(size=(148, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        assert await pilot.click("#preset-opus")
        assert app.config.thinker is AgentId.CLAUDE
        assert app.config.mode is Mode.AUTO
        assert not app.query_one("#worker-switch-claude", Switch).value
        assert await pilot.click("#thinker-codex")
        assert app.config.thinker is AgentId.CODEX
        assert await pilot.click("#worker-switch-claude")
        assert app.config.roles[AgentId.CLAUDE].worker
        assert await pilot.click("#worker-write-claude")
        assert app.config.roles[AgentId.CLAUDE].write
        await pilot.press("f2")
        assert app.config.thinker is AgentId.GEMINI
        await pilot.press("f4")
        assert app.config.thinker is AgentId.CODEX
        await pilot.press("f5")
        assert app.config.mode is Mode.SOLO and not app.config.enabled_workers()
        await submit(pilot, "/thinker neon")
        await submit(pilot, "/mode loop")
        await submit(pilot, "/worker claude on")
        await submit(pilot, "/worker claude ro")
        await submit(pilot, "/effort claude max")
        assert app.config.mode is Mode.LOOP
        assert app.config.roles[AgentId.CLAUDE].worker and not app.config.roles[AgentId.CLAUDE].write
        assert app.config.roles[AgentId.CLAUDE].effort == "max"
        assert "Neon" in app.header.plain and "Opus 5.5·max" in app.header.plain
        await submit(pilot, "/preset opus")
        assert app.query_one("#preset-opus", Button).has_class("active")
        assert app.config.thinker is AgentId.CLAUDE
        persisted = json.loads((app.config.cwd / "config" / "config.json").read_text())
        assert persisted["thinker"] == "claude"


@pytest.mark.asyncio
async def test_enter_multiline_stream_and_cross_model_handoff(cockpit):
    app, agents = cockpit
    async with app.run_test(size=(132, 36)) as pilot:
        await pilot.press("f5")
        await until(pilot, lambda: app.indexer is not None)
        prompt = app.query_one(PromptArea)
        await pilot.press("a", "shift+enter", "b", "ctrl+j", "c")
        assert prompt.text == "a\nb\nc"
        assert not app.session.messages
        await pilot.press("enter")
        await until(pilot, lambda: app.phase == "done" and not app.engine.running)
        await pilot.pause()
        assert prompt.text == ""
        assert app.session.messages[0].content == "a\nb\nc"
        reply = next(bubble for bubble in app.chat.query(MessageBubble) if bubble.message.role == "assistant")
        assert reply.has_class("agent-gemini")
        assert reply.rendered_text == "Streaming **Reply from gemini**"
        assert reply.reasoning_panel.display and reply.reasoning_panel.collapsed
        assert reply.tools_panel.display and reply.tools_panel.collapsed
        assert "returned content" in reply.message.tools
        await submit(pilot, "/thinker claude")
        await submit(pilot, "Follow up")
        await until(pilot, lambda: bool(agents[AgentId.CLAUDE].calls) and not app._busy)
        sent, options = agents[AgentId.CLAUDE].calls[0]
        assert options["session_id"] is None and "<handoff>" in sent
        assert any("Handoff loaded" in message for message in transcript(app))
        await submit(pilot, "/handoff")
        assert any("estimated tokens" in message for message in transcript(app))


@pytest.mark.asyncio
async def test_drawer_search_pins_completion_and_distillation(cockpit):
    app, agents = cockpit
    async with app.run_test(size=(150, 45)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        await pilot.press("ctrl+o")
        assert app.panel.has_class("open")
        search = app.panel.query_one("#vault-search", Input)
        search.value = "Roadmap#Rev"
        await pilot.pause()
        results = app.panel.query_one("#vault-results", OptionList)
        assert results.get_option_at_index(0).id == "Roadmap.md#Review"
        results.focus()
        results.highlighted = 0
        await pilot.press("enter")
        assert app.pins == ["Roadmap.md#Review"]
        pins = app.panel.query_one("#vault-pins", OptionList)
        pins.focus()
        pins.highlighted = 0
        await pilot.press("enter")
        assert app.pins == []
        results.focus()
        results.highlighted = 0
        await pilot.press("enter")
        await pilot.press("ctrl+o")
        assert not app.panel.has_class("open")
        prompt = app.query_one(PromptArea)
        text = 'Consider @"Project Notes#Mile'
        prompt.load_text(text)
        prompt.move_cursor((0, len(text)))
        await pilot.press("tab")
        assert prompt.text == 'Consider @"Project Notes.md#Milestones" '
        assert app.focused is prompt
        await pilot.press("enter")
        await until(pilot, lambda: bool(agents[AgentId.GEMINI].calls) and not app._busy)
        sent = agents[AgentId.GEMINI].calls[0][0]
        assert "Launch the search index after review" in sent
        assert "Schedule a verification checkpoint" in sent
        assert {item.heading for item in app.pack.items if item.tier == 2} == {"Milestones", "Review"}
        assert not app.pins and app.telemetry.turns == 1
        await pilot.press("ctrl+o")
        assert await pilot.click("#distill")
        await until(pilot, lambda: bool(list((app.vault.memory_dir / "40-Sessions").glob("*.md"))))
        await submit(pilot, "/remember decision Test convention | Use seeded input.")
        await until(pilot, lambda: (app.vault.memory_dir / "20-Decisions" / "Test convention.md").is_file())


@pytest.mark.asyncio
async def test_modals_vault_switch_and_session_resume(cockpit, tmp_path):
    app, agents = cockpit
    replacement = tmp_path / "replacement vault"
    replacement.mkdir()
    (replacement / "Only.md").write_text("Replacement content for testing.")
    async with app.run_test(size=(120, 35)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        await submit(pilot, "/vault")
        assert isinstance(app.screen, VaultModal)
        app.screen.query_one(Input).value = str(replacement)
        await pilot.press("enter")
        await until(pilot, lambda: app.vault.path == replacement)
        assert app.indexer.note_paths() == ["Only.md"]
        await submit(pilot, "First saved chat")
        await until(pilot, lambda: bool(agents[AgentId.GEMINI].calls) and not app._busy)
        session_id = app.session.id
        await submit(pilot, "/clear")
        assert app.session.id != session_id and not app.session.messages and not transcript(app)
        await pilot.press("ctrl+s")
        assert isinstance(app.screen, SessionsModal)
        listing = app.screen.query_one(OptionList)
        assert listing.get_option_at_index(0).id == session_id
        await pilot.press("enter")
        await until(pilot, lambda: app.session.id == session_id and len(transcript(app)) == 2)
        await submit(pilot, "/help")
        assert isinstance(app.screen, HelpModal)
        await pilot.press("escape")
        assert not isinstance(app.screen, HelpModal)


@pytest.mark.asyncio
async def test_auto_task_cards_topology_and_cancel(cockpit):
    app, agents = cockpit
    thinker, worker = agents[AgentId.GEMINI], agents[AgentId.CODEX]
    thinker.response = '\n```dispatch\n{"tasks":[{"id":"check","agent":"codex","prompt":"Check foo"}]}\n```'
    worker.block = True
    async with app.run_test(size=(140, 40)) as pilot:
        await submit(pilot, "Orchestrate the task")
        await until(pilot, lambda: worker.started.is_set() and bool(app.chat.query(TaskCard)))
        assert app.phase == "dispatching"
        card = app.chat.query_one(TaskCard)
        assert card.has_class("status-running")
        assert "gpt-6.2-sol" in card.title and card.collapsed
        assert "check running" in app.graph.plain
        assert await pilot.click("#cancel")
        await until(pilot, lambda: not app._busy)
        assert worker.closed.is_set()
        assert card.worker_task.status is TaskStatus.CANCELLED and card.has_class("status-cancelled")
        assert app.phase == "cancelled" and len(thinker.calls) == 1
        await pilot.press("f5")
        thinker.response = "Recovered"
        await submit(pilot, "Can send after cancelling")
        await until(pilot, lambda: len(thinker.calls) == 2 and not app._busy)
        assert app.session.messages[-1].content == "Streaming Recovered"


@pytest.mark.asyncio
async def test_cancel_hotkey_and_compact_layout(cockpit):
    app, agents = cockpit
    thinker = agents[AgentId.GEMINI]
    thinker.block = True
    async with app.run_test(size=(60, 23)) as pilot:
        assert not app.roster.display
        await pilot.press("ctrl+r")
        assert app.roster.display
        await pilot.press("ctrl+o")
        assert app.panel.has_class("-overlay") and app.panel.has_class("open")
        assert not app.roster.display
        await pilot.press("ctrl+o", "f5")
        await submit(pilot, "Cancel me by keyboard")
        await until(pilot, lambda: thinker.started.is_set())
        await pilot.press("ctrl+c")
        await until(pilot, lambda: thinker.closed.is_set() and not app._busy)
        assert app.phase == "cancelled"


def test_cli_init_doctor_and_wezterm_argument_forwarding(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: Config(cwd=tmp_path, quota_path=None))
    monkeypatch.setattr(cli, "resolve_binary", lambda binary: f"/mock/{binary}")
    monkeypatch.setattr(cli, "find_wezterm", lambda: "/mock/WezTerm with spaces")
    vault = tmp_path / "vault with spaces"
    vault.mkdir()
    assert cli.main(["init-vault", "--vault", str(vault)]) == 0
    assert (vault / "_ai-memory" / "00-INDEX.md").exists()
    assert cli.main(["--vault", str(vault), "doctor"]) == 0
    assert "SQLite FTS5: available" in capsys.readouterr().out
    received = []

    def run(argv, *, check):
        received.extend(argv)
        assert not check
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["--wezterm", "--vault", str(vault), "--thinker", "opus", "--mode", "solo"]) == 0
    assert received == [
        "/mock/WezTerm with spaces", "start", "--cwd", str(tmp_path), "--",
        sys.executable, "-m", "code772", "--cwd", str(tmp_path), "--vault", str(vault),
        "--thinker", "claude", "--mode", "solo",
    ]


@pytest.mark.asyncio
async def test_auto_stream_renders_before_worker_completion_and_synthesizes(cockpit):
    app, agents = cockpit
    thinker = agents[AgentId.GEMINI]
    worker = agents[AgentId.CLAUDE]
    thinker.response = '\n```dispatch\n{"tasks":[{"id":"verify","agent":"claude","prompt":"Review plan"}]}\n```'
    worker.block = True
    async with app.run_test(size=(140, 40)) as pilot:
        await submit(pilot, "Review the plan")
        await until(pilot, lambda: bool(app.chat.query(TaskCard)) and worker.started.is_set())
        card = app.chat.query_one(TaskCard)
        await until(pilot, lambda: str(card.output.content) == "Streaming ")
        assert card.has_class("status-running")
        thinker.response = "Synthesized result"
        worker.release.set()
        await until(pilot, lambda: not app._busy)
        assert card.has_class("status-done") and card.worker_task.elapsed > 0
        assert "Worker results:" in thinker.calls[1][0]
        assert thinker.calls[1][1]["session_id"] == "gemini-test"
        assert "Streaming Synthesized result" in transcript(app)
        assert app.store.load(app.session.id).messages[-1].tasks[0].elapsed > 0


@pytest.mark.asyncio
async def test_unavailable_vault_chat_and_mem_command(cockpit):
    app, agents = cockpit
    async with app.run_test(size=(135, 36)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        await submit(pilot, "/vault missing directory")
        await until(pilot, lambda: app.vault.path.name == "missing directory")
        assert app.vault_status.label == "not found"
        await submit(pilot, "/mem notes")
        assert app.panel.has_class("open")
        assert app.panel.query_one("#vault-search", Input).value == "notes"
        await pilot.press("ctrl+o", "f5")
        await submit(pilot, "Respond with memory disconnected")
        await until(pilot, lambda: bool(agents[AgentId.GEMINI].calls) and not app._busy)
        assert app.session.messages[-1].role == "assistant"
        assert "<memory>" not in agents[AgentId.GEMINI].calls[0][0]
