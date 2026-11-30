"""Optional quota readout from agent-widget caches or a custom stats script."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from code772.process import background_options, close_windows_pipes, create_subprocess

PROVIDERS = (("claude", "Opus"), ("codex", "Codex"), ("codex2", "Codex2"), ("codex3", "Codex3"), ("agy", "Neon"))


@dataclass(slots=True)
class QuotaInfo:
    providers: dict[str, dict[str, Any]] = field(default_factory=dict)
    error: str = ""

    def summary(self) -> str:
        if self.error:
            return ""
        parts = []
        for key, label in PROVIDERS:
            data = self.providers.get(key) or {}
            h5 = data.get("h5")
            if isinstance(h5, (int, float)):
                parts.append(f"{label} {h5:.0f}%")
        return " · ".join(parts)


def parse_stats(text: str) -> QuotaInfo:
    try:
        data = json.loads(text.strip().splitlines()[-1]) if text.strip() else None
    except (ValueError, IndexError):
        return QuotaInfo(error="unparseable stats output")
    if not isinstance(data, dict):
        return QuotaInfo(error="unexpected stats output")
    return QuotaInfo(providers={k: v for k, v in data.items() if isinstance(v, dict)})


def read_cached_quota(
    claude_cache: Path | str = "~/.claude/statusline-cache.json",
    codex_cache: Path | str = "~/.cache/agent-widget/codex.json",
    agy_cache: Path | str | None = None,
    codex2_cache: Path | str = "~/.cache/agent-widget/codex2.json",
) -> QuotaInfo:
    """Read the five-hour percentages without refreshing any provider's cache."""
    if agy_cache is None:
        agy_cache = Path(tempfile.gettempdir() if os.name == "nt" else "/tmp") / "agent-widget-agy.json"
    providers = {}
    for name, path, keys in (
        ("claude", claude_cache, ("rate_limits", "five_hour", "used_percentage")),
        ("codex", codex_cache, ("d", "h5")),
        ("codex2", codex2_cache, ("d", "h5")),
        ("agy", agy_cache, ("d", "h5")),
    ):
        try:
            value = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        if type(value) in (int, float) and -sys.float_info.max <= value <= sys.float_info.max:
            providers[name] = {"h5": value}
    return QuotaInfo(providers=providers)


async def read_quota(
    script: Path | None, timeout: float = 4.0, python: str | None = None, *, kill_grace: float = 1.0,
) -> QuotaInfo | None:
    """Run the stats script (if present) in its own process group with a timeout. Never raises
    (except for cancellation, which still tears the group down first).

    On timeout or cancellation the *whole process group* is killed and pipe
    shutdown is bounded by ``kill_grace``, so a descendant holding stdout open
    can never hang the reader. Survivors of a successful run are reaped too.
    """
    if script is None or not Path(script).is_file():
        return None
    try:
        proc = await create_subprocess(
            python or sys.executable, str(script),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            **background_options(new_session=True),
        )
    except OSError as exc:
        return QuotaInfo(error=str(exc))
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError, asyncio.CancelledError) as exc:
        await _kill_group(proc, kill_grace)
        if isinstance(exc, asyncio.CancelledError):
            raise
        return QuotaInfo(error="timeout")
    if os.name != "nt":
        _signal_group(proc.pid, signal.SIGKILL)  # reap any lingering descendants
    return parse_stats(out.decode("utf-8", errors="replace"))


def _signal_group(pid: int, sig: signal.Signals) -> None:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        return
    except OSError:
        with contextlib.suppress(OSError):
            os.kill(pid, sig)


async def _kill_group(proc: asyncio.subprocess.Process, grace: float) -> None:
    if os.name == "nt":
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        close_windows_pipes(proc)
    else:
        _signal_group(proc.pid, signal.SIGKILL)
    # Killing the group closes every inherited pipe; waiting is still bounded.
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), timeout=grace)
