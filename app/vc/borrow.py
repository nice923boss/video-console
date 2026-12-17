"""Pasting a clip copied in another project (web/js/components/tl-clipboard.js): the library items and takes it shows
are copied into this project first, files and all. Nothing in the project changes here: the records come back for
the paste's own media.add / take.add, so the paste and its items are one undo step. Undo leaves the copied files,
which 清理未使用的檔案 (store.purge_orphans) removes.

Files are copied, never linked, like an import (api/files.py import_picked): each project keeps its own file even if
the other one re-renders or deletes it."""
from __future__ import annotations

import filecmp
import os
import re
import shutil
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from .opfields import valid_id
from .util import AppError

FILE_RE = re.compile(r"^media/[A-Za-z0-9_./-]+$")
MAX_ITEMS = 200
SPARE = 512 * 1024 ** 2  # free space kept on the drive after the copy
# Its place on the other project's multicam clock means nothing here; a trashed item comes back as a live one.
DROP = ("sync", "trashed")
_GONE = object()


def is_file_ref(value: Any) -> bool:
    return isinstance(value, str) and bool(FILE_RE.match(value)) and ".." not in value.split("/")


def ids_of(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ITEMS or not all(valid_id(x) for x in value):
        raise AppError("素材清單格式不正確")
    return list(dict.fromkeys(value))


def pick(source: dict, target: dict, media_ids: list[str], take_ids: list[str]) -> list[tuple[str, dict]]:
    """("media" | "take", record) of each id the target lacks, as the source has it."""
    out: list[tuple[str, dict]] = []
    for kind, key, ids in (("media", "media", media_ids), ("take", "takes", take_ids)):
        for i in ids:
            if i in (target.get(key) or {}):
                continue
            record = (source.get(key) or {}).get(i)
            if not isinstance(record, dict):
                raise AppError("來源專案已經沒有這個素材（可能已刪除），沒辦法複製", 404)
            out.append((kind, record))
    return out


def label(kind: str, record: dict) -> str:
    if kind == "media":
        return str(record.get("name") or "")
    return str(record.get("label") or (record.get("source") or {}).get("name") or "")


def _walk(value: Any, move: Callable[[str], Any]) -> Any:
    """value with each project file path replaced by move(path); a key or entry move gives _GONE is left out."""
    if is_file_ref(value):
        return move(value)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            nv = _walk(v, move)
            if nv is not _GONE:
                out[k] = nv
        return out
    if isinstance(value, list):
        return [x for x in (_walk(v, move) for v in value) if x is not _GONE]
    return value


def files_of(record: dict) -> list[str]:
    found: list[str] = []
    _walk(record, lambda rel: found.append(rel) or rel)
    return list(dict.fromkeys(found))


def _src(src_dir: Path, rel: str) -> Path | None:
    path = src_dir / rel
    return path if path.is_file() else None


def check(src_dir: Path, items: list[tuple[str, dict]]) -> dict:
    """What a copy would take: each item's name and kind, and the bytes of its files that are still there."""
    for kind, record in items:
        if not is_file_ref(record.get("file")) or _src(src_dir, record["file"]) is None:
            name = label(kind, record) or record.get("id")
            raise AppError(f"來源專案找不到「{name}」的檔案（可能已被清理），沒辦法複製", 404)
    size = 0
    for rel in dict.fromkeys(r for _, rec in items for r in files_of(rec)):
        path = _src(src_dir, rel)
        size += path.stat().st_size if path else 0
    return {"items": [{"id": rec["id"], "kind": kind, "name": label(kind, rec), "fileKind": rec.get("kind")}
                      for kind, rec in items], "bytes": size}


def _target(src: Path, dst_dir: Path, rel: str, taken: dict[str, Path]) -> tuple[str, bool]:
    """(path in this project, copy needed): rel itself while it is free or already holds the same bytes (files are
    named by id, so a project duplicated from the source can hold it), else rel with -2, -3... before the extension."""
    p = PurePosixPath(rel)
    n = 1
    while True:
        cand = rel if n == 1 else str(p.with_name(f"{p.stem}-{n}{p.suffix}"))
        n += 1
        if cand in taken:  # another source file of this copy took it
            continue
        dst = dst_dir / cand
        if not dst.exists():
            return cand, True
        if dst.is_file() and dst.stat().st_size == src.stat().st_size and filecmp.cmp(src, dst, shallow=False):
            return cand, False


def copy_items(src_dir: Path, dst_dir: Path, items: list[tuple[str, dict]]) -> dict:
    """Copy the items' files into dst_dir; {"media": [...], "takes": [...]} with the paths they have there. A file
    that is gone from the source (a thumbnail, a speed copy) is left out of the record; the item's own file must be
    there. Files copied before a failure are removed again."""
    need = check(src_dir, items)
    free = shutil.disk_usage(dst_dir).free
    if need["bytes"] + SPARE > free:
        raise AppError(f"磁碟空間不足：需要 {need['bytes'] / (1 << 30):.1f} GB，剩 {free / (1 << 30):.1f} GB", 507)
    taken: dict[str, Path] = {}
    written: list[Path] = []
    now = round(time.time(), 3)

    def move(rel: str) -> Any:
        src = _src(src_dir, rel)
        if src is None:
            return _GONE
        for cand, path in taken.items():
            if path == src:
                return cand
        cand, fresh = _target(src, dst_dir, rel, taken)
        taken[cand] = src
        if fresh:
            dst = dst_dir / cand
            dst.parent.mkdir(parents=True, exist_ok=True)
            part = dst.with_name(f".part-{dst.name}")
            try:
                shutil.copyfile(src, part)
                os.replace(part, dst)
            except OSError as err:
                part.unlink(missing_ok=True)
                raise AppError(f"複製素材檔失敗：{err.strerror or err}", 500) from None
            written.append(dst)
        return cand

    out: dict[str, list[dict]] = {"media": [], "takes": []}
    try:
        for kind, record in items:
            moved = _walk({k: v for k, v in record.items() if k not in DROP}, move)
            if kind == "media":
                out["media"].append({**moved, "created": now})  # listed with the newest in 素材
            else:
                out["takes"].append(moved)
    except BaseException:
        for f in written:
            f.unlink(missing_ok=True)
        raise
    return out
