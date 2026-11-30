"""Exercise same-account scheduling at the engine and macOS bridge entry points."""

import asyncio
import importlib.util
from pathlib import Path

import pytest

from code772.config import Config
from code772.models import AgentId, EventKind, SessionState, StreamEvent, TaskStatus, WorkerTask
from code772.orchestrator import Engine, SessionStore

_SPEC = importlib.util.spec_from_file_location(
    "code772_macos_bridge", Path(__file__).resolve().parents[1] / "macos" / "bridge.py",
)
assert _SPEC and _SPEC.loader
bridge = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bridge)


class AccountAdapter:
    def __init__(self, agent, parallel_model=None, expected_workers=2):
        self.agent = agent
        self.parallel_model = parallel_model
        self.expected_workers = expected_workers
        self.calls = []
        self.running_workers = 0
        self.workers_overlapped = asyncio.Event()

    async def stream(self, prompt, *, model, effort, session_id, **options):
        self.calls.append((model, effort, session_id, prompt))
        call_number = len(self.calls)
        if model == self.parallel_model:
            self.running_workers += 1
            if self.running_workers == self.expected_workers:
                self.workers_overlapped.set()
            try:
                await asyncio.wait_for(self.workers_overlapped.wait(), timeout=2)
            finally:
                self.running_workers -= 1
        yield StreamEvent(EventKind.TEXT, self.agent, f"result-{call_number}")
        yield StreamEvent(EventKind.SESSION, self.agent, f"session-{call_number}")


@pytest.mark.asyncio
async def test_engine_gemini_workers_overlap_without_resuming_shared_session(tmp_path):
    agent = AgentId.GEMINI
    config = Config(cwd=tmp_path)
    adapter = AccountAdapter(agent, "gemini-4-hydrogen-low")
    engine = Engine(config, {agent: adapter})
    role = config.roles[agent].to_dict()
    session = SessionState(agent_sessions={"gemini:gemini-4-hydrogen-low": "prior-hydrogen"})

    await engine.run_agent(agent, "Plan", session=session, stream_id="thinker", write=False, resume=True)
    tasks = [
        WorkerTask(task_id, agent, f"Work on {task_id}", model="gemini-4-hydrogen", effort="low")
        for task_id in ("first", "second")
    ]
    await engine.run_plan(tasks, session=session)
    await engine.run_agent(agent, "Synthesize", session=session, stream_id="synthesis", write=False, resume=True)

    assert adapter.workers_overlapped.is_set()
    assert [call[:3] for call in adapter.calls] == [
        ("gemini-4-neon-xhigh", "xhigh", None),
        ("gemini-4-hydrogen-low", "low", None),
        ("gemini-4-hydrogen-low", "low", None),
        ("gemini-4-neon-xhigh", "xhigh", "session-1"),
    ]
    assert [task.status for task in tasks] == [TaskStatus.DONE, TaskStatus.DONE]
    assert {task.model_label for task in tasks} == {"Gemini 4 Hydrogen"}
    assert session.agent_sessions["gemini:gemini-4-hydrogen-low"] == "prior-hydrogen"
    assert config.roles[agent].to_dict() == role


