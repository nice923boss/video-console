"""Find the open Video Console window (Windows only, plain ctypes) so a second request brings it to the front
instead of opening another one.

The window is a Chrome or Edge --app window on a browser profile of our own, so it is told apart from the
user's normal browser windows by the --user-data-dir on its browser process's command line."""
from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes
from pathlib import Path

from .explorer import ENUMPROC, _activate
from .explorer import _api as _explorer_api

log = logging.getLogger("vc.appwindow")

BROWSER_CLASS = "Chrome_WidgetWin_1"  # Chrome and Edge top-level windows
PROGRAM_PAGE = "｜節目畫面｜"  # the program-output window, which is not the main window
TITLE_SUFFIX = "Video Console"  # "（已結束）" after it: a window onto a copy that has stopped
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_COMMAND_LINE_INFORMATION = 60  # Windows 8.1 and later


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]


def is_main_title(title: str) -> bool:
    """The main window's title: "Video Console", "<page>｜Video Console" or "<project>｜<page>｜Video Console"."""
    return title.endswith(TITLE_SUFFIX) and PROGRAM_PAGE not in title and not title.startswith("節目畫面｜")


def _api() -> tuple[ctypes.WinDLL, ctypes.WinDLL, ctypes.WinDLL]:
    user32, kernel32 = _explorer_api()
    ntdll = ctypes.WinDLL("ntdll")
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
                                                ctypes.POINTER(wintypes.ULONG)]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    return user32, kernel32, ntdll


def _command_line(kernel32: ctypes.WinDLL, ntdll: ctypes.WinDLL, pid: int) -> str:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_string_buffer(65536)
        status = ntdll.NtQueryInformationProcess(handle, PROCESS_COMMAND_LINE_INFORMATION, buf, len(buf), None)
        if status < 0:
            return ""
        us = UNICODE_STRING.from_buffer(buf)
        return ctypes.wstring_at(us.Buffer, us.Length // 2) if us.Buffer else ""
    finally:
        kernel32.CloseHandle(handle)


def find(profiles: Path) -> int | None:
    """The main Video Console window opened on a browser profile under the folder `profiles`, if one is open."""
    if sys.platform != "win32":
        return None
    user32, kernel32, ntdll = _api()
    marker = str(profiles).lower()
    ours: dict[int, bool] = {}  # pid -> runs on one of our profiles
    found: list[int] = []
    buf = ctypes.create_unicode_buffer(512)
    pid = wintypes.DWORD()

    def collect(hwnd: int, _: int) -> bool:
        user32.GetClassNameW(hwnd, buf, 512)
        if buf.value != BROWSER_CLASS or not user32.IsWindowVisible(hwnd):
            return True
        user32.GetWindowTextW(hwnd, buf, 512)
        if not is_main_title(buf.value):
            return True
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in ours:
            ours[pid.value] = marker in _command_line(kernel32, ntdll, pid.value).lower()
        if ours[pid.value]:
            found.append(hwnd)
            return False  # EnumWindows goes top to bottom: the first one is the one used last
        return True

    user32.EnumWindows(ENUMPROC(collect), 0)
    return found[0] if found else None


def bring_forward(hwnd: int) -> bool:
    """Restore the window if it is minimized and put it in front of every other window."""
    user32, kernel32, _ = _api()
    ok = _activate(user32, kernel32, hwnd)
    if not ok:
        log.warning("Could not bring the Video Console window to the front")
    return ok
