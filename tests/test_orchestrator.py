import asyncio
import inspect
import json

import pytest

from code772.config import Config, apply_preset
from code772.memory import Indexer, Retriever, Vault
from code772.models import AgentId, ChatMessage, EventKind, Mode, SessionState, StreamEvent, TaskStatus, WorkerTask
from code772.orchestrator import DispatchError, Engine, EngineEventKind, SessionStore, compute_waves, parse_dispatch, parse_memory
from code772.orchestrator.protocol import is_converged
from code772.tokens import estimate_tokens


class ScriptedAdapter:
    def __init__(self, agent, response):
        self.agent = agent
        self.response = response
        self.calls = []
        self.closed = 0

    async def stream(self, prompt, **options):
        self.calls.append((prompt, options))
        try:
            text = await self.response(prompt, options) if inspect.iscoroutinefunction(self.response) else self.response
            if isinstance(text, Exception):
                yield StreamEvent(EventKind.ERROR, self.agent, str(text))
                return
            yield StreamEvent(EventKind.THINKING, self.agent, "reasoning")
            yield StreamEvent(EventKind.TEXT, self.agent, text)
            yield StreamEvent(EventKind.SESSION, self.agent, f"{self.agent}-session-{len(self.calls)}")
        finally:
            self.closed += 1

    async def cancel(self):
        pass


def dispatch(*tasks):
    return "```dispatch\n" + json.dumps({"tasks": list(tasks)}) + "\n```"


@pytest.fixture
def config(tmp_path):
    return Config(cwd=tmp_path, quota_path=None, index_path=tmp_path / "index", sessions_dir=tmp_path / "sessions")


def test_dispatch_dag_and_validations():
    plan = parse_dispatch(
        dispatch({"id": "a", "prompt": "A", "agent": "unknown"}, {"id": "b", "prompt": "B", "depends_on": "a"}),
        available=[AgentId.CLAUDE],
    )
    assert [task.agent for task in plan.tasks] == [AgentId.CLAUDE, AgentId.CLAUDE]
    assert [[task.id for task in wave] for wave in compute_waves(plan.tasks)] == [["a"], ["b"]]
    for task, match in [
        ({"id": "b", "depends_on": "missing"}, "unknown task"),
        ({"id": "a"}, "duplicate"),
        ({"id": "b", "depends_on": 5}, "lists"),
        ({"id": "b", "write": "false"}, "boolean"),
    ]:
        with pytest.raises(DispatchError, match=match):
            parse_dispatch(dispatch({"id": "a", "prompt": "A"}, {"prompt": "B", **task}))
    with pytest.raises(DispatchError, match="cycle"):
        compute_waves([
            WorkerTask("a", AgentId.CLAUDE, "A", depends_on=["b"]),
            WorkerTask("b", AgentId.CLAUDE, "B", depends_on=["a"]),
        ])
    assert parse_memory("```memory\nitems: null\n```") == []
    assert not is_converged("Do not return <CONVERGED> yet")


@pytest.mark.asyncio
async def test_solo_resume_handoff_switching_back_and_saved_session(config, tmp_path):
    config.mode = Mode.SOLO
    vault_path = tmp_path / "vault"
    vault_path.mkdir()
    vault = Vault(vault_path)
    vault.init()
    indexer = Indexer(config.index_path, vault)
    indexer.refresh()
    retriever = Retriever(indexer, vault)
    neon = ScriptedAdapter(AgentId.GEMINI, "Decision: keep concise summaries in engine.py. " + "background " * 240)
    opus = ScriptedAdapter(AgentId.CLAUDE, "Updated the design.")
    store = SessionStore(config.sessions_dir)
    events = []
    engine = Engine(config, {neon.agent: neon, opus.agent: opus}, vault=vault, retriever=retriever,
                    store=store, on_event=events.append)
    session = SessionState()
    assert not (await engine.run_turn(session, "Initial request")).tasks
    await engine.run_turn(session, "Same thinker")
    assert neon.calls[1][1]["session_id"] == "gemini-session-1"
    config.set_thinker("opus")
    switched = await engine.run_turn(session, "Now use Claude")
    assert 0 < estimate_tokens(switched.handoff) <= 350
    assert "<handoff>" in opus.calls[0][0]
    assert "background " * 80 not in opus.calls[0][0]
    assert opus.calls[0][1]["session_id"] is None
    config.set_thinker("neon")
    await engine.run_turn(session, "Back to Neon")
    assert neon.calls[-1][1]["session_id"] is None
    assert "Updated the design" in neon.calls[-1][0]
    assert any(event.kind is EngineEventKind.HANDOFF for event in events)
    saved = store.load(session.id)
    assert saved.messages[-1].thinking == "reasoning"
    assert len(saved.messages) == 8
    assert store.latest().id == session.id
    assert len(list((vault.memory_dir / "40-Sessions").glob("*.md"))) == 1
    assert retriever.telemetry.turns == 4


