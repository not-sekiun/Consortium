import ctypes
import os
import sys


def _list_processes_linux():
    processes = []
    for entry in os.listdir("/proc"):
        if not entry.isdecimal():
            continue
        try:
            with open(
                os.path.join("/proc", entry, "stat"),
                encoding="utf-8",
                errors="replace",
            ) as stat_file:
                proc_stat = stat_file.read()
        except OSError:
            continue  # exited while iterating, or hidden from us
        # Format: pid (name) state ppid ...  The name may itself contain ")".
        head, sep, tail = proc_stat.rpartition(")")
        if not sep:
            continue
        fields = tail.split()
        if len(fields) < 2:
            continue
        try:
            ppid = int(fields[1])
        except ValueError:
            continue
        processes.append(
            {
                "pid": int(entry),
                "ppid": ppid,
                "name": head.partition("(")[2],
            }
        )
    return processes


def _list_processes_macos():
    class ShortInfo(ctypes.Structure):  # struct proc_bsdshortinfo
        _fields_ = [
            ("pid", ctypes.c_uint32),
            ("ppid", ctypes.c_uint32),
            ("pgid", ctypes.c_uint32),
            ("status", ctypes.c_uint32),
            ("comm", ctypes.c_char * 16),
            ("rest", ctypes.c_uint32 * 8),
        ]

    proc_pidt_shortbsdinfo = 13
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    lib.proc_listallpids.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.proc_listallpids.restype = ctypes.c_int
    lib.proc_pidinfo.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    lib.proc_pidinfo.restype = ctypes.c_int

    initial_count = lib.proc_listallpids(None, 0)
    if initial_count < 0:
        raise OSError(ctypes.get_errno(), "proc_listallpids failed")

    capacity = initial_count + 64  # room for new arrivals
    pids = (ctypes.c_int * capacity)()
    count = lib.proc_listallpids(pids, ctypes.sizeof(pids))
    if count <= 0:
        raise OSError(ctypes.get_errno(), "proc_listallpids failed")

    processes = []
    size = ctypes.sizeof(ShortInfo)
    for pid in pids[:count]:
        info = ShortInfo()
        if (
            lib.proc_pidinfo(pid, proc_pidt_shortbsdinfo, 0, ctypes.byref(info), size)
            == size
        ):
            processes.append(
                {
                    "pid": pid,
                    "ppid": info.ppid,
                    "name": info.comm.decode("utf-8", errors="replace"),
                }
            )
    return processes


def _list_processes_windows():
    from ctypes import wintypes

    class Entry(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    th32cs_snapprocess = 0x2
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for fn in (k32.Process32FirstW, k32.Process32NextW):
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        fn.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    snapshot = k32.CreateToolhelp32Snapshot(th32cs_snapprocess, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    processes = []
    try:
        entry = Entry(dwSize=ctypes.sizeof(Entry))
        ok = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            processes.append(
                {
                    "pid": entry.th32ProcessID,
                    "ppid": entry.th32ParentProcessID,
                    "name": entry.szExeFile,
                }
            )
            ok = k32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snapshot)
    return processes


def _list_processes():
    if sys.platform.startswith("linux"):
        return _list_processes_linux()
    elif sys.platform == "darwin":
        return _list_processes_macos()
    elif sys.platform == "win32":
        return _list_processes_windows()
    raise NotImplementedError(f"unsupported platform: {sys.platform}")
