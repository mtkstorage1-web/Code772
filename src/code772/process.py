"""Platform-specific subprocess launch options."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_CMD_META = re.compile(r'([()\[\]%!^"`<>&|;, *?])')


# npm's standard Node shim, with no additional environment or interpreter flags.
_NPM_NODE_SHIM = re.compile(
    r'@ECHO off\nGOTO start\n:find_dp0\nSET dp0=%~dp0\nEXIT /b\n'
    r':start\nSETLOCAL\nCALL :find_dp0\n\n?'
    r'IF EXIST "%dp0%\\node\.exe" \(\n'
    r'  SET "_prog=%dp0%\\node\.exe"\n\) ELSE \(\n'
    r'  SET "_prog=node"\n  SET PATHEXT=%PATHEXT:;\.JS;=;%\n\)\n\n'
    r'endLocal & goto #_undefined_# 2>NUL \|\| title %COMSPEC% & '
    r'"%_prog%" +"%dp0%\\([^"%\n]+)" +%\*',
    re.IGNORECASE,
)


def _npm_node_command(shim: Path, path: str | None) -> list[str] | None:
    try:
        with shim.open(encoding="utf-8-sig") as handle:
            match = _NPM_NODE_SHIM.fullmatch(handle.read(8192).strip())
    except (OSError, UnicodeError):
        return None
    if match is None:
        return None
    script = shim.parent / match[1]
    bundled_node = shim.with_name("node.exe")
    node = str(bundled_node) if bundled_node.is_file() else shutil.which("node.exe", path=path)
    if node and script.is_file():
        return [node, str(script)]
    return None


def background_options(*, new_session: bool = False) -> dict[str, int | bool]:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True} if new_session else {}


def utf8_env(env: dict[str, str] | None = None) -> dict[str, str] | None:
    if os.name != "nt":
        return env
    return {**(os.environ if env is None else env), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def command_line(argv: Sequence[str], env: dict[str, str] | None = None) -> Sequence[str] | str:
    """Resolve Windows CLI shims and quote both the cmd and native argument layers."""
    if os.name != "nt":
        return argv
    environment = os.environ if env is None else env
    executable = shutil.which(argv[0], path=environment.get("PATH"))
    if executable is None:
        raise FileNotFoundError(argv[0])
    executable = os.path.abspath(executable)
    shim = Path(executable)
    if shim.suffix.lower() not in (".cmd", ".bat"):
        return [executable, *argv[1:]]
    if node_argv := _npm_node_command(shim, environment.get("PATH")):
        # Launch Node directly so prompts can contain line breaks and shell metacharacters.
        return [*node_argv, *argv[1:]]

    if any(any(char in arg for char in "\r\n\0") for arg in (executable, *argv[1:])):
        raise OSError("Windows batch launchers cannot accept multiline arguments; use the native executable")
    # Force quotes around each argument, escaping backslashes before quotes and
    # before the closing quote according to the Windows native argv rules.
    def escape(value: str) -> str:
        return _CMD_META.sub(r"^\1", value)

    def argument(value: str) -> str:
        value = re.sub(r'(\\*)"', r'\1\1\\"', value)
        value = re.sub(r'(\\+)$', r'\1\1', value)
        value = escape(f'"{value}"')
        # npm's project-local shims expand their arguments through cmd again.
        if shim.parent.name.lower() == ".bin":
            value = escape(value)
        return value

    comspec = os.environ.get("COMSPEC") or str(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe")
    # Passing a string preserves the outer quotes required by cmd /s /c.
    command = " ".join([escape(executable), *(argument(arg) for arg in argv[1:])])
    return f'"{comspec}" /d /v:off /s /c "{command}"'


async def create_subprocess(
    *argv: str, env: dict[str, str] | None = None, limit: int = 65536, **kwargs: Any,
) -> asyncio.subprocess.Process:
    command = command_line(argv, env)
    env = utf8_env(env)
    if not isinstance(command, str):
        return await asyncio.create_subprocess_exec(*command, env=env, limit=limit, **kwargs)

    # The Windows Proactor forwards a raw command line to CreateProcess.
    # subprocess_exec would convert it back to argv and escape the cmd quotes.
    from asyncio.windows_events import ProactorEventLoop

    loop = asyncio.get_running_loop()
    if not isinstance(loop, ProactorEventLoop):
        raise OSError("Windows subprocesses require a Proactor event loop")
    protocol = asyncio.subprocess.SubprocessStreamProtocol(limit=limit, loop=loop)
    transport = await loop._make_subprocess_transport(
        protocol, command, False, kwargs.pop("stdin", None), kwargs.pop("stdout", None),
        kwargs.pop("stderr", None), 0, env=env, **kwargs,
    )
    return asyncio.subprocess.Process(transport, protocol, loop)


def close_windows_pipes(proc: asyncio.subprocess.Process) -> None:
    if os.name == "nt":
        # Descendants of the terminated process can still hold inherited pipes.
        # Close the local handles so they do not outlive the operation.
        for fd in (0, 1, 2):
            pipe = proc._transport.get_pipe_transport(fd)
            if pipe is not None:
                pipe.close()
