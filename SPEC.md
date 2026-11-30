# code772 — WezTerm Multi-AI Agent Cockpit Specification

## 1. Goal & Success Criteria
Build a rich, visual, WezTerm-first terminal user interface (`code772`) in `/Users/kngightzzy/code772` that serves as the user's primary AI chat interface, unifying three locally installed AI CLIs into a flexible **Thinker + Workers** architecture backed by a **least-token Obsidian memory engine**.

### Supported AI Backends (Local Subscriptions, Zero Extra API Keys)
1. **Gemini 4 Neon** via `agy` CLI
   - Default model: `gemini-4-neon-xhigh`, default effort: `xhigh`
   - Effort variants: `low` (`gemini-4-neon-low`), `medium` (`gemini-4-neon-medium`), `high` (`gemini-4-neon-high`), `xhigh` (`gemini-4-neon-xhigh`)
   - Invocation: `agy -p <prompt> --model <model_id> --effort <effort> --output-format stream-json --mode <plan|accept-edits|auto> [--conversation <id>] [--add-dir <dir>]`
2. **Claude Opus 5.5** via `claude` CLI
   - Default model: `claude-opus-5-5`, default effort: `medium`
   - Effort variants: `low`, `medium`, `high`, `xhigh`, `max`
   - Invocation: `claude -p <prompt> --model claude-opus-5-5 --effort <effort> --output-format stream-json --verbose --include-partial-messages [--resume <session_id>] [--add-dir <dir>]` + (`--permission-mode plan` when read-only OR `--dangerously-skip-permissions` when write-enabled)
3. **Codex GPT 6.2-sol** via `codex` CLI
   - Default model: `gpt-6.2-sol`, default effort: `low`
   - Effort variants: `low`, `medium`, `high`, `xhigh`
   - Invocation: `codex exec -m gpt-6.2-sol -c model_reasoning_effort="<effort>" --json --skip-git-repo-check -C <cwd> -s <read-only|workspace-write> [--add-dir <dir>] <prompt>` (and `codex exec resume <thread_id> ...` for resuming an existing thread, passing `-m`, `-c`, `--json`, `--skip-git-repo-check`, and prompt)

### Core Capabilities & Success Criteria
1. **Dynamic Thinker & Worker Role Assignment**:
   - Any of the 3 AIs (`gemini`, `claude`, `codex`) can be selected as the active **Thinker**, and any subset of the 3 AIs can be toggled ON/OFF as **Workers**, each with individually configurable effort level and write permissions.
   - Instant one-click/hotkey presets (`Neon Thinker`, `Opus Thinker`, `Codex Thinker`, `Solo Direct`) plus manual per-agent toggles in the visual left roster panel.
   - Seamless cross-model Thinker switching mid-conversation via compact Obsidian session handoff (<350 tokens) rather than replaying full chat transcripts.
2. **Visual WezTerm Terminal Interface (Python Textual, Rosé Pine Moon theme)**:
   - Palette matching user's WezTerm/tmux setup: base `#232136`, surface `#2a273f`, overlay `#393552`, text `#e0def4`, muted `#908caa`, Claude `#c4a7e7`, Gemini `#9ccfd8`, Codex `#f6c177`, error `#eb6f92`, Obsidian `#3e8fb0`.
   - Full mouse + keyboard support, responsive layout, OSC 2 dynamic tab/window title.
   - **Top Header Bar**: Active Thinker badge, active Workers status, Obsidian connection & live token-savings pill, workspace cwd, optional non-blocking quota readout from `~/agent-widget/stats.py` if present.
   - **Left Sidebar (Visual Agent Manager)**:
     - Interactive Thinker selector & effort cycler
     - Interactive Worker toggles, specialization tags, & effort cyclers
     - Live ASCII/Unicode **Orchestration Topology Graph** updating in real time as Thinker plans, dispatches parallel Workers, and synthesizes results
     - Preset quick buttons
   - **Center Main Chat Canvas**:
     - Streaming Markdown messages color-coded per AI (`Gemini 4 Neon`, `Claude Opus 5.5`, `Codex GPT 6.2-sol`, `Orchestrator`, `User`)
     - Collapsible Thinking/Reasoning and Tool-Call panels
     - Embedded collapsible Worker Task Cards showing worker model, role, elapsed timer, status (`queued`/`running`/`done`/`error`), and output
     - Rich composer with multiline input (`Enter` to send, `Shift+Enter` or `Ctrl+J` for newline), slash commands (`/thinker`, `/worker`, `/effort`, `/mode`, `/preset`, `/vault`, `/mem`, `/remember`, `/handoff`, `/sessions`, `/clear`, `/help`), and `@note` Obsidian autocomplete/pinning
   - **Right Collapsible Drawer (`Ctrl+O`) — Obsidian Least-Token Memory Panel**:
     - Vault status & path switcher
     - Live search across vault notes + pin/unpin notes or `#headings` for the next turn
     - Active Context Pack preview (exact notes/sections selected, token estimate vs budget bar, total tokens saved vs raw vault+history)
     - Quick "Distill & Save Memory" button
