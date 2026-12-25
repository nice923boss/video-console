"""Which data folder the projects are read from: this computer's own one (the home), or one somewhere else,
usually on an external drive that goes from computer to computer.

Only the projects and what belongs to them live there (see paths.Paths). Settings, API keys, logs and installed
tools stay in the home, so a drive plugged into another computer never touches that computer's own projects, and
keys (encrypted for one Windows account) never leave it.

The home's data-location.json remembers the choice. Each data folder used from elsewhere carries library.json with
an id, so it is found again when Windows gives the drive another letter. When it cannot be found the home is used
for that run and the choice is kept, so the drive works again once it is back."""
from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import threading
import uuid
from pathlib import Path
from typing import IO, Any, NamedTuple

from .paths import Paths
from .util import AppError, read_json, write_json_atomic

log = logging.getLogger("vc.datadir")

POINTER = "data-location.json"
MARKER = "library.json"
LOCK = "instance.lock"
NEW_FOLDER = "Video Console data"  # made inside a folder that already holds other files (e.g. a drive's root)
MAX_RECENT = 8
MAX_PATH = 200  # projects need room below it: Windows stops at 260 characters
_ID = re.compile(r"^lib_[a-f0-9]{32}$")
_PROJECT = re.compile(r"^p_[a-z0-9]{6,24}$")
_FIXED_DRIVES = (2, 3)  # GetDriveType: removable, fixed (external hard disks report as fixed)
_LIMITED_FS = ("FAT", "FAT32")  # no file past 4 GB
_pointer_lock = threading.Lock()


class Opened(NamedTuple):
    """What a start uses: library None is the home. missing says why a chosen folder is not used."""
    library: Path | None
    lock: IO[bytes] | None
    missing: dict[str, Any] | None


# ---------------------------------------------------------------- the folder itself
def library_id(folder: Path) -> str:
    """The id in the folder's library.json; "" when there is none or the folder cannot be read."""
    try:
        data = read_json(folder / MARKER, {})
    except (OSError, ValueError):
        return ""
    found = str(data.get("id") or "") if isinstance(data, dict) else ""
    return found if _ID.match(found) else ""


def available(folder: Path) -> bool:
    """True while the data folder is reachable (its marker is there, not just a folder of that name)."""
    try:
        return (folder / MARKER).is_file()
    except OSError:
        return False


def count_projects(folder: Path) -> int:
    try:
        return sum(1 for d in (folder / "projects").iterdir()
                   if _PROJECT.match(d.name) and (d / "project.json").is_file())
    except OSError:
        return 0


def _is_data(folder: Path) -> bool:
    """A data folder used before, or a copy of one."""
    if library_id(folder):
        return True
    try:
        return (folder / "projects").is_dir() and (
            count_projects(folder) > 0 or (folder / "jobs.json").is_file() or (folder / "settings.json").is_file())
    except OSError:
        return False


def _overlaps(a: Path, b: Path) -> bool:
    return a.is_relative_to(b) or b.is_relative_to(a)


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a)) == os.path.normcase(str(b))


def _filesystem(folder: Path) -> str:
    if sys.platform != "win32" or not folder.drive:
        return ""
    import ctypes
    name = ctypes.create_unicode_buffer(64)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(folder.anchor, None, 0, None, None, None, name, 64)
    return name.value if ok else ""


