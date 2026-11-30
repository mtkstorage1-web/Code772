"""WezTerm glass UI/UX: native ANSI transparency, header pills, roster polish,
live thinking indicator, composer/drawer/modal glass. Fake adapters only."""

import asyncio
import json
import re

import pytest
from rich.color import ColorType
from textual.widgets import Button, Footer, Label, Static, Switch

from code772.adapters.claude import ClaudeAdapter
from code772.config import Config
from code772.models import AgentId, ChatMessage, EventKind, StreamEvent
from code772.orchestrator import EngineEvent, EngineEventKind
from code772.ui.app import Code772App
from code772.ui.modals import HelpModal
from code772.ui.widgets import MessageBubble, PromptArea
from code772.ui.widgets.chat_view import SPINNER, tool_label
from code772.ui.widgets.header_bar import HeaderState, render_header

STATUS_RE = re.compile(rf"^[{SPINNER}] (Thinking…|Running .+…) · \d+\.\ds$")


class FakeAgent:
    def __init__(self, agent, gate=None):
        self.agent = agent
        self.gate = gate
        self.calls = []

    async def stream(self, prompt, **options):
        self.calls.append((prompt, options))
        if self.gate is not None:
            yield StreamEvent(EventKind.THINKING, self.agent, "pondering")
            yield StreamEvent(EventKind.TOOL_CALL, self.agent, "Read README.md", data={"tool": "Read"})
            await self.gate.wait()
        yield StreamEvent(EventKind.TEXT, self.agent, f"Reply from {self.agent}")
        yield StreamEvent(EventKind.SESSION, self.agent, f"{self.agent}-s")

    async def cancel(self):
        pass


def make_app(tmp_path, monkeypatch, gate=None):
    monkeypatch.setenv("CODE772_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CODE772_DATA_DIR", str(tmp_path / "data"))
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Roadmap.md").write_text("# Review\nSchedule a checkpoint.")
    cfg = Config(cwd=tmp_path, vault=vault, obsidian_enabled=True, quota_path=None,
                 index_path=tmp_path / "data" / "index.sqlite", sessions_dir=tmp_path / "data" / "sessions")
    fakes = {agent: FakeAgent(agent, gate) for agent in AgentId}
    return Code772App(cfg, adapters=fakes, persist_config=False)


@pytest.fixture
def app(tmp_path, monkeypatch):
    return make_app(tmp_path, monkeypatch)


async def until(pilot, predicate, timeout=3):
    async with asyncio.timeout(timeout):
        while not predicate():
            await pilot.pause(0.01)


def is_default(color) -> bool:
    return color.ansi == -1


def hexes(style) -> str:
    return str(style)


# ----------------------------------------------------------------------------- 1 native transparency
@pytest.mark.asyncio
async def test_native_ansi_color_and_ansi_default_screen(app):
    assert app.ansi_color is True and app.native_ansi_color is True
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        screen = app.screen
        assert is_default(screen.styles.background)
        assert screen.styles.color.hex.lower() == "#f2f2f7"
        # Panes are see-through: their effective background is the terminal default.
        for selector in ("#body", "#roster", "#chat", "#composer", "#topology"):
            widget = app.query_one(selector)
            assert widget.styles.background.a == 0, selector
            assert is_default(widget.background_colors[1]), selector
        assert is_default(app.query_one(Footer).styles.background)


