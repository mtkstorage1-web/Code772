"""Tests for parallel multi-thinker execution and ranked Main/Sub-Thinker loops in macos/bridge.py."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from code772.config import Config
from code772.models import AgentId, EventKind, StreamEvent
from code772.orchestrator.sessions import SessionStore

_BRIDGE_PATH = Path(__file__).resolve().parent.parent / "macos" / "bridge.py"
_SPEC = importlib.util.spec_from_file_location("code772_macos_bridge", _BRIDGE_PATH)
assert _SPEC and _SPEC.loader
bridge = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bridge)


class _FakeAdapter:
    def __init__(self, agent: AgentId, reply: str, delay: float = 0.01) -> None:
        self.agent = agent
        self.reply = reply
        self.delay = delay
        self.prompts: list[str] = []

    async def stream(self, prompt: str, **kwargs):
        self.prompts.append(prompt)
        await asyncio.sleep(self.delay)
        yield StreamEvent(kind=EventKind.TEXT, agent=self.agent, text=self.reply)


@pytest.mark.asyncio
async def test_multi_thinker_same_rank_parallel(tmp_path: Path) -> None:
    events: list[dict] = []
    cfg = Config(cwd=tmp_path)
    store = SessionStore(tmp_path / "sessions")
    fake_engine = SimpleNamespace(
        adapters={
            AgentId.GEMINI: _FakeAdapter(AgentId.GEMINI, "Gemini perspective"),
            AgentId.CLAUDE: _FakeAdapter(AgentId.CLAUDE, "Claude perspective"),
        }
    )
    ctrl = bridge.BridgeController(cfg, store=store, engine=fake_engine, emit=events.append)

    await ctrl.handle_command({
        "cmd": "send",
        "text": "Compare architectures",
        "session_id": ctrl.session.id,
        "thinkers": [
            {"id": "n1", "agent": "gemini", "model": "", "thinking": "low", "write": False, "rank": 1},
            {"id": "n2", "agent": "claude", "model": "", "thinking": "low", "write": False, "rank": 1},
        ],
    })
    await ctrl.active_turns[ctrl.session.id]

    starts = [e for e in events if e.get("type") == "message_start"]
    chunks = [e for e in events if e.get("type") == "chunk"]
    done = [e for e in events if e.get("type") == "turn_done"]

    assert {e["stream_id"] for e in starts} == {"thinker-L1-n1", "thinker-L1-n2"}
    assert {e["text"] for e in chunks} == {"Gemini perspective", "Claude perspective"}
    assert len(done) == 1
    assert len(ctrl.session.messages) == 3  # 1 user + 2 thinker replies


@pytest.mark.asyncio
async def test_ranked_main_and_sub_thinkers_loop(tmp_path: Path) -> None:
    events: list[dict] = []
    cfg = Config(cwd=tmp_path)
    store = SessionStore(tmp_path / "sessions")
    g_adapter = _FakeAdapter(AgentId.GEMINI, "Main plan / final")
    c_adapter = _FakeAdapter(AgentId.CLAUDE, "Claude sub-answer")
    x_adapter = _FakeAdapter(AgentId.CODEX, "Codex sub-answer")
    fake_engine = SimpleNamespace(
        adapters={
            AgentId.GEMINI: g_adapter,
            AgentId.CLAUDE: c_adapter,
            AgentId.CODEX: x_adapter,
        }
    )
    ctrl = bridge.BridgeController(cfg, store=store, engine=fake_engine, emit=events.append)

    await ctrl.handle_command({
        "cmd": "send",
        "text": "Design distributed cache",
        "session_id": ctrl.session.id,
        "thinkers": [
            {"id": "n1", "agent": "gemini", "rank": 1, "depends_on": []},
            {"id": "n2", "agent": "claude", "rank": 2, "depends_on": []},
            {"id": "n3", "agent": "codex", "rank": 2, "depends_on": []},
        ],
    })
    await ctrl.active_turns[ctrl.session.id]

    stream_order = [e["stream_id"] for e in events if e.get("type") == "message_start"]
    assert stream_order[0] == "thinker-L1-n1"
    assert set(stream_order[1:3]) == {"thinker-L2-n2", "thinker-L2-n3"}
    assert stream_order[3] == "thinker-final-n1"
    # Final synthesis prompt includes both sub-thinker answers
    assert "Claude sub-answer" in g_adapter.prompts[-1]
    assert "Codex sub-answer" in g_adapter.prompts[-1]
