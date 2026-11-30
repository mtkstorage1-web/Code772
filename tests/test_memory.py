import os
from pathlib import Path

import pytest

from code772.config import detect_vault
from code772.memory import Indexer, Retriever, Vault, VaultWriteError, distill_handoff, parse_frontmatter, parse_pins
from code772.memory.indexer import SectionHit, slice_sections
from code772.models import AgentId, ChatMessage, SessionState
from code772.tokens import TokenTelemetry, estimate_tokens, truncate_to_tokens


@pytest.fixture
def vault(tmp_path):
    path = tmp_path / "vault"
    path.mkdir()
    return Vault(path)


def test_vault_init_and_maintained_index(vault):
    outside = vault.path / "Personal.md"
    outside.write_text("private source")
    assert len(vault.init()) == 9
    assert not vault.init()
    note = vault.write_memory("decision", "Use SQLite", "Keep the index local.", tags=["#database"])
    skill = vault.write_memory("skill", "Code Review", "Check diffs carefully.")
    vault.update_index()
    assert note.parent.name == "20-Decisions"
    assert skill.name == "Skill - Code Review.md"
    assert skill.parent.name == "15-Skills"
    index_text = vault.index_note.read_text()
    assert "[[Use SQLite]]" in index_text
    assert "[[Hub - Skills]]" in index_text
    assert "[[Skill - Code Review]]" in (vault.memory_dir / "Hub - Skills.md").read_text()
    assert "Up: [[Hub - Skills]]" in skill.read_text()
    meta, body = parse_frontmatter(note.read_text())
    assert meta["summary"] == "Keep the index local."
    assert set(meta["tags"]) == {"ai-memory", "database"}
    assert "Keep the index local." in body
    assert outside.read_text() == "private source"
    with pytest.raises(VaultWriteError):
        vault.safe_write(outside, "overwrite")


def test_vault_blocks_symlinks_out_of_memory_folder(vault):
    personal = vault.path / "Personal"
    personal.mkdir()
    vault.memory_dir.symlink_to(personal, target_is_directory=True)
    with pytest.raises(VaultWriteError):
        vault.init()
    with pytest.raises(VaultWriteError):
        vault.write_memory("fact", "Test", "Body")
    assert not list(personal.iterdir())


def test_tcc_error_is_reported(vault, monkeypatch):
    def denied(_):
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(os, "scandir", denied)
    status = vault.status()
    assert not status.ok
    assert status.permission_denied
    assert status.label == "permission denied"
    assert list(vault.iter_notes()) == []


def test_heading_slicing_skips_boilerplate_and_code_headings():
    sections = slice_sections(
        "preamble\n<!-- hidden -->\n## Goals\n![[pic.png]]\nship it\n"
        "```sh\n# commented\n```\n## Next\nreview", "Plan",
    )
    assert [(section.heading, section.level) for section in sections] == [("Plan", 0), ("Goals", 2), ("Next", 2)]
    assert "hidden" not in sections[0].body
    assert "pic.png" not in sections[1].body
    assert "# commented" in sections[1].body


def test_incremental_index_search_and_switching(vault, tmp_path):
    first = vault.path / "Design.md"
    first.write_text("---\ntitle: Workspace Design\ntags: [design]\n---\n## Storage\nSQLite search and index.")
    second = vault.path / "Journal.md"
    second.write_text("# Today\n[[Design#Storage]] and #work.")
    db = tmp_path / "index.sqlite"
    indexer = Indexer(db, vault)
    assert indexer.refresh().indexed == 2
    assert indexer.refresh().unchanged == 2
    assert indexer.resolve_note("Workspace Design") == "Design.md"
    assert indexer.note_paths("Work") == ["Design.md"]
    hit, = indexer.search('SQLite "search"')
    assert hit.heading == "Storage" and hit.tags == ["design"]
    assert indexer.note_meta("Journal.md").links == ["Design"]
    mtime = first.stat().st_mtime
    first.write_text("## Changed\nUse BM25.")
    os.utime(first, (mtime + 2, mtime + 2))
    second.unlink()
    stats = indexer.refresh()
    assert (stats.indexed, stats.removed, stats.total_notes) == (1, 1, 1)
    assert not indexer.search("SQLite")
    assert indexer.search("BM25")[0].heading == "Changed"
    replacement = tmp_path / "other"
    replacement.mkdir()
    assert Indexer(db, Vault(replacement)).note_count() == 0
    with pytest.raises(ValueError, match="outside"):
        Indexer(vault.path / "bad.sqlite", vault)


def test_wikilink_boost_changes_rank(vault, tmp_path):
    (vault.path / "Anchor.md").write_text("Pinned neighbourhood [[B]]")
    indexer = Indexer(tmp_path / "index", vault)
    indexer.refresh()
    hits = [
        SectionHit(path=f"{title}.md", title=title, heading="", body="query",
                   score=1.0, tokens=3, mtime=100)
        for title in ("A", "B")
    ]
    linked = set(indexer.resolve_links(indexer.note_meta("Anchor.md").links))
    ranked = Retriever(indexer, vault)._rank(hits, "query", linked | {"B.md"}, now=100)
    assert [hit.title for hit in ranked] == ["B", "A"]


@pytest.mark.parametrize("budget", [0, 1, 24, 70, 450, 900])
def test_budget_is_hard_cap_and_pins_select_exact_heading(vault, tmp_path, budget):
    path = vault.path / "Project Notes.md"
    path.write_text("# Milestones\n" + "alpha roadmap concrete rollout. " * 400
                    + "\n# Private\n" + "private detail. " * 400)
    indexer = Indexer(tmp_path / "index", vault)
    indexer.refresh()
    telemetry = TokenTelemetry()
    retriever = Retriever(indexer, vault, telemetry)
    text = 'check @"Project Notes#Milestones" and @Roadmap. Contact me@example.test'
    assert parse_pins(text) == ["Project Notes#Milestones", "Roadmap"]
    pack = retriever.build("rollout", budget, ["Project Notes#Milestones"], history_tokens=60)
    assert estimate_tokens(pack.text) == pack.tokens <= budget
    assert pack.raw_tokens == indexer.total_tokens() + 60
    assert "private detail" not in pack.text
    if budget >= 70:
        assert any(item.tier == 2 and item.heading == "Milestones" for item in pack.items)
        assert pack.saved_tokens > 0 and telemetry.turns == 1
    retriever.build("rollout", budget, record=False)
    assert telemetry.turns == (1 if budget else 0)


def test_handoff_and_truncation_budgets():
    session = SessionState(last_thinker=AgentId.CLAUDE)
    session.messages.extend([
        ChatMessage("user", "Design an index."),
        ChatMessage("assistant", "Decision: use SQLite in indexer.py\n" + "detail " * 1000),
        ChatMessage("user", "Now add the query."),
    ])
    handoff = distill_handoff(session)
    assert estimate_tokens(handoff) <= 350
    assert all(part in handoff for part in ("Claude", "SQLite", "indexer.py", "add the query"))
    for budget in range(30):
        assert estimate_tokens(truncate_to_tokens("a " * 800, budget)) <= budget


def test_vault_auto_detection(tmp_path):
    registry = tmp_path / "obsidian.json"
    fallback = Path("/fallback")
    assert detect_vault(registry, fallback) == fallback
    registry.write_text('{"vaults":{"new":{"path":"/new","ts":10},"active":{"path":"/open","ts":1,"open":true}}}')
    assert detect_vault(registry, fallback) == Path("/open")