@pytest.mark.asyncio
async def test_transparent_panes_emit_default_background_sgr49(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        chat = app.query_one("#chat")
        strip = chat.render_line(chat.size.height // 2)
        segments = [s for s in strip if s.text and s.style]
        assert segments
        for seg in segments:
            assert seg.style.bgcolor is None or seg.style.bgcolor.type is ColorType.DEFAULT
        # The whole frame is mostly glass: the terminal backdrop shows through most cells.
        total = glass = 0
        for line in app.screen._compositor.render_strips():
            for seg in line:
                if seg.style and not seg.control:
                    total += len(seg.text)
                    if seg.style.bgcolor is None or seg.style.bgcolor.type is ColorType.DEFAULT:
                        glass += len(seg.text)
        assert glass / total > 0.75


# ----------------------------------------------------------------------------- 2 header
@pytest.mark.asyncio
async def test_header_has_no_tooltip_obstructing_thinker_controls(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        app.quota = "Opus 12% · Codex 40%"
        app._update_header()
        await pilot.pause()
        assert app.header.tooltip is None
        await pilot.hover("#header", offset=(4, 0))
        await pilot.pause(0.8)  # longer than Textual's tooltip delay
        assert not any(tooltip.display for tooltip in app.screen.query("Tooltip"))
        # The THINKER pills stay the top-most widget at their own coordinates.
        for agent in AgentId:
            button = app.query_one(f"#thinker-{agent}", Button)
            widget, _ = app.screen.get_widget_at(button.region.x + 1, button.region.y)
            assert widget is button


def test_header_uses_glass_pills_not_solid_accent_blocks():
    state = HeaderState(thinker=AgentId.CLAUDE, effort="high", workers=[(AgentId.CODEX, "low")],
                        vault_label="connected", vault_ok=True, savings="12k saved", cwd="/tmp/x", quota="Opus 1%")
    for width in (40, 100, 160):
        text = render_header(state, width)
        assert text.cell_len <= width
        assert "✦" in text.plain and "⬢" in text.plain
        backgrounds = {str(span.style).split(" on ")[-1] for span in text.spans if " on " in str(span.style)}
        assert backgrounds <= {"#232326", "#323236"}, backgrounds
    full = render_header(state, 200)
    thinker_glyph = next(s for s in full.spans if full.plain[s.start:s.end] == " ✦")
    assert str(thinker_glyph.style) == "bold #c4a7e7 on #323236"  # AI-coloured glyph on the active pill
    label = next(s for s in full.spans if "Claude" in full.plain[s.start:s.end])
    assert "bold #f2f2f7 on #323236" == str(label.style)


@pytest.mark.asyncio
async def test_header_bar_is_chrome_glass(app):
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        assert app.header.styles.background.hex.lower() == "#1c1c1e"
        assert app.header.styles.height.value == 1


# ----------------------------------------------------------------------------- 3 roster
@pytest.mark.asyncio
async def test_worker_switch_is_glass_track_with_accent_thumb(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        app.config.roles[AgentId.CLAUDE].worker = True
        app.config.roles[AgentId.CODEX].worker = False
        app._sync_config()
        await pilot.pause()
        on = app.query_one("#worker-switch-claude", Switch)
        off = app.query_one("#worker-switch-codex", Switch)
        assert on.value and not off.value
        on_style = on.get_component_rich_style("switch--slider")
        off_style = off.get_component_rich_style("switch--slider")
        assert on_style.color.name == "#c4a7e7" and on_style.bgcolor.name == "#232326"
        assert off_style.color.name == "#8e8e93" and off_style.bgcolor.name == "#232326"

        def luminance(color):
            channels = [value / 255 for value in color.get_truecolor()]
            linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                      for value in channels]
            return sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))

        assert (luminance(off_style.color) + 0.05) / (luminance(off_style.bgcolor) + 0.05) >= 3
        for switch in (on, off):
            assert switch.styles.background.hex.lower() == "#232326"
            assert switch.region.height == 1  # no clunky bordered default block


@pytest.mark.asyncio
async def test_roster_pills_and_ids_intact(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        for agent in AgentId:
            for wid in (f"#thinker-{agent}", f"#worker-card-{agent}", f"#worker-switch-{agent}",
                        f"#worker-effort-{agent}", f"#worker-write-{agent}"):
                assert app.query_one(wid)
        assert app.query_one("#topology")
        active = app.query_one(f"#thinker-{app.config.thinker}", Button)
        idle = next(app.query_one(f"#thinker-{a}", Button) for a in AgentId if a is not app.config.thinker)
        assert active.has_class("active")
        assert active.styles.background.hex.lower() == "#323236"
        assert active.styles.color.hex.lower() == "#f2f2f7" and active.styles.text_style.bold
        assert idle.styles.background.hex.lower() == "#232326"
        assert idle.styles.color.hex.lower() == "#98989d"
        dot = active.label.spans[0] if hasattr(active.label, "spans") else None
        assert dot is not None and dot.style.foreground.hex.lower() == app.config.thinker.color  # AI-accent dot
        assert app.query_one("#mode-auto", Button).styles.background.hex.lower() == "#323236"


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(140, 40), (100, 30)])
async def test_specialization_text_never_clipped_mid_word(app, size):
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        for agent in AgentId:
            label = app.query_one(f"#worker-spec-{agent}", Label)
            spec = app.config.roles[agent].specialization
            shown = label.render_line(0).text.rstrip()
            if size[0] >= 125:  # default roster width: the full specialization fits
                assert shown == spec
            else:  # narrow roster: tidy ellipsis instead of a hard cut like "refacto"
                assert shown == spec or (shown.endswith("…") and spec.startswith(shown[:-1].rstrip()))


