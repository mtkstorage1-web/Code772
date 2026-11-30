"""Tests for the Canva-style draggable CanvasBoard widget."""

from __future__ import annotations

import pytest

from code772.config import Config
from code772.models import AgentId, TaskStatus
from code772.ui.app import Code772App
from code772.ui.widgets.canvas_board import CanvasBoard, DraggableNoteCard


def test_canvas_board_linking_cycle_prevention_and_compile() -> None:
    board = CanvasBoard(starter_notes=False)
    n1 = board.add_note(AgentId.CLAUDE, "Design API")
    n2 = board.add_note(AgentId.CODEX2, "Implement API")
    n3 = board.add_note(AgentId.GEMINI, "Verify docs")

    assert board.toggle_link(n1.id, n2.id) is True
    assert board.toggle_link(n2.id, n3.id) is True
    # Cycle n3 -> n1 must be rejected
    assert board.toggle_link(n3.id, n1.id) is False

    tasks = board.compile_tasks()
    assert [t.id for t in tasks] == [n1.id, n2.id, n3.id]
    assert tasks[1].depends_on == [n1.id]
    assert tasks[2].depends_on == [n2.id]

    # Unlinking removes dependency
    assert board.toggle_link(n1.id, n2.id) is False
    assert board.notes[n2.id].depends_on == []


@pytest.mark.asyncio
async def test_canvas_tab_toggle_and_draggable_notes(tmp_path) -> None:
    cfg = Config(cwd=tmp_path, obsidian_enabled=False)
    app = Code772App(cfg, persist_config=False)
    async with app.run_test(size=(140, 40)) as pilot:
        board = app.canvas_board
        assert board.display is False
        assert not app.query("Roster")
        assert not app.query("HeaderBar")
        assert app.query_one("#topology").display is True

        # Switch to full-screen Canvas via top-right Workflow button
        await pilot.click("#btn-workflow-canvas")
        await pilot.pause()
        assert board.display is True
        assert app.query_one("#center").display is False

        # Starts blank
        assert len(list(board.query(DraggableNoteCard))) == 0

        # Add Gemini + Claude + Codex2
        await pilot.click("#canvas-add-gemini")
        await pilot.click("#canvas-add-claude")
        await pilot.click("#canvas-add-codex2")
        await pilot.pause()
        assert len(list(board.query(DraggableNoteCard))) == 3

        # Tap Q to enter connect mode from selected node
        await pilot.press("q")
        await pilot.pause()
        assert board.link_source_id == board.selected_id

        # Status update reflects on note
        board.set_task_status("n1", TaskStatus.DONE)
        assert board.notes["n1"].status is TaskStatus.DONE
