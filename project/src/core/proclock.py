"""Provide advisory and single-instance locks for scheduler processes."""

from __future__ import annotations

import os
import socket

SCHEDULER_LOCK_STALE_SECONDS = 2400  # 40 minutes


def lock_owner() -> str:
    """Build a unique `hostname:pid` identity for the process that owns a lock.

    Returns:
        Identity string of the current process.
    """
    return f"{socket.gethostname()}:{os.getpid()}"


def pid_is_alive(pid: int) -> bool:
    """Check whether an operating-system process with identifier `pid` is currently running.

    Uses `psutil.pid_exists` when installed, and uses Win32 `OpenProcess` plus
    `GetExitCodeProcess` on Windows when `psutil` is absent because `os.kill(pid, 0)` sends
    `CTRL_C_EVENT` (`0`) to the console group on Windows instead of probing liveness.

    Args:
        pid: Process identifier to probe.

    Returns:
        True when the process exists and has not exited, otherwise False.
    """
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        import psutil

        return bool(psutil.pid_exists(pid))
    except ImportError:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return ctypes.get_last_error() == 5
            try:
                exit_code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == 259
                return False
            finally:
                kernel32.CloseHandle(handle)
        try:
            os.kill(pid, 0)
            return True
        except (OSError, SystemError):
            return False


CAPTURE_LOCK_NAME = "capture.lock"
# Lock one byte far from the content so other processes can still read the lock owner identity.
_LOCK_OFFSET = 1 << 20


class SingleInstanceLock:
    """Hold an exclusive file lock for the lifetime of a process; the OS releases it when the process dies.

    The advisory lock in `pipeline_state` depends on a heartbeat and a staleness
    threshold, so two scrape processes can still run together. This file lock has no
    stale state: while the holder is alive no other process can take it, and when the
    holder dies the lock disappears.

    Attributes:
        path: Lock file path, placed on a local disk next to the operational DB.
    """

    def __init__(self, path: str | os.PathLike) -> None:
        """Record the lock file path without opening the file.

        Args:
            path: Lock file path.
        """
        self.path = os.fspath(path)
        self._fh = None

    def acquire(self) -> bool:
        """Take the lock without waiting.

        Returns:
            True if the lock was taken, False if another process holds it.
        """
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        fh = open(self.path, "a+", encoding="utf-8")
        try:
            fh.seek(_LOCK_OFFSET)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        fh.truncate(0)
        fh.write(lock_owner())
        fh.flush()
        self._fh = fh
        return True

    def holder(self) -> str:
        """Read the process identity written in the lock file.

        Returns:
            `hostname:pid` string, empty if it cannot be read.
        """
        try:
            with open(self.path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    def release(self) -> None:
        """Release the lock if held; repeated calls are safe."""
        if self._fh is None:
            return
        try:
            self._fh.seek(_LOCK_OFFSET)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self._fh.close()
            self._fh = None


def capture_lock() -> SingleInstanceLock:
    """Create the lock shared by every scraping process (morninger, run_once, orchestrator).

    The lock file sits next to the operational DB, outside OneDrive, so every process on
    the same machine points to the same file.

    Returns:
        A lock that is not yet taken.
    """
    from src.core.config import resolve_db_path
    return SingleInstanceLock(resolve_db_path().parent / CAPTURE_LOCK_NAME)
