"""Bring a package made by package.py back in: extract its media and a project.json that only references them.

A full backup restores every take and media file, the AI assistant's documents, review snapshots,
voice-clean stems and the p5 page folders (p5src/N/); clips linked to a p5 page this computer does not have
are pointed at the copy (a page path relative to the project folder, made absolute by store.adopt). A hand-off
package only holds the active pictures, videos and audio, so takes and media whose files it lacks are dropped
from the imported project. Preview proxies are never packed, so they are made again after import.

The material folder in a package (materials/) is always extracted. The project is pointed at that copy (the setting
"materials", made absolute by store.adopt) unless the original folder is on this computer."""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
import zipfile
from pathlib import Path

from . import materials
from .ops import _MEDIA_PATH
from .package import EXTRA_PREFIXES, FORMAT, package_layout
from .util import AppError, is_within, long_path

log = logging.getLogger("vc.unpack")

_CHUNK = 1 << 20


def _read_json(zf: zipfile.ZipFile, name: str) -> object:
    try:
        return json.loads(zf.read(name).decode("utf-8"))
    except (KeyError, ValueError, UnicodeDecodeError):
        return None


def _valid_project(project: object) -> bool:
    return (isinstance(project, dict) and isinstance(project.get("settings"), dict)
            and isinstance(project.get("shots"), list)
            and all(isinstance(s, dict) and isinstance(s.get("id"), str) for s in project["shots"]))


def _prune(project: dict, restored: set[str]) -> int:
    """Drop takes / media whose file did not come out of the package and every reference to them;
    returns how many were dropped. Missing thumbnails fall back to the picture itself, or to none."""
    dropped = 0
    for key in ("takes", "media"):
        items = project.get(key) if isinstance(project.get(key), dict) else {}
        kept = {}
        for item_id, item in items.items():
            if not isinstance(item, dict) or item.get("file") not in restored:
                dropped += 1
                continue
            for extra in ("thumb", "strip", "wave"):
                if item.get(extra) and item[extra] not in restored:
                    item[extra] = item["file"] if extra == "thumb" and item.get("kind") == "image" else None
            if item.get("original") and item["original"] not in restored:  # the export reads the copy then
                del item["original"]
            for preview in ("preview2", "preview4", "previewAudio"):  # unset: made again when played
                if preview in item and item[preview] not in restored:
                    del item[preview]
            if "previewAudioSpeeds" in item:
                speeds = item["previewAudioSpeeds"] if isinstance(item["previewAudioSpeeds"], dict) else {}
                speeds = {k: v for k, v in speeds.items() if v in restored}
                if speeds:
                    item["previewAudioSpeeds"] = speeds
                else:
                    del item["previewAudioSpeeds"]
            kept[item_id] = item
        project[key] = kept
    for shot in project["shots"]:
        for key in ("activeImage", "activeVideo"):
            if shot.get(key) not in project["takes"]:
                shot[key] = None
        if shot.get("ref") not in project["takes"] and shot.get("ref") not in project["media"]:
            shot["ref"] = None
        shot["extraRefs"] = [r for r in shot.get("extraRefs") or [] if r in project["takes"] or r in project["media"]]
    for member in project.get("cast") or []:
        if isinstance(member, dict) and member.get("lookRef") not in project["takes"] and member.get("lookRef") not in project["media"]:
            member["lookRef"] = None
    audio = project.get("audio") if isinstance(project.get("audio"), list) else []
    project["audio"] = [c for c in audio if isinstance(c, dict) and c.get("mediaId") in project["media"]]
    layers = project.get("layers") if isinstance(project.get("layers"), list) else []
    project["layers"] = [x for x in layers if isinstance(x, dict) and x.get("id")]
    ids = {x["id"] for x in project["layers"]}
    overlays = project.get("overlays") if isinstance(project.get("overlays"), list) else []
    project["overlays"] = [o for o in overlays if isinstance(o, dict) and o.get("mediaId") in project["media"]
                           and o.get("layer") in ids]
    tracks = project.get("captionTracks") if isinstance(project.get("captionTracks"), list) else []
    project["captionTracks"] = [x for x in tracks if isinstance(x, dict) and x.get("id")]
    track_ids = {x["id"] for x in project["captionTracks"]}
    for cap in project.get("captions") or []:
        if isinstance(cap, dict) and cap.get("track") and cap["track"] not in track_ids:
            cap["track"] = None
    return dropped


def _safe_extra(name: str, dst: Path, prefixes: tuple[str, ...]) -> bool:
    """A document / review / stem / p5 / material file name that stays inside dst."""
    parts = name.split("/")
    return (name.startswith(prefixes) and not name.endswith("/") and "\\" not in name and ":" not in name
            and all(part not in ("", ".", "..") for part in parts) and is_within(dst / name, dst))


