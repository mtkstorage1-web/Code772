"""Abstract agent adapter, subprocess runner and clean process-group cancellation."""

from __future__ import annotations

import abc
import asyncio
import codecs
import contextlib
import json
import os
import re
import shutil
import signal
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from code772.models import AgentId, EventKind, StreamEvent
from code772.process import background_options, close_windows_pipes, create_subprocess

STREAM_LIMIT = 16 * 1024 * 1024  # generous line limit for large NDJSON events
STDERR_TAIL = 4000
EXIT_POLL = 0.05  # seconds between leader-exit polls (independent of pipe closure)
_LOG_PREFIX_RE = re.compile(r"^\s*\[(?:INFO|WARN|WARNING|ERROR|DEBUG|TRACE)\]", re.IGNORECASE)


def parse_json_line(line: str) -> dict[str, Any] | None:
    """Parse one NDJSON line defensively; returns ``None`` for anything non-object."""
    line = line.strip()
    if not line or line[0] != "{":
        return None
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def safe_prompt(prompt: str) -> str:
    """Prevent a prompt from being parsed as a CLI flag."""
    return " " + prompt if prompt.startswith("-") else prompt


class ProcessRunner:
    """Stream a CLI's stdout and bound pipe draining after the child exits.

    POSIX cleanup reaps the process group. Windows cleanup terminates the
    launched process and closes its local pipe handles.
    """

    def __init__(self, term_grace: float = 2.0, drain_grace: float = 1.0) -> None:
        self.term_grace = term_grace
        self.drain_grace = drain_grace
        self.proc: asyncio.subprocess.Process | None = None
        self.returncode: int | None = None
        self.stderr_text: str = ""
        self.pipe_timed_out = False
        self._stderr_task: asyncio.Task[None] | None = None
        self._termination_task: asyncio.Task[None] | None = None
        self._exit_task: asyncio.Task[int] | None = None

    async def start(self, argv: Sequence[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
        spawn = asyncio.create_task(create_subprocess(
            *argv,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **background_options(new_session=True),
            limit=STREAM_LIMIT,
        ))
        try:
            self.proc = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            with contextlib.suppress(OSError):
                self.proc = await spawn
                await self.terminate()
            raise
        self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while data := await self.proc.stderr.read(8192):
                self.stderr_text = (self.stderr_text + decoder.decode(data))[-STDERR_TAIL:]
        finally:
            self.stderr_text = (self.stderr_text + decoder.decode(b"", final=True))[-STDERR_TAIL:]

    def _exit_waiter(self) -> asyncio.Task[int]:
        """A task resolving with the group leader's exit status.

        ``Process.wait()`` may itself wait for every pipe to close (CPython's
        subprocess transport wakes ``wait()`` only once the pipes disconnect on
        some versions), so a descendant holding stdout open could stall it. The
        returncode is set as soon as the child is reaped, so it is polled too.
        """
        assert self.proc is not None
        if self._exit_task is None:
            self._exit_task = asyncio.ensure_future(self._leader_exit())
        return self._exit_task

    async def _leader_exit(self) -> int:
        proc = self.proc
        assert proc is not None
        waiter = asyncio.ensure_future(proc.wait())
        try:
            while proc.returncode is None and not waiter.done():
                await asyncio.wait({waiter}, timeout=EXIT_POLL)
            return proc.returncode if proc.returncode is not None else waiter.result()
        finally:
            if not waiter.done():
                waiter.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await waiter

    async def lines(self) -> AsyncIterator[str]:
        """Yield stdout lines until EOF, or until the drain grace expires after the leader exits."""
        assert self.proc is not None and self.proc.stdout is not None
        stdout = self.proc.stdout
        exited = self._exit_waiter()
        deadline: float | None = None
        loop = asyncio.get_running_loop()
        while True:
            read = asyncio.ensure_future(stdout.readline())
            try:
                if deadline is None:
                    await asyncio.wait({read, exited}, return_when=asyncio.FIRST_COMPLETED)
                    if not read.done():
                        # Leader exited: drain whatever is buffered, but never wait unboundedly
                        # for a descendant that inherited the pipe.
                        deadline = loop.time() + self.drain_grace
                if not read.done():
                    remaining = deadline - loop.time() if deadline is not None else 0.0
                    if remaining > 0:
                        await asyncio.wait({read}, timeout=remaining)
                if not read.done():
                    self.pipe_timed_out = True
                    read.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await read
                    return
                raw = read.result()
            except (asyncio.LimitOverrunError, ValueError):
                # Line exceeded the limit: StreamReader already discarded it.
                continue
            finally:
                if not read.done():
                    read.cancel()
            if not raw:
                return
            yield raw.decode("utf-8", errors="replace").rstrip("\r\n")

    async def wait(self) -> int:
        """Leader exit status, then a bounded stderr drain.

        ``asyncio.wait`` never raises for the awaited tasks' own failures or
        cancellation, so the *only* CancelledError that can escape here is a
        cancellation of the caller — which always propagates (a cancelled run
        can never be reported as a clean exit 0).
        """
        assert self.proc is not None
        exited = self._exit_waiter()
        await asyncio.wait({exited})
        if exited.cancelled():
            raise asyncio.CancelledError
        self.returncode = exited.result()
        if self._stderr_task is not None:
            if not self._stderr_task.done():
                await asyncio.wait({self._stderr_task}, timeout=self.drain_grace)
            if not self._stderr_task.done():
                self._stderr_task.cancel()
                self.pipe_timed_out = True
        return self.returncode

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def group_alive(self) -> bool:
        if os.name == "nt":
            return self.running
        return self.proc is not None and _group_exists(self.proc.pid)

    async def cleanup(self) -> str | None:
        """Reap surviving descendants of a finished run. Returns an error message on failure."""
        if self.proc is None:
            return None
        if self.running or self.group_alive():
            await self.terminate()
        close_windows_pipes(self.proc)
        if self.group_alive():
            if os.name == "nt":
                return f"process {self.proc.pid} survived termination"
            return f"process group {self.proc.pid} survived SIGKILL"
        return None

    async def terminate(self) -> None:
        """Terminate the process or group and escalate after a grace period."""
        if self._termination_task is None or (self._termination_task.done() and self.group_alive()):
            self._termination_task = asyncio.create_task(self._terminate())
        await asyncio.shield(self._termination_task)

    async def _terminate(self) -> None:
        proc = self.proc
        if proc is None:
            return
        self._signal(force=False)
        deadline = asyncio.get_running_loop().time() + self.term_grace
        try:
            await asyncio.wait_for(asyncio.shield(self._exit_waiter()), timeout=self.term_grace)
            while self.group_alive():
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                await asyncio.sleep(min(remaining, 0.05))
        except (TimeoutError, asyncio.TimeoutError):
            self._signal(force=True)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(self._exit_waiter()), timeout=self.term_grace)
            kill_deadline = asyncio.get_running_loop().time() + self.term_grace
            while self.group_alive() and asyncio.get_running_loop().time() < kill_deadline:
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            self._signal(force=True)
            raise
        finally:
            close_windows_pipes(proc)
            if self._stderr_task is not None and not self._stderr_task.done():
                self._stderr_task.cancel()
        self.returncode = proc.returncode

    def _signal(self, *, force: bool) -> None:
        proc = self.proc
        assert proc is not None
        if os.name == "nt":
            if self.running:
                with contextlib.suppress(ProcessLookupError):
                    (proc.kill if force else proc.terminate)()
        else:
            _signal_group(proc.pid, signal.SIGKILL if force else signal.SIGTERM)


async def terminate_fully(runner: ProcessRunner) -> None:
    """``runner.terminate()``, awaited to completion even if the caller is cancelled
    meanwhile (termination is shielded); the cancellation is re-raised afterwards."""
    cancelled = False
    while True:
        try:
            await runner.terminate()
            break
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


def _signal_group(pid: int, sig: signal.Signals) -> None:
    try:
        # start_new_session makes the child PID the process group ID.
        os.killpg(pid, sig)
    except ProcessLookupError:
        return
    except OSError:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.kill(pid, sig)


def _group_exists(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class StreamParser(abc.ABC):
    """Stateful per-run NDJSON parser converting raw lines to StreamEvents.

    Non-JSON stdout is tracked separately from the structured answer:

    * malformed JSON lines are diagnostics only and never become answer text;
    * plain-text lines (banners, or a CLI that ignored ``--output-format``) are
      surfaced live as diagnostics and buffered — blank lines included, so the
      Markdown structure survives — and only become the answer in
      :meth:`finish` when the stream produced no structured answer at all.
    """

    def __init__(self, agent: AgentId) -> None:
        self.agent = agent
        self.session_id: str | None = None
        self.text_parts: list[str] = []
        self.error: str | None = None
        self.diagnostics: list[str] = []
        self._plain: list[str] = []
        self._saw_json = False

    def ev(self, kind: EventKind, text: str = "", **data: Any) -> StreamEvent:
        if kind is EventKind.TEXT and text:
            if data.get("replace"):
                self.text_parts = [text]
            else:
                self.text_parts.append(text)
        if kind is EventKind.SESSION and text:
            self.session_id = text
        if kind is EventKind.ERROR and text:
            self.error = text
        return StreamEvent(kind=kind, agent=self.agent, text=text, data=data)

    @property
    def answer_text(self) -> str:
        return "".join(self.text_parts)

    def feed(self, line: str) -> list[StreamEvent]:
        """Parse a line. Non-JSON lines are diagnostics / plain-text fallback candidates."""
        if not line.strip():
            if self._plain:
                self._plain.append("")
            return []
        obj = parse_json_line(line)
        if obj is None:
            return self._diagnostic(line)
        self._saw_json = True
        try:
            return self.handle(obj)
        except Exception as exc:  # defensive: never let a weird event kill a run
            return [self.ev(EventKind.STATUS, f"unparsed event: {exc}", diagnostic=True)]

    def _diagnostic(self, line: str) -> list[StreamEvent]:
        self.diagnostics.append(line)
        del self.diagnostics[:-50]
        head = line.lstrip()
        if head.startswith("{") or head.startswith(("[{", '["', "[[")) or head == "[":
            # Malformed JSON is never answer text.
            return [self.ev(EventKind.STATUS, f"malformed event: {line[:200]}", diagnostic=True)]
        if _LOG_PREFIX_RE.match(line):
            # Explicit CLI log lines ([INFO]/[WARN]/[ERROR]/[DEBUG]) are diagnostics only.
            return [self.ev(EventKind.STATUS, line[:400], diagnostic=True)]
        # Anything else — including Markdown links ``[x](y)`` and checkboxes ``[ ]`` — is
        # a plain-text fallback candidate.
        self._plain.append(line)
        return [self.ev(EventKind.STATUS, line[:400], diagnostic=True)]

    @abc.abstractmethod
    def handle(self, obj: dict[str, Any]) -> list[StreamEvent]:
        """Convert a decoded JSON object to events (unknown types -> [])."""

    def finish(self) -> list[StreamEvent]:
        """End of stream: emit the plain-text fallback when no structured answer arrived."""
        if self.answer_text.strip() or not self._plain:
            return []
        lines = list(self._plain)
        while lines and not lines[-1].strip():
            lines.pop()
        text = "\n".join(lines)
        return [self.ev(EventKind.TEXT, text + "\n", fallback=True)] if text.strip() else []

    def reconcile_final(self, final: str) -> list[StreamEvent]:
        """Reconcile an authoritative final answer against the streamed text.

        Emits the final text when nothing was streamed, nothing when the stream
        already equals it (ignoring only line endings, trailing whitespace and
        surrounding blank lines — indentation and paragraph breaks are
        meaningful Markdown), and otherwise an
        authoritative ``replace`` event: a streamed draft the provider dropped
        from its final answer never survives, even as a substring.
        """
        if not isinstance(final, str) or not final.strip():
            return []
        streamed = normalize_text(self.answer_text)
        if not streamed:
            return [self.ev(EventKind.TEXT, final, final=True)]
        if normalize_text(final) == streamed:
            return []
        return [self.ev(EventKind.TEXT, final, final=True, replace=True)]


def normalize_text(text: str) -> str:
    """Canonical answer text: CRLF -> LF, outer blank lines and trailing whitespace dropped.

    Indentation, interior blank lines and in-line spacing are preserved.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\n").rstrip()


@dataclass(slots=True)
class AgentResult:
    """Accumulated result of a single adapter run."""

    agent: AgentId
    text: str = ""
    thinking: str = ""
    tools: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)  # paths the agent reported writing
    session_id: str | None = None
    error: str | None = None
    returncode: int | None = None
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None and not self.cancelled


RunnerFactory = Callable[[], ProcessRunner]


class AgentAdapter(abc.ABC):
    """Base class for CLI-backed streaming adapters."""

    agent: AgentId
    binary: str

    def __init__(self, binary: str | None = None, runner_factory: RunnerFactory | None = None, env: dict[str, str] | None = None) -> None:
        if binary:
            self.binary = binary
        self.runner_factory: RunnerFactory = runner_factory or ProcessRunner
        self.env = env
        self._active: set[ProcessRunner] = set()

    # -------------------------------------------------------------- interface
    @abc.abstractmethod
    def build_argv(
        self,
        prompt: str,
        *,
        effort: str,
        model: str | None = None,
        write: bool,
        cwd: Path,
        session_id: str | None = None,
        add_dirs: Sequence[Path | str] = (),
        write_paths: Sequence[str] | None = None,
    ) -> list[str]:
        """Return the argv list for one invocation.

        ``write_paths`` (workspace-relative, already validated) narrows a
        write-enabled run to exactly those files where the CLI supports it.
        """

    @abc.abstractmethod
    def new_parser(self) -> StreamParser:
        """Return a fresh stateful parser."""

    # -------------------------------------------------------------- helpers
    def available(self) -> bool:
        return resolve_binary(self.binary) is not None

    def executable(self) -> str:
        return resolve_binary(self.binary) or self.binary

    async def stream(
        self,
        prompt: str,
        *,
        effort: str,
        model: str | None = None,
        write: bool,
        cwd: Path,
        session_id: str | None = None,
        add_dirs: Sequence[Path | str] = (),
        write_paths: Sequence[str] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Run the CLI and yield normalized events. Always ends with DONE."""
        model_override = {"model": model} if model is not None else {}
        argv = self.build_argv(
            prompt, effort=effort, write=write, cwd=cwd, session_id=session_id, add_dirs=add_dirs,
            write_paths=write_paths, **model_override,
        )
        argv[0] = self.executable() if argv[0] == self.binary else argv[0]
        parser = self.new_parser()
        runner = self.runner_factory()
        if cwd and not Path(cwd).is_dir():
            # Fail closed: never fall back to the cockpit's inherited cwd (wrong project).
            yield parser.ev(EventKind.ERROR, f"workspace directory does not exist: {cwd}", missing_cwd=True)
            yield parser.ev(EventKind.DONE, returncode=126)
            return
        try:
            await runner.start(argv, cwd=Path(cwd) if cwd else None, env=self._env())
        except FileNotFoundError:
            yield parser.ev(EventKind.ERROR, f"`{self.binary}` CLI not found on PATH", missing=True)
            yield parser.ev(EventKind.DONE, returncode=127)
            return
        except OSError as exc:
            yield parser.ev(EventKind.ERROR, f"failed to start `{self.binary}`: {exc}")
            yield parser.ev(EventKind.DONE, returncode=126)
            return
        self._active.add(runner)
        completed = False
        try:
            async for line in runner.lines():
                for event in parser.feed(line):
                    yield event
            for event in parser.finish():
                yield event
            code = await runner.wait()
            if runner.pipe_timed_out:
                yield parser.ev(EventKind.STATUS, "output pipe held open by a descendant after exit; closed",
                                warning=True)
            failure = await runner.cleanup()
            # Only now is the process group known to be reaped; a cancellation during
            # descendant cleanup still finishes termination in ``finally``.
            completed = True
            if failure:
                yield parser.ev(EventKind.STATUS, f"cleanup failed: {failure}", warning=True, cleanup_failed=True)
            if code != 0 and parser.error is None:
                tail = runner.stderr_text.strip().splitlines()[-3:]
                detail = " | ".join(tail) if tail else "no stderr"
                yield parser.ev(EventKind.ERROR, f"{self.binary} exited with code {code}: {detail}", returncode=code)
            yield parser.ev(EventKind.DONE, session_id=parser.session_id, returncode=code)
        finally:
            try:
                if not completed:
                    await terminate_fully(runner)
            finally:
                self._active.discard(runner)

    async def cancel(self) -> None:
        """Terminate every in-flight process of this adapter."""
        runners = list(self._active)
        await asyncio.gather(*(r.terminate() for r in runners), return_exceptions=True)

    def _env(self) -> dict[str, str] | None:
        if self.env is None:
            return None
        merged = dict(os.environ)
        merged.update(self.env)
        return merged


def resolve_binary(name: str) -> str | None:
    """Locate a CLI on PATH (plus a few common user bin dirs)."""
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        return shutil.which(name, path=str(Path(appdata) / "npm")) if appdata else None
    for extra in ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.npm-global/bin", "~/.bun/bin"):
        candidate = Path(extra).expanduser() / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


async def collect(
    events: AsyncIterator[StreamEvent],
    agent: AgentId,
    on_event: Callable[[StreamEvent], Any] | None = None,
) -> AgentResult:
    """Drain an event stream into an AgentResult, forwarding each event."""
    result = AgentResult(agent=agent)
    text: list[str] = []
    thinking: list[str] = []
    try:
        async for event in events:
            if on_event is not None:
                on_event(event)
            match event.kind:
                case EventKind.TEXT:
                    if event.data.get("replace"):
                        text[:] = [event.text]
                    else:
                        text.append(event.text)
                case EventKind.THINKING:
                    thinking.append(event.text)
                case EventKind.TOOL_CALL | EventKind.TOOL_RESULT:
                    result.tools.append(event.text)
                    files = event.data.get("files")
                    if isinstance(files, list):
                        result.files.extend(str(f) for f in files if f)
                case EventKind.SESSION:
                    result.session_id = event.text or result.session_id
                case EventKind.ERROR:
                    result.error = event.text
                case EventKind.DONE:
                    result.returncode = event.data.get("returncode")
                    result.session_id = event.data.get("session_id") or result.session_id
    except asyncio.CancelledError:
        result.cancelled = True
        raise
    finally:
        result.text = "".join(text).strip()
        result.thinking = "".join(thinking).strip()
    return result


def first_str(obj: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = obj.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def stringify(value: Any, limit: int = 400) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"
