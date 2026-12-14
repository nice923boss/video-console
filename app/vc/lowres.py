"""Smaller copies of video files for a lighter preview (PV-06). When the preview resolution is set to 1/2 or
1/4, the video files the sequence and the picture-in-picture clips play are copied at that size on a background
thread, so long or 4K footage decodes faster in the browser. The copies are saved in media/thumbs next to the
other derived files and recorded on the take or media item (preview2 / preview4), so each is made once; the
export never reads them. The size is a fraction of the item's width and height, which for an item that kept its
camera original (originals.py) are the original's: its file, the import's preview copy, often is the 1/2 copy. Files above 30 fps (59.94 / 60 fps camera footage) are copied at half the
frame rate: at full rate they dropped frames in the preview, most of all while the player sped a picture up to
catch up with the sound."""
from __future__ import annotations

import logging
import queue
import threading
from pathlib import Path
from typing import Callable

from .framegrid import frame_rate
from .media import Media
from .store import ProjectStore
from .takes import THUMB_DIR
from .util import AppError

log = logging.getLogger("vc.lowres")

SCALES = (2, 4)
IDLE_EXIT = 5.0  # seconds the worker waits for more before it stops
HIGH_FPS = 31.0  # above this the copy is made at half the frame rate


def halved(item: dict) -> bool:
    return float(item.get("fps") or 0) > HIGH_FPS


def lacks_copy(item: dict, scale: int) -> bool:
    """No copy at this scale yet, or a full-rate one made before high frame rates were halved."""
    path = item.get(f"preview{scale}")
    return not path or (halved(item) and not path.endswith("h.mp4"))


def wanted(project: dict, scale: int, extra: tuple[str, ...] = ()) -> list[str]:
    """Video takes and media items the preview plays (active shot videos, picture-in-picture clips, and the
    library items in extra: the camera angles the multicam panel shows) that have no copy at this scale yet.
    See-through WebM files keep playing the original (H.264 has no alpha)."""
    ids = [s.get("activeVideo") for s in project.get("shots", []) if not s.get("disabled")]
    ids += [o.get("mediaId") for o in project.get("overlays", []) if not o.get("disabled")]
    ids += [m for m in extra if not (project["media"].get(m) or {}).get("trashed")]
    out: list[str] = []
    for item_id in ids:
        item = project["takes"].get(item_id) or project["media"].get(item_id) if item_id else None
        if (item and item.get("kind") == "video" and item.get("file") and lacks_copy(item, scale)
                and not item.get("alphaCodec") and item_id not in out):
            out.append(item_id)
    return out


class LowRes:
    def __init__(self, store: ProjectStore, media: Callable[[], Media]):
        self._store = store
        self._media = media
        self._queued: set[tuple[str, str, int]] = set()
        self._todo: queue.Queue[tuple[str, str, int]] = queue.Queue()
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    def request(self, pid: str, scale: int, media_ids: list | None = None) -> int:
        """Queue the copies the project still lacks at this scale (and of the library items media_ids); returns
        how many are still to be made. Each file is tried once per run, so one ffmpeg cannot read is not read
        again on every request."""
        if scale not in SCALES:
            raise AppError("預覽解析度只能是 1/2 或 1/4")
        if media_ids is not None and (not isinstance(media_ids, list) or len(media_ids) > 200
                                      or not all(isinstance(m, str) for m in media_ids)):
            raise AppError("mediaIds 要是素材 id 的清單（最多 200 個）")
        self._media().require()
        with self._lock:
            ids = wanted(self._store.get(pid), scale, tuple(media_ids or ()))
            for item_id in ids:
                key = (pid, item_id, scale)
                if key not in self._queued:
                    self._queued.add(key)
                    self._todo.put(key)
            if ids and self._worker is None:
                self._worker = threading.Thread(target=self._run, name="lowres", daemon=True)
                self._worker.start()
            return len(ids)

    def _run(self) -> None:
        while True:
            try:
                pid, item_id, scale = self._todo.get(timeout=IDLE_EXIT)
            except queue.Empty:
                with self._lock:
                    if self._todo.empty():
                        self._worker = None
                        return
                continue
            try:
                self._make(pid, item_id, scale)
            except AppError as exc:  # the project was deleted meanwhile, or the file is unreadable
                log.warning("Preview copy of %s in %s skipped: %s", item_id, pid, exc.message)
            except Exception:
                log.exception("Preview copy of %s in %s failed", item_id, pid)

    def _make(self, pid: str, item_id: str, scale: int) -> None:
        project = self._store.get(pid)
        item = project["takes"].get(item_id) or project["media"].get(item_id)
        pdir = self._store.project_dir(pid)
        src = pdir / item["file"] if item else None
        if src is None or not src.is_file() or not lacks_copy(item, scale):
            return
        size = target_size(item, scale)
        if item.get("original") and is_copy(item, scale, self._media().probe(src)):
            # The import's preview copy of a kept original (originals.py) is already this small.
            rel = item["file"]
        else:
            dst = pdir / THUMB_DIR / f"{item_id}_p{scale}{'h' if halved(item) else ''}.mp4"
            part = dst.with_name(f"{dst.stem}.part.mp4")  # the browser never sees a half-written file
            dst.parent.mkdir(parents=True, exist_ok=True)
            self._media().run(transcode_args(src, part, scale, float(item.get("fps") or 0), size), timeout=3 * 3600)
            part.replace(dst)
            rel = f"{THUMB_DIR}/{dst.name}"
        self._store.apply(pid, [{"op": "item.derive", "id": item_id, "patch": {f"preview{scale}": rel}}],
                          origin="job", undoable=False)
        log.info("Made the 1/%d preview copy of %s in %s", scale, item_id, pid)


def target_size(item: dict, scale: int) -> tuple[int, int] | None:
    """1/scale of the item's picture size (even sides): an item that kept its camera original records the
    original's size, while its file is a smaller copy. None when the item has no size: then of the file's."""
    w, h = int(item.get("width") or 0), int(item.get("height") or 0)
    if w <= 0 or h <= 0:
        return None
    return max(2, w // scale // 2 * 2), max(2, h // scale // 2 * 2)


def is_copy(item: dict, scale: int, info: dict) -> bool:
    """Whether the item's file can serve as its 1/scale copy: an original was kept, the file is no larger than
    that size, and no frame rate needs halving."""
    size = target_size(item, scale)
    return bool(item.get("original") and size and not halved(item)
                and int(info.get("width") or 0) <= size[0] + 2 and int(info.get("height") or 0) <= size[1] + 2)


def transcode_args(src: Path, dst: Path, scale: int, fps: float = 0.0,
                   size: tuple[int, int] | None = None) -> list[str]:
    """H.264 at 1/scale of the picture size (size, or the file's own; even sides) and half the frame rate above
    30 fps, a keyframe every 15 frames so seeking stays quick, and the first sound stream, which the preview plays
    from the same element."""
    rate = f"fps={frame_rate(fps / 2)}," if fps > HIGH_FPS else ""
    dims = f"{size[0]}:{size[1]}" if size else f"trunc(iw/{scale}/2)*2:trunc(ih/{scale}/2)*2"
    return ["-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-sn",
            "-vf", f"{rate}scale={dims}:flags=bilinear",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-g", "15", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst)]
