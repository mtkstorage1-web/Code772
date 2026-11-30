# code772

A WezTerm-first cockpit for Gemini 4 Neon (`agy`), Claude Opus 5.5 (`claude`), Codex GPT 6.2-sol (`codex`), and Codex 2 GPT 6.2-sol (`codex2`). Choose a Thinker for the conversation, configure Workers for delegated tasks, and bring relevant Obsidian sections into each turn. The cockpit uses your authenticated local CLIs.

## Setup

With Python 3.11+ and uv installed, run these commands from the checkout:

```sh
uv venv
uv pip install --python .venv/bin/python -e '.[dev]'
bin/code772 doctor
bin/code772 --vault ~/Documents/Obsidian/Obsidian init-vault
bin/code772 --cwd ~/projects/my-project --thinker gemini --model gemini-4-carbon
```

Run `bin/code772 --wezterm --cwd /path/to/workspace` to open a dedicated WezTerm window. If the project environment is on your PATH, use the installed `code772` command directly.

Codex 2 uses `~/.codex-account2` as its `CODEX_HOME` and keeps its own conversation thread. Select it with `--thinker codex2` or `/thinker codex2`, or enable it as a Worker with `/worker codex2 on`. Its Worker starts disabled.

## Cockpit controls

| Key | Action |
| --- | --- |
| Enter | Send the prompt |
| Shift+Enter or Ctrl+J | Insert a newline |
| Tab / Ctrl+N | Accept / cycle slash-command and `@note` suggestions |
| Ctrl+C | Cancel the active turn |
| Ctrl+O / Ctrl+R | Toggle the Obsidian drawer / agent roster |
| Ctrl+S | Browse saved sessions |
| F2 / F3 / F4 / F5 | Neon Thinker / Opus Thinker / Codex Thinker / Solo Direct |
| F1 / Ctrl+Q | Help / quit |

Use the roster to switch Thinkers between turns, toggle Workers, cycle effort, or set RO/RW. The Thinker has its **own** RO/RW button (next to its effort, or `/thinker rw|ro`), off by default; it governs the Thinker's solo answers and auto planning turn and is never inherited from any Worker card — not even the Worker card of the agent currently acting as Thinker. Synthesis, loop spec and loop summary turns are always read-only. Thinker switches use a compact handoff. **Auto** delegates independent tasks in parallel and synthesizes the results when delegation is needed. **Solo** sends the turn straight to the Thinker. **Loop** runs a spec, builder, and critic workflow for up to three rounds. Workers start read-only; RW is an explicit per-Worker opt-in, and a dispatched task only gets write access when its Worker is RW **and** it names workspace-relative files (absolute paths, `..` and symlinks escaping the workspace are rejected). Reported writes outside the granted files fail the task. In loop mode the builder has no file list: when its Worker is RW it may edit any file inside the workspace, and only reported writes that resolve outside the workspace fail it. Concurrent writers are serialised per file; lock keys are case-insensitive (`SPEC.md` and `spec.md` are one file on APFS) and existing files also lock by device/inode, so symlink or hard-link aliases cannot write concurrently. Retrieved notes and handoffs are passed to models as untrusted data, sanitised *before* they are budgeted. Loop mode needs two enabled Workers; the critic's verdict counts only when `<CONVERGED>` is alone on the first non-empty line outside any code block, followed by at most one short confirmation sentence — any list, numbered fix item, multi-line body or failure wording after it means "not converged".

Click a Thinker or Worker model pill to see the models and thinking levels available for that agent.
Use `/model` to open the Thinker picker, `/model claude` to open Claude’s picker, or
`/model claude claude-sonnet-5-5` to set a model directly. Tab completes agent names and catalog IDs.
You can also enter a custom model ID directly. Each agent’s selection is saved in `config.json`.
Changing models keeps the current thinking level if supported and otherwise uses the new model’s default.
Orchestrator models use a fixed thinking level. Codex reads its model catalog from
`~/.codex/models_cache.json` when available. Pass `--model <model-id>` to select the Thinker model at launch.

The roster’s topology shows the current pipeline stage, activity and elapsed time for the Thinker
and workers, file locks held by running tasks, and the most recent events from the turn.

### Write boundaries — what is and is not enforced

code772 cannot sandbox the CLIs itself; it chooses CLI flags and then audits what each CLI *reports*. Be clear about the limits:

| CLI | Read-only (RO) | File-scoped RW Worker | Unscoped RW (Thinker RW, loop builder) |
| --- | --- | --- | --- |
| `claude` | `--permission-mode plan` | `--permission-mode default` plus `Edit/Write/MultiEdit(./path)` allow rules for exactly the granted files (glob characters escaped; paths with spaces, quotes, commas, parentheses or backslashes get **no** rule, so those edits are denied). Allow rules from your own Claude settings files still apply on top. | `--dangerously-skip-permissions` |
| `codex` | `-s read-only` (OS sandbox) | `-s workspace-write`: the OS sandbox allows writes anywhere in the workspace, not per file | `-s workspace-write` |
| `agy` | `--mode plan --sandbox --dangerously-skip-permissions` runs commands in plan mode inside the agy sandbox (macOS Seatbelt) | `--mode accept-edits --sandbox --dangerously-skip-permissions` allows edits anywhere the agy workspace permits | `--mode accept-edits --sandbox --dangerously-skip-permissions` by default. With `agy_auto` enabled, `--mode auto --dangerously-skip-permissions` runs without the sandbox. |