@pytest.mark.asyncio
async def test_compact_pills_stay_one_row_when_disabled_or_busy(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        for busy in (False, True):
            app.roster.disabled = busy
            app.composer.set_busy(busy)
            await pilot.pause()
            for wid in ("#send", "#cancel", "#thinker-claude", "#mode-auto", "#worker-effort-codex"):
                button = app.query_one(wid, Button)
                assert button.region.height == 1, (wid, busy)
                assert str(button.label).split()[-1] in button.render_line(0).text, (wid, busy)
        app.roster.disabled = False


# ----------------------------------------------------------------------------- 4 chat + live indicator
def test_status_line_format_and_tool_label():
    t = [10.0]
    bubble = MessageBubble(ChatMessage("assistant", "", AgentId.CLAUDE), "Thinker", live=True, clock=lambda: t[0])
    assert bubble.live and bubble.has_class("-live")
    t[0] = 13.2
    assert bubble.status_text() == "⠋ Thinking… · 3.2s"
    bubble.tick_live()
    assert bubble.frame == 1
    bubble.add_stream(StreamEvent(EventKind.TOOL_CALL, AgentId.CLAUDE, "$ ls -la", data={"tool": "shell"}))
    assert bubble.status_text() == "⠙ Running shell… · 3.2s"
    assert tool_label(StreamEvent(EventKind.TOOL_CALL, AgentId.CLAUDE, "Edit app.py")) == "Edit"
    bubble.stop_live()
    assert not bubble.live and not bubble.status.display and not bubble.has_class("-live")
    frame = bubble.frame
    bubble.tick_live()
    assert bubble.frame == frame  # stopped indicators never animate again
    # History / non-streaming bubbles are never live.
    assert not MessageBubble(ChatMessage("assistant", "done", AgentId.CLAUDE), live=True).live
    assert not MessageBubble(ChatMessage("user", "hi")).live


@pytest.mark.asyncio
async def test_live_indicator_lifecycle_via_engine_events(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        chat = app.chat
        start = EngineEvent(EngineEventKind.MESSAGE_START, stream_id="s1", agent=AgentId.CLAUDE,
                            data={"label": "Thinker"})
        await chat.handle_event(start)
        await pilot.pause()
        bubble = chat.streams["s1"]
        assert bubble.live and bubble.status.display
        status = str(bubble.status.render())
        assert STATUS_RE.match(status) and "Thinking…" in status
        first_frame = bubble.frame
        await pilot.pause(0.35)
        assert bubble.frame > first_frame  # ChatView timer animates it smoothly
        # Reasoning keeps it live; a tool call names the tool.
        await chat.handle_event(EngineEvent(EngineEventKind.STREAM, stream_id="s1", agent=AgentId.CLAUDE,
                                            stream=StreamEvent(EventKind.THINKING, AgentId.CLAUDE, "hmm")))
        await chat.handle_event(EngineEvent(EngineEventKind.STREAM, stream_id="s1", agent=AgentId.CLAUDE,
                                            stream=StreamEvent(EventKind.TOOL_CALL, AgentId.CLAUDE,
                                                               "Grep TODO", data={"tool": "Grep"})))
        await chat.flush_streams()
        await pilot.pause(0.2)
        assert bubble.live and "Running Grep…" in str(bubble.status.render())
        # A Thinker block alone is not answer text: still thinking.
        await chat.handle_event(EngineEvent(EngineEventKind.STREAM, stream_id="s1", agent=AgentId.CLAUDE,
                                            stream=StreamEvent(EventKind.TEXT, AgentId.CLAUDE, "   ")))
        await chat.flush_streams()
        assert bubble.live
        # Answer text starts streaming → indicator disappears cleanly.
        await chat.handle_event(EngineEvent(EngineEventKind.STREAM, stream_id="s1", agent=AgentId.CLAUDE,
                                            stream=StreamEvent(EventKind.TEXT, AgentId.CLAUDE, "Hello")))
        await chat.flush_streams()
        await pilot.pause()
        assert not bubble.live and not bubble.status.display
        # MESSAGE_END with no text at all also ends it.
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_START, stream_id="s2", agent=AgentId.CODEX))
        second = chat.streams["s2"]
        assert second.live
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_END, stream_id="s2", agent=AgentId.CODEX))
        assert not second.live and not second.status.display
        # A turn that stops without MESSAGE_END (cancel) never leaves a spinner behind.
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_START, stream_id="s3", agent=AgentId.GEMINI))
        third = chat.streams["s3"]
        chat.start_turn()
        assert not third.live


@pytest.mark.asyncio
async def test_live_indicator_end_to_end_turn(tmp_path, monkeypatch):
    gate = asyncio.Event()
    app = make_app(tmp_path, monkeypatch, gate)
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.indexer is not None)
        app.config.mode = app.config.mode.__class__("solo")
        prompt = app.query_one(PromptArea)
        prompt.focus()
        prompt.load_text("hello there")
        await pilot.press("enter")
        await until(pilot, lambda: any(b.live for b in app.chat.query(MessageBubble)))
        bubble = next(b for b in app.chat.query(MessageBubble) if b.live)
        await until(pilot, lambda: "Running Read…" in str(bubble.status.render()))
        assert bubble.status.display and bubble.status.region.height == 1
        gate.set()
        await until(pilot, lambda: not app._busy)
        await pilot.pause()
        assert not bubble.live and not bubble.status.display
        assert "Reply from" in bubble.message.content
        assert not any(b.live for b in app.chat.query(MessageBubble))