def _rebase_p5(project: dict, sources: object, restored: set[str]) -> int:
    """Point p5 links whose page this computer lacks at the packed copy (relative to the project folder);
    returns how many were moved."""
    folders = {}
    for src in sources if isinstance(sources, list) else []:
        if isinstance(src, dict) and isinstance(src.get("dir"), str) and isinstance(src.get("from"), str):
            folders[Path(src["from"])] = src["dir"]
    moved = 0
    for item in project.get("media", {}).values():
        link = item.get("p5") if isinstance(item, dict) else None
        if not isinstance(link, dict) or not isinstance(link.get("page"), str) or not link["page"]:
            continue
        page = Path(link["page"])
        copy = f"{folders[page.parent]}/{page.name}" if page.parent in folders else ""
        if copy in restored and not page.is_file():
            link["page"] = copy
            moved += 1
    return moved


def _room_for(zf: zipfile.ZipFile, dst: Path) -> None:
    need = sum(info.file_size for info in zf.infolist())
    free = shutil.disk_usage(dst).free
    if need > free:
        raise AppError(f"磁碟空間不足：匯入需要約 {need / (1 << 30):.1f} GB，"
                       f"專案資料夾所在的磁碟只剩 {free / (1 << 30):.1f} GB", 409)


def _extract(zf: zipfile.ZipFile, name: str, target: Path) -> None:
    """Material files keep their dates: a build script may compare them to see what to render again."""
    target = long_path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with zf.open(name) as src, open(target, "wb") as out:
        shutil.copyfileobj(src, out, _CHUNK)
    if name.startswith(materials.PREFIX):
        try:
            when = time.mktime((*zf.getinfo(name).date_time, 0, 0, -1))
            os.utime(target, (when, when))
        except (ValueError, OverflowError, OSError):
            pass


def _keep_materials(project: dict, restored: set[str]) -> dict | None:
    """Point the project at the material folder that came out of the package unless its own is on this computer;
    {files, kept: whether the original is used} or None when the package has none."""
    count = sum(name.startswith(materials.PREFIX) for name in restored)
    if not count:
        if materials.folder_of(project) == materials.DIR:
            project["settings"].pop("materialFolder")
        return None
    folder = materials.folder_of(project)
    kept = bool(folder) and Path(folder).is_absolute() and Path(folder).is_dir()
    if not kept:
        project["settings"]["materialFolder"] = materials.DIR
    return {"files": count, "kept": kept}


def unpack_package(zip_path: Path, dst: Path) -> dict:
    """Extract the package at zip_path into the empty folder dst.

    Returns {"project", "fullBackup", "files", "dropped", "p5Moved", "materials"}; the project still carries its old id."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise AppError("這不是有效的 ZIP 檔", 400) from None
    with zf:
        names = set(zf.namelist())
        project = _read_json(zf, "project.json")
        if not _valid_project(project):
            raise AppError("ZIP 裡沒有可用的 project.json，不是 Video Console 打包的專案", 400)
        manifest = _read_json(zf, "manifest.json") if "manifest.json" in names else None
        manifest = manifest if isinstance(manifest, dict) and manifest.get("format") == FORMAT else {}
        full = bool(manifest.get("fullBackup"))
        prefixes = (*(EXTRA_PREFIXES if full else ()), *((materials.PREFIX,) if manifest.get("materials") else ()))
        _room_for(zf, dst)
        restored: set[str] = set()
        for arc, rel, _ in package_layout(project, {"fullBackup": full, "includeVideos": True}):
            if rel in restored or arc not in names:
                continue
            target = dst / rel
            if not _MEDIA_PATH.match(rel) or ".." in rel.split("/") or not is_within(target, dst):
                log.warning("Skipped unsafe package path %r", rel)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(arc) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, _CHUNK)
            restored.add(rel)
        for name in sorted(names) if prefixes else []:
            if name in restored or not name.startswith(prefixes):
                continue
            if not _safe_extra(name, dst, prefixes):
                log.warning("Skipped unsafe package path %r", name)
                continue
            _extract(zf, name, dst / name)
            restored.add(name)
    dropped = _prune(project, restored)
    moved = _rebase_p5(project, manifest.get("p5Sources"), restored)
    kept = _keep_materials(project, restored)
    log.info("Unpacked %s (%s, %d files, %d dropped)", zip_path.name, "full" if full else "hand-off",
             len(restored), dropped)
    return {"project": project, "fullBackup": full, "files": len(restored), "dropped": dropped, "p5Moved": moved,
            "materials": kept}
