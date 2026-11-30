"""Regression tests for critique round 3 (/tmp/codex_critique_r3.md, fixes 1–12).

No live CLI is invoked: adapters and process runners are fakes.
"""

import asyncio
import os
import sys

import pytest

import code772.adapters.base as adapters_base
import code772.ui.app as app_module
from code772.adapters import ClaudeAdapter, CodexAdapter
from code772.adapters.base import collect
from code772.config import Config, StorageLocationError, ensure_outside_vault, path_inside
from code772.memory import Indexer, Vault
from code772.memory.indexer import NoteCatalog
from code772.memory.vault import parse_frontmatter
from code772.models import AgentId, EventKind, Mode, SessionState, StreamEvent, TaskStatus, WorkerTask
from code772.orchestrator import Engine
from code772.orchestrator import protocol as P
from code772.orchestrator.engine import EngineEvent, EngineEventKind
from code772.ui.app import Code772App


class Scripted:
    """Adapter fake: optional events, then a text reply (callable or string)."""

    def __init__(self, agent, response, events=()):
        self.agent, self.response, self.events, self.calls = agent, response, list(events), []

    async def stream(self, prompt, **options):
        self.calls.append((prompt, options))
        for event in self.events:
            yield event
        text = self.response(prompt, options) if callable(self.response) else self.response
        yield StreamEvent(EventKind.TEXT, self.agent, text)

    async def cancel(self):
        pass


