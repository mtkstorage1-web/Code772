import asyncio
import json
import tomllib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from textual.app import App
from textual.widgets import Button

from test_tui import FakeAgent, submit, transcript, until

from code772 import cli
from code772.adapters import AgyAdapter, ClaudeAdapter, Codex2Adapter, CodexAdapter, ProcessRunner, default_adapters
from code772.adapters.agy import detect_blocking_agy_mcps
from code772.config import QUOTA_SCRIPT, Config, load_config
from code772.models import AgentId, ChatMessage, EventKind, Mode, SessionState, StreamEvent, TaskStatus, WorkerTask, models_for
from code772.orchestrator import Engine, EngineEvent, EngineEventKind
from code772.telemetry import QuotaInfo, read_cached_quota
from code772.ui import app as app_module
from code772.ui.widgets.chat_view import ChatView, MessageBubble
from code772.ui.widgets.composer import COMMANDS, parse_command


async def test_obsidian_disabled_by_default(tmp_path, monkeypatch):
    assert Config().obsidian_enabled is False
    assert Config.from_dict({"vault": str(tmp_path)}).obsidian_enabled is False
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Roadmap.md").write_text("# Roadmap\nPrivate vault content.")
    cfg = Config(cwd=tmp_path, vault=vault, quota_path=None, mode=Mode.SOLO, distill_memory=True,
                 index_path=tmp_path / "index.sqlite", sessions_dir=tmp_path / "sessions")
    thinker = FakeAgent(cfg.thinker)
    thinker.response += '\n```memory\n{"items": [{"kind": "fact", "title": "Test", "body": "Example"}]}\n```'
    app = app_module.Code772App(cfg, adapters={cfg.thinker: thinker}, persist_config=False)
    startup = Mock(side_effect=AssertionError("unexpected vault indexing"))
    monkeypatch.setattr(app, "_start_vault", startup)
    notify = Mock()
    monkeypatch.setattr(app, "notify", notify)
    disabled = "Obsidian is disabled — run /obsidian on to enable."
    async with app.run_test(size=(140, 40)) as pilot:
        assert app.engine.vault is app.engine.retriever is app.indexer is None
        assert app.header.state.show_obsidian is False
        assert app.header.state.vault_label == ""
        assert "Obsidian" not in app.header.plain and "saved" not in app.header.plain
        await pilot.press("ctrl+o")
        assert any(call.args[0] == disabled for call in notify.call_args_list)
        for command in ("/mem Roadmap", "/vault elsewhere", "/remember a fact", "/handoff save"):
            await submit(pilot, command)
            await until(pilot, lambda: transcript(app)[-1:] == [disabled])
        assert transcript(app).count(disabled) == 4
        assert not app.panel.has_class("open")
        app.session.messages.append(ChatMessage("assistant", "Previous reply"))
        await submit(pilot, "Summarize @Roadmap")
        await until(pilot, lambda: bool(thinker.calls) and not app._busy)
        assert "Private vault content." not in thinker.calls[0][0]
        assert app.pack.empty
    startup.assert_not_called()
    assert list(vault.iterdir()) == [vault / "Roadmap.md"]
    assert not list(tmp_path.glob("index*.sqlite"))


async def test_obsidian_commands_connect_and_disconnect_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE772_CONFIG_DIR", str(tmp_path / "config"))
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Roadmap.md").write_text("# Roadmap\nPlan the launch.")
    cfg = Config(cwd=tmp_path, vault=vault, quota_path=None,
                 index_path=tmp_path / "index.sqlite", sessions_dir=tmp_path / "sessions")
    app = app_module.Code772App(cfg)
    assert "/obsidian [on|off]" in COMMANDS["/obsidian"]
    async with app.run_test(size=(140, 40)) as pilot:
        await submit(pilot, "/obsidian on")
        await until(pilot, lambda: app.indexer is not None)
        assert cfg.obsidian_enabled and load_config().obsidian_enabled
        assert app.engine.vault is app.vault and app.vault.path == vault
        assert app.engine.retriever.indexer is app.indexer
        assert "Roadmap.md" in app.note_matches("Road")
        assert "Obsidian" in app.header.plain
        await pilot.press("ctrl+o")
        assert app.panel.has_class("open")
        await submit(pilot, "/obsidian off")
        assert cfg.obsidian_enabled is False
        assert load_config().obsidian_enabled is False
        assert app.vault is app.engine.vault is app.engine.retriever is app.indexer is None
        assert not app._indexing and not app.panel.has_class("open")
        assert not app.note_matches("Road")
        assert app.header.state.show_obsidian is False
        assert "Obsidian" not in app.header.plain and "saved" not in app.header.plain


