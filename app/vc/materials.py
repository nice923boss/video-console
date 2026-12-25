"""A project's material folder (settings.materialFolder): where whoever makes the video keeps its scripts, tools,
sources and renders, usually outside the app's own data. The app only remembers the path, reports on it, and packs
it into a ZIP on request, so a project can be picked up again years later without writing everything again.

A package holds the folder under materials/ and manifest.json says where it came from. Import puts it in the
project folder's own materials/ and points the setting there, unless the original folder is on this computer."""
from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from .util import AppError, is_within, long_path

DIR = "materials"
PREFIX = f"{DIR}/"
# Folders a tool makes again by itself; they hold tens of thousands of files and no work of the user's.
SKIP_DIRS = {"node_modules", "__pycache__", "venv"}
_OWN_PACKAGE = re.compile(r"_package(-\d+)?\.zip$", re.I)  # packing earlier packages would double every backup
SKIPPED_SHOWN = 20


class Scan(NamedTuple):
    files: list[tuple[str, Path, int]]  # (path relative to the folder, path to open, bytes)
    bytes: int
    skipped: list[str]  # relative paths left out, folders ending in "/"


def folder_of(project: dict) -> str:
    return str((project.get("settings") or {}).get("materialFolder") or "")


def check(folder: str, project_dir: Path) -> Path:
    """The folder as a path; raises when it holds the app's own project data (a package would hold itself)."""
    path = Path(folder)
    if is_within(project_dir, path):
        raise AppError("素材夾不能是 Video Console 存放專案的資料夾，請改選這支影片自己的素材夾")
    return path


def _is_link(path: Path) -> bool:
    """A symbolic link or junction: its files live elsewhere (Python 3.10 has no os.path.isjunction)."""
    try:
        return bool(os.lstat(path).st_reparse_tag) if os.name == "nt" else path.is_symlink()
    except OSError:
        return False


def scan(folder: Path) -> Scan:
    """Every file a package takes from the folder, and what it leaves out."""
    root = long_path(folder)
    files: list[tuple[str, Path, int]] = []
    skipped: list[str] = []
    total = 0

    def unreadable(exc: OSError) -> None:
        name = Path(exc.filename or root)
        skipped.append(f"{name.relative_to(root).as_posix()}/" if name.is_relative_to(root) else str(name))

    for dirpath, dirnames, filenames in os.walk(root, onerror=unreadable):
        here = Path(dirpath)
        rel = here.relative_to(root)
        kept = []
        for name in sorted(dirnames):
            linked = _is_link(here / name)
            if name in SKIP_DIRS or name.startswith(".") or linked:
                skipped.append(f"{(rel / name).as_posix()}/")
            else:
                kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            arc = (rel / name).as_posix()
            if name.startswith(".") or name.endswith(".part") or _OWN_PACKAGE.search(name):
                skipped.append(arc)
                continue
            try:
                size = (here / name).stat().st_size
            except OSError:  # gone or a broken link
                skipped.append(arc)
                continue
            total += size
            files.append((arc, here / name, size))
    return Scan(files, total, skipped)


def status(project: dict, project_dir: Path) -> dict[str, Any]:
    """What the project settings and the package dialog show about the folder."""
    folder = folder_of(project)
    out = {"folder": folder, "exists": False, "files": 0, "bytes": 0, "skipped": [], "skippedCount": 0,
           "inProject": bool(folder) and is_within(Path(folder), project_dir)}
    if not folder or not Path(folder).is_dir():
        return out
    found = scan(check(folder, project_dir))
    return {**out, "exists": True, "files": len(found.files), "bytes": found.bytes,
            "skipped": found.skipped[:SKIPPED_SHOWN], "skippedCount": len(found.skipped)}


def require(project: dict, project_dir: Path) -> Path | None:
    """The folder to pack, None when the project has none; raises when it is set but cannot be found."""
    folder = folder_of(project)
    if not folder:
        return None
    path = check(folder, project_dir)
    if not path.is_dir():
        raise AppError(f"找不到素材夾 {folder}（硬碟沒接上，或已搬走、改名）。請接上硬碟或重新指定素材夾，"
                       "或取消勾選「包含素材夾」", 409)
    return path


def p5_sources(folder: Path, pages: list[str]) -> list[dict]:
    """manifest p5Sources for the linked p5 pages inside the folder: they are packed with it, not again as p5src/."""
    out = []
    for root in dict.fromkeys(Path(page).parent for page in pages):
        try:
            rel = root.relative_to(folder)
        except ValueError:
            continue
        if not any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts):
            out.append({"dir": str(PurePosixPath(DIR, *rel.parts)), "from": str(root)})
    return out


def rehome(project: dict, project_dir: Path) -> None:
    """Make links into the project's own folder (material folder, p5 pages) point at where that folder is now:
    its data folder was copied elsewhere, or its drive got another letter."""
    def here(raw: str) -> str:
        parts = Path(raw).parts
        spots = [i for i in range(1, len(parts)) if (parts[i - 1].lower(), parts[i]) == ("projects", project_dir.name)]
        if not spots or Path(raw).is_relative_to(project_dir):
            return raw
        now = project_dir.joinpath(*parts[spots[-1] + 1:])
        return str(now) if now.exists() else raw

    folder = folder_of(project)
    if folder and here(folder) != folder:
        project["settings"]["materialFolder"] = here(folder)
    for item in (project.get("media") or {}).values():
        link = item.get("p5") if isinstance(item, dict) else None
        if isinstance(link, dict) and isinstance(link.get("page"), str):
            link["page"] = here(link["page"])


def rebase(project: dict, new: Path, old: Path | None = None) -> None:
    """Make a material folder kept inside the project folder point into `new`, where the project now is: the
    "materials" an import leaves (unpack.py), or a folder inside `old`, the project it was copied from."""
    folder = folder_of(project)
    if folder == DIR:
        project["settings"]["materialFolder"] = str(new / DIR)
    elif folder and old is not None and Path(folder).is_relative_to(old):
        project["settings"]["materialFolder"] = str(new / Path(folder).relative_to(old))