Headless `agy -p` needs `--dangerously-skip-permissions` to run shell commands. The `--sandbox` flag still applies in plan and accept-edits modes.

Per-file scope for Codex and Gemini — and for anything a CLI does without reporting it (for example shell commands) — is therefore only checked *after* the run, from the tool events the CLI emits; it is not a hard boundary. Keep Workers RO unless you trust the task, and use version control.

## Commands

| Command | Action |
| --- | --- |
| `/thinker [agent] [ro\|rw]` | Show or select the Thinker, or set the Thinker's own write permission |
| `/worker [agent [on\|off\|ro\|rw]]` | List Workers, toggle a Worker, or set its permission |
| `/model [agent] [model-id]` | Open the model picker or select a model directly |
| `/effort [agent] [level]` | Set or cycle a level supported by the selected model |
| `/mode [auto\|solo\|loop]` | Show or change the orchestration mode |
| `/preset [neon\|opus\|codex\|solo]` | Show or apply a preset |
| `/obsidian [on\|off]` | Enable or disable Obsidian memory |
| `/vault [path]` | Open the vault picker or switch vaults |
| `/mem [query]` | Open the Obsidian drawer and optionally search |
| `/remember [--overwrite] <fact>` | Save a fact to Obsidian (existing notes are only replaced when the first word is exactly `--overwrite`) |
| `/remember decision <title> \| <body>` | Save a titled decision. Also accepts `fact`, `project`, and `session` |
| `/handoff [save]` | Preview the compact handoff (writes nothing), or save it to `_ai-memory/40-Sessions/` and refresh the index |
| `/distill [on\|off]` | Show or toggle Auto-Distill (also a button in the Obsidian drawer) |
| `/sessions [id\|new]` | Browse, resume, or start a session |
| `/clear` | Start a fresh conversation while keeping saved sessions |
| `/help` | Show keyboard and command help |

Only registered commands are commands. A single unknown word such as `/foo` is reported as an unknown command; anything path-like — `/Users/me/app.py explain this`, or a single segment that exists on disk such as `/tmp is full` — is sent as ordinary chat text.

The Codex Worker card's **Acct 1** or **Acct 2** button switches accounts for both the Thinker and Worker. Switching clears the current conversation's Codex thread ID and keeps its chat history. The quota readout shows **Codex2** when `~/.cache/agent-widget/codex2.json` is available.

## Obsidian memory

Obsidian memory is off by default. Run `/obsidian on` to connect and index your vault, or `/obsidian off` to disconnect it. The setting is saved for future launches.

Search the drawer by title, content, or `note#heading`. Select a result to pin it to the next turn. Select it again or choose it from **Next-turn pins** to unpin. Inline references work too, including `@Roadmap`, `@Roadmap#Milestones`, and `@"Project Notes#Milestones"`. A sentence period after a bare reference is punctuation (`@roadmap.` pins `roadmap`), and Tab completion uses the very same token parser, from an in-memory note catalog refreshed after each index update. A folder-qualified wikilink such as `[[Projects/Roadmap]]` only resolves to a note in that folder, never to a same-named note elsewhere. Recently modified matching sections are always part of the ranking candidates.

The Context Pack shows the selected sections and estimated tokens. Default budgets are 900 tokens for the Thinker, 450 for each Worker, and 350 for a handoff. The savings estimate compares the Thinker pack with raw vault and local transcript text. **Distill & Save Memory** writes a compact session handoff under `_ai-memory/40-Sessions/`. Vault writes from the memory engine stay within `_ai-memory/` (written through `O_NOFOLLOW` directory handles). Model-proposed ```memory``` blocks are saved only when **Auto-Distill** is on (the drawer's **Auto-Distill** button, `/distill on|off`, or `distill_memory` in the config; off by default), never from a failed turn or a turn in which any Worker failed or was cancelled, and never overwrite existing notes. Handoff and `/remember` saves run in the background so the cockpit stays responsive. Note reads also go through `O_NOFOLLOW` directory handles, so a folder swapped for a symlink cannot make code772 read outside the vault. Budgets are conservative estimates: ASCII text counts about 4 characters per token and every non-ASCII character counts its UTF-8 byte length; the handoff stays strictly below its budget.

Settings live in `~/.config/code772/config.json`. The SQLite index (one database per vault, keyed by a hash of its canonical path) and saved sessions live in `~/.local/share/code772/`; index, sessions and config are refused inside the vault. If `CODE772_DATA_DIR` points inside the vault, sessions and the index fall back to `~/.local/share/code772` (or a per-user temp directory when that is inside the vault too). Symlinks that point outside the vault are never indexed, and notes or folders that become unreadable, vanish or fail to stat are dropped from the index; newly denied folders appear in the vault status after each refresh. Set `CODE772_CONFIG_DIR` and `CODE772_DATA_DIR` to override those locations. When macOS denies access, grant the terminal access to the vault in System Settings or use the picker to select another location. The optional quota readout uses `~/agent-widget/stats.py` when present.

## Tests

```sh
PYTHONPATH=src .venv/bin/pytest -v
```

Adapter and TUI tests use mocked subprocesses and scripted responses. Adapter warnings (a descendant holding the output pipe open, failed process-group cleanup, CLI warnings) are shown in the chat transcript.