def test_cached_quota_reads_local_files_and_skips_bad_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", Mock(side_effect=AssertionError("unexpected spawn")))
    claude, codex, agy = (tmp_path / f"{name}.json" for name in ("claude", "codex", "agy"))
    claude.write_text('{"rate_limits":{"five_hour":{"used_percentage":21.5}}}')
    codex.write_text('{"d":{"h5":0}}')
    agy.write_text('{"d":{"h5":63}}')
    assert read_cached_quota(claude, codex, agy).providers == {
        "claude": {"h5": 21.5}, "codex": {"h5": 0}, "agy": {"h5": 63},
    }
    claude.write_text('{"rate_limits":[]}')
    codex.write_text("{broken")
    assert read_cached_quota(claude, codex, agy).summary() == "Neon 63%"
    agy.unlink()
    assert read_cached_quota(claude, codex, agy).summary() == ""


def test_cached_codex2_quota(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cache = tmp_path / ".cache" / "agent-widget"
    cache.mkdir(parents=True)
    (cache / "codex2.json").write_text('{"d":{"h5":42}}')
    missing = tmp_path / "missing.json"
    info = read_cached_quota(missing, missing, missing)
    assert info.providers == {"codex2": {"h5": 42}}
    assert info.summary() == "Codex2 42%"


def test_codex2_config_and_legacy_session(tmp_path):
    for alias in ("codex2", "gpt2", "sol2", "x2", "codex-2", "account2"):
        assert AgentId.parse(alias) is AgentId.CODEX2

    cfg = Config.from_dict({"thinker": "codex2", "codex_account": 2, "vault": str(tmp_path / "vault")})
    assert "codex_account" not in cfg.to_dict()
    assert load_config(cfg.save(tmp_path / "config.json")).thinker is AgentId.CODEX2
    legacy = SessionState.from_dict({"codex_account": 2, "agent_sessions": {"codex": "secondary"}})
    assert legacy.agent_sessions == {"codex2": "secondary"}


def test_codex2_uses_its_own_home_and_model_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    primary_home = tmp_path / "primary"
    monkeypatch.setenv("CODEX_HOME", str(primary_home))
    monkeypatch.setenv("CODE772_TEST_ENV", "inherited")
    secondary_home = tmp_path / ".codex-account2"
    primary_home.mkdir()
    secondary_home.mkdir()
    (primary_home / "config.toml").write_text('[mcp_servers.primary]\ncommand = "uvx"\n')
    (secondary_home / "config.toml").write_text('[mcp_servers.secondary]\ncommand = "uvx"\n')
    adapters = default_adapters()
    assert isinstance(adapters[AgentId.CODEX2], Codex2Adapter)
    assert adapters[AgentId.CODEX].codex_home is None
    adapter = adapters[AgentId.CODEX2]
    assert adapter._env()["CODEX_HOME"] == str(secondary_home)
    assert adapter._env()["CODE772_TEST_ENV"] == "inherited"
    events = adapter.new_parser().handle({"type": "thread.started", "thread_id": "secondary"})
    assert events == [StreamEvent(EventKind.SESSION, AgentId.CODEX2, "secondary")]
    argv = adapter.build_argv("hello", cwd=tmp_path, write=False, effort="low")
    servers = tomllib.loads(next(arg for arg in argv if arg.startswith("mcp_servers=")))["mcp_servers"]
    assert servers["secondary"] == {"enabled": False}
    assert "primary" not in servers

    assert any(spec.id == "gpt-6.2-sol" for spec in models_for(AgentId.CODEX2))
    for home, slug in ((primary_home, "primary-model"), (secondary_home, "secondary-model")):
        (home / "models_cache.json").write_text(json.dumps({
            "models": [{"slug": slug, "supported_reasoning_levels": ["low", "high"]}],
        }))
    assert [spec.id for spec in models_for(AgentId.CODEX)] == ["primary-model"]
    assert [spec.id for spec in models_for(AgentId.CODEX2)] == ["secondary-model"]


def test_cli_accepts_codex2_thinker(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: Config(cwd=tmp_path))
    launch = Mock(return_value=SimpleNamespace(run=Mock(), return_code=0))
    monkeypatch.setattr(app_module, "Code772App", launch)
    assert cli.main(["--thinker", "codex2"]) == 0
    assert launch.call_args.args[0].thinker is AgentId.CODEX2


@pytest.mark.asyncio
async def test_codex2_roster_and_commands(tmp_path):
    cfg = Config(cwd=tmp_path, sessions_dir=tmp_path / "sessions")
    app = app_module.Code772App(cfg, persist_config=False)
    async with app.run_test(size=(100, 45)) as pilot:
        assert app.roster.region.width == 30
        visible = app.roster.scrollable_content_region
        for agent in AgentId:
            button = app.query_one(f"#thinker-{agent}", Button)
            assert visible.x <= button.region.x < button.region.right <= visible.right
            assert button.content_region.width >= len(agent.info.short) + 2
        assert app.query_one("#worker-card-codex2").agent is AgentId.CODEX2
        assert await pilot.click("#thinker-codex2")
        assert cfg.thinker is AgentId.CODEX2

        await submit(pilot, "/thinker codex")
        assert cfg.thinker is AgentId.CODEX
        await submit(pilot, "/thinker codex2")
        assert cfg.thinker is AgentId.CODEX2
        await submit(pilot, "/worker codex2")
        assert cfg.roles[AgentId.CODEX2].worker
        await submit(pilot, "/model codex2")
        assert app.screen.query("OptionList")
        await pilot.press("escape")
        await submit(pilot, "/model codex2 custom-secondary")
        await submit(pilot, "/effort codex2 high")
        assert cfg.roles[AgentId.CODEX2].model_id == "custom-secondary"
        assert cfg.roles[AgentId.CODEX2].effective_effort == "high"
        await submit(pilot, "/effort codex2")
        assert cfg.roles[AgentId.CODEX2].effective_effort == "xhigh"
        assert cfg.roles[AgentId.CODEX].model_id != "custom-secondary"


@pytest.mark.asyncio
async def test_codex2_thread_and_parallel_workers(tmp_path):
    primary, secondary = AgentId.CODEX, AgentId.CODEX2
    agents = {agent: FakeAgent(agent) for agent in (primary, secondary)}
    cfg = Config(cwd=tmp_path, thinker=secondary, mode=Mode.SOLO)
    cfg.toggle_worker(secondary, True)
    engine = Engine(cfg, agents)
    session = SessionState(agent_sessions={"codex": "primary-thread"})
    await engine.run_turn(session, "First turn")
    await engine.run_turn(session, "Follow-up")
    assert agents[secondary].calls[-1][1]["session_id"] == "codex2-test"
    expected_sessions = {"codex": "primary-thread", f"codex2:{cfg.thinker_role.model}": "codex2-test"}
    assert session.agent_sessions == expected_sessions

    for adapter in agents.values():
        adapter.started.clear()
        adapter.block = True
    tasks = [WorkerTask(str(agent), agent, "Review") for agent in agents]
    async with asyncio.timeout(3):
        async with asyncio.TaskGroup() as group:
            group.create_task(engine.run_plan(tasks, session=session))
            await asyncio.gather(*(adapter.started.wait() for adapter in agents.values()))
            for adapter in agents.values():
                adapter.release.set()
    assert all(task.status is TaskStatus.DONE for task in tasks)
    assert all(adapter.calls[-1][1]["session_id"] is None for adapter in agents.values())
    assert session.agent_sessions == expected_sessions


@pytest.mark.asyncio
async def test_app_quota_spawns_only_for_custom_script(tmp_path, monkeypatch):
    cached = Mock(return_value=QuotaInfo(providers={"agy": {"h5": 12}}))
    scripted = AsyncMock(return_value=QuotaInfo(providers={"codex": {"h5": 23}}))
    monkeypatch.setattr(app_module, "read_cached_quota", cached)
    monkeypatch.setattr(app_module, "read_quota", scripted)
    app = SimpleNamespace(config=Config(), _update_header=Mock())
    for path in (None, QUOTA_SCRIPT):
        app.config.quota_path = path
        await app_module.Code772App._read_quota(app)
        assert app.quota == "Neon 12%"
    assert cached.call_count == 2
    scripted.assert_not_awaited()
    app.config.quota_path = tmp_path / "custom.py"
    await app_module.Code772App._read_quota(app)
    scripted.assert_awaited_once_with(app.config.quota_path)
    assert app.quota == "Codex 23%"


@pytest.mark.parametrize("session_id", [None, "existing-thread"])
def test_adapter_mcp_options(tmp_path, session_id):
    options = dict(cwd=tmp_path, write=False, effort="low", session_id=session_id)
    strict = ClaudeAdapter().build_argv("hello", **options)
    assert "--strict-mcp-config" in strict
    assert json.loads(strict[strict.index("--mcp-config") + 1]) == {"mcpServers": {}}
    assert "--strict-mcp-config" not in ClaudeAdapter(allow_mcp=True).build_argv("hello", **options)
    assert "--strict-mcp-config" in ClaudeAdapter(allow_mcp=True).build_argv("hello", allow_mcp=False, **options)

    codex_home = tmp_path / "codex"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text('[mcp_servers.user]\ncommand = "uvx"\n')
    project_config = tmp_path / ".codex"
    project_config.mkdir()
    (project_config / "config.toml").write_text('[mcp_servers.project]\nurl = "https://example.invalid"\n')
    codex = CodexAdapter(allow_mcp=False, env={"CODEX_HOME": str(codex_home)})
    argv = codex.build_argv("hello", **options)
    assert argv[argv.index("--disable") + 1] == "plugins"
    override = next(arg for arg in argv if arg.startswith("mcp_servers="))
    servers = tomllib.loads(override)["mcp_servers"]
    assert servers["user"] == {"enabled": False}
    assert servers["project"]["enabled"] is False
    assert "--disable" not in codex.build_argv("hello", allow_mcp=True, **options)
    assert "--disable" not in CodexAdapter().build_argv("hello", **options)
    if session_id:
        assert argv[argv.index("resume") + 1] == session_id


@pytest.mark.asyncio
async def test_mcp_slash_command_persists_and_updates_live_adapters(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE772_CONFIG_DIR", str(tmp_path / "config"))
    vault = tmp_path / "vault"
    vault.mkdir()
    cfg = Config(cwd=tmp_path, vault=vault, index_path=tmp_path / "index.sqlite",
                 sessions_dir=tmp_path / "sessions")
    app = app_module.Code772App(cfg)
    assert parse_command("/mcp on") == ("/mcp", "on")
    assert "/mcp [on|off]" in COMMANDS["/mcp"]
    async with app.run_test() as pilot:
        for value, expected in (("on", True), ("off", False), ("", True)):
            app.composer.prompt.load_text(f"/mcp {value}".strip())
            await pilot.press("enter")
            assert cfg.allow_mcp is expected
            assert load_config().allow_mcp is expected
            for agent in (AgentId.CLAUDE, AgentId.CODEX, AgentId.CODEX2):
                assert app.engine.adapters[agent].allow_mcp is expected
        assert not await app._command("/mcp", "invalid")
        assert cfg.allow_mcp is True


@pytest.mark.asyncio
async def test_agy_mcp_detection_warns_in_doctor_and_at_startup(tmp_path, monkeypatch, capsys):
    path = tmp_path / "mcp_config.json"
    assert detect_blocking_agy_mcps(path) == []
    path.write_text(json.dumps({"mcpServers": {
        "xcode": {"command": "xcrun"}, "blender": {"disabled": False},
        "other": {"url": "https://example.invalid"}, "disabled": {"disabled": True},
        "invalid": [],
    }}))
    assert detect_blocking_agy_mcps(path) == ["blender", "other", "xcode"]
    cfg = Config(cwd=tmp_path, vault=tmp_path / "vault", index_path=tmp_path / "index.sqlite",
                 sessions_dir=tmp_path / "sessions")
    cfg.vault.mkdir()
    monkeypatch.setattr(cli, "detect_blocking_agy_mcps", lambda: detect_blocking_agy_mcps(path))
    cli._doctor(cfg)
    output = capsys.readouterr().out
    assert "Agy MCP servers may delay startup" in output
    assert all(f"agy mcp disable {name}" in output for name in ("xcode", "blender", "other"))
    monkeypatch.setattr(app_module, "detect_blocking_agy_mcps", lambda: detect_blocking_agy_mcps(path))
    app = app_module.Code772App(cfg, persist_config=False)
    notify = Mock()
    monkeypatch.setattr(app, "notify", notify)
    async with app.run_test():
        assert any("agy mcp disable xcode && agy mcp disable blender" in call.args[0]
                   for call in notify.call_args_list)


@pytest.mark.parametrize("session_id", [None, "existing-conversation"])
def test_agy_headless_read_only_keeps_sandbox_when_resuming(tmp_path, session_id):
    argv = AgyAdapter().build_argv(
        "hello", cwd=tmp_path, write=False, effort="low", session_id=session_id,
    )
    assert argv[argv.index("--mode") + 1] == "plan"
    assert "--sandbox" in argv
    assert "--dangerously-skip-permissions" in argv
    if session_id:
        assert argv[argv.index("--conversation") + 1] == session_id


def test_agy_browser_fallback_preserves_explicit_settings(monkeypatch):
    monkeypatch.delenv("BROWSER", raising=False)
    assert AgyAdapter()._env()["BROWSER"] == "/usr/bin/false"
    monkeypatch.setenv("BROWSER", "existing")
    assert AgyAdapter()._env()["BROWSER"] == "existing"
    assert AgyAdapter(env={"BROWSER": "custom"})._env()["BROWSER"] == "custom"


def test_stall_hint_appears_only_before_text_or_tools():
    clock = Mock(return_value=0.0)
    bubble = MessageBubble(ChatMessage(role="assistant", content=""), live=True, clock=clock)
    clock.return_value = 24.9
    assert "Thinking…" in bubble.status_text()
    clock.return_value = 25.0
    assert "Still waiting… · 25.0s (network or MCP startup · Ctrl+C to cancel)" in bubble.status_text()
    bubble.add_stream(StreamEvent(kind=EventKind.TOOL_CALL, agent=AgentId.CODEX, text="Read"))
    assert "Running Read…" in bubble.status_text()
    bubble.add_stream(StreamEvent(kind=EventKind.TOOL_RESULT, agent=AgentId.CODEX, text="done"))
    assert "Still waiting" not in bubble.status_text()
    answered = MessageBubble(ChatMessage(role="assistant", content="Answer"), live=True, clock=clock)
    clock.return_value = 60.0
    assert "Still waiting" not in answered.status_text()


class ChatTestApp(App):
    def compose(self):
        yield ChatView()


@pytest.mark.parametrize("result, final_text, engine_error, expected, collapsed", [
    ("error: command denied", "", "", "_No final reply — tool call returned an error (see Tool calls below)._", False),
    ("ok: README.md", "```memory\n[]\n```", "",
     "_Agent finished after tool calls without a final text reply (see Tool calls below)._", False),
    (None, "   ", "", "_Agent finished without a final text reply._", True),
    ("error: command denied", "The command was denied.", "", "The command was denied.", True),
    ("error: command denied", "", "Agent process failed", "", True),
])
async def test_message_end_empty_reply_notice(result, final_text, engine_error, expected, collapsed):
    app = ChatTestApp()
    agent = AgentId.GEMINI
    async with app.run_test():
        chat = app.query_one(ChatView)
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_START, stream_id="s", agent=agent))
        if result is not None:
            for kind, text in ((EventKind.TOOL_CALL, "shell ls"), (EventKind.TOOL_RESULT, result)):
                await chat.handle_event(EngineEvent(
                    EngineEventKind.STREAM, stream_id="s", stream=StreamEvent(kind, agent, text),
                ))
        if engine_error:
            await chat.handle_event(EngineEvent(EngineEventKind.ERROR, stream_id="s", text=engine_error))
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_END, stream_id="s", text=final_text))
        bubble = chat.streams["s"]
        assert bubble.rendered_text == expected
        assert bubble.tools_panel.collapsed is collapsed
        if not collapsed:
            assert bubble.tools_panel.display and result in str(bubble.tools.render())


