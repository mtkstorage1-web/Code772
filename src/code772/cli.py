"""Command-line entry point and WezTerm launcher."""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from code772 import __version__
from code772.adapters import resolve_binary
from code772.adapters.agy import agy_mcp_warning, detect_blocking_agy_mcps
from code772.config import QUOTA_SCRIPT, Config, load_config
from code772.memory import Vault
from code772.models import AgentId, Mode
from code772.process import command_line, utf8_env

WEZTERM_LOCATIONS = (
    Path("~/WezTerm-macos-20261121-002403-ee6f3044/WezTerm.app/Contents/MacOS/wezterm").expanduser(),
    Path("/Applications/WezTerm.app/Contents/MacOS/wezterm"),
)


def _parser() -> argparse.ArgumentParser:
    # Suppressed defaults allow these flags on either side of a subcommand.
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument("--cwd", type=Path, default=argparse.SUPPRESS, help="agent workspace directory")
    options.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Obsidian vault directory")
    options.add_argument("--thinker", default=argparse.SUPPRESS, help="gemini, claude, codex or codex2")
    options.add_argument("--model", default=argparse.SUPPRESS, help="model ID for the selected Thinker")
    options.add_argument("--mode", choices=list(Mode), default=argparse.SUPPRESS)
    parser = argparse.ArgumentParser(prog="code772", description="WezTerm multi-AI cockpit", parents=[options])
    parser.add_argument("--version", action="version", version=f"code772 {__version__}")
    parser.add_argument("--wezterm", action="store_true", help="open in a separate WezTerm window")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("init-vault", parents=[options], help="initialize the vault's _ai-memory folder")
    commands.add_parser("doctor", parents=[options], help="check paths and dependencies")
    return parser


def find_wezterm() -> str | None:
    if os.name == "nt":
        return shutil.which("wezterm")
    return shutil.which("wezterm") or next(
        (str(path) for path in WEZTERM_LOCATIONS if path.is_file() and os.access(path, os.X_OK)),
        None,
    )


def _launch_wezterm(config: Config, model_id: str | None = None) -> int:
    wezterm = find_wezterm()
    if wezterm is None:
        print("code772: WezTerm executable not found", file=sys.stderr)
        return 1
    argv = [
        wezterm, "start", "--cwd", str(config.cwd), "--",
        sys.executable, "-m", "code772", "--cwd", str(config.cwd),
        "--vault", str(config.resolved_vault()), "--thinker", str(config.thinker), "--mode", str(config.mode),
    ]
    if model_id is not None:
        argv += ["--model", model_id]
    if os.name == "nt":
        return subprocess.run(command_line(argv), check=False, env=utf8_env()).returncode
    return subprocess.run(argv, check=False).returncode


def _doctor(config: Config) -> int:
    from importlib.metadata import PackageNotFoundError, version

    print(f"code772 {__version__} · Python {sys.version.split()[0]}")
    ok = True
    for dependency in ("textual", "rich", "pyyaml"):
        try:
            installed = version(dependency)
        except PackageNotFoundError:
            installed = "missing"
            ok = False
        print(f"{dependency}: {installed}")
    for agent in AgentId:
        binary = resolve_binary(agent.info.cli)
        print(f"{agent.info.cli}: {binary or 'missing'}")
        ok &= binary is not None
    blockers = detect_blocking_agy_mcps()
    if blockers:
        print(f"Warning: {agy_mcp_warning(blockers)}")
    print(f"WezTerm: {find_wezterm() or 'missing (optional)'}")
    print(f"Workspace: {config.cwd}")
    status = Vault(config.resolved_vault()).status()
    print(f"Obsidian: {status.path} · {status.label} · {status.message}")
    try:
        with sqlite3.connect(":memory:") as connection:
            connection.execute("CREATE VIRTUAL TABLE probe USING fts5(body)")
        print("SQLite FTS5: available")
    except sqlite3.Error as exc:
        print(f"SQLite FTS5: {exc}")
        ok = False
    quota = config.quota_path
    if quota is None or quota.expanduser() == QUOTA_SCRIPT:
        print("Quota: local caches (optional)")
    else:
        print(f"Quota: {quota if quota.expanduser().is_file() else 'script missing (optional)'}")
    return 0 if ok and status.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.wezterm and args.command:
        parser.error("--wezterm is only used when launching the cockpit")
    cfg = load_config()
    try:
        if hasattr(args, "cwd"):
            cfg.cwd = args.cwd.expanduser().resolve()
        if not cfg.cwd.is_dir():
            raise ValueError(f"workspace directory not found: {cfg.cwd}")
        if hasattr(args, "vault"):
            vault = args.vault.expanduser()
            cfg.vault = vault if vault.is_absolute() else cfg.cwd / vault
        if hasattr(args, "thinker"):
            cfg.set_thinker(args.thinker)
        if hasattr(args, "model"):
            cfg.set_model(cfg.thinker, args.model)
        if hasattr(args, "mode"):
            cfg.mode = Mode.parse(args.mode)
        if args.command == "doctor":
            return _doctor(cfg)
        if args.command == "init-vault":
            vault = Vault(cfg.resolved_vault())
            created = vault.init()
            print(f"{vault.memory_dir} ({len(created)} paths created)")
            return 0
        if args.wezterm:
            return _launch_wezterm(cfg, cfg.thinker_role.model_id if hasattr(args, "model") else None)
        from code772.ui.app import Code772App

        app = Code772App(cfg)
        app.run()
        return app.return_code or 0
    except (OSError, ValueError) as exc:
        print(f"code772: {exc}", file=sys.stderr)
        return 1