def inspect(raw: str, home: Path) -> dict[str, Any]:
    """What picking this folder means, without changing anything: {path, kind, projects, free, limited}.
    kind: "home" (this computer's own), "existing" (a data folder or a copy of one) or "new" (an empty one is
    made at path). A folder that holds a data folder, or a data folder's own projects/, leads to that data folder;
    one with other files in it gets a new folder inside, so nothing is scattered among them."""
    text = str(raw or "").strip().strip('"').strip()
    if not text or re.search(r"[\x00-\x1f]", text) or not Path(text).is_absolute():
        raise AppError("資料位置要填完整路徑，例如 E:\\Video Console data")
    try:
        path = Path(os.path.abspath(text))  # the letter the user picked, even when it stands for another folder
        anchor_ok = Path(path.anchor).exists()
    except OSError as exc:
        raise AppError(f"無法讀取 {text}（{exc.strerror or exc}）") from exc
    if not anchor_ok:
        raise AppError(f"找不到磁碟 {path.anchor}，請確認硬碟已接上", 404)
    if path.is_file():
        raise AppError("資料位置要選資料夾，不是檔案")
    if _same(path.resolve(), home.resolve()):
        return _facts(home, "home")
    if path.name.lower() == "projects" and _is_data(path.parent):
        path = path.parent
    if not _is_data(path):
        inner = next((path / name for name in (NEW_FOLDER, "data") if _is_data(path / name)), None)
        if inner is not None:
            path = inner
        elif _in_use_by_others(path):
            path = path / NEW_FOLDER
    if _same(path.resolve(), home.resolve()):
        return _facts(home, "home")
    if _overlaps(path.resolve(), home.resolve()):
        raise AppError("不能選本機資料資料夾裡面或外層的位置，請選別的資料夾")
    if len(str(path)) > MAX_PATH:
        raise AppError(f"路徑太長（最多 {MAX_PATH} 字），請選層數少一點的資料夾")
    return _facts(path, "existing" if _is_data(path) else "new")


def _in_use_by_others(path: Path) -> bool:
    """The folder is a drive's root or already holds files."""
    if path == Path(path.anchor):
        return True
    try:
        return path.is_dir() and any(path.iterdir())
    except OSError as exc:
        raise AppError(f"無法讀取 {path}（{exc.strerror or exc}）") from exc


def _facts(path: Path, kind: str) -> dict[str, Any]:
    near = next((p for p in (path, *path.parents) if p.exists()), Path(path.anchor))
    try:
        free = shutil.disk_usage(near).free
    except OSError:
        free = 0
    return {"path": str(path), "kind": kind, "projects": count_projects(path), "free": free,
            "limited": _filesystem(path) in _LIMITED_FS}


def prepare(path: Path, home: Path) -> str:
    """Make the folder a usable data folder and return its id. Raises when it cannot be written to. A copy of a
    folder that is still where it was gets an id of its own, so the two are never taken for each other."""
    try:
        for folder in (path, path / "projects", path / "run"):
            folder.mkdir(parents=True, exist_ok=True)
        found = library_id(path)
        if not found or any(p["id"] == found and not _same(Path(p["path"]), path) and library_id(Path(p["path"])) == found
                            for p in read_pointer(home)["recent"]):
            found = "lib_" + uuid.uuid4().hex
        write_json_atomic(path / MARKER, {"id": found})  # also written when unchanged: proves the disk accepts it
    except OSError as exc:
        raise AppError(f"無法寫入 {path}（{exc.strerror or exc}），請確認硬碟沒有唯讀或寫入保護") from exc
    return found


# ---------------------------------------------------------------- the choice, kept in the home
def read_pointer(home: Path) -> dict[str, Any]:
    """{"current": {"path", "id"} or None, "recent": [{"path", "id"}, ...]}; anything malformed is dropped."""
    try:
        data = read_json(home / POINTER, {})
    except (OSError, ValueError) as exc:
        log.warning("Ignoring unreadable %s: %s", POINTER, exc)
        data = {}
    data = data if isinstance(data, dict) else {}
    recent = data.get("recent")
    return {"current": _place(data.get("current")),
            "recent": [p for p in map(_place, recent if isinstance(recent, list) else []) if p][:MAX_RECENT]}


def _place(raw: Any) -> dict[str, str] | None:
    path, lid = (str(raw.get(k) or "") for k in ("path", "id")) if isinstance(raw, dict) else ("", "")
    return {"path": path, "id": lid} if path and Path(path).is_absolute() and _ID.match(lid) else None


def choose(home: Path, path: Path | None, lid: str = "") -> None:
    """Remember the folder to use from the next start on; None goes back to the home. Either way the folder
    stays in the recent list."""
    with _pointer_lock:
        old = read_pointer(home)
        place = {"path": str(path), "id": lid} if path is not None else None
        known = [p for p in (place, old["current"], *old["recent"]) if p]
        recent = [p for i, p in enumerate(known)
                  if all(p["id"] != q["id"] and not _same(Path(p["path"]), Path(q["path"])) for q in known[:i])]
        write_json_atomic(home / POINTER, {"current": place, "recent": recent[:MAX_RECENT]})