async def test_message_end_dispatch_only_with_mounted_tasks():
    app = ChatTestApp()
    async with app.run_test():
        chat = app.query_one(ChatView)
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_START, stream_id="dispatch", agent=AgentId.GEMINI))
        task = WorkerTask(id="review", agent=AgentId.CODEX, prompt="Review changes")
        await chat.handle_event(EngineEvent(EngineEventKind.PLAN, tasks=[task]))
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_END, stream_id="dispatch"))
        assert chat.task_cards[task.id].is_mounted
        assert chat.streams["dispatch"].rendered_text == ""
        assert not chat.streams["dispatch"].live

        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_START, stream_id="synth", agent=AgentId.GEMINI))
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_END, stream_id="synth"))
        assert chat.streams["synth"].rendered_text == "_Agent finished without a final text reply._"


@pytest.mark.asyncio
async def test_stderr_tail_updates_before_eof():
    stderr = asyncio.StreamReader()
    runner = ProcessRunner()
    runner.proc = SimpleNamespace(stderr=stderr)
    drain = asyncio.create_task(runner._drain_stderr())
    try:
        stderr.feed_data(b"waiting\n\xc3")
        await asyncio.sleep(0)
        assert runner.stderr_text == "waiting\n"
        assert not drain.done()
        stderr.feed_data(b"\xa9")
    finally:
        stderr.feed_eof()
        await drain
    assert runner.stderr_text == "waiting\né"
