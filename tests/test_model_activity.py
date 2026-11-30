"""Model selection and sidebar activity without invoking the AI CLIs."""

import asyncio
import json
import subprocess

import pytest
from textual import events
from textual.widgets import Button, OptionList

from code772 import cli
from code772.adapters.agy import AgyAdapter
from code772.adapters.claude import ClaudeAdapter
from code772.adapters.codex import CodexAdapter
from code772.config import Config, load_config
from code772.memory.retriever import ContextPack
from code772.models import AgentId, EventKind, Mode, RoleConfig, StreamEvent, TaskStatus, WorkerTask
from code772.models import CODEX_MODELS, load_codex_models, models_for
from code772.orchestrator.engine import EngineEvent, EngineEventKind
from code772.ui.modals import ModelModal
from code772.ui.widgets.chat_view import SPINNER, MessageBubble, TaskCard
from test_glass_ui import make_app, until


def test_model_catalogs_and_effort_rules(tmp_path):
    gemini, claude = AgentId.GEMINI, AgentId.CLAUDE
    assert [(m.id, m.default_effort) for m in models_for(gemini)] == [
        ("gemini-4-neon", "xhigh"), ("gemini-4-carbon", "high"), ("gemini-4-argon", "high"),
        ("gemini-4-hydrogen", "high"), ("gemini-3.8-flash", "medium"),
        ("gemini-pro-orchestrator-neon", ""), ("gemini-pro-orchestrator", ""),
        ("gemini-pro-orchestrator-argon", ""),
    ]
    assert [m.id for m in models_for(claude)] == ["claude-opus-5-5", "claude-sonnet-5-5", "fable"]
    assert all(m.fixed_effort and not m.efforts and not m.effort_suffix for m in models_for(gemini)[5:])
    legacy = RoleConfig.from_dict({"agent": "gemini", "effort": "medium"})
    assert legacy.model_id == "gemini-4-neon" and legacy.model == "gemini-4-neon-medium"

    cfg = Config(vault=tmp_path / "vault")
    assert cfg.cycle_model(gemini) == "gemini-4-carbon"
    role = cfg.roles[gemini]
    assert (role.model, role.display_model, role.short_model) == ("gemini-4-carbon-high", "Gemini 4 Carbon", "Carbon")
    with pytest.raises(ValueError, match="Choose from low, medium, high"):
        cfg.set_effort(gemini, "xhigh")
    assert cfg.cycle_effort(gemini) == "low"
    cfg.set_model(gemini, "gemini-4-argon")
    assert role.effort == "low"
    cfg.set_model(gemini, "gemini-pro-orchestrator-neon")
    assert role.model == "gemini-pro-orchestrator-neon" and cfg.cycle_effort(gemini) == ""
    with pytest.raises(ValueError, match="fixed thinking level"):
        cfg.set_effort(gemini, "low")
    cfg.set_model(gemini, "vendor/custom-model")
    assert role.model == "vendor/custom-model" and role.effort == "xhigh"
    assert cfg.cycle_model(gemini) == "gemini-4-neon"
    cfg.set_model(claude, "claude-sonnet-5-5")
    cfg.set_effort(claude, "max")
    path = cfg.save(tmp_path / "config.json")
    restored = load_config(path).roles[claude]
    assert (restored.model_id, restored.effort) == ("claude-sonnet-5-5", "max")


