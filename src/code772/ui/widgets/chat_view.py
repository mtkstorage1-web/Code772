"""Streaming transcript with reasoning, tool events and worker task cards."""

from __future__ import annotations

import time

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Collapsible, Markdown, Static

from code772.models import ChatMessage, EventKind, StreamEvent, TaskStatus, WorkerTask
from code772.orchestrator import EngineEvent, EngineEventKind, strip_blocks


def is_visible_status(event: StreamEvent) -> bool:
    """Adapter status events that must reach the transcript (warnings and cleanup failures)."""
    return event.kind is EventKind.STATUS and bool(event.data.get("warning") or event.data.get("cleanup_failed"))


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def tool_label(event: StreamEvent) -> str:
    """Short name of the tool behind a TOOL_CALL/TOOL_RESULT event (``Read``, ``shell``…)."""
    name = str(event.data.get("tool") or "") or (event.text.split(maxsplit=1) or [""])[0]
    return name[:24] + "…" if len(name) > 24 else name


class MessageBubble(Vertical):
    """One transcript entry. A *live* bubble (a streaming assistant answer) shows an
    animated ``⠋ Thinking… · 3.2s`` status line until answer text arrives or the stream ends."""

    def __init__(self, message: ChatMessage, label: str = "", *, live: bool = False,
                 clock=time.monotonic) -> None:
        classes = f"role-{message.role}"
        if message.agent:
            classes += f" agent-{message.agent}"
        super().__init__(classes=classes)
        self.message = message
        name = message.model_label or (message.agent.display if message.agent else message.role.capitalize())
        self.label = f"{name} · {label}" if label else name
        self.body = Markdown(message.content, open_links=False)
        self.reasoning = Static(message.thinking, classes="thinking-body", markup=False)
        self.tools = Static("\n".join(message.tools), classes="tools-body", markup=False)
        self.reasoning_panel = Collapsible(self.reasoning, title="Reasoning")
        self.tools_panel = Collapsible(self.tools, title="Tool calls")
        self.reasoning_panel.display = bool(message.thinking)
        self.tools_panel.display = bool(message.tools)
        self.rendered_text = message.content
        self._clock = clock
        self._streaming = live
        self.live = live and not message.content.strip()
        self.started = clock()
        self.frame = 0
        self._active_tools: list[tuple[object, str]] = []
        self.tool_failed = False
        self.status = Static(self.status_text(), classes="msg-status", markup=False)
        self.status.display = self.live
        self.set_class(self.live, "-live")

    def status_text(self) -> str:
        elapsed = self._clock() - self.started
        spinner = SPINNER[self.frame % len(SPINNER)]
        if elapsed >= 25.0 and not self.message.content.strip() and not self.message.tools:
            return f"{spinner} Still waiting… · {elapsed:.1f}s (network or MCP startup · Ctrl+C to cancel)"
        what = f"Running {self._active_tools[-1][1]}…" if self._active_tools else "Thinking…"
        return f"{spinner} {what} · {elapsed:.1f}s"

    def tick_live(self) -> None:
        """Advance the spinner and elapsed time (driven by ChatView's timer)."""
        if not self.live:
            return
        self.frame += 1
        self.status.update(self.status_text())

    def stop_live(self) -> None:
        """Stop the indicator when the stream or turn ends."""
        self._streaming = False
        self._show_live(False)

    def show_empty_reply(self) -> None:
        if not self.message.tools:
            self.message.content = "_Agent finished without a final text reply._"
            return
        self.tools_panel.collapsed = False
        if self.tool_failed:
            self.message.content = "_No final reply — tool call returned an error (see Tool calls below)._"
        else:
            self.message.content = "_Agent finished after tool calls without a final text reply (see Tool calls below)._"

    def _show_live(self, visible: bool) -> None:
        if visible != self.live:
            self.live = visible
            self.status.display = visible
            self.set_class(visible, "-live")

    def compose(self) -> ComposeResult:
        yield Static(self.label, classes="msg-header", markup=False)
        yield self.status
        yield self.body
        yield self.reasoning_panel
        yield self.tools_panel

    def add_stream(self, event: StreamEvent) -> None:
        match event.kind:
            case EventKind.TEXT if event.data.get("replace"):
                self.message.content = event.text  # authoritative final answer
            case EventKind.TEXT:
                self.message.content += event.text
            case EventKind.THINKING:
                self.message.thinking += event.text
            case EventKind.TOOL_CALL | EventKind.TOOL_RESULT:
                self.message.tools.append(event.text)
                if event.kind is EventKind.TOOL_RESULT and (
                    event.data.get("is_error") or event.text.startswith("error:")
                ):
                    self.tool_failed = True
                self._track_tool(event)

    def _track_tool(self, event: StreamEvent) -> None:
        call_id = event.data.get("tool_call_id")
        if event.kind is EventKind.TOOL_CALL:
            if event.data.get("update") or event.data.get("completed"):
                return
            if call_id is None or all(active_id != call_id for active_id, _ in self._active_tools):
                self._active_tools.append((call_id, tool_label(event) or "tool"))
            return
        tool = tool_label(event) if event.data.get("tool") else ""
        for index, (active_id, name) in enumerate(self._active_tools):
            matches = active_id == call_id if call_id is not None else not tool or name == tool
            if matches:
                self._active_tools.pop(index)
                break

    async def render_stream(self) -> None:
        text = self.message.content
        if self.message.role == "assistant":
            text = strip_blocks(text, include_unclosed=True)
        if text != self.rendered_text:
            await self.body.update(text)
            self.rendered_text = text
        self._show_live(self._streaming and not text.strip())
        if self.live:
            self.status.update(self.status_text())
        if self.message.thinking:
            self.reasoning_panel.display = True
            self.reasoning.update(self.message.thinking)
        if self.message.tools:
            self.tools_panel.display = True
            self.tools.update("\n".join(self.message.tools))


