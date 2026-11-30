"""Multiline prompt input, command hints and Obsidian reference completion."""

from __future__ import annotations

import os
import re
from collections.abc import Callable

from textual import events, on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, Static, TextArea

from code772.memory.retriever import ref_at
from code772.models import AgentId, models_for

COMMANDS = {
    "/thinker": "/thinker [gemini|claude|codex|codex2] [ro|rw]",
    "/worker": "/worker [agent [on|off|ro|rw]]",
    "/model": "/model [agent] [model-id]",
    "/effort": "/effort [agent] [level]",
    "/mode": "/mode [auto|solo|loop]",
    "/preset": "/preset [neon|opus|codex|solo]",
    "/obsidian": "/obsidian [on|off]  (enable or disable Obsidian memory)",
    "/vault": "/vault [path]",
    "/mem": "/mem [search query]",
    "/remember": "/remember <fact>  or  /remember <kind> <title> | <body>",
    "/handoff": "/handoff [save]",
    "/distill": "/distill [on|off]  (auto-save model-proposed memory)",
    "/mcp": "/mcp [on|off]  (toggle MCP for Claude and Codex)",
    "/sessions": "/sessions [session-id|new]",
    "/clear": "/clear",
    "/help": "/help",
}

_COMMAND_SHAPE = re.compile(r"/[A-Za-z][\w-]*")
_TRAILING_PUNCT = frozenset(".,;:!?)]'")
_DEFAULT_HINT = "Enter send · Shift+Enter / Ctrl+J newline · /help · @note"


def parse_command(text: str) -> tuple[str | None, str]:
    """Classify a submission against the slash-command registry.

    Returns ``(command, arg)`` for a registered command, ``("?" + token, arg)``
    for an explicit unknown command (``/foo`` — a single word that is not an
    existing filesystem path), and ``(None, text)`` for ordinary prompts. Paths
    are always chat text: multi-segment ones (``/Users/me/app.py explain``) and
    single-segment ones that exist (``/tmp is full``, ``/opt``).
    """
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None, text
    words = stripped.split(maxsplit=1)
    token = words[0]
    arg = words[1].strip() if len(words) > 1 else ""
    if token.lower() in COMMANDS:
        return token.lower(), arg
    if _COMMAND_SHAPE.fullmatch(token) and not _is_existing_path(token):
        return "?" + token, arg
    return None, text


def _is_existing_path(token: str) -> bool:
    try:
        return os.path.lexists(token)
    except (OSError, ValueError):
        return False


class PromptArea(TextArea):
    class Submitted(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    async def on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop().prevent_default()
            self.post_message(self.Submitted(self.text))
        elif event.key in ("shift+enter", "ctrl+j"):
            event.stop().prevent_default()
            self.replace("\n", *self.selection, maintain_selection_offset=False)
        elif event.key in ("tab", "ctrl+n") and isinstance(self.parent, Composer):
            if self.parent.complete(cycle=event.key == "ctrl+n"):
                event.stop().prevent_default()


class Composer(Vertical):
    DEFAULT_CSS = """
    Composer .composer-actions { height: 1; }
    Composer .hint { width: 1fr; text-overflow: ellipsis; text-wrap: nowrap; }
    Composer Button { height: 1; min-width: 8; border: none; margin-left: 1; }
    """

    class Cancel(Message):
        pass

    def __init__(self, note_matches: Callable[[str], list[str]],
                 thinker: Callable[[], AgentId] = lambda: AgentId.GEMINI, **kwargs) -> None:
        super().__init__(**kwargs)
        self.note_matches = note_matches
        self.thinker = thinker
        self._choice = 0
        self._fragment = ""

    def compose(self) -> ComposeResult:
        yield PromptArea(id="prompt", placeholder="Type a message")
        with Horizontal(classes="composer-actions"):
            yield Static(_DEFAULT_HINT, classes="hint", id="prompt-hint", markup=False)
            yield Button("Send", id="send", compact=True)
            yield Button("Cancel", id="cancel", compact=True, disabled=True)

    @property
    def prompt(self) -> PromptArea:
        return self.query_one(PromptArea)

    def set_busy(self, busy: bool) -> None:
        self.query_one("#send", Button).disabled = busy
        self.query_one("#cancel", Button).disabled = not busy

    def _suggestions(self) -> tuple[int, int, str, list[str]]:
        """Return ``(start, end, fragment, matches)`` for the token under the cursor.

        ``@ref`` tokens use the same full-token rules as submission parsing, so
        the replacement always covers the whole token, not just the part before
        the cursor.
        """
        row, column = self.prompt.cursor_location
        line = self.prompt.document.get_line(row)
        before = line[:column]
        if row == 0 and before.startswith("/") and not any(c.isspace() for c in before):
            end = column
            while end < len(line) and not line[end].isspace():
                end += 1
            return 0, end, before, [command for command in COMMANDS if command.startswith(before)]
        if row == 0 and (match := re.fullmatch(r"/model\s+(?:(\S+)\s+)?(\S*)", before, re.IGNORECASE)):
            agent_name, fragment = match.groups()
            if agent_name:
                try:
                    agent = AgentId.parse(agent_name)
                except ValueError:
                    return column, column, fragment, []
                choices = [spec.id for spec in models_for(agent)]
            else:
                choices = [str(agent) for agent in AgentId]
                choices.extend(spec.id for spec in models_for(self.thinker()))
            end = column
            while end < len(line) and not line[end].isspace():
                end += 1
            return match.start(2), end, fragment, [choice for choice in choices if choice.startswith(fragment.lower())]
        token = ref_at(line, column)
        if token is not None:
            matches = ['@"' + value + '"' for value in self.note_matches(token.ref) if '"' not in value]
            return token.start, token.end, line[token.start:token.end], matches
        return column, column, "", []

    def update_hint(self) -> None:
        _, _, fragment, matches = self._suggestions()
        if fragment != self._fragment:
            self._choice = 0
            self._fragment = fragment
        hint = _DEFAULT_HINT
        if matches:
            match = matches[self._choice % len(matches)]
            hint = f"Tab {match}"
            if len(matches) > 1:
                hint += f" · Ctrl+N next ({self._choice % len(matches) + 1}/{len(matches)})"
        else:
            command = self.prompt.text.partition(" ")[0].strip()
            hint = COMMANDS.get(command, hint)
        self.query_one("#prompt-hint", Static).update(hint)

    def complete(self, *, cycle: bool) -> bool:
        start, end, fragment, matches = self._suggestions()
        if not matches:
            return False
        if fragment != self._fragment:
            self._choice = 0
            self._fragment = fragment
        if cycle:
            self._choice = (self._choice + 1) % len(matches)
            self.update_hint()
        else:
            row, _ = self.prompt.cursor_location
            line = self.prompt.document.get_line(row)
            choice = matches[self._choice % len(matches)]
            # A space follows the completion unless whitespace or punctuation already does
            # (``@roadmap.`` keeps its sentence period right after the closing quote).
            if end >= len(line) or not (line[end].isspace() or line[end] in _TRAILING_PUNCT):
                choice += " "
            self.prompt.replace(choice, (row, start), (row, end), maintain_selection_offset=False)
        return True

    @on(TextArea.Changed, "#prompt")
    @on(TextArea.SelectionChanged, "#prompt")
    def _prompt_changed(self) -> None:
        self.update_hint()

    @on(Button.Pressed, "#send")
    def _send(self) -> None:
        self.post_message(PromptArea.Submitted(self.prompt.text))

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.post_message(self.Cancel())