def forget(home: Path, path: str) -> None:
    """Drop a folder from the recent list (its files are not touched)."""
    with _pointer_lock:
        data = read_pointer(home)
        write_json_atomic(home / POINTER, {**data, "recent": [
            p for p in data["recent"] if not _same(Path(p["path"]), Path(path))]})


# ---------------------------------------------------------------- finding and opening it
def drives() -> list[str]:
    """Roots of the disks plugged in now (no network or optical drives)."""
    if sys.platform != "win32":
        return []
    import ctypes
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    roots = [f"{chr(65 + i)}:\\" for i in range(26) if mask >> i & 1]
    return [r for r in roots if ctypes.windll.kernel32.GetDriveTypeW(r) in _FIXED_DRIVES]


def known(home: Path, path: str) -> dict[str, str] | None:
    """The remembered place with this path: one to find again, never to make anew when its drive is not there."""
    data = read_pointer(home)
    return next((p for p in (data["current"], *data["recent"])
                 if p and _same(Path(p["path"]), Path(path))), None)


def locate(place: dict[str, str], roots: list[str] | None = None) -> Path | None:
    """The folder with this id: where it was, or at the same path on another drive letter."""
    path = Path(place["path"])
    if library_id(path) == place["id"]:
        return path
    if not re.fullmatch(r"[A-Za-z]:", path.drive):
        return None
    rel = path.relative_to(path.anchor)
    for root in drives() if roots is None else roots:
        if library_id(Path(root) / rel) == place["id"]:
            return Path(root) / rel
    return None


def lock_library(library: Path) -> IO[bytes] | None:
    """Keep other copies of the app off the folder: the same lock a copy that calls it home would take."""
    (library / "run").mkdir(exist_ok=True)
    return acquire_lock(library / "run" / LOCK)


def open_chosen(home: Path) -> Opened:
    """The data folder this start uses, falling back to the home when the chosen one cannot be used."""
    place = read_pointer(home)["current"]
    if place is None:
        return Opened(None, None, None)
    library = locate(place)
    if library is None:
        log.warning("Data folder %s not found; using %s", place["path"], home)
        return Opened(None, None, {**place, "reason": "missing"})
    if _overlaps(library.resolve(), home.resolve()):
        return Opened(None, None, {**place, "reason": "unusable"})
    try:
        lock = lock_library(library)
        if lock is None:
            log.warning("Data folder %s is open in another copy; using %s", library, home)
            return Opened(None, None, {**place, "path": str(library), "reason": "busy"})
        for folder in Paths(home, library).library_folders():
            folder.mkdir(exist_ok=True)
    except OSError as exc:
        log.warning("Data folder %s cannot be used (%s); using %s", library, exc, home)
        return Opened(None, None, {**place, "path": str(library), "reason": "unusable"})
    if not _same(library, Path(place["path"])):
        log.info("Data folder %s is now at %s", place["path"], library)
        choose(home, library, place["id"])
    return Opened(library, lock, None)


def acquire_lock(path: Path) -> IO[bytes] | None:
    """Exclusive lock held for the life of this process; None when another copy already holds it."""
    f = open(path, "a+b")  # noqa: SIM115 - kept open on purpose: closing it releases the lock
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


# ---------------------------------------------------------------- what the settings page shows
def state(paths: Paths, missing: dict[str, Any] | None) -> dict[str, Any]:
    """{home, current, external, missing, recent}. missing: the chosen folder this run could not use, with
    back true once it is plugged in again (App.check_missing)."""
    if missing is not None:
        missing = {"path": missing["path"], "reason": missing["reason"], "back": bool(missing.get("back"))}
    return {"home": str(paths.home), "current": str(paths.data), "external": paths.external, "missing": missing,
            "recent": [{"path": p["path"], "current": paths.external and _same(Path(p["path"]), paths.data)}
                       for p in read_pointer(paths.home)["recent"]]}
