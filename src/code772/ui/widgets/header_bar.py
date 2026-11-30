"""Top status bar: Thinker badge, Workers, mode, Obsidian savings pill, cwd, quota."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from rich.text import Text
from textual.events import Resize
from textual.widgets import Static

from code772.config import Config
from code772.models import AgentId, Mode

# wezterm.lua glass palette (Apple dark chrome) + Rosé Pine Moon accents.
CHROME = "#1c1c1e"      # bar / chrome glass
PILL = "#232326"        # inactive glass pill
PILL_ACTIVE = "#323236"  # active glass pill
TEXT = "#f2f2f7"
MUTED = "#98989d"
HAIRLINE = "#48484e"
OBSIDIAN = "#3e8fb0"
ERROR = "#eb6f92"

@dataclass(slots=True)
class HeaderState:
    thinker: AgentId = AgentId.GEMINI
    effort: str = ""
    workers: list[tuple[AgentId, str]] = field(default_factory=list)
    mode: str = "auto"
    vault_label: str = "…"
    vault_ok: bool = False
    savings: str = ""
    cwd: str = ""
    quota: str = ""
    phase: str = ""
    model_label: str = ""
    model_short: str = ""
    worker_models: dict[AgentId, str] = field(default_factory=dict)
    show_obsidian: bool = True

    def sync_roles(self, cfg: Config) -> None:
        workers = cfg.enabled_workers() if cfg.mode is not Mode.SOLO else []
        self.thinker = cfg.thinker
        self.mode = str(cfg.mode)
        self.effort = cfg.thinker_effort
        self.model_label = cfg.thinker_role.display_model
        self.model_short = cfg.thinker_role.short_model
        self.workers = [(role.agent, role.effective_effort) for role in workers]
        self.worker_models = {role.agent: role.short_model for role in workers}


def short_path(path: str, width: int = 28) -> str:
    home = str(Path.home())
    if path == home or path.startswith(home + "/"):
        path = "~" + path[len(home):]
    if len(path) <= width:
        return path
    return "…" + path[-(width - 1):]


_VAULT_SHORT = {"connected (no _ai-memory)": "no _ai-memory", "permission denied": "denied"}

# Detail sacrificed, in order, until the header fits the available cells.
DROP_ORDER = (
    "quota", "cwd_long", "savings_detail", "wide_sep", "workers_label", "vault_long",
    "display_name", "worker_effort", "obsidian_word", "phase_text", "cwd", "effort", "savings",
    "worker_names", "brand",
)


def _build(state: HeaderState, dropped: frozenset[str]) -> Text:
    def keep(feature: str) -> bool:
        return feature not in dropped

    t = Text(no_wrap=True, overflow="ellipsis")
    # Brand pill: obsidian diamond glyph on a glass pill, never a solid colour block.
    if keep("brand"):
        t.append(" ◆", style=f"bold {OBSIDIAN} on {PILL}")
        t.append(" code772 ", style=f"bold {TEXT} on {PILL}")
    else:
        t.append("◆", style=f"bold {OBSIDIAN}")
    t.append(" ")
    color = state.thinker.color
    name = (state.model_label or state.thinker.display) if keep("display_name") else (
        state.model_short or state.thinker.info.short
    )
    # Active Thinker = active tab: #323236 pill, crisp bold label, AI-coloured glyph.
    t.append(" ✦", style=f"bold {color} on {PILL_ACTIVE}")
    t.append(f" {name} ", style=f"bold {TEXT} on {PILL_ACTIVE}")
    if state.effort and keep("effort"):
        t.append(f" {state.effort}", style=color)
    sep = "  │ " if keep("wide_sep") else " │ "
    t.append(sep, style=HAIRLINE)
    if keep("workers_label"):
        t.append("Workers ", style=MUTED)
    if state.workers:
        for agent, effort in state.workers:
            if keep("worker_names"):
                t.append("● ", style=agent.color)
                t.append(state.worker_models.get(agent, agent.info.short), style=f"bold {TEXT}")
            else:
                t.append(f"●{agent.info.short[:1]}", style=f"bold {agent.color}")
            t.append(f"·{effort} " if effort and keep("worker_effort") else " ", style=MUTED)
    else:
        t.append("off ", style=MUTED)
    t.append("│ ", style=HAIRLINE)
    t.append(f"{state.mode}", style=f"bold {TEXT}")
    if state.phase:
        t.append(f" ⟳ {state.phase}" if keep("phase_text") else " ⟳", style=f"italic {OBSIDIAN}")
    if state.show_obsidian:
        t.append(sep, style=HAIRLINE)
        glyph_color = OBSIDIAN if state.vault_ok else ERROR
        label = state.vault_label if keep("vault_long") else _VAULT_SHORT.get(state.vault_label, state.vault_label)
        t.append(" ⬢", style=f"bold {glyph_color} on {PILL}")
        t.append(f" Obsidian {label} " if keep("obsidian_word") else f" {label} ",
                 style=f"{TEXT if state.vault_ok else ERROR} on {PILL}")
        if state.savings and keep("savings"):
            savings = state.savings if keep("savings_detail") else state.savings.split(" (")[0]
            t.append(f" {savings}", style=OBSIDIAN)
    if state.cwd and keep("cwd"):
        t.append(sep, style=HAIRLINE)
        t.append(short_path(state.cwd, 28 if keep("cwd_long") else 16), style=MUTED)
    if state.quota and keep("quota"):
        t.append(sep, style=HAIRLINE)
        t.append(f"quota {state.quota}", style=MUTED)
    return t


def render_header(state: HeaderState, width: int = 160) -> Text:
    """Render the header so it fits in ``width`` cells, dropping detail by priority
    (see ``DROP_ORDER``). As a last resort the line is cropped with an ellipsis,
    so it never exceeds ``width``."""
    width = max(1, width)
    dropped: set[str] = set()
    text = _build(state, frozenset(dropped))
    for feature in DROP_ORDER:
        if text.cell_len <= width:
            return text
        dropped.add(feature)
        text = _build(state, frozenset(dropped))
    if text.cell_len > width:
        text.truncate(width, overflow="ellipsis")
    return text


class HeaderBar(Static):
    """Single-line status bar docked at the top."""

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__("", id=id, markup=False)
        self.state = HeaderState()

    def set_state(self, state: HeaderState) -> None:
        # No tooltip: a hover tooltip here floated over the roster's THINKER controls.
        self.state = state
        self._render_state()

    def _render_state(self) -> None:
        width = self.size.width or 160
        self.update(render_header(self.state, width))

    def on_resize(self, event: Resize) -> None:
        self._render_state()

    @property
    def plain(self) -> str:
        return render_header(self.state, self.size.width or 160).plain
