"""Camera originals kept beside the copy the editor plays (IM-11). Footage the browser cannot play, and log
footage, is imported as two files: the camera original as it came (item "original") and an H.264 copy at most
PROXY_LONG pixels on its long side with the log restore baked in (item "file"), which the preview, the analysis
and the AI uploads read. The export and the edits that make a new picture (reverse, stabilize, erase, a grabbed
frame) read the original through the same restore, so they keep its full size and are not a re-encode of a
re-encode. Sound always comes from the copy: it holds the loudest of the camera's tracks (media.to_web_video).
An item's width, height and fps are the original's; its duration is the copy's."""
from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Callable

from . import logcolor
from .media import AS_709, TAGS_709, TO_709, Media
from .util import AppError

log = logging.getLogger("vc.originals")

PROXY_LONG = 1920
CACHE = "media/cache"


def proxy_size(width: int, height: int) -> tuple[int, int]:
    """The preview copy's size: the original's with its long side at most PROXY_LONG, even sides."""
    k = min(1.0, PROXY_LONG / max(int(width), int(height), 1))
    return max(2, int(width * k) // 2 * 2), max(2, int(height * k) // 2 * 2)


def original_of(project_dir: Path, item: dict) -> Path | None:
    """The camera original an import kept; None when the item's file is all there is (or the original is gone)."""
    rel = item.get("original")
    path = project_dir / rel if isinstance(rel, str) and rel else None
    return path if path is not None and path.is_file() else None


def restored(item: dict) -> dict | None:
    """The item's log record when its picture is restored to Rec.709 (logcolor.decide, CL-01)."""
    found = item.get("log")
    return found if isinstance(found, dict) and found.get("restored") else None


def cube_rel(project_dir: Path, found: dict) -> str:
    """The restore LUT under media/cache, relative to the project folder (the export's working folder); written
    when missing or when the restore has changed since."""
    name = f"log-{found['curve']}-{found['gamut']}.cube"
    path = project_dir / CACHE / name
    text = logcolor.build_cube(found["curve"], found["gamut"])
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return f"{CACHE}/{name}"


def cover_size(width: int, height: int, frame: tuple[int, int]) -> tuple[int, int] | None:
    """The smallest even size of a width x height picture that still covers frame; None when that is no smaller."""
    if not width or not height:
        return None
    k = max(frame[0] / width, frame[1] / height)
    if k >= 1:
        return None
    return 2 * math.ceil(width * k / 2 - 1e-6), 2 * math.ceil(height * k / 2 - 1e-6)


def picture_source(project_dir: Path, item: dict, frame: tuple[int, int] | None = None) -> tuple[str, str]:
    """(file relative to the project, filter prefix) the export reads a video item's picture from: the kept
    original through the import's restore, or the item's own file; either way it leaves the prefix as BT.709.
    frame, when the picture is shown no larger than that, lets the restore scale it down to cover the frame first:
    the LUT then runs on a quarter of a 4K original's pixels for a 1080p export (about half the time)."""
    if original_of(project_dir, item) is None:
        return item["file"], AS_709
    found = restored(item)
    if not found:
        return item["original"], AS_709
    size = cover_size(int(item.get("width") or 0), int(item.get("height") or 0), frame) if frame else None
    colour = logcolor.video_filter(found["curve"], cube_rel(project_dir, found), size=size, scaler="lanczos")
    return item["original"], f"{colour},{TO_709},{AS_709}"


def master_copy(media: Media, project_dir: Path, item: dict, work: Path, start: float, length: float,
                cancelled: Callable[[], bool] | None = None,
                on_progress: Callable[[float], None] | None = None) -> tuple[Path, float]:
    """The footage a new picture is made from, and where `start` falls in it. Without a kept original that is
    the item's file itself. With one, it is [start, start + length) of the original through the import's
    restore at its full size and the copy's sound, written to work/master.mp4, and start becomes 0."""
    file = project_dir / item["file"]
    if not file.is_file():
        raise AppError(f"找不到檔案 {item['file']}（可能已被刪除或搬移）", 410)
    src = original_of(project_dir, item)
    if src is None:
        return file, start
    vf, tags = "scale=trunc(iw/2)*2:trunc(ih/2)*2", []
    found = restored(item)
    if found:
        (work / "log.cube").write_text(logcolor.build_cube(found["curve"], found["gamut"]), encoding="utf-8")
        vf, tags = f"{logcolor.video_filter(found['curve'], 'log.cube')},{TO_709}", TAGS_709
    span = ["-ss", f"{max(0.0, start):.3f}", "-t", f"{length:.3f}"]
    sound = bool(item.get("hasAudio"))
    dst = work / "master.mp4"
    encoder = media.pick_encoder("auto")
    while True:
        args = [*span, "-i", str(src), *([*span, "-i", str(file)] if sound else []),
                "-map", "0:V:0", *(["-map", "1:a:0", "-c:a", "aac", "-b:a", "192k"] if sound else ["-an"]),
                *media.encoder_args(encoder, "high"), "-vf", vf, *tags, "-movflags", "+faststart", dst.name]
        try:
            media.run_progress(args, length, on_progress, cancelled, cwd=work, timeout=6 * 3600)
            return dst, 0.0
        except AppError as exc:
            if exc.status == 499 or encoder == "libx264":
                raise
            log.warning("Reading the original of %s with %s failed (%s); retrying with libx264", item.get("id"),
                        encoder, exc.message)
            dst.unlink(missing_ok=True)
            encoder = "libx264"


def grab(media: Media, project_dir: Path, item: dict, at: float | None, dst: Path) -> bool:
    """One frame of the kept original through the import's restore as a picture file (dst, absolute): the frame
    at `at` seconds, or the last one when at is None. False when the item kept no original."""
    if original_of(project_dir, item) is None:
        return False
    rel, prefix = picture_source(project_dir, item)
    if at is None:
        media.run(["-sseof", "-0.5", "-i", rel, "-an", "-vf", prefix, "-update", "1", str(dst)], timeout=300,
                  cwd=project_dir)
        if not dst.exists():
            media.run(["-i", rel, "-an", "-vf", prefix, "-update", "1", str(dst)], timeout=1800, cwd=project_dir)
    else:
        media.run(["-ss", f"{max(0.0, at):.3f}", "-i", rel, "-frames:v", "1", "-an", "-vf", prefix, str(dst)],
                  timeout=300, cwd=project_dir)
    return True