def test_codex_cache_loading_and_refresh(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    cache = tmp_path / ".codex" / "models_cache.json"
    cache.parent.mkdir()
    assert load_codex_models() == CODEX_MODELS
    assert len(CODEX_MODELS) == 12 and CODEX_MODELS[0].default_effort == "low"
    cache.write_text("{not JSON")
    assert load_codex_models() == CODEX_MODELS
    cache.write_text(json.dumps({"models": [
        None, {"slug": "broken"}, {"slug": "gpt-6.2-sol", "default_reasoning_level": "ultra",
        "supported_reasoning_levels": [{"effort": "ultra"}, {"effort": "high"}, {"effort": "unknown"}]},
        {"slug": "custom-fixed", "supported_reasoning_levels": []},
    ]}))
    specs = models_for(AgentId.CODEX)
    assert [spec.id for spec in specs] == ["gpt-6.2-sol", "custom-fixed"]
    assert specs[0].efforts == ("high", "ultra") and specs[0].default_effort == "ultra"
    cfg = Config()
    role = cfg.roles[AgentId.CODEX]
    assert role.effort == "ultra"
    assert cfg.cycle_effort(AgentId.CODEX) == "high"
    cfg.cycle_model(AgentId.CODEX)
    assert role.model == "custom-fixed" and role.effort == ""
    cache.write_text("[]")
    assert load_codex_models() == CODEX_MODELS


@pytest.mark.parametrize(("adapter", "flag", "model", "effort", "expected"), [
    (AgyAdapter(), "--model", "gemini-4-carbon-high", "high", ("--effort", "high")),
    (AgyAdapter(), "--model", "gemini-pro-orchestrator-neon", "", ()),
    (ClaudeAdapter(), "--model", "claude-sonnet-5-5", "max", ("--effort", "max")),
    (ClaudeAdapter(), "--model", "custom", "", ()),
    (CodexAdapter(), "-m", "gpt-6.2-astra", "ultra", ("-c", 'model_reasoning_effort="ultra"')),
    (CodexAdapter(), "-m", "custom", "", ()),
])
def test_model_argv_override(adapter, flag, model, effort, expected, tmp_path):
    argv = adapter.build_argv("prompt", model=model, effort=effort, cwd=tmp_path, write=False,
                              session_id="existing")
    assert argv[argv.index(flag) + 1] == model
    if expected:
        index = argv.index(expected[0])
        assert tuple(argv[index:index + 2]) == expected
    else:
        assert "--effort" not in argv and "-c" not in argv


def test_cli_model_forwarding(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: Config(cwd=tmp_path, vault=tmp_path / "vault"))
    monkeypatch.setattr(cli, "find_wezterm", lambda: "/mock/wezterm")
    received = []
    def run(argv, *, check):
        received.extend(argv)
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["--wezterm", "--model", "fable", "--thinker", "claude"]) == 0
    assert received[-2:] == ["--model", "fable"]