class TaskCard(Collapsible):
    def __init__(self, task: WorkerTask) -> None:
        self.worker_task = task
        self.output = Static(self._output(), classes="task-output", markup=False)
        super().__init__(self.output, title=self.render_title(), classes=f"status-{task.status}")
        self.status_class = f"status-{task.status}"

    def render_title(self) -> str:
        task = self.worker_task
        model = task.model or task.agent.info.default_model
        return escape(
            f"{task.id} · {task.model_label or task.agent.display} ({model}) · {task.role} · {task.status} · {task.elapsed:.1f}s"
        )

    def _output(self) -> str:
        task = self.worker_task
        return "\n\n".join(part for part in (task.output or task.prompt, task.error) if part)

    def update_task(self) -> None:
        self.remove_class(self.status_class)
        self.status_class = f"status-{self.worker_task.status}"
        self.add_class(self.status_class)
        self.title = self.render_title()
        self.output.update(self._output())


class ChatView(VerticalScroll):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.streams: dict[str, MessageBubble] = {}
        self.task_cards: dict[str, TaskCard] = {}
        self._task_counts_at_start: dict[str, int] = {}
        self._error_streams: set[str] = set()
        self._dirty: set[MessageBubble] = set()
        self._worker_text: dict[str, str] = {}
        self._dirty_tasks: set[str] = set()

    def on_mount(self) -> None:
        self.set_interval(0.12, self.flush_streams)
        self.set_interval(0.5, self.refresh_timers)
        self.set_interval(0.1, self.tick_live)

    def tick_live(self) -> None:
        for bubble in self.streams.values():
            if bubble.live and bubble.is_mounted:
                bubble.tick_live()

    def stop_live(self) -> None:
        """Stop every live indicator (turn finished or cancelled without MESSAGE_END)."""
        for bubble in self.streams.values():
            bubble.stop_live()

    def follow_end(self) -> None:
        self.scroll_end(animate=False, x_axis=False)

    async def add_message(self, message: ChatMessage, label: str = "", *, live: bool = False) -> MessageBubble:
        follow = message.role == "user" or self.is_vertical_scroll_end
        bubble = MessageBubble(message, label, live=live)
        await self.mount(bubble)
        if follow:
            self.follow_end()
        return bubble

    def start_turn(self) -> None:
        self.stop_live()
        self.streams.clear()
        self.task_cards.clear()
        self._task_counts_at_start.clear()
        self._error_streams.clear()
        self._worker_text.clear()
        self._dirty_tasks.clear()

    async def restore(self, messages: list[ChatMessage]) -> None:
        self.start_turn()
        self._dirty.clear()
        await self.remove_children()
        for message in messages:
            await self.add_message(message)
            for task in message.tasks:
                await self.mount(TaskCard(task))
        self.follow_end()

    async def handle_event(self, event: EngineEvent) -> None:
        sid = event.stream_id
        follow = self.is_vertical_scroll_end
        match event.kind:
            case EngineEventKind.MESSAGE_START:
                message = ChatMessage("assistant", "", event.agent, model_label=event.data.get("model_label", ""))
                bubble = await self.add_message(message, event.data.get("label", ""), live=True)
                self.streams[sid] = bubble
                self._task_counts_at_start[sid] = len(self.task_cards)
            case EngineEventKind.STREAM if event.stream and is_visible_status(event.stream):
                # Adapter warnings (cleanup failures, held pipes, CLI warnings) are shown, never dropped.
                who = event.agent.display if event.agent else "adapter"
                where = f" · {sid.removeprefix('task-')}" if sid.startswith("task-") else ""
                await self.add_message(ChatMessage("error" if event.stream.data.get("cleanup_failed") else "orchestrator",
                                                   f"⚠ {who}{where}: {event.stream.text}"))
            case EngineEventKind.STREAM if event.stream:
                if sid in self.streams:
                    bubble = self.streams[sid]
                    bubble.add_stream(event.stream)
                    self._dirty.add(bubble)
                elif sid.startswith("task-") and sid[5:] in self.task_cards and event.stream.kind is EventKind.TEXT:
                    task_id = sid[5:]
                    previous = "" if event.stream.data.get("replace") else self._worker_text.get(task_id, "")
                    self._worker_text[task_id] = previous + event.stream.text
                    self._dirty_tasks.add(task_id)
            case EngineEventKind.MESSAGE_END if sid in self.streams:
                bubble = self.streams[sid]
                bubble.message.content = event.text
                error = event.data.get("error")
                dispatched = bool(event.tasks) or len(self.task_cards) > self._task_counts_at_start[sid]
                has_error = error or sid in self._error_streams or "" in self._error_streams
                if not (dispatched or has_error or strip_blocks(event.text, include_unclosed=True)):
                    bubble.show_empty_reply()
                self._dirty.discard(bubble)
                bubble.stop_live()
                await bubble.render_stream()
                if error:
                    await self.add_message(ChatMessage("error", error))
            case EngineEventKind.PLAN | EngineEventKind.TASK:
                for task in event.tasks if event.kind is EngineEventKind.PLAN else [event.task]:
                    if task is None:
                        continue
                    if task.id not in self.task_cards:
                        card = TaskCard(task)
                        self.task_cards[task.id] = card
                        await self.mount(card)
                    else:
                        card = self.task_cards[task.id]
                        card.worker_task = task
                        card.update_task()
            case EngineEventKind.ERROR | EngineEventKind.STATUS | EngineEventKind.MEMORY:
                if event.kind is EngineEventKind.ERROR:
                    self._error_streams.add(sid)
                role = "error" if event.kind is EngineEventKind.ERROR else "orchestrator"
                text = f"Memory saved · {event.text}" if event.kind is EngineEventKind.MEMORY else event.text
                await self.add_message(ChatMessage(role, text))
        if follow and event.kind is not EngineEventKind.STREAM:
            self.follow_end()

    async def flush_streams(self) -> None:
        if not (self._dirty or self._dirty_tasks):
            return
        follow = self.is_vertical_scroll_end
        dirty, self._dirty = self._dirty, set()
        for bubble in dirty:
            if bubble.is_mounted:
                await bubble.render_stream()
        for task_id in self._dirty_tasks:
            card = self.task_cards.get(task_id)
            if card and card.worker_task.status is TaskStatus.RUNNING:
                card.output.update(self._worker_text[task_id])
        self._dirty_tasks.clear()
        if follow:
            self.follow_end()

    def refresh_timers(self) -> None:
        for card in self.task_cards.values():
            if card.worker_task.status is TaskStatus.RUNNING:
                card.title = card.render_title()
