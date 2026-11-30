"""Streaming adapters for the three local AI CLIs."""

from __future__ import annotations

from code772.adapters.agy import AgyAdapter, AgyParser
from code772.adapters.base import (
    AgentAdapter,
    AgentResult,
    ProcessRunner,
    StreamParser,
    collect,
    parse_json_line,
    resolve_binary,
)
from code772.adapters.claude import ClaudeAdapter, ClaudeParser
from code772.adapters.codex import Codex2Adapter, Codex3Adapter, CodexAdapter, CodexParser
from code772.models import AgentId

__all__ = [
    "AgentAdapter",
    "AgentResult",
    "AgyAdapter",
    "AgyParser",
    "ClaudeAdapter",
    "ClaudeParser",
    "Codex2Adapter",
    "Codex3Adapter",
    "CodexAdapter",
    "CodexParser",
    "ProcessRunner",
    "StreamParser",
    "collect",
    "default_adapters",
    "parse_json_line",
    "resolve_binary",
]


def default_adapters(
    agy_auto: bool = False, allow_mcp: bool = False,
) -> dict[AgentId, AgentAdapter]:
    """Instantiate the real CLI adapters."""
    return {
        AgentId.GEMINI: AgyAdapter(full_auto=agy_auto),
        AgentId.CLAUDE: ClaudeAdapter(allow_mcp=allow_mcp),
        AgentId.CODEX: CodexAdapter(allow_mcp=allow_mcp),
        AgentId.CODEX2: Codex2Adapter(allow_mcp=allow_mcp),
        AgentId.CODEX3: Codex3Adapter(allow_mcp=allow_mcp),
    }