async def test_model_picker_completion_and_live_header(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    async with app.run_test(size=(160, 45)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        assert await pilot.click("#thinker-model")
        assert isinstance(app.screen, ModelModal)
        options = app.screen.query_one("#model-list", OptionList)
        assert options.option_count == 8
        assert "✓ Gemini 4 Neon" in options.get_option_at_index(0).prompt.plain
        assert "low / medium / high" in options.get_option_at_index(1).prompt.plain
        await pilot.press("down", "enter")
        await until(pilot, lambda: app.config.thinker_role.model_id == "gemini-4-carbon")
        assert "Gemini 4 Carbon" in app.header.plain
        assert "Carbon" in str(app.query_one("#thinker-model", Button).label)

        assert await pilot.click("#worker-model-claude")
        assert isinstance(app.screen, ModelModal) and app.screen.agent is AgentId.CLAUDE
        await pilot.press("escape")
        prompt = app.composer.prompt
        prompt.focus()
        prompt.load_text("/mod")
        prompt.move_cursor(prompt.document.end)
        await pilot.press("tab")
        assert prompt.text == "/model "
        prompt.load_text("/model claude claude-son")
        prompt.move_cursor(prompt.document.end)
        await pilot.press("tab")
        assert prompt.text == "/model claude claude-sonnet-5-5 "
        await pilot.press("enter")
        assert app.config.roles[AgentId.CLAUDE].model == "claude-sonnet-5-5"
        prompt.load_text("/model gemini-pro-orchestrator-neon")
        await pilot.press("enter")
        assert app.query_one("#thinker-effort", Button).disabled
        prompt.load_text("/mode solo")
        await pilot.press("enter")
        prompt.load_text("hello")
        await pilot.press("enter")
        await until(pilot, lambda: app.session.messages and not app._busy)
        adapter = app.engine.adapters[AgentId.GEMINI]
        assert adapter.calls[-1][1]["model"] == "gemini-pro-orchestrator-neon"
        assert adapter.calls[-1][1]["effort"] == ""
        assert any(b.message.model_label == "Orchestrator Neon" for b in app.chat.query(MessageBubble))
        assert app.session.messages[-1].model_label == "Orchestrator Neon"


@pytest.mark.parametrize(("size", "mode", "phases", "labels"), [
    ((160, 45), Mode.AUTO, ("packing", "thinking", "dispatching", "synthesizing"), ("Mem", "Think", "Work", "Synth")),
    ((100, 30), Mode.SOLO, ("packing", "thinking"), ("Mem", "Think")),
    ((100, 30), Mode.LOOP, ("packing", "spec", "round 1: building", "round 1: critiquing", "synthesizing"),
     ("Mem", "Spec", "Build", "Review", "Synth")),
])
async def test_activity_stepper_and_feed(tmp_path, monkeypatch, size, mode, phases, labels):
    gate = asyncio.Event()
    app = make_app(tmp_path, monkeypatch, gate)
    app.config.mode = mode
    app.config.set_model(AgentId.GEMINI, "gemini-4-carbon")
    app.config.set_model(AgentId.CLAUDE, "claude-sonnet-5-5")
    async with app.run_test(size=size) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        graph = app.graph
        assert app.screen.region.contains_region(app.composer.region)
        for index, phase in enumerate(phases):
            app.post_message(app.EngineUpdate(EngineEvent(EngineEventKind.PHASE, text=phase)))
            await until(pilot, lambda: graph.phase == phase)
            assert f"◉{labels[index]}" in graph.plain
            assert all(f"✓{label}" in graph.plain for label in labels[:index])
            assert all(f"○{label}" in graph.plain for label in labels[index + 1:])
        app.post_message(app.EngineUpdate(EngineEvent(EngineEventKind.PHASE, text="done")))
        await until(pilot, lambda: graph.phase == "done")
        assert all(f"✓{label}" in graph.plain for label in labels)

        task = WorkerTask("audit", AgentId.CLAUDE, "Audit", write=True, files=["main.py"],
                          status=TaskStatus.RUNNING, started_at=graph.phase_started,
                          model="claude-sonnet-5-5", model_label="Claude Sonnet 5.5", effort="medium")
        events = [
            EngineEvent(EngineEventKind.PACK, pack=ContextPack()),
            EngineEvent(EngineEventKind.PLAN, tasks=[task]),
            EngineEvent(EngineEventKind.STREAM, stream_id="task-audit",
                        stream=StreamEvent(EventKind.TOOL_CALL, AgentId.CLAUDE, "Read main.py", {"tool": "Read"})),
        ]
        for event in events:
            app.post_message(app.EngineUpdate(event))
        await until(pilot, lambda: any("Started Read" in line for line in graph.feed))
        assert "Obsidian context loaded" in graph.plain and "Dispatched 1 task" in graph.plain
        assert "Sonnet 5.5 · medium" in graph.plain and "🔒1" in graph.plain and "Read main.py" in graph.plain
        assert "Claude Sonnet 5.5" in app.chat.query_one(TaskCard).title
        frame = graph.frame
        graph.tick()
        assert graph.frame == frame + 1
        for event in [
            EngineEvent(EngineEventKind.STREAM, stream_id="task-audit",
                        stream=StreamEvent(EventKind.TOOL_RESULT, AgentId.CLAUDE, "ok")),
            EngineEvent(EngineEventKind.HANDOFF, data={"tokens": 42}),
            EngineEvent(EngineEventKind.MEMORY, text="Handoff note"),
        ]:
            app.post_message(app.EngineUpdate(event))
        await until(pilot, lambda: any("Memory saved" in line for line in graph.feed))
        assert len(graph.feed) == 4 and "Finished Read" in graph.plain and "Handoff loaded" in graph.plain
        assert "Obsidian context loaded" not in graph.plain

        # A real turn through the fake adapter drives the timer without manually ticking it.
        app.config.mode = Mode.SOLO
        prompt = app.composer.prompt
        prompt.focus()
        prompt.load_text("Think briefly")
        await pilot.press("enter")
        await until(pilot, lambda: graph.thinker_live and any("Started Read" in line for line in graph.feed))
        assert "◆ Carbon · high" in graph.plain and "thinking · " in graph.plain
        await pilot.pause()
        assert graph.region.y in range(app.roster.region.y, app.roster.region.bottom)
        frame = graph.frame
        await until(pilot, lambda: graph.frame > frame)
        gate.set()
        await until(pilot, lambda: not app._busy)
        assert not graph.thinker_live and graph.phase == "done"


@pytest.mark.parametrize(("base", "effort"), [("gemini-4-neon", "low"), ("gemini-4-carbon", "high")])
def test_explicit_gemini_variant_wins_over_stored_effort(tmp_path, base, effort):
    variant = f"{base}-{effort}"
    cfg = Config()
    assert cfg.set_model(AgentId.GEMINI, variant) == base
    role = cfg.thinker_role
    assert (role.model_id, role.effort, role.model) == (base, effort, variant)
    loaded = RoleConfig.from_dict({"agent": "gemini", "model_id": variant, "effort": "xhigh"})
    assert (loaded.model_id, loaded.effort, loaded.model) == (base, effort, variant)

    argv = AgyAdapter().build_argv("prompt", model=variant, effort="xhigh", cwd=tmp_path, write=False)
    assert argv[argv.index("--model") + 1] == variant
    assert argv[argv.index("--effort") + 1] == effort


def test_codex_home_takes_precedence(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    default = tmp_path / ".codex" / "models_cache.json"
    custom = tmp_path / "custom" / "models_cache.json"
    for cache in (default, custom):
        cache.parent.mkdir()
        cache.write_text(json.dumps({"models": [
            {"slug": cache.parent.name, "supported_reasoning_levels": ["high"]},
        ]}))
    monkeypatch.setenv("CODEX_HOME", str(custom.parent))
    assert [model.id for model in load_codex_models()] == ["custom"]
    assert [model.id for model in load_codex_models(default)] == [".codex"]
    monkeypatch.delenv("CODEX_HOME")
    assert [model.id for model in load_codex_models()] == [".codex"]


@pytest.mark.parametrize(("levels", "effective"), [(["low", "high"], "high"), ([], "")])
async def test_refreshed_effort_in_live_ui_and_launch(tmp_path, monkeypatch, levels, effective):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    cache = tmp_path / "models_cache.json"

    def write_catalog(efforts, default):
        cache.write_text(json.dumps({"models": [
            {"slug": "gpt-6.2-sol", "supported_reasoning_levels": efforts, "default_reasoning_level": default},
        ]}))

    write_catalog(["ultra", "high"], "ultra")
    app = make_app(tmp_path, monkeypatch)
    app.config.thinker = AgentId.CODEX
    async with app.run_test(size=(160, 45)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        thinker_effort = app.query_one("#thinker-effort", Button)
        worker_effort = app.query_one("#worker-effort-codex", Button)
        assert app.header.state.effort == "ultra"
        assert "ultra" in str(thinker_effort.label) and "ultra" in str(worker_effort.label)

        task = WorkerTask("refresh-worker", AgentId.CODEX, "Review")
        app.engine.authorize_plan([task])
        assert task.effort == "ultra"

        write_catalog(levels, "high")
        await until(pilot, lambda: app.header.state.effort == effective)
        assert app.config.thinker_role.effort == "ultra"
        assert app.config.thinker_effort == effective
        assert dict(app.header.state.workers)[AgentId.CODEX] == effective
        assert "ultra" not in app.header.plain
        assert f"◆ 6.2 Sol · {effective or 'fixed'}" in app.graph.plain
        for button in (thinker_effort, worker_effort):
            assert str(button.label) == (f"{effective} ⟳" if effective else "Fixed")
            assert button.disabled == (not effective)

        app.composer.prompt.load_text("/mode solo")
        await pilot.press("enter")
        app.composer.prompt.load_text("hello")
        await pilot.press("enter")
        await until(pilot, lambda: app.session.messages and not app._busy)
        _, options = app.engine.adapters[AgentId.CODEX].calls[-1]
        assert options["effort"] == effective

        await app.engine._execute(task, "Review", app.session, [])
        _, options = app.engine.adapters[AgentId.CODEX].calls[-1]
        assert options["effort"] == task.effort == effective
        await until(pilot, lambda: task.id in app.tasks)
        assert f"6.2 Sol · {effective or 'fixed'}" in app.graph.plain


async def test_loop_review_resets_and_synthesis_has_its_own_stage(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    app.config.mode = Mode.LOOP
    async with app.run_test(size=(100, 30)):
        graph = app.graph
        for phase in ("packing", "spec", "round 1: building", "round 1: critiquing", "round 2: building"):
            graph.set_phase(phase)
        assert "✓Spec" in graph.plain and "◉Build" in graph.plain
        assert "○Review" in graph.plain and "○Synth" in graph.plain
        graph.set_phase("round 2: critiquing")
        assert "◉Review" in graph.plain
        graph.set_phase("synthesizing")
        assert "✓Review" in graph.plain and "◉Synth" in graph.plain
        graph.set_phase("done")
        assert "✓Synth" in graph.plain


async def test_packing_animates_while_context_retrieval_waits(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    app.config.mode = Mode.SOLO
    entered, release = asyncio.Event(), asyncio.Event()

    async def build_pack(*args, **kwargs):
        entered.set()
        await release.wait()
        return ContextPack()

    monkeypatch.setattr(app.engine, "abuild_pack", build_pack)
    async with app.run_test(size=(100, 30)) as pilot:
        try:
            app.composer.prompt.load_text("Retrieve context")
            await pilot.press("enter")
            await until(pilot, lambda: entered.is_set() and app.graph.phase == "packing")
            graph = app.graph
            frame = graph.frame
            graph.phase_started -= 2
            await until(pilot, lambda: graph.frame > frame)
            assert f"{SPINNER[graph.frame % len(SPINNER)]} ◆" in graph.plain
            assert "packing · 2." in graph.plain
        finally:
            release.set()
        await until(pilot, lambda: not app._busy)
        assert app.graph.phase == "done"
        assert "done ·" not in app.graph.plain


async def test_roster_wheel_keeps_position_during_turn_activity(tmp_path, monkeypatch):
    gate = asyncio.Event()
    app = make_app(tmp_path, monkeypatch, gate)
    app.config.mode = Mode.SOLO
    async with app.run_test(size=(100, 30)) as pilot:
        try:
            app.composer.prompt.load_text("Hold the turn")
            await pilot.press("enter")
            await until(pilot, lambda: app.graph.thinker_live and bool(app.graph.feed))
            assert app.roster.region.contains(app.graph.region.x, app.graph.region.y)

            tasks = [WorkerTask(f"item-{i}", AgentId.CODEX, "Long plan") for i in range(25)]
            app.post_message(app.EngineUpdate(EngineEvent(EngineEventKind.PLAN, tasks=tasks)))
            await until(pilot, lambda: len(app.graph.tasks) == len(tasks))
            await pilot.pause()
            start = app.roster.scroll_y
            await pilot._post_mouse_events([events.MouseScrollDown], app.roster, offset=(3, 8), times=3)
            await until(pilot, lambda: app.roster.scroll_y > start)
            scrolled = app.roster.scroll_y

            app.post_message(app.EngineUpdate(EngineEvent(EngineEventKind.STATUS, text="Still working")))
            await until(pilot, lambda: "Still working" in app.graph.feed)
            await pilot.pause()
            assert app.roster.scroll_y == scrolled
        finally:
            gate.set()
        await until(pilot, lambda: not app._busy)
