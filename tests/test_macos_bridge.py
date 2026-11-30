"""Unit tests for the macOS NDJSON bridge controller."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from code772.config import Config
from code772.models import AgentId, Mode
from code772.orchestrator.sessions import SessionStore

BRIDGE_PATH = Path(__file__).resolve().parent.parent / "macos" / "bridge.py"
_spec = importlib.util.spec_from_file_location("code772_macos_bridge", BRIDGE_PATH)
assert _spec is not None and _spec.loader is not None
bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge)


class _DummyEngine:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def run_turn(self, session: Any, prompt: str, pins: tuple[Any, ...] = ()) -> None:
        self.prompts.append(prompt)


@pytest.mark.asyncio
async def test_bridge_config_and_session_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODE772_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CODE772_DATA_DIR", str(tmp_path / "data"))

    events: list[dict[str, Any]] = []
    cfg = Config()
    cfg.cwd = tmp_path
    store = SessionStore(tmp_path / "sessions")
    engine = _DummyEngine()

    ctrl = bridge.BridgeController(cfg, store=store, engine=engine, emit=events.append)
    ctrl.emit_ready()

    assert events[-1]["type"] == "ready"
    assert events[-1]["thinker"] == cfg.thinker.value

    await ctrl.handle_command({"cmd": "set_thinker", "agent": "claude", "write": True})
    assert cfg.thinker is AgentId.CLAUDE
    assert cfg.thinker_write is True
    assert events[-1]["type"] == "config_updated"
    assert events[-1]["thinker"] == "claude"
    assert events[-1]["thinker_write"] is True

    await ctrl.handle_command({"cmd": "set_model", "agent": "claude", "model": "claude-opus-5-5"})
    assert cfg.roles[AgentId.CLAUDE].model_id == "claude-opus-5-5"
    await ctrl.handle_command({"cmd": "set_effort", "agent": "claude", "effort": "high"})
    assert cfg.roles[AgentId.CLAUDE].effort == "high"

    await ctrl.handle_command({"cmd": "set_worker", "agent": "codex", "enabled": True, "write": True})
    assert cfg.roles[AgentId.CODEX].worker is True
    assert cfg.roles[AgentId.CODEX].write is True

    await ctrl.handle_command({"cmd": "set_mode", "mode": "solo"})
    assert cfg.mode is Mode.SOLO
    assert events[-1]["mode"] == "solo"

    sub = tmp_path / "workspace"
    sub.mkdir()
    await ctrl.handle_command({"cmd": "set_cwd", "path": str(sub)})
    assert cfg.cwd == sub.resolve()
    assert events[-1]["cwd"] == str(sub.resolve())


@pytest.mark.asyncio
async def test_bridge_run_board_dispatches_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODE772_CONFIG_DIR", str(tmp_path / "cfg"))
    events: list[dict[str, Any]] = []
    cfg = Config()
    cfg.cwd = tmp_path
    store = SessionStore(tmp_path / "sessions")
    engine = _DummyEngine()
    monkeypatch.setattr(bridge, "Engine", lambda *args, **kwargs: engine)

    ctrl = bridge.BridgeController(cfg, store=store, engine=engine, emit=events.append)
    await ctrl.handle_command({
        "cmd": "run_board",
        "tasks": [
            {
                "id": "t1",
                "agent": "claude",
                "model": "claude-opus-5-5",
                "role": "architect",
                "thinking": "medium",
                "write": False,
                "depends_on": [],
                "prompt": "Plan the refactor",
            },
            {
                "id": "t2",
                "agent": "codex",
                "model": "gpt-6.2-sol",
                "role": "implementer",
                "thinking": "low",
                "write": True,
                "depends_on": ["t1"],
                "prompt": "Apply changes",
            },
        ],
    })
    await ctrl.active_turns[ctrl.session.id]

    assert len(engine.prompts) == 1
    assert "[t1] claude" in engine.prompts[0]
    assert "(after t1)" in engine.prompts[0]
    assert any(e["type"] == "turn_done" for e in events)