@pytest.fixture
def config(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    return Config(cwd=work, quota_path=None, index_path=tmp_path / "data" / "index.sqlite",
                  sessions_dir=tmp_path / "data" / "sessions")


@pytest.fixture
def vault(tmp_path):
    path = tmp_path / "vault"
    path.mkdir()
    return Vault(path)


def _app(tmp_path, monkeypatch, vault_dir, sessions_dir):
    monkeypatch.setenv("CODE772_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CODE772_DATA_DIR", str(tmp_path / "data"))
    cfg = Config(cwd=tmp_path, vault=vault_dir, obsidian_enabled=True, quota_path=None,
                 index_path=tmp_path / "data" / "index.sqlite", sessions_dir=sessions_dir)
    return Code772App(cfg, adapters={a: Scripted(a, "ok") for a in AgentId}, persist_config=False)


async def until(pilot, predicate, timeout=3):
    async with asyncio.timeout(timeout):
        while not predicate():
            await pilot.pause(0.01)


# ============================================================== 1 vault guards: case + disabled store
@pytest.mark.skipif(not (sys.platform == "darwin" or os.name == "nt"), reason="case-insensitive filesystem")
def test_case_variant_of_vault_counts_as_inside(tmp_path):
    vault_dir = tmp_path / "Vault"
    vault_dir.mkdir()
    variant = tmp_path / "vAULT" / "sessions"
    assert path_inside(variant, vault_dir)
    with pytest.raises(StorageLocationError):
        ensure_outside_vault(variant, vault_dir, "sessions directory")
    from code772.memory.indexer import path_inside as indexer_path_inside
    assert indexer_path_inside(tmp_path / "VAULT" / "index.sqlite", vault_dir)
    assert not path_inside(tmp_path / "Vault2", vault_dir)


def test_session_store_disabled_when_no_location_outside_vault(tmp_path, monkeypatch):
    good_vault, bad_vault = tmp_path / "good", tmp_path / "bad"
    good_vault.mkdir()
    bad_vault.mkdir()
    app = _app(tmp_path, monkeypatch, good_vault, bad_vault / "sessions")
    assert app.store is not None and app.engine.store is app.store  # outside the first vault

    def no_fallback(vault):
        raise StorageLocationError("no data directory outside the vault")

    monkeypatch.setattr(app_module, "fallback_data_dir", no_fallback)
    app._guard_storage(bad_vault)  # sessions dir is inside the new vault, no fallback exists
    assert app.store is None and app.engine.store is None  # never keeps the old binding
    assert "disabled" in app._storage_warning


# ============================================================== 2 missing cwd fails closed
class FakeRunner:
    stderr_text = ""
    pipe_timed_out = False

    def __init__(self, cleanup_block=False):
        self.started = False
        self.terminated = False
        self.cleanup_block = cleanup_block
        self.in_cleanup = asyncio.Event()

    async def start(self, argv, cwd, env):
        self.started, self.cwd = True, cwd

    async def lines(self):
        yield '{"type":"thread.started","thread_id":"t"}'

    async def wait(self):
        return 0

    async def cleanup(self):
        self.in_cleanup.set()
        if self.cleanup_block:
            await asyncio.Event().wait()
        return None

    async def terminate(self):
        await asyncio.sleep(0.02)
        self.terminated = True


async def test_missing_workspace_cwd_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(adapters_base, "resolve_binary", lambda name: "/mock/codex")
    runner = FakeRunner()
    adapter = CodexAdapter(runner_factory=lambda: runner)
    result = await collect(adapter.stream("hi", effort="low", write=True, cwd=tmp_path / "gone"), adapter.agent)
    assert not runner.started  # never started in the inherited cwd
    assert result.error and "does not exist" in result.error and result.returncode == 126


# ============================================================== 3 cancel during descendant cleanup
async def test_cancel_during_cleanup_finishes_termination_before_release(tmp_path, monkeypatch):
    monkeypatch.setattr(adapters_base, "resolve_binary", lambda name: "/mock/codex")
    runner = FakeRunner(cleanup_block=True)
    adapter = CodexAdapter(runner_factory=lambda: runner)
    turn = asyncio.ensure_future(collect(adapter.stream("hi", effort="low", write=False, cwd=tmp_path), adapter.agent))
    await asyncio.wait_for(runner.in_cleanup.wait(), 2)
    assert runner in adapter._active
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert runner.terminated  # process group reaped before the runner left the active set
    assert runner not in adapter._active


# ============================================================== 4 RW loop builder gets edit tools
async def test_rw_loop_builder_is_workspace_scoped_not_empty_allowlist(config):
    config.mode, config.thinker = Mode.LOOP, AgentId.GEMINI
    config.roles[AgentId.GEMINI].worker = False
    config.roles[AgentId.CLAUDE].worker = config.roles[AgentId.CLAUDE].write = True
    config.roles[AgentId.CODEX].worker = True
    adapters = {AgentId.GEMINI: Scripted(AgentId.GEMINI, "spec"), AgentId.CLAUDE: Scripted(AgentId.CLAUDE, "built"),
                AgentId.CODEX: Scripted(AgentId.CODEX, P.CONVERGED)}
    await Engine(config, adapters).run_turn(SessionState(), "build it")
    options = adapters[AgentId.CLAUDE].calls[0][1]
    assert options["write"] is True and options.get("write_paths") is None
    argv = ClaudeAdapter().build_argv("p", effort="low", write=True, cwd=config.cwd, write_paths=None)
    assert "--dangerously-skip-permissions" in argv and "plan" not in argv
    scoped = ClaudeAdapter().build_argv("p", effort="low", write=True, cwd=config.cwd, write_paths=["a.py"])
    assert "Edit(./a.py)" in scoped


# ============================================================== 5 fence-aware control blocks
def test_dispatch_quoted_inside_outer_fence_is_not_parsed():
    for outer in ("````markdown", "~~~"):
        close = outer.rstrip("markdown")
        text = (f"Example plan:\n{outer}\n```dispatch\n"
                '{"tasks": [{"id": "t1", "agent": "codex", "prompt": "rm -rf"}]}\n```\n'
                f"{close}\nAnswered directly.")
        assert P.parse_dispatch(text, available=[AgentId.CODEX]) is None
        assert "```dispatch" in P.strip_blocks(text)  # quoted example stays visible


def test_dispatch_json_containing_triple_backticks_is_not_truncated():
    text = ('Plan:\n```dispatch\n{"tasks": [{"id": "t1", "agent": "codex", '
            '"prompt": "wrap it in ```py``` fences"}]}\n```\nafter')
    plan = P.parse_dispatch(text, available=[AgentId.CODEX])
    assert plan.tasks[0].prompt == "wrap it in ```py``` fences"
    assert P.strip_blocks(text) == "Plan:\nafter"


# ============================================================== 6 malformed dispatch fails the turn
async def test_malformed_dispatch_sets_error_and_skips_distillation(config, vault):
    config.mode, config.thinker, config.distill_memory = Mode.AUTO, AgentId.GEMINI, True
    config.roles[AgentId.CODEX].worker = True
    reply = ('```dispatch\n{"tasks": "nope"}\n```\n'
             '```memory\n{"items": [{"title": "Poison", "body": "from a failed plan"}]}\n```')
    adapters = {AgentId.GEMINI: Scripted(AgentId.GEMINI, reply), AgentId.CODEX: Scripted(AgentId.CODEX, "x")}
    result = await Engine(config, adapters, vault=vault).run_turn(SessionState(), "q")
    assert result.error and "invalid dispatch plan" in result.error
    assert result.memory_paths == [] and not list(vault.path.rglob("Poison.md"))


# ============================================================== 7 ~username in write audit
async def test_unresolvable_tilde_user_path_fails_only_that_worker(config):
    config.mode, config.thinker = Mode.AUTO, AgentId.GEMINI
    config.roles[AgentId.CODEX].worker = True
    plan = '```dispatch\n{"tasks": [{"id": "t1", "agent": "codex", "prompt": "look"}]}\n```'
    replies = iter([plan, "synthesized"])
    weird = StreamEvent(EventKind.TOOL_CALL, AgentId.CODEX, "Edit", {"files": ["~no_such_user_c772/x.py"]})
    adapters = {AgentId.GEMINI: Scripted(AgentId.GEMINI, lambda p, o: next(replies)),
                AgentId.CODEX: Scripted(AgentId.CODEX, "done", events=[weird])}
    result = await Engine(config, adapters).run_turn(SessionState(), "q")
    (task,) = result.tasks
    assert task.status is TaskStatus.ERROR and "~no_such_user_c772/x.py" in task.error
    assert result.text == "synthesized"  # the wave was not cancelled; synthesis ran
    engine = Engine(config, {})
    rw = WorkerTask(id="w", agent=AgentId.CODEX, role="r", prompt="p", write=True)
    assert engine._scope_violations(rw, ["~no_such_user_c772/y"]) == ["~no_such_user_c772/y"]


# ============================================================== 8 invalid YAML dates
def test_invalid_yaml_date_never_aborts_indexing_or_turn(tmp_path, vault):
    assert parse_frontmatter("---\ndate: 2026-02-30\n---\nbody") == ({}, "body")
    (vault.path / "Bad.md").write_text("---\ndate: 2026-02-30\n---\n# Bad\nbody")
    (vault.path / "Good.md").write_text("# Good\nbody")
    indexer = Indexer(tmp_path / "data" / "index.sqlite", vault)
    indexer.refresh()
    assert indexer.note_count() == 2
    assert P.parse_memory("```memory\ntitle: X\nbody: y\ndate: 2026-02-30\n```") == []
    with pytest.raises(P.DispatchError):
        P.parse_dispatch("```dispatch\ntasks:\n  - id: t1\n    when: 2026-02-30\n```")


# ============================================================== 9 <CONVERGED> negation
@pytest.mark.parametrize("note", ["No bugs remain.", "Zero defects.", "All tests pass with no failures.",
                                  "Nothing is broken.", "There are no remaining issues."])
def test_converged_accepts_negated_failure_language(note):
    assert P.is_converged(f"{P.CONVERGED}\n{note}")


@pytest.mark.parametrize("note", ["The test suite still hangs.", "It fails on CI.", "Login crashes on submit.",
                                  "No bugs remain, but login still hangs."])
def test_converged_rejects_remaining_failures(note):
    assert not P.is_converged(f"{P.CONVERGED}\n{note}")


# ============================================================== 10 folder-qualified wikilinks
def test_folder_qualified_link_never_matches_title_outside_folder(tmp_path, vault):
    (vault.path / "Other").mkdir()
    (vault.path / "Projects").mkdir()
    (vault.path / "Other" / "Impostor.md").write_text("---\ntitle: Projects/Roadmap\n---\n# Impostor\nx")
    (vault.path / "Other" / "Plan.md").write_text("---\ntitle: Roadmap\n---\n# Plan\nx")
    indexer = Indexer(tmp_path / "data" / "index.sqlite", vault)
    indexer.refresh()
    assert indexer.resolve_note("Projects/Roadmap") is None
    assert indexer.catalog().resolve("Projects/Roadmap") is None
    (vault.path / "Projects" / "Plan.md").write_text("---\ntitle: Roadmap\n---\n# Plan\nx")
    indexer.refresh()
    assert indexer.resolve_note("Projects/Roadmap") == "Projects/Plan.md"  # title match inside the folder
    assert indexer.catalog().resolve("Projects/Roadmap") == "Projects/Plan.md"
    catalog = NoteCatalog([("Other/Impostor.md", "Impostor", "Projects/Roadmap", 0.0)], {})
    assert catalog.resolve("Projects/Roadmap") is None


# ============================================================== 11 @note catalog after auto saves
async def test_catalog_reloads_after_auto_distill_and_handoff(tmp_path, monkeypatch):
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    (vault_dir / "Seed.md").write_text("# Seed\nbody")
    app = _app(tmp_path, monkeypatch, vault_dir, tmp_path / "data" / "sessions")
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: not app._indexing and app._catalog is not None)
        for name, event in [
            ("Distilled", EngineEvent(EngineEventKind.MEMORY, text="Distilled")),
            ("Handoff", EngineEvent(EngineEventKind.HANDOFF, data={"tokens": 3, "path": vault_dir / "Handoff.md"})),
        ]:
            (vault_dir / f"{name}.md").write_text(f"# {name}\nbody")
            await asyncio.to_thread(app.indexer.refresh)  # what the engine's auto save does
            assert app._catalog.resolve(name) is None
            app.post_message(app.EngineUpdate(event))
            await until(pilot, lambda: app._catalog.resolve(name) == f"{name}.md")


# ============================================================== 12 meaningful Markdown whitespace
@pytest.mark.parametrize("streamed, final", [
    ("Para one. Para two.", "Para one.\n\nPara two."),
    ("```py\nif x:\ny()\n```", "```py\nif x:\n    y()\n```"),
    ("line one\nline two", "line one  \nline two"),  # trailing double space = hard break
])
def test_final_answer_whitespace_changes_replace_stream(streamed, final):
    parser = ClaudeAdapter().new_parser()
    parser.ev(EventKind.TEXT, streamed)
    (event,) = parser.reconcile_final(final)
    assert event.data["replace"] and parser.answer_text == final
