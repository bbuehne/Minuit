"""Run a program with a time limit that covers everything it starts.

bd starts git, git starts its own helpers, and a helper can hang (a sign-in that never
answers). `subprocess.run(timeout=...)` stops only the program itself: its helpers live on,
and on Windows it then waits, with no limit, for them to let go of the output (minuit-til).
`run` ends the whole tree when the limit passes, and never waits long after that.

- Windows: the program joins a job object before it runs its first instruction (it is created
  suspended), so everything it starts is in the job too, and ending the job ends them all.
- Elsewhere: the program gets a session of its own and the whole process group is killed. A
  helper that moves to another session escapes that, but Minuit still stops waiting for it.

Only passing the limit ends the helpers. A program that finishes in time may leave one behind
on purpose (a Dolt server that bd started, which agents then use).
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

log = logging.getLogger("minuit.process")

AFTER_KILL_S = 5.0  # how long to wait for a tree that was just ended

if sys.platform == "win32":  # written so that type checkers follow it
    import ctypes
    from ctypes import wintypes

    _CREATE_SUSPENDED = 0x4
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    _ntdll.NtResumeProcess.restype = ctypes.c_long

    class _Tree:
        """A program and everything it starts, held in a job object."""

        def __init__(self, cmd: Sequence[str], **options):
            self._job = _kernel32.CreateJobObjectW(None, None)
            try:
                self.proc = subprocess.Popen(cmd, creationflags=subprocess.CREATE_NO_WINDOW | _CREATE_SUSPENDED,
                                             **options)
            except BaseException:
                self.close()
                raise
            handle = int(self.proc._handle)  # type: ignore[attr-defined]
            if self._job and not _kernel32.AssignProcessToJobObject(self._job, handle):
                log.warning("cannot put %s in a job (Windows error %d): only the program itself can be stopped",
                            cmd[0], ctypes.get_last_error())
                self.close()
            if _ntdll.NtResumeProcess(handle) < 0:
                self.kill()
                self.close()
                raise OSError(f"Windows would not start {cmd[0]}")

        def kill(self) -> None:
            if self._job:
                _kernel32.TerminateJobObject(self._job, 1)
            self.proc.kill()  # does nothing to a program that has already ended

        def close(self) -> None:
            if self._job:
                _kernel32.CloseHandle(self._job)
                self._job = None

else:
    class _Tree:
        """A program and everything it starts, in a session of its own."""

        def __init__(self, cmd: Sequence[str], **options):
            self.proc = subprocess.Popen(cmd, start_new_session=True, **options)

        def kill(self) -> None:
            # The group outlives its first program, so this also ends helpers left behind by one
            # that has finished. Its number is not reused while any of them is alive.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.kill()

        def close(self) -> None:
            pass


def run(cmd: Sequence[str], *, cwd: Path | None = None, timeout_s: float,
        env: dict[str, str] | None = None, input: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run `cmd`, with `input` or none on its standard input, and return its output. Raises subprocess.TimeoutExpired after
    ending the whole tree, or OSError when it could not be started."""
    tree = _Tree(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = tree.proc.communicate(input, timeout=timeout_s)
        return subprocess.CompletedProcess(cmd, tree.proc.returncode, out, err)
    except BaseException:
        tree.kill()
        try:
            tree.proc.communicate(timeout=AFTER_KILL_S)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            log.warning("%s: something it started still holds its output; no longer waiting", cmd[0])
        raise
    finally:
        tree.close()
