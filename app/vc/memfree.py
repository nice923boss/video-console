"""Memory-heavy helper apps on this computer stopped while an export runs short of memory, and started again after.

ComfyUI, Audio8Voice and PeelStudio each keep several GB committed while they sit idle. When several 4K encoders
side by side run out of memory, the ones not working right now (no queued or running job, no CPU use) are closed;
the export retries, and they are started again with the command line they had, whether the export worked or not.
Each runs under its own renamed pythonw (pythonw_<name>.exe), so the image name finds it without touching anything
else; its whole process tree goes (ComfyUI's tray starts the server as a child). Windows only: the processes are
read through PowerShell's CIM, so VC needs no extra package.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

CPU_BUSY = 0.15  # CPU seconds per second, summed over the tree, above which an app counts as working
SAMPLE = 1.5  # seconds between the two CPU readings
DROPPED_ENV = ("PYTHONHOME", "PYTHONPATH", "PYTHONEXECUTABLE", "__PYVENV_LAUNCHER__")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PS_LIST = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-CimInstance Win32_Process | Select-Object "
           "ProcessId,ParentProcessId,Name,CommandLine,KernelModeTime,UserModeTime,PrivatePageCount "
           "| ConvertTo-Json -Compress")


@dataclass(frozen=True)
class Proc:
    pid: int
    parent: int
    name: str
    cmdline: str
    cpu: float  # seconds used so far
    private_mb: int


@dataclass(frozen=True)
class Stopped:
    """An app this module closed: what it takes to start it again the way it ran."""
    label: str
    cmdline: str
    cwd: str
    freed_mb: int


def processes() -> list[Proc]:
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_LIST], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=NO_WINDOW).stdout
    rows = json.loads(out or "[]")
    return [Proc(int(r["ProcessId"]), int(r["ParentProcessId"] or 0), r.get("Name") or "", r.get("CommandLine") or "",
                 ((r.get("KernelModeTime") or 0) + (r.get("UserModeTime") or 0)) / 1e7,
                 int(r.get("PrivatePageCount") or 0) // (1024 * 1024))
            for r in (rows if isinstance(rows, list) else [rows])]


def tree(root: Proc, procs: list[Proc]) -> list[Proc]:
    """root and everything it started, root first."""
    found, todo = [root], [root.pid]
    while todo:
        pid = todo.pop()
        for p in procs:
            if p.parent == pid and p not in found:
                found.append(p)
                todo.append(p.pid)
    return found


def launch_dir(cmdline: str) -> str:
    """The folder of the program a command line runs (each app's start.bat starts it from there)."""
    m = re.match(r'\s*"([^"]+)"|\s*(\S+)', cmdline)
    return str(Path((m.group(1) or m.group(2)) if m else ".").parent)


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=3) as r:
        return json.loads(r.read().decode("utf-8"))


def _comfy_busy(group: list[Proc]) -> bool:
    ports = [int(m.group(1)) for p in group if (m := re.search(r"--port\s+(\d+)", p.cmdline))]
    q = _get_json(f"http://127.0.0.1:{ports[0] if ports else 8188}/queue")
    return bool(q.get("queue_running") or q.get("queue_pending"))


def _peel_busy(group: list[Proc]) -> bool:
    cfg = Path(launch_dir(group[0].cmdline)) / "config.json"
    port = int(json.loads(cfg.read_text(encoding="utf-8")).get("port") or 7411) if cfg.is_file() else 7411
    return bool(_get_json(f"http://127.0.0.1:{port}/api/jobs").get("jobs"))


@dataclass(frozen=True)
class App:
    label: str
    image: str  # the renamed pythonw that only this app runs under
    busy: Callable[[list[Proc]], bool] | None = None  # the app's own word on queued or running work
    restart_args: tuple[str, ...] = ()  # added when started again (PeelStudio would otherwise open a browser tab)


APPS = (
    App("ComfyUI", "pythonw_comfyui.exe", _comfy_busy),
    App("Audio8Voice", "pythonw_audio8voice.exe"),
    App("PeelStudio", "pythonw_peelstudio.exe", _peel_busy, ("--no-window",)),
)


def _cpu_used(before: list[Proc], after: list[Proc], seconds: float) -> float:
    was = {p.pid: p.cpu for p in before}
    return sum(p.cpu - was[p.pid] for p in after if p.pid in was) / seconds


def idle(app: App, group: list[Proc]) -> bool:
    """No queued or running job, as far as the app tells, and hardly any CPU use over SAMPLE seconds."""
    if app.busy is not None:
        try:
            if app.busy(group):
                return False
        except (OSError, ValueError) as exc:
            log.info("%s：問不到工作狀態（%s），只看 CPU 使用率", app.label, exc)
    time.sleep(SAMPLE)
    pids = {p.pid for p in group}
    return _cpu_used(group, [p for p in processes() if p.pid in pids], SAMPLE) < CPU_BUSY


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/f", "/t", "/pid", str(pid)], capture_output=True, timeout=30,
                   creationflags=NO_WINDOW)


def release(apps: tuple[App, ...] = APPS) -> list[Stopped]:
    """Close the listed apps that are running but idle; what was closed, to start again with restore()."""
    if os.name != "nt":
        return []
    try:
        procs = processes()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.error("讀不到執行中的程式清單，無法釋放記憶體：%s", exc)
        return []
    stopped: list[Stopped] = []
    for app in apps:
        for root in [p for p in procs if p.name.lower() == app.image]:
            group = tree(root, procs)
            if not idle(app, group):
                log.info("%s 正在工作，輸出記憶體不足時不關閉它", app.label)
                continue
            freed = sum(p.private_mb for p in group)
            kill_tree(root.pid)
            extra = [a for a in app.restart_args if a not in root.cmdline.split()]
            stopped.append(Stopped(app.label, " ".join([root.cmdline, *extra]), launch_dir(root.cmdline), freed))
            log.warning("輸出記憶體不足：暫時關閉閒置的 %s（約 %d MB），輸出完會再開啟", app.label, freed)
    return stopped


def restore(stopped: list[Stopped]) -> None:
    """Start again what release() closed, detached from VC, with the command line it had."""
    env = {k: v for k, v in os.environ.items() if k not in DROPPED_ENV}
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    for s in stopped:
        try:
            subprocess.Popen(s.cmdline, cwd=s.cwd, env=env, creationflags=flags, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log.info("輸出結束，已重新開啟 %s", s.label)
        except OSError as exc:
            log.error("重新開啟 %s 失敗（%s）：%s", s.label, exc, s.cmdline)
