"""Widgets for the code772 cockpit."""

from .canvas_board import CanvasBoard, DraggableNoteCard, JobNote
from .chat_view import ChatView, MessageBubble, TaskCard
from .composer import Composer, PromptArea
from .header_bar import HeaderBar
from .obsidian_panel import ObsidianPanel
from .roster import Roster, TopologyGraph, WorkerCard

__all__ = [
    "CanvasBoard", "ChatView", "Composer", "DraggableNoteCard", "HeaderBar",
    "JobNote", "MessageBubble", "ObsidianPanel", "PromptArea", "Roster",
    "TaskCard", "TopologyGraph", "WorkerCard",
]