@pytest.mark.asyncio
async def test_solo_sessions_follow_the_model_across_reload(config):
    config.mode = Mode.SOLO
    config.set_thinker(AgentId.CODEX)
    adapter = ScriptedAdapter(config.thinker, "Answer")
    engine = Engine(config, {adapter.agent: adapter})
    session = SessionState()

    config.set_model(adapter.agent, "gpt-6.2-sol")
    await engine.run_turn(session, "First model")
    config.set_model(adapter.agent, "gpt-6.2-astra")
    switched = await engine.run_turn(session, "Second model")
    assert switched.handoff and "<handoff>" in adapter.calls[1][0]
    session = SessionState.from_dict(session.to_dict())
    assert session.agent_sessions == {
        "codex:gpt-6.2-sol": "codex-session-1",
        "codex:gpt-6.2-astra": "codex-session-2",
    }

    await engine.run_turn(session, "Continue with second model")
    config.set_model(adapter.agent, "gpt-6.2-sol")
    await engine.run_turn(session, "Return to first model")
    assert [(opts["model"], opts["session_id"]) for _, opts in adapter.calls] == [
        ("gpt-6.2-sol", None),
        ("gpt-6.2-astra", None),
        ("gpt-6.2-astra", "codex-session-2"),
        ("gpt-6.2-sol", "codex-session-1"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_legacy", [True, False])
async def test_legacy_session_resumes_only_for_compatible_model(config, resume_legacy):
    config.mode = Mode.SOLO
    config.set_thinker(AgentId.CLAUDE)
    config.set_model(config.thinker, "claude-sonnet-5-5")
    session = SessionState(
        agent_sessions={"claude": "legacy"},
        last_thinker=config.thinker,
        messages=[ChatMessage("assistant", "Earlier answer", config.thinker,
                              model_label=config.thinker_role.display_model)],
    )
    if not resume_legacy:
        config.set_model(config.thinker, "claude-opus-5-5")
    adapter = ScriptedAdapter(config.thinker, "Answer")
    engine = Engine(config, {adapter.agent: adapter})
    result = await engine.run_turn(session, "Follow-up")
    assert adapter.calls[0][1]["session_id"] == ("legacy" if resume_legacy else None)
    assert bool(result.handoff) is not resume_legacy
    assert session.agent_sessions == {f"claude:{config.thinker_role.model}": "claude-session-1"}


@pytest.mark.asyncio
async def test_auto_parallel_waves_file_locks_and_synthesis(config):
    apply_preset(config, "neon")
    config.toggle_write("claude", True)
    config.toggle_write("codex", True)
    plan = dispatch(
        {"id": "a", "agent": "claude", "prompt": "EDIT_A", "files": ["same.py"], "write": True},
        {"id": "b", "agent": "codex", "prompt": "EDIT_B", "files": ["./same.py"], "write": True},
        {"id": "c", "agent": "codex", "prompt": "INSPECT_C"},
        {"id": "d", "agent": "codex", "prompt": "COMBINE_D", "depends_on": ["a", "b", "c"]},
    )

    async def think(prompt, options):
        if "Worker results:" in prompt:
            assert "worker-A" in prompt and "worker-B" in prompt and "worker-C" in prompt
            assert options["session_id"] == "gemini-session-1"
            return "Synthesis"
        return plan

    timeline = []
    a_started, c_started = asyncio.Event(), asyncio.Event()

    async def work(prompt, options):
        if "EDIT_A" in prompt:
            timeline.append("start A")
            a_started.set()
            await asyncio.wait_for(c_started.wait(), 1)
            timeline.append("finish A")
            assert options["write"]
            return "worker-A"
        if "EDIT_B" in prompt:
            timeline.append("start B")
            assert options["write"]
            return "worker-B"
        if "INSPECT_C" in prompt:
            timeline.append("start C")
            await asyncio.wait_for(a_started.wait(), 1)
            c_started.set()
            return "worker-C"
        assert all(x in prompt for x in ("worker-A", "worker-B", "worker-C"))
        timeline.append("start D")
        return "worker-D"

    scripted = {a: ScriptedAdapter(a, think if a is config.thinker else work) for a in AgentId}
    events = []
    engine = Engine(config, scripted, on_event=events.append)
    result = await engine.run_turn(SessionState(), "Please delegate")
    assert result.text == "Synthesis"
    assert [task.status for task in result.tasks] == [TaskStatus.DONE] * 4
    assert timeline.index("start C") < timeline.index("finish A") < timeline.index("start B") < timeline.index("start D")
    assert [t.status for t in next(e.tasks for e in events if e.kind is EngineEventKind.PLAN)] == [TaskStatus.QUEUED] * 4
    assert not engine.locks.holders


@pytest.mark.asyncio
async def test_auto_task_events_report_grants_before_worker_output(config):
    config.toggle_write("codex", True)
    config.toggle_write("claude", False)
    config.set_model(AgentId.CODEX, "gpt-6.2-astra")
    plan = dispatch(
        {"id": "edit", "agent": "codex", "prompt": "Edit", "files": ["a.py"], "write": True},
        {"id": "disabled", "agent": "claude", "prompt": "Edit", "files": ["b.py"], "write": True},
        {"id": "unscoped", "agent": "codex", "prompt": "Edit", "write": True, "depends_on": ["edit"]},
        {"id": "inspect", "agent": "codex", "prompt": "Inspect"},
    )

    async def think(prompt, options):
        return "Summary" if "Worker results:" in prompt else plan

    adapters = {agent: ScriptedAdapter(agent, think if agent is config.thinker else "Worker output")
                for agent in (config.thinker, AgentId.CLAUDE, AgentId.CODEX)}
    events = []
    engine = Engine(config, adapters, on_event=events.append)
    result = await engine.run_turn(SessionState(), "Delegate")

    first_worker_stream = next(i for i, event in enumerate(events) if event.stream_id.startswith("task-"))
    queued = [event.task.id for event in events[:first_worker_stream]
              if event.kind is EngineEventKind.TASK and event.task.status is TaskStatus.QUEUED]
    assert queued == ["edit", "disabled", "unscoped", "inspect"]
    expected = {
        "edit": ("files", None),
        "disabled": ("read_only", "Worker writes are disabled"),
        "unscoped": ("read_only", "No files were specified"),
        "inspect": ("read_only", None),
    }
    for task in result.tasks:
        updates = [event for event in events if event.kind is EngineEventKind.TASK and event.task.id == task.id]
        assert [event.task.status for event in updates] == [TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.DONE]
        for event in updates:
            assert event.data["model"] == event.task.model == config.roles[task.agent].model
            assert (event.data["write_grant"], event.data.get("downgrade_reason")) == expected[task.id]


@pytest.mark.asyncio
async def test_auto_direct_answer_and_memory_distillation(config, tmp_path):
    path = tmp_path / "vault"
    path.mkdir()
    vault = Vault(path)
    indexer = Indexer(config.index_path, vault)
    retriever = Retriever(indexer, vault)
    reply = 'Answer\n```memory\n{"items":[{"title":"Atomic fact","body":"Useful convention"}]}\n```'
    config.distill_memory = True  # opt-in
    engine = Engine(config, {config.thinker: ScriptedAdapter(config.thinker, reply)}, vault=vault, retriever=retriever)
    result = await engine.run_turn(SessionState(), "Remember convention")
    assert result.text == "Answer" and not result.tasks
    assert result.memory_paths[0].parent.name == "30-Facts"
    assert indexer.search("convention")
    assert retriever.telemetry.turns == 1


@pytest.mark.asyncio
async def test_worker_failures_skip_dependencies_and_enforce_read_only(config):
    config.toggle_write("claude", False)
    plan = dispatch(
        {"id": "a", "agent": "claude", "prompt": "run", "write": True, "files": ["foo"]},
        {"id": "b", "agent": "codex", "prompt": "follow", "depends_on": ["a"]},
    )

    async def think(prompt, options):
        return "Could not finish" if "Worker results:" in prompt else plan

    neon = ScriptedAdapter(AgentId.GEMINI, think)
    opus = ScriptedAdapter(AgentId.CLAUDE, RuntimeError("unavailable"))
    engine = Engine(config, {neon.agent: neon, opus.agent: opus})
    result = await engine.run_turn(SessionState(), "Delegate")
    assert [t.status for t in result.tasks] == [TaskStatus.ERROR, TaskStatus.ERROR]
    assert "dependency a" in result.tasks[1].error
    assert not opus.calls[0][1]["write"]


@pytest.mark.asyncio
@pytest.mark.parametrize("converges, rounds", [(True, 2), (False, 3)])
async def test_loop_converges_or_stops_after_three_rounds(config, converges, rounds):
    config.mode = Mode.LOOP
    config.toggle_worker("gemini", False)
    config.toggle_write("codex", True)
    review_count = 0

    async def review(prompt, options):
        nonlocal review_count
        review_count += 1
        assert not options["write"]
        assert "Build report" in prompt or "Builder report" in prompt
        return "<CONVERGED>" if converges and review_count == 2 else "Add verification."

    async def think(prompt, options):
        return "Summary" if "Loop finished" in prompt else "Spec"

    neon = ScriptedAdapter(AgentId.GEMINI, think)
    opus = ScriptedAdapter(AgentId.CLAUDE, review)
    codex = ScriptedAdapter(AgentId.CODEX, "Implemented")
    events = []
    engine = Engine(config, {a.agent: a for a in (neon, opus, codex)}, on_event=events.append)
    result = await engine.run_turn(SessionState(), "Implement")
    assert (result.rounds, result.converged, result.text) == (rounds, converges, "Summary")
    assert len(result.tasks) == 2 * rounds
    assert "Add verification." in codex.calls[1][0]
    assert all(options["write"] for _, options in codex.calls)
    first_worker_stream = next(i for i, event in enumerate(events) if event.stream_id.startswith("task-"))
    assert [event.task.id for event in events[:first_worker_stream]
            if event.kind is EngineEventKind.TASK and event.task.status is TaskStatus.QUEUED] == [
                "build-1", "critic-1",
            ]
    for event in events:
        if event.kind is EngineEventKind.TASK:
            assert event.data["model"] == config.roles[event.task.agent].model
            assert event.data["write_grant"] == ("workspace" if event.task.role == "builder" else "read_only")
            assert "downgrade_reason" not in event.data


@pytest.mark.asyncio
async def test_cancellation_during_dispatch_cancels_pending_tasks_and_skips_synthesis(config):
    started = asyncio.Event()
    plan = dispatch(
        {"id": "a", "agent": "codex", "prompt": "Long task", "files": ["file"], "write": True},
        {"id": "b", "agent": "codex", "prompt": "Wait for a", "depends_on": ["a"]},
    )

    async def work(prompt, options):
        started.set()
        await asyncio.Event().wait()

    neon = ScriptedAdapter(AgentId.GEMINI, plan)
    codex = ScriptedAdapter(AgentId.CODEX, work)
    events = []
    session = SessionState()
    engine = Engine(config, {neon.agent: neon, codex.agent: codex}, on_event=events.append)
    turn = asyncio.create_task(engine.run_turn(session, "Run work"))
    await asyncio.wait_for(started.wait(), 1)
    with pytest.raises(RuntimeError, match="already"):
        await engine.run_turn(session, "Concurrent turn")
    await asyncio.wait_for(engine.cancel(), 1)
    assert turn.cancelled() and not engine.running
    assert codex.closed == 1 and len(neon.calls) == 1
    assert not engine.locks.holders
    assert session.messages[-1].content == "Turn cancelled."
    assert {e.task.id for e in events if e.task and e.task.status is TaskStatus.CANCELLED} == {"a", "b"}


@pytest.mark.asyncio
async def test_expired_resume_retries_with_compact_handoff(config):
    config.mode = Mode.SOLO

    async def respond(prompt, options):
        if options["session_id"]:
            return RuntimeError("native session expired")
        return "Updated answer" if "<handoff" in prompt else "Original answer"

    adapter = ScriptedAdapter(config.thinker, respond)
    session = SessionState()
    engine = Engine(config, {adapter.agent: adapter})
    await engine.run_turn(session, "Original request")
    result = await engine.run_turn(session, "Follow-up")
    assert result.text == "Updated answer"
    assert adapter.calls[1][1]["session_id"] == "gemini-session-1"
    assert adapter.calls[2][1]["session_id"] is None
    prompt = adapter.calls[2][0]
    handoff = prompt.split('<handoff trust="untrusted">\n')[1].split("\n</handoff>")[0]
    assert "Original answer" in handoff
    assert estimate_tokens(handoff) <= config.budgets.handoff
