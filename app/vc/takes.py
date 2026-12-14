"""Bring generated or imported files into a project: final location, browser-safe video, thumbnails, metadata."""
from __future__ import annotations

import json
import logging
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import logcolor, originals
from .media import Media, image_size
from .sequence import clip_bounds, clip_speed, video_take
from .util import AppError, kind_of, new_id, now

if TYPE_CHECKING:
    from .jobs import JobControl
    from .store import ProjectStore

log = logging.getLogger("vc.takes")

TAKE_DIR = "media/takes"
IMPORT_DIR = "media/import"
THUMB_DIR = "media/thumbs"
# A waveform file's name carries its rate (media.WAVE_PEAKS_PER_SEC): backfill.py remakes a wave whose name lacks
# it, and the new name keeps the browser from drawing a cached copy of the old one.
WAVE_SUFFIX = "_wave100.json"
MAX_REF_BYTES = 4 * 1024 * 1024
MAX_REF_SIDE = 2048
_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
         ".gif": "image/gif", ".bmp": "image/bmp"}


def stage_file(
    media: Media,
    project_dir: Path,
    src: Path,
    folder: str,
    item_id: str,
    *,
    cancelled: Callable[[], bool] | None = None,
    on_progress: Callable[[float, str], None] | None = None,
    log_choice: str | None = None,
) -> dict:
    """Move src to project_dir/folder/<item_id><ext> and describe it.

    Videos the browser cannot play become MP4 (Media.to_web_video). A log picture (logcolor.decide with
    `log_choice`, CL-01) is turned into Rec.709 colour in that same conversion. When the picture had to be
    re-encoded, the camera original stays as <item_id>.orig<ext> and the MP4 is a preview copy at most 1920
    pixels wide (originals.py); a container change alone keeps the picture and removes the original. Returns the
    file part of a take / media item: kind, file, thumb, strip, wave, width, height, duration, fps, hasAudio,
    log when the picture was shot in log, and original when one is kept. `log_choice` is the import's choice (auto, off, a curve); None, for a
    file the app made itself, skips the check.
    """
    kind = kind_of(src.name)
    if kind is None:
        raise AppError(f"不支援的檔案類型：{src.suffix or '（沒有副檔名）'}", 415)
    dst_dir = project_dir / folder
    dst_dir.mkdir(parents=True, exist_ok=True)
    thumbs = project_dir / THUMB_DIR
    thumbs.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / f"{item_id}{src.suffix.lower()}"
    shutil.move(str(src), dst)
    info: dict = {"kind": kind, "file": f"{folder}/{dst.name}", "thumb": None, "strip": None, "width": 0,
                  "height": 0, "duration": 0.0, "fps": 0.0, "hasAudio": False}
    try:
        if kind == "image":
            _stage_image(media, dst, thumbs / f"{item_id}.jpg", info)
        elif kind == "video":
            dst = _stage_video(media, dst, thumbs, item_id, info, cancelled, on_progress, log_choice)
            info["file"] = f"{folder}/{dst.name}"
            if info.get("original"):
                info["original"] = f"{folder}/{info['original']}"
        else:
            _stage_audio(media, dst, thumbs / f"{item_id}{WAVE_SUFFIX}", info)
    except BaseException:
        dst.unlink(missing_ok=True)
        for leftover in [*dst_dir.glob(f"{item_id}.*"), *thumbs.glob(f"{item_id}*")]:  # a kept original too
            leftover.unlink(missing_ok=True)
        raise
    return info


def _stage_image(media: Media, path: Path, thumb: Path, info: dict) -> None:
    size = image_size(path)
    if size is None and media.available:
        probe = media.probe(path)
        size = (probe["width"], probe["height"])
    if not size or not size[0]:
        raise AppError("無法讀取這張圖片（檔案可能損毀）", 415)
    info["width"], info["height"] = size
    if media.available:
        try:
            media.thumbnail(path, thumb)
            info["thumb"] = f"{THUMB_DIR}/{thumb.name}"
            return
        except AppError as exc:
            log.warning("Thumbnail failed for %s: %s", path.name, exc.message)
    # No ffmpeg (or it could not read the format): the browser shows the full image instead.
    info["thumb"] = info["file"]