@pytest.mark.asyncio
async def test_message_bubble_glass_styles(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        user = await app.chat.add_message(ChatMessage("user", "Hi"))
        answer = await app.chat.add_message(ChatMessage("assistant", "Yo", AgentId.GEMINI))
        await pilot.pause()
        assert user.styles.background.hex.lower() == "#1c1c1e"
        assert user.styles.border_top == ("round", user.styles.border_top[1])
        assert user.styles.border_top[1].hex.lower() == "#323236"
        assert answer.styles.background.a == 0  # clear glass
        kind, color = answer.styles.border_left
        assert kind == "thick" and color.hex.lower() == "#9ccfd8"
        assert answer.query_one(".msg-header", Static).styles.color.hex.lower() == "#9ccfd8"


# ----------------------------------------------------------------------------- 5 composer, drawer, modal, footer
@pytest.mark.asyncio
async def test_composer_drawer_modal_and_footer_glass(app):
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        prompt = app.query_one(PromptArea)
        assert prompt.styles.background.hex.lower() == "#1c1c1e"
        assert prompt.has_focus
        kind, color = prompt.styles.border_top
        assert kind == "round" and color.hex.lower() in ("#9ccfd8", "#c4a7e7")
        assert app.query_one("#send", Button).styles.background.hex.lower() == "#323236"
        assert app.query_one("#cancel", Button).styles.color.hex.lower() == "#eb6f92"
        app.query_one("#roster").focus()
        await pilot.pause()
        assert prompt.styles.border_top[1].hex.lower() == "#323236"

        footer = app.query_one(Footer)
        key = footer.query("FooterKey").first()
        assert key.get_component_rich_style("footer-key--key").color.name == "#c4a7e7"
        assert key.get_component_rich_style("footer-key--description").color.name == "#98989d"
        assert key.styles.background.a == 0

        await pilot.press("ctrl+o")
        await pilot.pause()
        assert app.panel.styles.background.hex.lower() == "#1c1c1e"
        assert app.panel.styles.border_left[1].hex.lower() == "#323236"
        drawer = app.panel.region
        for button_id in ("#send", "#cancel"):
            assert not drawer.overlaps(app.query_one(button_id, Button).region)

        await pilot.press("f1")
        await until(pilot, lambda: isinstance(app.screen, HelpModal))
        await pilot.pause()
        box = app.screen.query_one(".modal-box")
        assert box.styles.background.hex.lower() == "#1c1c1e"
        assert box.styles.border_top[0] == "round"
        assert 0 < app.screen.styles.background.a < 1  # translucent backdrop


@pytest.mark.parametrize("kind", ["dispatch", "memory"])
async def test_live_indicator_survives_streamed_control_blocks(app, kind):
    async with app.run_test():
        chat = app.chat
        agent = AgentId.GEMINI
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_START, stream_id="s", agent=agent))
        bubble = chat.streams["s"]

        async def stream(text, **data):
            await chat.handle_event(EngineEvent(
                EngineEventKind.STREAM, stream_id="s", stream=StreamEvent(EventKind.TEXT, agent, text, data),
            ))
            await chat.flush_streams()

        for chunk in (f"```{kind}", '\n{"item": "private"}\n', "```\n"):
            await stream(chunk)
            assert bubble.live and bubble.status.display and bubble.rendered_text == ""
        await stream("Visible text")
        assert not bubble.live and bubble.rendered_text == "Visible text"
        await stream(f"```{kind}\nprivate", replace=True)
        assert bubble.live and bubble.status.display and bubble.rendered_text == ""
        await chat.handle_event(EngineEvent(EngineEventKind.MESSAGE_END, stream_id="s", agent=agent))
        assert not bubble.live and not bubble.status.display


@pytest.mark.parametrize("finish_first", [True, False])
def test_concurrent_claude_tools_keep_remaining_activity(finish_first):
    agent = AgentId.CLAUDE
    parser = ClaudeAdapter().new_parser()
    bubble = MessageBubble(ChatMessage("assistant", "", agent), live=True)

    def feed(obj):
        for event in parser.feed(json.dumps(obj)):
            bubble.add_stream(event)

    for call_id, name in (("a", "Read"), ("b", "Grep")):
        feed({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": name}]}})
    assert "Running Grep" in bubble.status_text()
    first, second = ("a", "b") if finish_first else ("b", "a")
    for call_id, label in ((first, "Running Grep" if finish_first else "Running Read"), (second, "Thinking")):
        feed({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": "ok"},
        ]}})
        assert label in bubble.status_text()