@pytest.mark.asyncio
@pytest.mark.parametrize("use_saved_nodes", [True, False])
async def test_gemini_board_dispatches_two_hydrogen_nodes(tmp_path, use_saved_nodes):
    agent = AgentId.GEMINI
    config = Config(cwd=tmp_path, obsidian_enabled=False)
    adapter = AccountAdapter(agent, "gemini-4-hydrogen-medium")
    events = []
    ctrl = bridge.BridgeController(
        config, store=SessionStore(tmp_path / "sessions"),
        engine=Engine(config, {agent: adapter}), emit=events.append,
    )
    role = config.roles[agent].to_dict()
    nodes = [
        {"id": "lead", "agent": "agy", "role": "Thinker", "rank": 1,
         "model": "gemini-4-neon", "effort": "high", "prompt": "Make a plan"},
        {"id": "a", "agent": "gemini", "role": "Worker", "rank": 2, "depends_on": ["lead"],
         "model": "gemini-4-hydrogen", "effort": "medium", "prompt": "Handle A"},
        {"id": "b", "agent": "gemini", "role": "Worker", "rank": 2, "depends_on": ["lead"],
         "model": "gemini-4-hydrogen", "thinking": "medium", "prompt": "Handle B"},
    ]
    await ctrl.handle_command({"cmd": "sync_nodes", "board_nodes": nodes})
    ctrl.store.save(ctrl.session)
    await ctrl.handle_command({"cmd": "load_session", "id": ctrl.session.id})
    assert next(event for event in events if event["type"] == "session_loaded")["board_nodes"] == nodes

    command = {"cmd": "run_board"}
    if not use_saved_nodes:
        command["tasks"] = [
            {"id": node["id"], "prompt": node["prompt"],
             "thinking": "xhigh" if node["id"] == "lead" else "medium"}
            for node in nodes
        ]
    await ctrl.handle_command(command)
    await ctrl.active_turns[ctrl.session.id]

    assert adapter.workers_overlapped.is_set()
    lead_effort = "high" if use_saved_nodes else "xhigh"
    assert [call[:3] for call in adapter.calls] == [
        (f"gemini-4-neon-{lead_effort}", lead_effort, None),
        ("gemini-4-hydrogen-medium", "medium", None),
        ("gemini-4-hydrogen-medium", "medium", None),
    ]
    worker_prompts = [call[3] for call in adapter.calls[1:]]
    assert all("[Output from lead]:\nresult-1" in prompt for prompt in worker_prompts)
    assert any("Handle A" in prompt for prompt in worker_prompts)
    assert any("Handle B" in prompt for prompt in worker_prompts)
    assert {event["id"] for event in events if event["type"] == "task" and event["status"] == "done"} == {
        "lead", "a", "b",
    }
    assert config.roles[agent].to_dict() == role


@pytest.mark.asyncio
@pytest.mark.parametrize("with_thinker", [True, False], ids=["thinker-fan-out", "independent"])
async def test_board_workers_overlap_across_lines(tmp_path, with_thinker):
    agent = AgentId.GEMINI
    config = Config(cwd=tmp_path, obsidian_enabled=False)
    adapter = AccountAdapter(agent, "gemini-4-hydrogen-medium", expected_workers=3)
    events = []
    ctrl = bridge.BridgeController(
        config, store=SessionStore(tmp_path / "sessions"),
        engine=Engine(config, {agent: adapter}), emit=events.append,
    )
    workers = [
        {"id": f"worker-{rank}", "agent": "gemini", "rank": rank,
         "model": "gemini-4-hydrogen", "effort": "medium", "prompt": f"Handle line {rank}"}
        for rank in (2, 3, 4)
    ]
    nodes = []
    if with_thinker:
        nodes.append({"id": "lead", "agent": "gemini", "role": "Thinker", "rank": 1,
                      "model": "gemini-4-neon", "prompt": "Make a plan"})
        for worker in workers:
            worker["depends_on"] = ["lead"]
    nodes.extend(workers)

    await ctrl.handle_command({"cmd": "run_board", "tasks": nodes})
    await ctrl.active_turns[ctrl.session.id]

    assert adapter.workers_overlapped.is_set()
    worker_prompts = [prompt for model, _, _, prompt in adapter.calls if model == adapter.parallel_model]
    assert len(worker_prompts) == len(workers)
    if with_thinker:
        assert all("[Output from lead]:\nresult-1" in prompt for prompt in worker_prompts)
    assert {event["id"] for event in events if event["type"] == "task" and event["status"] == "done"} == {
        node["id"] for node in nodes
    }


@pytest.mark.asyncio
async def test_ranked_claude_thinkers_keep_opus_and_sonnet_overrides(tmp_path):
    agent = AgentId.CLAUDE
    config = Config(cwd=tmp_path, obsidian_enabled=False)
    adapter = AccountAdapter(agent)
    ctrl = bridge.BridgeController(
        config, store=SessionStore(tmp_path / "sessions"),
        engine=Engine(config, {agent: adapter}), emit=lambda event: None,
    )
    role = config.roles[agent].to_dict()
    await ctrl.handle_command({
        "cmd": "send", "text": "Review the design",
        "thinkers": [
            {"id": "lead", "agent": "claude", "rank": 1, "model": "claude-opus-5-5", "effort": "max"},
            {"id": "review", "agent": "claude", "rank": 2, "depends_on": ["lead"],
             "model": "claude-sonnet-5-5", "thinking": "low"},
        ],
    })
    await ctrl.active_turns[ctrl.session.id]

    assert [call[:3] for call in adapter.calls] == [
        ("claude-opus-5-5", "max", None),
        ("claude-sonnet-5-5", "low", None),
        ("claude-opus-5-5", "max", None),
    ]
    assert "[lead]:\nresult-1" in adapter.calls[1][3]
    assert "result-2" in adapter.calls[2][3]
    assert config.roles[agent].to_dict() == role
