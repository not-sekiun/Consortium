"""A Windows job object, which stops a process with everything it started.

Unlike `taskkill /T`, which follows parents, it also reaches processes whose parent has
already ended.
"""

import ctypes
from ctypes import wintypes

_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
_kernel32.CreateJobObjectW.restype = wintypes.HANDLE
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
_kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


class WindowsJob:
    """Holds a process and every process it starts from now on."""

    def __init__(self, pid: int) -> None:
        self._handle = _checked(_kernel32.CreateJobObjectW(None, None))
        try:
            process = _checked(
                _kernel32.OpenProcess(
                    _PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid
                )
            )
            try:
                _checked(_kernel32.AssignProcessToJobObject(self._handle, process))
            finally:
                _kernel32.CloseHandle(process)
        except OSError:
            _kernel32.CloseHandle(self._handle)
            raise

    def kill(self) -> None:
        try:
            _checked(_kernel32.TerminateJobObject(self._handle, 1))
        finally:
            _kernel32.CloseHandle(self._handle)


def _checked(result: int) -> int:
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    return result