def _stage_video(media: Media, path: Path, thumbs: Path, item_id: str, info: dict,
                 cancelled: Callable[[], bool] | None, on_progress: Callable[[float, str], None] | None,
                 log_choice: str | None = None) -> Path:
    media.require()
    probe = media.probe(path)
    if not probe["hasVideo"]:
        raise AppError("這個影片檔沒有畫面軌", 415)
    found = logcolor.decide(path, probe, log_choice) if log_choice else None
    restore = bool(found and found["restored"])
    original = None
    if restore or not media.web_playable(probe, path):
        web = path.with_name(f"{item_id}.web.mp4")
        cube = path.with_name(f"{item_id}.log.cube")
        colour, step = None, None
        # The camera original is kept and a smaller preview copy made (originals.py), unless only the container
        # was the problem (the picture is then copied as it is) or the picture is see-through (the copy loses it).
        keep = (restore or not media.web_copyable(probe)) and not probe.get("alpha")
        size = originals.proxy_size(probe["width"], probe["height"]) if keep else None
        if keep:
            info.update(width=probe["width"], height=probe["height"], fps=round(float(probe["fps"] or 0.0), 3))
        if restore:
            cube.write_text(logcolor.build_cube(found["curve"], found["gamut"]), encoding="utf-8")
            colour = logcolor.video_filter(found["curve"], cube.name, size=size)
            text = f"還原 {found['label']} 色彩"
            if on_progress:
                on_progress(0.06, text)
                step = (lambda f: on_progress(0.06 + 0.9 * f, text))
        elif on_progress:
            on_progress(0.97, "轉換成瀏覽器可播放的格式")
        try:
            media.to_web_video(path, web, cancelled, colour=colour, on_progress=step, size=size)
        except BaseException:
            web.unlink(missing_ok=True)
            raise
        finally:
            cube.unlink(missing_ok=True)
        if keep:
            original = path.with_name(f"{item_id}.orig{path.suffix.lower()}")
            path.replace(original)
        else:
            path.unlink(missing_ok=True)
        final = path.with_name(f"{item_id}.mp4")
        web.replace(final)
        path = final
        probe = media.probe(path)
    duration = float(probe["duration"] or 0.0)
    info.update(duration=round(duration, 3), hasAudio=bool(probe["hasAudio"]))
    if original is None:
        info.update(width=probe["width"], height=probe["height"], fps=round(float(probe["fps"] or 0.0), 3))
    else:
        info["original"] = original.name  # stage_file adds the folder
    if found:
        info["log"] = found
    if probe.get("alpha"):
        info["alphaCodec"] = probe["vcodec"]  # the export decodes it with libvpx so the clip stays see-through
    thumb = thumbs / f"{item_id}.jpg"
    strip = thumbs / f"{item_id}_strip.jpg"
    try:
        media.thumbnail(path, thumb, at=round(duration * 0.4, 2) if duration > 1 else None)
        info["thumb"] = f"{THUMB_DIR}/{thumb.name}"
    except AppError as exc:
        log.warning("Video thumbnail failed for %s: %s", path.name, exc.message)
    # The filmstrip and the waveform (drawn under the picture clip) come from one read of the file; if that
    # run fails each is tried alone, and a failure only loses the drawing, not the import.
    envelope = None
    if duration > 0 and info["hasAudio"]:
        try:
            envelope = media.strip_and_waveform(path, strip, duration)
        except AppError as exc:
            strip.unlink(missing_ok=True)
            log.warning("Combined strip and waveform failed for %s, trying each alone: %s", path.name, exc.message)
    if duration > 0 and not strip.is_file():
        try:
            media.strip(path, strip, duration)
        except AppError as exc:
            log.warning("Video filmstrip failed for %s: %s", path.name, exc.message)
    if strip.is_file():
        info["strip"] = f"{THUMB_DIR}/{strip.name}"
    if info["hasAudio"] and envelope is None:
        try:
            envelope = media.waveform(path)
        except AppError as exc:
            log.warning("Video waveform failed for %s: %s", path.name, exc.message)
    if envelope:
        peaks, wave_duration, level = envelope
        wave = thumbs / f"{item_id}{WAVE_SUFFIX}"
        wave.write_text(json.dumps({"peaks": peaks, "duration": wave_duration, "level": level}), encoding="utf-8")
        info["wave"] = f"{THUMB_DIR}/{wave.name}"
    return path


def _stage_audio(media: Media, path: Path, wave: Path, info: dict) -> None:
    media.require()
    probe = media.probe(path)
    if not probe["hasAudio"]:
        raise AppError("這個檔案裡沒有聲音軌", 415)
    peaks, duration, level = media.waveform(path)
    wave.write_text(json.dumps({"peaks": peaks, "duration": duration, "level": level}), encoding="utf-8")
    info.update(kind="audio", duration=round(float(probe["duration"] or duration), 3), hasAudio=True,
                wave=f"{THUMB_DIR}/{wave.name}")