3. **Orchestration Engine (`auto` | `solo` | `loop`)**:
   - `auto`: Pack Obsidian Context -> Thinker answers directly OR emits a ```` ```dispatch ```` JSON block -> Orchestrator runs independent worker tasks in parallel (respecting `depends_on` DAG waves & per-file write locks so concurrent workers never collide on the same file) -> Thinker synthesizes concise worker outputs -> Optional memory distillation into Obsidian `_ai-memory/`.
   - `solo`: Direct chat with the active Thinker + Obsidian Context Pack (zero worker dispatch overhead).
   - `loop`: Thinker specs -> Builder Worker implements -> Critic Worker reviews adversarially -> iterates up to 3 rounds until `<CONVERGED>`.
   - Cancellation (`Ctrl+C` / cancel button) cleanly terminates active subprocess groups (`SIGTERM` -> `SIGKILL`) without freezing the UI.
4. **Least-Token Obsidian Memory Engine**:
   - Default vault auto-detected from `~/Library/Application Support/obsidian/obsidian.json` (falling back to `/Users/kngightzzy/Documents/Obsidian/Obsidian`), overridable via config/CLI/TUI.
   - Dedicated structured subfolder `<vault>/_ai-memory/`:
     - `00-INDEX.md` (auto-maintained compact Map of Content with `[[wikilinks]]` and 1-line summaries)
     - `10-Projects/` (project architecture & state notes)
     - `20-Decisions/` (atomic ADR/decision notes)
     - `30-Facts/` (preferences & reusable patterns)
     - `40-Sessions/` (compact cross-AI session handoffs)
   - Local SQLite FTS5 index stored **outside** the vault at `~/.local/share/code772/index.sqlite` (so iCloud/Obsidian Sync never chokes on SQLite files). Incremental mtime-based re-indexing.
   - **3-Tier Progressive Disclosure**:
     - Tier 0: Tiny index header (active project summary + top candidate note titles/1-line summaries)
     - Tier 1: Heading-sliced BM25/FTS5 + tag + 1-hop `[[wikilink]]` + recency-ranked sections stripped of boilerplate
     - Tier 2: Explicitly pinned / `@note` references
   - Strict deterministic token budget caps (default: `900` tokens Thinker context, `450` tokens per Worker, `350` tokens session handoff) + live telemetry tracking raw vault/history tokens vs injected tokens (% saved).
   - Graceful macOS TCC `PermissionError` handling (never crashes if macOS hasn't granted Documents access yet; shows clear status + lets user switch vault path or grant permission).
5. **CLI Entrypoint & WezTerm Launcher**:
   - `code772` launches the TUI inside the current WezTerm terminal (with `--cwd`, `--vault`, `--thinker`, `--mode`, `--wezterm`, `init-vault`, `doctor` subcommands/flags).
   - `--wezterm` opens a dedicated WezTerm window/tab running `code772` (locating `wezterm` in PATH or `/Users/kngightzzy/WezTerm-macos-20261121-002403-ee6f3044/WezTerm.app/Contents/MacOS/wezterm` or `/Applications/WezTerm.app/Contents/MacOS/wezterm`).

## 2. Constraints & Non-Goals
- **Constraints**:
  - Python 3.11+ (`python3` is 3.14.7 on this machine) with `textual`, `rich`, `pyyaml` (minimal dependencies, zero heavy ML/embedding libraries so startup is <500ms and offline indexing is instantaneous).
  - Never interpolate user prompts or file paths into shell strings (`subprocess` / `asyncio.create_subprocess_exec` with argument lists only).
  - Never modify or overwrite the user's personal Obsidian notes outside `<vault>/_ai-memory/`; all reads outside `_ai-memory/` are strictly read-only.
  - All CLI adapters must parse NDJSON defensively (surviving malformed lines, unknown event types, plain-text fallback, and non-zero exit codes) and support clean cancellation.
  - Keep all modules clean, typed, well-structured, and covered by fast automated unit + Textual Pilot TUI tests (`pytest`).
- **Non-Goals**:
  - Do NOT build a web browser server or Electron/Tauri app; this is a pure WezTerm terminal application.
  - Do NOT require cloud API keys or vector database daemons (use local CLIs + local SQLite FTS5).
  - Do NOT spawn live `agy`/`claude`/`codex` network calls inside automated unit tests (use deterministic mocked subprocess/adapter fakes in `pytest`).

## 3. Target Directory & Module Layout (`/Users/kngightzzy/code772`)
```
/Users/kngightzzy/code772/
├── SPEC.md
├── README.md
├── pyproject.toml
├── bin/
│   └── code772                  # Executable launcher using project .venv
├── src/
│   └── code772/
│       ├── __init__.py
│       ├── cli.py               # Entrypoint: TUI launch, --wezterm, init-vault, doctor
│       ├── config.py            # Config model, presets, persistence (~/.config/code772/config.json), vault auto-detect
│       ├── models.py            # Dataclasses: AgentId, RoleConfig, StreamEvent, WorkerTask, ChatMessage, SessionState
│       ├── tokens.py            # Deterministic token estimation, truncation, savings telemetry
│       ├── adapters/
│       │   ├── __init__.py
│       │   ├── base.py          # Abstract AgentAdapter, subprocess runner, clean process-group cancellation
│       │   ├── agy.py           # Gemini 4 Neon (agy CLI) streaming adapter
│       │   ├── claude.py        # Claude Opus 5.5 (claude CLI) streaming adapter
│       │   └── codex.py         # Codex GPT 6.2-sol (codex exec CLI) streaming adapter
│       ├── memory/
│       │   ├── __init__.py
│       │   ├── vault.py         # Obsidian vault init (_ai-memory/), frontmatter R/W, MOC updater, TCC-safe IO
│       │   ├── indexer.py       # Incremental SQLite FTS5 + heading/tag/wikilink indexer (stored outside vault)
│       │   └── retriever.py     # 3-tier progressive disclosure Context Pack builder + session handoff distiller
│       ├── orchestrator/
│       │   ├── __init__.py
│       │   ├── protocol.py      # Prompts, ```dispatch``` & ```memory``` block parsers, validation
│       │   ├── engine.py        # Thinker <-> Parallel Worker DAG engine (auto/solo/loop), file locks, handoff
│       │   └── sessions.py      # Local session persistence & resume (~/.local/share/code772/sessions/)
│       ├── telemetry/
│       │   ├── __init__.py
│       │   └── quota.py         # Optional async reader for ~/agent-widget/stats.py
│       └── ui/
│           ├── __init__.py
│           ├── theme.tcss       # Rosé Pine Moon Textual stylesheet
│           ├── widgets/
│           │   ├── __init__.py
│           │   ├── header_bar.py    # Top status bar (Thinker, Workers, Obsidian savings, quota)
│           │   ├── roster.py        # Left panel: Thinker/Worker cards, effort cyclers, presets, live topology graph
│           │   ├── chat_view.py     # Center chat feed: streaming markdown, collapsible thinking/tools, worker cards
│           │   ├── composer.py      # Multiline prompt box, slash commands & @note completion hints
│           │   └── obsidian_panel.py# Right drawer: vault search, context pack preview, token bar, pin/save actions
│           ├── modals.py        # Settings/Vault picker modal, Session picker modal, Help modal
│           └── app.py           # Main Textual App wiring events, hotkeys, slash commands, orchestrator
└── tests/
    ├── test_adapters.py         # NDJSON parsing, CLI argv generation, cancellation, error handling
    ├── test_memory.py           # Vault init, FTS5 indexing, heading slicing, wikilink boost, budget enforcement
    ├── test_orchestrator.py     # Auto/solo/loop flows, DAG waves, file locks, handoff switching
    └── test_tui.py              # Textual headless Pilot tests (presets, thinker swap, chat turn, Obsidian drawer)
```
