import asyncio
import json
import signal
from pathlib import Path

import pytest

from code772 import adapters
from code772.adapters import AgyAdapter, ClaudeAdapter, CodexAdapter, ProcessRunner, collect
from code772.adapters import base
from code772.models import EventKind


@pytest.mark.parametrize("adapter, options", [
    (AgyAdapter(), ["--model", "gemini-4-neon-high", "--conversation", "thread", "--mode", "plan", "--sandbox"]),
    (ClaudeAdapter(), ["--model", "claude-opus-5-5", "--resume", "thread", "--permission-mode", "plan"]),
    (CodexAdapter(), ["resume", "thread", "gpt-6.2-sol", 'model_reasoning_effort="high"', "--json"]),
])
def test_argv_uses_literal_arguments_and_resume(adapter, options):
    prompt = '-n echo "$(should be literal)"'
    argv = adapter.build_argv(
        prompt, effort="high", write=False, cwd=Path("/tmp/two words"),
        session_id="thread", add_dirs=["/tmp/extra path"],
    )
    assert argv[0] == adapter.binary
    assert f" {prompt}" in argv
    assert all(option in argv for option in options)
    if not isinstance(adapter, CodexAdapter):
        assert argv[argv.index("--add-dir") + 1] == "/tmp/extra path"


def test_write_modes_and_default_effort():
    args = dict(effort="bogus", write=True, cwd=Path("/tmp/two words"), add_dirs=["/tmp/more space"])
    assert "--dangerously-skip-permissions" in ClaudeAdapter().build_argv("request", **args)
    codex = CodexAdapter().build_argv("request", **args)
    assert codex[codex.index("-C") + 1] == "/tmp/two words"
    assert codex[codex.index("-s") + 1] == "workspace-write"
    assert codex[codex.index("--add-dir") + 1] == "/tmp/more space"
    assert 'model_reasoning_effort="low"' in codex
    assert "read-only" in CodexAdapter().build_argv("request", **(args | {"write": False}))


@pytest.mark.parametrize("write, full_auto, write_paths, mode, sandbox", [
    (False, False, None, "plan", True),
    (False, True, None, "plan", True),
    (True, False, None, "accept-edits", True),
    (True, True, ["src/a.py"], "accept-edits", True),
    (True, True, [], "accept-edits", True),
    (True, True, None, "auto", False),
])
def test_agy_headless_permission_modes(tmp_path, write, full_auto, write_paths, mode, sandbox):
    argv = AgyAdapter(full_auto=full_auto).build_argv(
        "request", effort="low", write=write, cwd=tmp_path, write_paths=write_paths,
    )
    assert argv[:3] == ["agy", "-p", "request"]
    assert argv[argv.index("--mode") + 1] == mode
    assert ("--sandbox" in argv) == sandbox
    assert argv.count("--dangerously-skip-permissions") == 1


def test_agy_ndjson_deltas_session_tools_and_stats():
    parser = AgyAdapter().new_parser()
    objects = [
        {"type": "init", "conversation_id": "gemini-1"},
        {"type": "thought", "content": "reasoning"},
        {"type": "message", "role": "user", "content": "echo"},
        {"type": "message", "delta": True, "content": [{"text": "Hello"}, " world"]},
        {"type": "assistant", "content": "Hello world"},
        {"type": "tool_use", "name": "read", "parameters": {"path": "a.md"}},
        {"type": "tool_result", "output": "ok"},
        {"type": "result", "response": "Hello world", "stats": {"tokens": 5}},
    ]
    events = [event for obj in objects for event in parser.feed(json.dumps(obj))]
    assert [event.kind for event in events] == [
        EventKind.SESSION, EventKind.THINKING, EventKind.TEXT, EventKind.TOOL_CALL,
        EventKind.TOOL_RESULT, EventKind.USAGE,
    ]
    assert parser.session_id == "gemini-1"
    assert parser.text_parts == ["Hello world"]