# What stage_file returns only for some files: a waveform, a see-through codec, the log record, the kept camera
# original (originals.py).
OPTIONAL_KEYS = ("wave", "alphaCodec", "log", "original")


def new_take(shot_id: str | None, staged: dict, *, source: dict, prompt: str = "", negative: str = "",
             seed: int | None = None, params: dict | None = None, parent: str | None = None,
             job_id: str | None = None, label: str = "", take_id: str | None = None) -> dict:
    take = {
        "id": take_id or new_id("t"),
        "shot": shot_id,
        **{k: staged.get(k) for k in ("kind", "file", "thumb", "strip", "width", "height", "duration", "fps",
                                       "hasAudio")},
        "created": now(),
        "source": source,
        "prompt": prompt,
        "negative": negative,
        "seed": seed,
        "params": params or {},
        "parent": parent,
        "favorite": False,
        "rating": 0,
        "note": "",
        "label": label,
        "jobId": job_id,
    }
    take.update({k: staged[k] for k in OPTIONAL_KEYS if staged.get(k)})
    return take


def new_media(staged: dict, name: str, media_id: str) -> dict:
    item = {"id": media_id, "name": name[:200], "created": now(), "favorite": False, "note": ""}
    item.update({k: staged.get(k) for k in ("kind", "file", "thumb", "strip", "width", "height", "duration", "fps",
                                             "hasAudio")})
    item.update({k: staged[k] for k in OPTIONAL_KEYS if staged.get(k)})
    return item


RELINK_KEYS = ("file", "thumb", "strip", "wave", "width", "height", "duration", "fps", "hasAudio", "alphaCodec", "log",
               "original")


def relink_ops(project: dict, item: dict, staged: dict) -> list[dict]:
    """Point a media item or a take, and the takes the library made from the same file, at a newly staged file
    (LB-09, LB-10 for a take).

    Facts the new file lacks (a wave, low-res preview and audio copies of the old one) are dropped."""
    patch = {k: staged[k] for k in RELINK_KEYS if staged.get(k) is not None}
    stale = [k for k in (*RELINK_KEYS, "preview2", "preview4", "previewAudio", "previewAudioSpeeds") if k not in patch]
    targets = [item] + [t for t in project["takes"].values() if t["id"] != item["id"]
                        and t.get("file") == item.get("file") and (t.get("source") or {}).get("backend") == "import"]
    return [{"op": "item.relink", "id": x["id"], "patch": patch, "unset": [k for k in stale if k in x]} for x in targets]


def swap_overlay_op(project: dict, overlay: dict, media: dict) -> tuple[dict, str]:
    """Show library item `media` in an upper-track clip instead of its file (ED-33); position, size, crop, grade,
    keying and keyframes stay. A video keeps the clip's length when it is long enough, else plays from 0 and the
    clip shortens to fit. A name still equal to the old file's follows the new one; a name the user gave stays."""
    patch: dict[str, Any] = {"mediaId": media["id"]}
    old = project["media"].get(overlay.get("mediaId")) or {}
    if (overlay.get("name") or "") == (old.get("name") or "")[:120]:
        patch["name"] = str(media.get("name") or "")[:120]
    message = f"已換成「{media.get('name') or ''}」"
    if media.get("kind") == "video" and media.get("duration"):
        speed = float(overlay.get("speed") or 1.0)
        duration, start, length = float(media["duration"]), float(overlay.get("in") or 0.0), float(overlay["length"])
        if start + length * speed > duration + 1e-3:
            patch["in"] = 0.0
            if length * speed > duration + 1e-3:
                patch["length"] = round(max(0.1, duration / speed), 3)
                message += f"，新影片較短，片段縮成 {patch['length']:.2f} 秒"
    return {"op": "overlay.update", "id": overlay["id"], "patch": patch}, message


# ---------------------------------------------------------------- references
def find_item(project: dict, item_id: str | None) -> dict | None:
    """A take or an imported media item by id."""
    if not item_id:
        return None
    return project["takes"].get(item_id) or project["media"].get(item_id)


def item_path(project_dir: Path, item: dict) -> Path:
    path = project_dir / item["file"]
    if not path.is_file():
        raise AppError(f"找不到檔案 {item['file']}（可能已被刪除或搬移）", 410)
    return path


