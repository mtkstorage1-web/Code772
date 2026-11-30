"""Search, next-turn pins, and an inspected Context Pack."""

from __future__ import annotations

from collections.abc import Sequence

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from code772.memory import ContextPack, VaultStatus
from code772.tokens import TokenTelemetry, budget_bar


class ObsidianPanel(VerticalScroll):
    DEFAULT_CSS = """
    ObsidianPanel #vault-apply { margin-top: 1; }
    ObsidianPanel #context-preview { height: auto; }
    """

    class VaultRequested(Message):
        def __init__(self, path: str) -> None:
            super().__init__()
            self.path = path

    class SearchRequested(Message):
        def __init__(self, query: str) -> None:
            super().__init__()
            self.query = query

    class PinToggled(Message):
        def __init__(self, ref: str) -> None:
            super().__init__()
            self.ref = ref

    class DistillRequested(Message):
        """Save this session's handoff note now (one-off)."""

    class AutoDistillToggled(Message):
        """Flip ``distill_memory``: auto-save model-proposed ```memory``` blocks after each turn."""

    class CloseRequested(Message):
        pass

    def compose(self) -> ComposeResult:
        yield Static("Obsidian", classes="panel-title")
        yield Static("Reading vault…", id="vault-status", markup=False)
        with Horizontal(classes="path-row"):
            yield Input(placeholder="Vault path", id="vault-path")
            yield Button("Switch", id="vault-apply", compact=True)
        yield Static("SEARCH", classes="section-title")
        yield Input(placeholder="Filter notes or headings", id="vault-search")
        yield OptionList(id="vault-results")
        yield Static("NEXT-TURN PINS", classes="section-title")
        yield OptionList(id="vault-pins")
        yield Static("CONTEXT PACK", classes="section-title")
        yield Static("Send a message or pin a section.", id="context-preview", markup=False)
        with Horizontal(classes="button-row"):
            yield Button("Distill & Save Memory", id="distill", compact=True)
            yield Button("Close", id="vault-close", compact=True)
        with Horizontal(classes="button-row"):
            yield Button("Auto-Distill: off", id="auto-distill", compact=True)

    def set_status(self, status: VaultStatus) -> None:
        label = self.query_one("#vault-status", Static)
        label.update(Text(f"{status.label} · {status.message}"))
        label.set_class(status.ok, "vault-ok")
        label.set_class(not status.ok, "vault-bad")
        self.query_one("#vault-path", Input).value = str(status.path)

    def show_auto_distill(self, enabled: bool) -> None:
        button = self.query_one("#auto-distill", Button)
        button.label = f"Auto-Distill: {'on' if enabled else 'off'}"
        button.set_class(enabled, "active")
        button.tooltip = (
            "Model-proposed memory blocks are saved to _ai-memory after successful turns" if enabled
            else "Model-proposed memory blocks are ignored (use /remember or Distill & Save)"
        )

    def show_results(self, refs: Sequence[tuple[str, str]], pins: Sequence[str]) -> None:
        options = [Option(Text(("● " if ref in pins else "○ ") + label), id=ref) for ref, label in refs]
        results = self.query_one("#vault-results", OptionList)
        highlighted = results.highlighted_option
        results.set_options(options or [Option("No matching notes", disabled=True)])
        if highlighted:
            for index, option in enumerate(options):
                if option.id == highlighted.id:
                    results.highlighted = index
                    break

    def show_pins(self, pins: Sequence[str]) -> None:
        options = [Option(Text(f"× {pin}"), id=pin) for pin in pins]
        self.query_one("#vault-pins", OptionList).set_options(options or [Option("No pins", disabled=True)])

    def show_pack(self, pack: ContextPack, telemetry: TokenTelemetry, *, preview: bool = False) -> None:
        prefix = "Preview" if preview else "Injected"
        lines = [
            f"{prefix} · {pack.tokens}/{pack.budget} estimated tokens",
            budget_bar(pack.tokens, pack.budget),
            f"Vault + history · {pack.raw_tokens:,} estimated tokens",
            f"Total {telemetry.summary()}",
        ]
        lines.extend(
            f"T{item.tier} · {item.path + ' · ' if item.path else ''}{item.label} · {item.tokens} tok"
            + (" · truncated" if item.truncated else "")
            for item in pack.items
        )
        self.query_one("#context-preview", Static).update(Text("\n".join(lines)))

    @on(Input.Changed, "#vault-search")
    def _search(self, event: Input.Changed) -> None:
        self.post_message(self.SearchRequested(event.value))

    @on(Input.Submitted, "#vault-path")
    @on(Button.Pressed, "#vault-apply")
    def _switch(self) -> None:
        self.post_message(self.VaultRequested(self.query_one("#vault-path", Input).value))

    @on(OptionList.OptionSelected, "#vault-results")
    @on(OptionList.OptionSelected, "#vault-pins")
    def _pin(self, event: OptionList.OptionSelected) -> None:
        if event.option_id:
            self.post_message(self.PinToggled(event.option_id))

    @on(Button.Pressed, "#distill")
    def _distill(self) -> None:
        self.post_message(self.DistillRequested())

    @on(Button.Pressed, "#auto-distill")
    def _auto_distill(self) -> None:
        self.post_message(self.AutoDistillToggled())

    @on(Button.Pressed, "#vault-close")
    def _close(self) -> None:
        self.post_message(self.CloseRequested())