def test_claude_partial_events_do_not_repeat_full_message():
    parser = ClaudeAdapter().new_parser()
    objects = [
        {"type": "system", "subtype": "init", "session_id": "claude-1"},
        {"type": "stream_event", "event": {"type": "content_block_delta",
                                         "delta": {"type": "thinking_delta", "thinking": "reasoning"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta",
                                         "delta": {"type": "text_delta", "text": "Hi"}}},
        {"type": "stream_event", "event": {"type": "content_block_start",
                                         "content_block": {"type": "tool_use", "id": "tool", "name": "Read"}}},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Hi"}, {"type": "thinking", "thinking": "reasoning"},
            {"type": "tool_use", "id": "tool", "name": "Read"},
        ]}},
        {"type": "result", "subtype": "success", "result": "Hi", "usage": {"input_tokens": 8}},
    ]
    events = [event for obj in objects for event in parser.feed(json.dumps(obj))]
    assert [event.kind for event in events] == [
        EventKind.SESSION, EventKind.THINKING, EventKind.TEXT, EventKind.TOOL_CALL, EventKind.USAGE,
    ]
    assert parser.text_parts == ["Hi"]


def test_codex_current_and_legacy_events():
    parser = CodexAdapter().new_parser()
    for etype in ("item.started", "item.updated"):
        assert not parser.feed(json.dumps({"type": etype, "item": {"type": "agent_message", "text": "Hi"}}))
    objects = [
        {"type": "thread.started", "thread_id": "codex-1"},
        {"type": "item.completed", "item": {"type": "reasoning", "text": "reasoning"}},
        {"type": "item.started", "item": {"type": "command_execution", "command": "pwd"}},
        {"type": "item.completed", "item": {"type": "command_execution", "exit_code": 0}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Hi"}},
        {"msg": {"type": "agent_message", "message": "Legacy"}},
        {"type": "turn.failed", "error": {"message": "limit"}},
    ]
    events = [event for obj in objects for event in parser.feed(json.dumps(obj))]
    assert [event.kind for event in events] == [
        EventKind.SESSION, EventKind.THINKING, EventKind.TOOL_CALL, EventKind.TOOL_RESULT,
        EventKind.TEXT, EventKind.TEXT, EventKind.ERROR,
    ]
    assert parser.text_parts == ["Hi\n", "Legacy\n"]
    assert parser.error == "limit"


@pytest.mark.parametrize("adapter", [AgyAdapter(), ClaudeAdapter(), CodexAdapter()])
def test_unknown_blank_malformed_and_plain_events(adapter):
    parser = adapter.new_parser()
    assert not parser.feed("")
    assert not parser.feed('{"type":"future.schema"}')
    for line in ("plain output", "", "second paragraph", "{broken"):
        events = parser.feed(line)
        if not line:
            assert not events
            continue
        (event,) = events
        assert event.kind is EventKind.STATUS and event.data["diagnostic"]
    assert not parser.text_parts  # diagnostics are never answer text while streaming
    (fallback,) = parser.finish()
    assert fallback.kind is EventKind.TEXT and fallback.data["fallback"]
    # Blank lines survive (Markdown structure); malformed JSON never becomes answer text.
    assert fallback.text == "plain output\n\nsecond paragraph\n"


class FakeRunner:
    stderr_text = "earlier\ncontext\nrejected"
    running = True
    pipe_timed_out = False

    def __init__(self, *, error=None, block=False):
        self.error = error
        self.block = block
        self.started = asyncio.Event()
        self.terminated = False

    async def start(self, argv, cwd, env):
        self.argv, self.cwd, self.env = argv, cwd, env
        if self.error:
            raise self.error

    async def lines(self):
        self.started.set()
        yield '{"type":"thread.started","thread_id":"local-1"}'
        yield "partial"
        if self.block:
            await asyncio.Event().wait()

    async def wait(self):
        self.running = False
        return 13

    async def terminate(self):
        self.terminated = True
        self.running = False

    async def cleanup(self):
        return None


@pytest.mark.asyncio
async def test_adapter_error_exit_with_stderr(tmp_path, monkeypatch):
    runner = FakeRunner()
    monkeypatch.setattr(adapters.base, "resolve_binary", lambda name: "/mock/codex")
    adapter = CodexAdapter(runner_factory=lambda: runner)
    result = await collect(adapter.stream("hello", effort="low", write=False, cwd=tmp_path), adapter.agent)
    assert runner.argv[0] == "/mock/codex"
    assert runner.cwd == tmp_path
    assert result.session_id == "local-1"
    assert result.text == "partial"
    assert result.returncode == 13
    assert "rejected" in result.error
    assert not adapter._active


@pytest.mark.asyncio
@pytest.mark.parametrize("error, code", [(FileNotFoundError(), 127), (PermissionError("blocked"), 126)])
async def test_start_errors(error, code, tmp_path):
    runner = FakeRunner(error=error)
    adapter = CodexAdapter(runner_factory=lambda: runner)
    result = await collect(adapter.stream("hi", effort="low", write=False, cwd=tmp_path), adapter.agent)
    assert result.error
    assert result.returncode == code


@pytest.mark.asyncio
async def test_cancelling_consumer_terminates_runner(tmp_path):
    runner = FakeRunner(block=True)
    adapter = CodexAdapter(runner_factory=lambda: runner)
    task = asyncio.create_task(collect(adapter.stream("hi", effort="low", write=False, cwd=tmp_path), adapter.agent))
    await asyncio.wait_for(runner.started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runner.terminated
    assert not adapter._active


@pytest.mark.asyncio
async def test_process_runner_signals_group_and_escalates(monkeypatch):
    signals = []
    exited = asyncio.Event()

    class Process:
        pid = 772
        returncode = None

        async def wait(self):
            await exited.wait()
            return self.returncode

    proc = Process()

    def send(pid, sig):
        signals.append((pid, sig))
        if sig == signal.SIGKILL:
            proc.returncode = -9
            exited.set()

    monkeypatch.setattr(base.os, "killpg", send)
    runner = ProcessRunner(term_grace=0.01)
    runner.proc = proc
    await asyncio.gather(runner.terminate(), runner.terminate())
    assert [s for s in signals if s[1]] == [(772, signal.SIGTERM), (772, signal.SIGKILL)]
    assert runner.returncode == -9


@pytest.mark.asyncio
async def test_cancel_during_subprocess_spawn_reaps_late_child(monkeypatch):
    spawning = asyncio.Event()
    release = asyncio.Event()
    signals = []

    class Process:
        pid = 773
        returncode = None

        async def wait(self):
            return self.returncode

    proc = Process()

    async def spawn(*argv, **options):
        assert argv == ("mock-command", "literal prompt")
        assert options["start_new_session"]
        spawning.set()
        await release.wait()
        return proc

    def signal_group(pid, sig):
        assert pid == 773
        if sig == 0:
            raise ProcessLookupError
        signals.append(sig)
        proc.returncode = -int(sig)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(base.os, "killpg", signal_group)
    runner = ProcessRunner(term_grace=0.01)
    starting = asyncio.create_task(runner.start(["mock-command", "literal prompt"]))
    await asyncio.wait_for(spawning.wait(), 1)
    starting.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await starting
    assert signals == [signal.SIGTERM]
    assert runner.returncode == -signal.SIGTERM


@pytest.mark.asyncio
async def test_termination_reaches_children_after_group_leader_exits(monkeypatch):
    signals = []

    class Process:
        pid = 774
        returncode = -signal.SIGTERM

        async def wait(self):
            return self.returncode

    def signal_group(pid, sig):
        assert pid == 774
        if sig:
            signals.append(sig)

    monkeypatch.setattr(base.os, "killpg", signal_group)
    runner = ProcessRunner(term_grace=0.01)
    runner.proc = Process()
    await runner.terminate()
    assert signals == [signal.SIGTERM, signal.SIGKILL]