def reference_image(media: Media, path: Path) -> tuple[bytes, str]:
    """Bytes + MIME type of a reference image, shrunk when it is too large to upload comfortably."""
    data = path.read_bytes()
    ext = path.suffix.lower()
    size = image_size(path) or (0, 0)
    too_big = len(data) > MAX_REF_BYTES or max(size) > MAX_REF_SIDE
    if (not too_big and ext in (".png", ".jpg", ".jpeg", ".webp")) or not media.available:
        return data, _MIME.get(ext, "image/png")
    with tempfile.TemporaryDirectory(prefix="vc-ref-") as tmp:
        out = Path(tmp) / "ref.png"
        scale = f"scale='min({MAX_REF_SIDE},iw)':'min({MAX_REF_SIDE},ih)':force_original_aspect_ratio=decrease"
        media.run(["-i", str(path), "-frames:v", "1", "-vf", scale, str(out)], timeout=120)
        result = out.read_bytes()
        if len(result) > MAX_REF_BYTES:
            out = Path(tmp) / "ref.jpg"
            media.run(["-i", str(path), "-frames:v", "1", "-vf", scale, "-q:v", "3", str(out)], timeout=120)
            return out.read_bytes(), "image/jpeg"
        return result, "image/png"


# ---------------------------------------------------------------- shots
def find_shot(project: dict, shot_id: str | None) -> tuple[int, dict]:
    for i, shot in enumerate(project["shots"]):
        if shot["id"] == shot_id:
            return i, shot
    raise AppError("找不到這個鏡頭（可能已被刪除）", 404)


def shot_label(index: int, shot: dict) -> str:
    name = (shot.get("name") or "").strip()
    return f"#{index + 1} {name}" if name else f"鏡頭 {index + 1}"


def take_ops(project: dict, takes: list[dict], slot: str | None = None, extra: dict | None = None) -> list[dict]:
    """Ops adding finished takes; the first one becomes its shot's `slot` (activeImage / activeVideo) plus `extra`.

    A take whose shot was deleted while the job ran is kept as a loose take (shot None).
    """
    shots = {s["id"] for s in project["shots"]}
    ops: list[dict] = []
    for i, take in enumerate(takes):
        if take.get("shot") not in shots:
            take = {**take, "shot": None}
        ops.append({"op": "take.add", "take": take})
        patch = {**({slot: take["id"]} if slot else {}), **(extra or {})} if i == 0 else {}
        if patch and take["shot"]:
            ops.append({"op": "shot.update", "id": take["shot"], "patch": patch})
    return ops


# ED-31: how a shot's footage is replaced. "keep" holds the shot's length on the timeline, taking the new file from
# its start; "full" plays the whole new file, so the shot grows or shrinks.
FITS = ("keep", "full")


def replace_fit(project: dict, shot_id: str | None, staged: dict, fit: str | None) -> tuple[dict, str] | None:
    """The shot patch for a video replacing a shot's footage, and a note for the job; None when nothing applies.

    The length kept is the shot's as it is now (a still or an empty shot: its duration). A file too short to fill it
    plays whole, and the note says so.
    """
    shot = next((s for s in project["shots"] if s["id"] == shot_id), None)
    if fit not in FITS or shot is None or staged.get("kind") != "video":
        return None
    full = float(staged.get("duration") or 0.0)
    speed = clip_speed(shot, "video")
    if fit == "full":
        return {"trimIn": 0.0, "trimOut": None}, f"已整段放入，長度 {full / speed:.2f} 秒"
    t_in, t_out = clip_bounds(project, shot)
    length = (t_out - t_in) / clip_speed(shot, "video" if video_take(project, shot) else "image")
    if length * speed >= full - 1e-3:
        return ({"trimIn": 0.0, "trimOut": None},
                f"新素材只有 {full / speed:.2f} 秒，比原本的 {length:.2f} 秒短，已整段放入")
    return {"trimIn": 0.0, "trimOut": round(length * speed, 3)}, f"已保留原長度 {length:.2f} 秒"


def linked(ctl: JobControl) -> bool:
    """Whether a job's take moves the other tracks along: off when the timeline's link toggle was off at submit."""
    return ctl.payload.get("link") is not False


def commit_takes(store: ProjectStore, pid: str, takes: list[dict], slot: str | None = None,
                 extra: dict | None = None, link: bool = False) -> None:
    """Record a job's takes in the project (not undoable: undo is for the user's own edits).

    With link, a shot whose length the new take changes carries the items on the other tracks (linked.py).
    """
    ops = take_ops(store.get(pid), takes, slot, extra)
    store.apply(pid, [{"op": "linked", "ops": ops}] if link else ops, origin="job", undoable=False)
