"""Jobs that run on this machine with ffmpeg only: camera moves on stills, frame grabs, imports, export, package."""
from __future__ import annotations

import logging
import math
import os
import re
import shutil
import zlib
from pathlib import Path
from typing import Any, Callable

from . import erase, gyro, logcolor, materials, originals, p5src
from .edits import freeze_overlay, track_busy
from .export import AUDIO_CODECS, captions_srt, export_options, render
from .exportdir import ensure_root, project_root, record_export, unique_path
from .jobs import JobControl
from .media import (ALPHA_DECODERS, HANDHELD_FRAME_DEFAULT, HANDHELD_NUMBERS, KENBURNS, KENBURNS_FRAME_DEFAULTS,
                    KENBURNS_LABELS, Media, clean_stab)
from .opfields import AUDIO_FIELDS, new_overlay, valid_id
from .package import build_package
from .review_pack import folder_name, music_clips, write_pack
from .sequence import VOICE_TRACK, build_sequence, overlay_speed
from .settings import SettingsStore
from .store import ProjectStore
from .takes import (FITS, IMPORT_DIR, TAKE_DIR, commit_takes, find_item, find_shot, item_path, linked, new_media,
                    new_take, relink_ops, replace_fit, shot_label, stage_file, swap_overlay_op)
from .util import AppError, clamp, kind_of, new_id

log = logging.getLogger("vc.localjobs")

LOCAL_KINDS = ("kenburns", "lastframe", "reverse", "stabilize", "erase", "ingest", "export", "package", "duplicate",
               "mcsync", "camcolor")
UPLOAD_RE = re.compile(r"^media/cache/upload-[a-z0-9_]+\.[a-z0-9]{1,5}$")
ENCODERS = ("auto", "libx264", "h264_nvenc", "h264_amf", "h264_qsv")


def kenburns_frame(value: Any, default: dict, what: str = "自訂運鏡的起點、終點") -> dict:
    """A Ken Burns framing {"x", "y", "zoom"}: x, y the view's centre as a share of the picture (0..1), zoom
    1..8 (1 is the whole picture). Missing keys take default's; anything that is not an object is a 400."""
    if value is None:
        return dict(default)
    if not isinstance(value, dict):
        raise AppError(f"{what}要是 {{x, y, zoom}}")
    return {
        "x": round(clamp(number(value.get("x"), default["x"]), 0.0, 1.0), 4),
        "y": round(clamp(number(value.get("y"), default["y"]), 0.0, 1.0), 4),
        "zoom": round(clamp(number(value.get("zoom"), default["zoom"]), 1.0, 8.0), 4),
    }


HANDHELD_KEYS = ("frame", *HANDHELD_NUMBERS)


def handheld_payload(payload: dict, shot_id: str) -> dict:
    """A handheld move's framing (the shot size it holds) and shake numbers, clamped into HANDHELD_NUMBERS' ranges.
    The seed left out is drawn from the shot id, so shots made in one go do not sway alike."""
    out: dict[str, Any] = {"frame": kenburns_frame(payload.get("frame"), HANDHELD_FRAME_DEFAULT, "模擬手持的景別")}
    for key, (default, low, high) in HANDHELD_NUMBERS.items():
        if key == "seed":
            default = zlib.crc32(shot_id.encode("utf-8")) % (int(high) + 1)
        value = clamp(number(payload.get(key), default), low, high)
        out[key] = int(round(value)) if key == "seed" else round(value, 4)
    return out


def number(value: Any, default: float) -> float:
    """A numeric request field; missing means default, garbage is refused."""
    if value is None or value == "":
        return float(default)
    if isinstance(value, bool):
        raise AppError("數值格式不正確")
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise AppError("數值格式不正確") from None
    if not math.isfinite(result):
        raise AppError("數值格式不正確")
    return result


def even_size(value: Any, default: int) -> int:
    return int(clamp(int(number(value, default)), 64, 4096)) // 2 * 2


def _link_or_copy(src: Path, dst: Path) -> None:
    """Hard link when possible (instant on NTFS), so the upload survives a failed run and can be retried."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


# set with the import, so a placed sound needs no second edit (trim, fades, volume keys)
CLIP_FIELDS = ("in", "out", "fadeIn", "fadeOut", "keyframes")


class LocalJobs:
    def __init__(self, store: ProjectStore, settings: SettingsStore, media: Callable[[], Media]):
        self._store = store
        self._settings = settings
        self._media = media

    # ---------------------------------------------------------------- dispatch
    def prepare(self, kind: str, project: dict, shot_id: str | None, payload: dict) -> dict:
        return getattr(self, f"_prepare_{kind}")(project, shot_id, payload)

    def execute(self, ctl: JobControl) -> dict:
        work = self._store.project_dir(ctl.pid) / "media" / "cache" / f"job-{ctl.id}"
        work.mkdir(parents=True, exist_ok=True)
        try:
            return getattr(self, f"_run_{ctl.kind}")(ctl, work)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ---------------------------------------------------------------- kenburns
    def _prepare_kenburns(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        index, shot = find_shot(project, shot_id)
        item = find_item(project, payload.get("source") or shot.get("activeImage"))
        if not item:
            raise AppError("這個鏡頭還沒有圖片，請先生成或匯入圖片")
        if item.get("kind") != "image":
            raise AppError("運鏡動畫需要圖片")
        preset = str(payload.get("preset") or "zoom_in")
        if preset not in KENBURNS and preset not in ("custom", "handheld"):
            raise AppError(f"不支援的運鏡方式：{preset}")
        frames: dict[str, Any] = {}
        if preset == "custom":
            frames = {"from": kenburns_frame(payload.get("from"), KENBURNS_FRAME_DEFAULTS[0]),
                      "to": kenburns_frame(payload.get("to"), KENBURNS_FRAME_DEFAULTS[1])}
        elif preset == "handheld":
            frames = handheld_payload(payload, shot["id"])
        settings = project["settings"]
        return {
            "title": f"運鏡動畫：{shot_label(index, shot)}",
            "lane": "local:ffmpeg",
            "shotId": shot["id"],
            "payload": {
                "source": item["id"],
                "preset": preset,
                **frames,
                "duration": round(clamp(number(payload.get("duration"), shot.get("duration") or 5.0), 0.5, 60.0), 2),
                "width": even_size(payload.get("width"), settings["width"]),
                "height": even_size(payload.get("height"), settings["height"]),
                "fps": round(clamp(number(payload.get("fps"), settings["fps"]), 1, 60)),
            },
        }

    def _run_kenburns(self, ctl: JobControl, work: Path) -> dict:
        p = ctl.payload
        project = self._store.get(ctl.pid)
        pdir = self._store.project_dir(ctl.pid)
        item = find_item(project, p["source"])
        if not item:
            raise AppError("來源圖片已被刪除", 410)
        src = item_path(pdir, item)
        media = self._media()
        media.require()
        out = work / "kenburns.mp4"
        frames = (p["from"], p["to"]) if p["preset"] == "custom" else None
        hand = {k: p[k] for k in HANDHELD_KEYS} if p["preset"] == "handheld" else None
        media.kenburns(src, out, p["width"], p["height"], p["fps"], p["duration"], p["preset"],
                       cancelled=ctl.cancelled,
                       on_progress=lambda f: ctl.progress(0.02 + f * 0.9, "產生運鏡動畫"), frames=frames,
                       handheld=hand)
        ctl.check()
        tid = new_id("t")
        staged = stage_file(media, pdir, out, TAKE_DIR, tid, cancelled=ctl.cancelled, on_progress=ctl.progress)
        label = KENBURNS_LABELS.get(p["preset"], p["preset"])
        moved = {"from": p["from"], "to": p["to"]} if frames else hand or {}
        take = new_take(
            ctl.shot_id, staged, take_id=tid, job_id=ctl.id, parent=item["id"], label=label,
            source={"backend": "local", "tool": "kenburns", "preset": p["preset"], "presetName": label, **moved},
            prompt=item.get("prompt") or "", negative=item.get("negative") or "", seed=item.get("seed"),
            params={"duration": p["duration"], "preset": p["preset"], **moved},
        )
        commit_takes(self._store, ctl.pid, [take], "activeVideo", link=linked(ctl))
        return {"takeIds": [tid], "message": "運鏡動畫完成"}

    # ---------------------------------------------------------------- lastframe
    def _prepare_lastframe(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        if payload.get("overlay"):
            # A freeze of an upper-track video clip (edits.freeze_overlay).
            over = next((o for o in project.get("overlays") or [] if o["id"] == payload["overlay"]), None)
            item = project["media"].get(payload.get("source") or "")
            if not over or not item or item.get("kind") != "video":
                raise AppError("找不到這個上層影片片段")
            at = round(clamp(number(payload.get("at"), 0.0), 0.0, float(item.get("duration") or 0.0)), 3)
            return {"title": f"定格：{over.get('name') or '上層片段'}", "lane": "local:ffmpeg", "shotId": None,
                    "payload": {"overlay": over["id"], "source": item["id"], "t": number(payload.get("t"), 0.0), "at": at}}
        index, shot = find_shot(project, shot_id)
        item = find_item(project, payload.get("source") or shot.get("activeVideo"))
        if not item:
            raise AppError("這個鏡頭還沒有影片")
        if item.get("kind") != "video":
            raise AppError("擷取畫面需要影片")
        target = payload.get("target") or "next"
        if target not in ("next", "self", "shot"):
            raise AppError("擷取畫面的目標不正確")
        t_index, t_shot = index, shot
        if target == "shot":
            # A freeze frame: the grab becomes the still of a shot the timeline made for it.
            t_index, t_shot = find_shot(project, payload.get("targetShot"))
        elif target == "next":
            if index + 1 >= len(project["shots"]):
                raise AppError("這是最後一個鏡頭，沒有下一個鏡頭可以接")
            t_index, t_shot = index + 1, project["shots"][index + 1]
        at = payload.get("at")
        if at is not None:
            at = round(clamp(number(at, 0.0), 0.0, max(0.0, float(item.get("duration") or 0.0))), 3)
        title = ("擷取畫面" if at is not None else "擷取尾幀") + f"：{shot_label(index, shot)}"
        if target == "shot":
            title = f"定格：{shot_label(t_index, t_shot)}"
        elif target == "next":
            title += f" → {shot_label(t_index, t_shot)}"
        return {"title": title, "lane": "local:ffmpeg", "shotId": t_shot["id"],
                "payload": {"source": item["id"], "fromShot": shot["id"], "target": target, "at": at}}

    def _run_lastframe(self, ctl: JobControl, work: Path) -> dict:
        p = ctl.payload
        project = self._store.get(ctl.pid)
        pdir = self._store.project_dir(ctl.pid)
        item = find_item(project, p["source"])
        if not item:
            raise AppError("來源影片已被刪除", 410)
        src = item_path(pdir, item)
        media = self._media()
        media.require()
        out = work / "frame.png"
        ctl.progress(0.2, "擷取畫面")
        if originals.grab(media, pdir, item, p.get("at"), out):
            pass  # from the camera original the import kept
        elif p.get("at") is None:
            media.last_frame(src, out)
        else:
            media.frame_at(src, p["at"], out, ALPHA_DECODERS.get(item.get("alphaCodec") or "") if p.get("overlay") else None)
        if not out.is_file():
            raise AppError("無法從影片擷取畫面（影片可能損毀）", 500)
        ctl.check()
        if p.get("overlay"):
            return self._frozen_overlay(ctl, pdir, media, out, item)
        tid = new_id("t")
        staged = stage_file(media, pdir, out, TAKE_DIR, tid)
        take = new_take(
            ctl.shot_id, staged, take_id=tid, job_id=ctl.id, parent=item["id"],
            label="尾幀" if p.get("at") is None else f"{p['at']:.2f} 秒畫面",
            source={"backend": "local", "tool": "lastframe", "from": item["id"]},
            prompt=item.get("prompt") or "", negative=item.get("negative") or "",
        )
        commit_takes(self._store, ctl.pid, [take], "activeImage", link=linked(ctl))
        return {"takeIds": [tid], "message": "已擷取畫面"}

    def _frozen_overlay(self, ctl: JobControl, pdir: Path, media: Media, out: Path, item: dict) -> dict:
        """The grab joins the library and the freeze edit goes in with it as one undo step; the edit is planned
        again on the current project, so a clip moved or crowded meanwhile fails the job before anything changes."""
        p, mid = ctl.payload, new_id("m")
        with self._store.locked(ctl.pid):
            ops = freeze_overlay(self._store.get(ctl.pid), p["t"], p["overlay"], mid)["ops"]
            staged = stage_file(media, pdir, out, IMPORT_DIR, mid)
            still = {**new_media(staged, f"{item.get('name') or '影片'}（定格）", mid),
                     "source": {"backend": "local", "tool": "lastframe", "from": item["id"], "at": p["at"]}}
            self._store.apply(ctl.pid, [{"op": "media.add", "media": still}, *ops], origin="job", label="定格")
        return {"mediaIds": [mid], "message": "已定格"}

    # ---------------------------------------------------------------- reverse
    def _prepare_reverse(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        index, shot = find_shot(project, shot_id)
        item = find_item(project, payload.get("source") or shot.get("activeVideo"))
        if not item or item.get("kind") != "video" or not item.get("duration"):
            raise AppError("倒放需要影片")
        return {"title": f"倒放：{shot_label(index, shot)}", "lane": "local:ffmpeg", "shotId": shot["id"],
                "payload": {"source": item["id"]}}

    def _run_reverse(self, ctl: JobControl, work: Path) -> dict:
        p = ctl.payload
        project = self._store.get(ctl.pid)
        pdir = self._store.project_dir(ctl.pid)
        item = find_item(project, p["source"])
        if not item:
            raise AppError("來源影片已被刪除", 410)
        media = self._media()
        media.require()
        out = work / "reverse.mp4"
        src, _ = originals.master_copy(media, pdir, item, work, 0.0, float(item["duration"]), ctl.cancelled,
                                       lambda f: ctl.progress(0.02 + f * 0.3, "讀取原檔"))
        media.reverse(src, out, float(item["duration"]), bool(item.get("hasAudio")), cancelled=ctl.cancelled,
                      on_progress=lambda f: ctl.progress(0.02 + f * 0.9, "倒放影片"))
        ctl.check()
        tid = new_id("t")
        staged = stage_file(media, pdir, out, TAKE_DIR, tid, cancelled=ctl.cancelled, on_progress=ctl.progress)
        take = new_take(
            ctl.shot_id, staged, take_id=tid, job_id=ctl.id, parent=item["id"], label="倒放",
            source={"backend": "local", "tool": "reverse", "from": item["id"]},
            prompt=item.get("prompt") or "", negative=item.get("negative") or "",
        )
        # The kept part of the clip is the same footage, now running the other way: mirror the trims.
        shot = next((s for s in self._store.get(ctl.pid)["shots"] if s["id"] == ctl.shot_id), None)
        extra = {}
        if shot and shot.get("activeVideo") == item["id"]:
            dur = float(staged.get("duration") or item["duration"])
            t_in, t_out = float(shot.get("trimIn") or 0.0), shot.get("trimOut")
            extra = {"trimIn": round(max(0.0, dur - float(t_out)), 3) if t_out is not None else 0.0,
                     "trimOut": round(dur - t_in, 3) if t_in > 0 else None}
        commit_takes(self._store, ctl.pid, [take], "activeVideo", extra, link=linked(ctl))
        return {"takeIds": [tid], "message": "倒放完成"}

    # ---------------------------------------------------------------- stabilize
    def _prepare_stabilize(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        # An upper-track clip (payload["overlay"]) gets a stabilized copy of its library video, a shot a version.
        over = None
        if payload.get("overlay"):
            over = next((o for o in project.get("overlays") or [] if o["id"] == payload["overlay"]), None)
            if not over:
                raise AppError("找不到這個上層片段")
            item = project["media"].get(payload.get("source") or over.get("mediaId"))
        else:
            index, shot = find_shot(project, shot_id)
            item = find_item(project, payload.get("source") or shot.get("activeVideo"))
        if not item or item.get("kind") != "video" or not item.get("duration"):
            raise AppError("防抖需要影片")
        dur = float(item["duration"])
        start = clamp(number(payload.get("from"), 0.0), 0.0, dur)
        end = clamp(number(payload.get("to"), dur), 0.0, dur)
        if end - start < 0.2:
            raise AppError("防抖的範圍太短")
        span = {"source": item["id"], "from": round(start, 3), "to": round(end, 3)}
        if payload.get("settings") is not None:
            span["settings"] = clean_stab(payload["settings"])
            if span["settings"]["engine"] == "gyro":
                # Found now, so a missing camera file or Gyroflow shows at once instead of as a failed job.
                gyro.require()
                folder = str((project.get("settings") or {}).get("gyroFolder") or "")
                span["original"] = str(gyro.locate(self._media(), folder, item))
        if over:
            return {"title": f"防抖：{over.get('name') or '上層片段'}", "lane": "local:ffmpeg", "shotId": None,
                    "payload": {"overlay": over["id"], **span}}
        return {"title": f"防抖：{shot_label(index, shot)}", "lane": "local:ffmpeg", "shotId": shot["id"],
                "payload": span}

    def _run_stabilize(self, ctl: JobControl, work: Path) -> dict:
        p = ctl.payload
        project = self._store.get(ctl.pid)
        pdir = self._store.project_dir(ctl.pid)
        item = find_item(project, p["source"])
        if not item:
            raise AppError("來源影片已被刪除", 410)
        start, end = float(p["from"]), float(p["to"])
        settings = clean_stab(p.get("settings"))
        media = self._media()
        media.require()
        out = work / "stabilize.mp4"
        source = {"backend": "local", "tool": "stabilize", "from": item["id"], "start": start, "end": end,
                  "settings": settings}
        if settings["engine"] == "gyro":
            start = self._gyro_stabilize(ctl, work, media, project, item, p, out)
            source = {**source, "start": start, "original": p["original"]}
        else:
            src, at = originals.master_copy(media, pdir, item, work, start, end - start, ctl.cancelled,
                                            lambda f: ctl.progress(0.02 + f * 0.3, "讀取原檔"))
            zoom = media.stabilize(src, out, at, end - start, bool(item.get("hasAudio")),
                                   cancelled=ctl.cancelled, on_progress=lambda f: ctl.progress(0.02 + f * 0.9, "防抖"),
                                   settings=settings)
            if zoom is not None:
                source = {**source, "zoom": zoom}
        ctl.check()
        if p.get("overlay"):
            return self._stabilized_overlay(ctl, pdir, media, out, item, source)
        tid = new_id("t")
        staged = stage_file(media, pdir, out, TAKE_DIR, tid, cancelled=ctl.cancelled, on_progress=ctl.progress)
        take = new_take(
            ctl.shot_id, staged, take_id=tid, job_id=ctl.id, parent=item["id"], label="防抖",
            source=source, prompt=item.get("prompt") or "", negative=item.get("negative") or "",
        )
        # The copy starts `start` seconds into the footage: shift the trims, unless the clip was moved to
        # another version or re-trimmed past the copy while it rendered (then it is only kept as a version).
        shot = next((s for s in self._store.get(ctl.pid)["shots"] if s["id"] == ctl.shot_id), None)
        t_in, t_out = (float(shot.get("trimIn") or 0.0), shot.get("trimOut")) if shot else (0.0, None)
        last = float(t_out) if t_out is not None else float(item["duration"])
        if shot and shot.get("activeVideo") == item["id"] and t_in >= start - 1e-3 and last <= end + 1e-3:
            dur = float(staged.get("duration") or end - start)
            extra = {"trimIn": round(max(0.0, t_in - start), 3),
                     "trimOut": round(min(last - start, dur), 3) if t_out is not None else None}
            commit_takes(self._store, ctl.pid, [take], "activeVideo", extra, link=linked(ctl))
        else:
            commit_takes(self._store, ctl.pid, [take], link=linked(ctl))
        return {"takeIds": [tid], "message": "防抖完成"}

    def _gyro_stabilize(self, ctl: JobControl, work: Path, media: Media, project: dict, item: dict, p: dict,
                        out: Path) -> float:
        """Gyroflow steadies the camera original over the payload's range at the project frame size; out gets
        that picture with the footage's own sound. Returns where the copy starts in the footage (a frame
        boundary at or just before "from")."""
        original = Path(p["original"])
        if not original.is_file():
            raise AppError(f"找不到相機原始檔：{original}", 410)
        info = media.probe(original)
        fps = float(item.get("fps") or info.get("fps") or 30.0)
        frame = project.get("settings") or {}
        size = gyro.output_size(int(info.get("width") or 0), int(info.get("height") or 0),
                                int(frame.get("width") or 1920), int(frame.get("height") or 1080))
        steady = work / "gyroflow.mp4"
        settings = clean_stab(p.get("settings"))
        start = gyro.render(original, steady, float(p["from"]), float(p["to"]), fps, size, settings["gyroSmooth"],
                            ctl.cancelled, lambda n, m: ctl.progress(0.02 + 0.73 * n / max(1, m), "陀螺儀防抖"))
        ctl.check()
        gyro.finish(media, steady, item_path(self._store.project_dir(ctl.pid), item), out, start,
                    float(p["to"]) - start, bool(item.get("hasAudio")), ctl.cancelled,
                    lambda f: ctl.progress(0.75 + f * 0.17, "防抖：壓縮影片"), log=item.get("log"))
        return round(start, 6)

    def _stabilized_overlay(self, ctl: JobControl, pdir: Path, media: Media, out: Path, item: dict,
                            source: dict) -> dict:
        """The copy joins the library; the clip switches to it with "in" shifted by start, unless it moved to
        other footage or out of the copy's range while it rendered (then the copy just stays in the library)."""
        mid = new_id("m")
        staged = stage_file(media, pdir, out, IMPORT_DIR, mid, cancelled=ctl.cancelled, on_progress=ctl.progress)
        copy = {**new_media(staged, f"{item.get('name') or '影片'}（防抖）", mid), "parent": item["id"], "source": source}
        start, end = source["start"], source["end"]
        ops = [{"op": "media.add", "media": copy}]
        with self._store.locked(ctl.pid):
            project = self._store.get(ctl.pid)
            over = next((o for o in project["overlays"] if o["id"] == ctl.payload["overlay"]), None)
            t_in = float(over.get("in") or 0.0) if over else 0.0
            last = min(float(item["duration"]), t_in + float(over.get("length") or 0.0) * overlay_speed(project, over)) if over else 0.0
            if over and over.get("mediaId") == item["id"] and t_in >= start - 1e-3 and last <= end + 1e-3:
                ops.append({"op": "overlay.update", "id": over["id"],
                            "patch": {"mediaId": mid, "in": round(max(0.0, t_in - start), 3)}})
            self._store.apply(ctl.pid, ops, origin="job", undoable=False)
        return {"mediaIds": [mid], "message": "防抖完成"}

    # ---------------------------------------------------------------- erase (erase.py)
    def _prepare_erase(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        return erase.prepare(project, shot_id, payload)

    def _run_erase(self, ctl: JobControl, work: Path) -> dict:
        return erase.run(self._store, self._media(), ctl, work)

    # ---------------------------------------------------------------- ingest
    def _prepare_ingest(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        rel = str(payload.get("upload") or "")
        if not UPLOAD_RE.match(rel):
            raise AppError("上傳檔案路徑不正確")
        if not (self._store.project_dir(project["id"]) / rel).is_file():
            raise AppError("找不到上傳的檔案", 404)
        name = str(payload.get("name") or "").strip()[:200] or Path(rel).name
        kind = kind_of(rel)
        if kind is None:
            raise AppError(f"不支援的檔案類型：{Path(rel).suffix}", 415)
        target = payload.get("target") or "library"
        if target not in ("library", "shot", "relink", "overlay"):
            raise AppError("匯入目標不正確")
        sound_only = bool(payload.get("soundOnly")) and kind != "audio"
        if sound_only:  # a video dropped on a sound track; from here on it is a sound file
            if kind != "video":
                raise AppError("只取聲音請選影片或聲音檔")
            if target != "library":
                raise AppError("只取聲音只能匯入素材庫或音軌")
            kind = "audio"
            name = f"{Path(name).stem[:190]}.m4a"  # what the library holds, and what a relink would ask for
        out: dict[str, Any] = {"upload": rel, "name": name, "target": target}
        if sound_only:
            out["soundOnly"] = True
        lane = "local:audio" if kind == "audio" else "local:ffmpeg"
        if kind == "video":  # CL-01: auto, off, or the log curve it was shot in
            out["log"] = logcolor.parse_choice(payload.get("log"))
        if target == "relink":
            old = find_item(project, payload.get("media"))  # a library item, or a take (LB-10)
            if old is None:
                raise AppError("找不到要重新連結的素材", 404)
            label = old.get("name") or old.get("label") or "版本"
            if old.get("kind") != kind:
                names = {"image": "圖片", "video": "影片", "audio": "聲音"}
                raise AppError(f"請選同類型的檔案：「{label}」是{names.get(old.get('kind'), '素材')}")
            return {"title": f"重新連結：{label} ← {name}", "lane": lane, "shotId": None,
                    "payload": {**out, "media": old["id"]}}
        if target == "overlay":  # ED-33: a new file for one upper-track clip
            clip = next((o for o in project["overlays"] if o.get("id") == payload.get("overlay")), None)
            if clip is None:
                raise AppError("找不到要更換畫面的片段", 404)
            if kind not in ("image", "video"):
                raise AppError("更換畫面請選圖片或影片檔")
            label = clip.get("name") or "上方畫面"
            return {"title": f"更換畫面：{label} ← {name}", "lane": "local:ffmpeg", "shotId": None,
                    "payload": {**out, "overlay": clip["id"]}}
        if kind == "audio" and payload.get("gain") is not None:
            out["gain"] = round(clamp(number(payload.get("gain"), 1.0), 0.0, 4.0), 4)
        shot_key = None
        title = f"匯入：{name}"
        if target == "shot":
            if kind == "audio":
                raise AppError("聲音檔只能放到素材庫或音軌")
            index, shot = find_shot(project, shot_id)
            shot_key = shot["id"]
            title += f" → {shot_label(index, shot)}"
            fit = payload.get("fit")
            if fit is not None:  # ED-31: replaces the shot's footage
                if fit not in FITS:
                    raise AppError("取代方式不正確")
                if kind != "video":
                    raise AppError("取代片段請選影片檔")
                out["fit"] = fit
                title = f"取代片段：{shot_label(index, shot)} ← {name}"
        elif kind == "audio" and payload.get("track"):
            out["track"] = True
            out["start"] = round(clamp(number(payload.get("start"), 0.0), 0.0, 36000.0), 3)
            audio_track = payload.get("audioTrack")
            if audio_track:
                if audio_track != VOICE_TRACK and not valid_id(audio_track):
                    raise AppError("音軌代號不正確")
                out["audioTrack"] = audio_track
            clip = {k: AUDIO_FIELDS[k](v) for k, v in (payload.get("clip") or {}).items() if k in CLIP_FIELDS}
            if clip.get("out") is not None and clip["out"] <= clip.get("in", 0.0):
                raise AppError("出點要在入點之後")
            if clip:
                out["clip"] = clip
        elif kind in ("image", "video") and payload.get("layer"):
            if not valid_id(payload["layer"]):
                raise AppError("畫面軌道代號不正確")
            out["layer"] = payload["layer"]
            out["start"] = round(clamp(number(payload.get("start"), 0.0), 0.0, 36000.0), 3)
            title += " → 畫面軌"
        return {"title": title, "lane": lane, "shotId": shot_key, "payload": out}

    def _run_ingest(self, ctl: JobControl, work: Path) -> dict:
        p = ctl.payload
        pdir = self._store.project_dir(ctl.pid)
        upload = pdir / p["upload"]
        if not upload.is_file():
            raise AppError("找不到上傳的檔案（可能已被清除），請重新匯入", 410)
        media = self._media()
        src = work / f"source{upload.suffix.lower()}"
        _link_or_copy(upload, src)
        ctl.progress(0.05, "處理檔案")
        if p.get("soundOnly"):
            sound = work / "sound.m4a"
            media.extract_audio(src, sound, lambda f: ctl.progress(0.05 + 0.85 * f, "取出聲音"), ctl.cancelled)
            src.unlink(missing_ok=True)
            src = sound
        if p["target"] == "relink":
            staged = stage_file(media, pdir, src, IMPORT_DIR, new_id("m"), cancelled=ctl.cancelled,
                                on_progress=ctl.progress, log_choice=p.get("log"))
            with self._store.locked(ctl.pid):
                project = self._store.get(ctl.pid)
                item = find_item(project, p["media"])
                if item is None:
                    raise AppError("素材已被刪除，沒有重新連結", 410)
                # Undoable: the user asked for this swap, and the old file stays on disk until cleaned up.
                self._store.apply(ctl.pid, relink_ops(project, item, staged), origin="job", label="重新連結素材")
            result: dict[str, Any] = {"takeIds" if item["id"] in project["takes"] else "mediaIds": [item["id"]]}
        elif p["target"] == "shot":
            tid = new_id("t")
            staged = stage_file(media, pdir, src, IMPORT_DIR, tid, cancelled=ctl.cancelled, on_progress=ctl.progress,
                                log_choice=p.get("log"))
            take = new_take(ctl.shot_id, staged, take_id=tid, job_id=ctl.id, label=Path(p["name"]).stem[:120],
                            source={"backend": "import", "name": p["name"]})
            slot = "activeImage" if staged["kind"] == "image" else "activeVideo"
            # The length a replacement keeps is the shot's as the job ends, not as it was queued.
            with self._store.locked(ctl.pid):
                fit = replace_fit(self._store.get(ctl.pid), ctl.shot_id, staged, p.get("fit"))
                commit_takes(self._store, ctl.pid, [take], slot, extra=fit[0] if fit else None, link=linked(ctl))
            result = {"takeIds": [tid]}
            if fit:
                result["message"] = fit[1]
        else:
            mid = new_id("m")
            staged = stage_file(media, pdir, src, IMPORT_DIR, mid, cancelled=ctl.cancelled, on_progress=ctl.progress,
                                log_choice=p.get("log"))
            item = new_media(staged, p["name"], mid)
            if "gain" in p:
                item["gain"] = p["gain"]  # the volume picked at import; the library's "加到音軌" starts there too
            ops = [{"op": "media.add", "media": item}]
            # Checked and added under the project lock: two sounds dropped on one spot finish side by side.
            with self._store.locked(ctl.pid):
                if staged["kind"] == "video":  # a p5 render (M05.webm) finds the source its siblings link to
                    link = p5src.project_link(self._store.get(ctl.pid), p["name"])
                    if link:
                        item["p5"] = link
                if staged["kind"] == "audio" and p.get("track"):
                    clip = {"id": new_id("a"), "mediaId": mid, "name": p["name"][:120], "start": p.get("start", 0.0),
                            "volume": p.get("gain", 1.0), **p.get("clip", {})}
                    # The track it was dropped on, unless that track already plays something there: then one of its own.
                    track = p.get("audioTrack")
                    length = max(0.1, (clip.get("out") or float(item.get("duration") or 0.0)) - clip.get("in", 0.0))
                    if track and not track_busy(self._store.get(ctl.pid), track, clip["start"], length):
                        clip["track"] = track
                    ops.append({"op": "audio.add", "item": clip})
                project = self._store.get(ctl.pid) if p.get("layer") else None
                if project:
                    # the empty track it was dropped on may have gone meanwhile (emptytracks.py): put it back on top
                    if not any(x.get("id") == p["layer"] for x in project.get("layers", [])):
                        ops.append({"op": "layer.add", "layer": {"id": p["layer"]}})
                    frame = project["settings"]
                    ops.append({"op": "overlay.add", "item": new_overlay(new_id("o"), item, p["layer"],
                                                                        p.get("start", 0.0), frame["width"],
                                                                        frame["height"])})
                self._store.apply(ctl.pid, ops, origin="job", undoable=False)
                result = {"mediaIds": [mid]}
                if p["target"] == "overlay":
                    project = self._store.get(ctl.pid)
                    clip = next((o for o in project["overlays"] if o.get("id") == p["overlay"]), None)
                    if clip is None:
                        result["message"] = "片段已被刪除，新檔留在素材庫"
                    else:  # undoable: undo brings back the old picture; the new file stays in the library
                        op, result["message"] = swap_overlay_op(project, clip, item)
                        self._store.apply(ctl.pid, [op], origin="job", label="更換畫面")
        upload.unlink(missing_ok=True)
        return {"message": "匯入完成", **result}

    # ---------------------------------------------------------------- export / package
    def _export_folder(self, project: dict) -> str:
        """The folder this project's export goes to (its own, else the shared one), fixed when the job is queued:
        projects queued one after another each land in their own folder, whatever is changed meanwhile."""
        shared = str(self._settings.section("export").get("folder") or "")
        return str(project_root(project, shared, self._store.paths.data))

    def _export_root(self, ctl: JobControl) -> Path:
        """The job's folder; a job queued before jobs carried one uses the project's folder as it is now."""
        folder = str(ctl.payload.get("folder") or "")
        return ensure_root(Path(folder) if folder else Path(self._export_folder(self._store.get(ctl.pid))))

    def _prepare_export(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        overrides = dict(payload.get("options") or {})
        for key in ("burnCaptions", "clipAudio"):
            if key in overrides:
                overrides[key] = bool(overrides[key])
        if (overrides.get("encoder") or "auto") not in ENCODERS:
            raise AppError("不支援的影片編碼器")
        if (overrides.get("format") or "mp4") not in ("mp4", *AUDIO_CODECS):
            raise AppError("不支援的輸出格式")
        review = bool(payload.get("review"))
        if review and (overrides.get("format") or "mp4") != "mp4":
            raise AppError("審稿包只能輸出 MP4 影片")
        srt = bool(payload.get("srt"))
        if srt and (overrides.get("format") or "mp4") != "mp4":
            raise AppError("SRT 字幕檔只能和影片一起輸出")
        opts = export_options(project, self._settings.section("export"), overrides)
        if review:
            opts["keyint"] = 1.0  # a keyframe every second, so the review page seeks fast when dragged
        if not build_sequence(project):
            raise AppError("序列裡沒有任何鏡頭可以輸出（請確認鏡頭有勾選「放入序列」）")
        what = "審稿包" if review else "音訊" if opts["format"] in AUDIO_CODECS else "影片"
        # musicSwap: the review page offers 更換配樂, so the cut's sound without its music is written too.
        swap = review and bool(payload.get("musicSwap"))
        return {"title": f"輸出{what}：{project['name']}", "lane": "local:export", "shotId": None,
                "payload": {"options": opts, "folder": self._export_folder(project),
                            **({"review": True} if review else {}),
                            **({"musicSwap": True} if swap else {}), **({"srt": True} if srt else {})}}

    def _run_export(self, ctl: JobControl, work: Path) -> dict:
        media = self._media()
        media.require()
        opts = ctl.payload["options"]
        pref = opts.get("encoder") or "auto"
        if pref == "auto":
            pref = self._settings.section("ffmpeg").get("encoder") or "auto"
        ctl.progress(0.0, "準備輸出")
        pdir = self._store.project_dir(ctl.pid)
        # One snapshot for both the video and a review page's shot table, so the two always agree.
        project = self._store.get(ctl.pid)
        out_dir = self._export_root(ctl)
        if ctl.payload.get("review"):
            out_dir = unique_path(out_dir, folder_name(project))
            out_dir.mkdir()
        # A review package that lets the client try new music also gets the cut's sound without the old music
        # (see _review_stem), when the cut has any.
        music = {a["id"] for a in music_clips(project)} if ctl.payload.get("musicSwap") else set()
        share = 0.9 if music else 1.0
        label = "輸出音訊中" if opts.get("format") in AUDIO_CODECS else "輸出影片中"
        result = stem = None
        try:
            result = render(media, project, pdir, opts, pref, on_progress=lambda f: ctl.progress(f * share, label),
                            cancelled=ctl.cancelled, out_dir=out_dir)
            if music:
                stem = self._review_stem(ctl, media, project, pdir, opts, pref, out_dir, music,
                                         (pdir / result["file"]).stem)
        except BaseException:
            if ctl.payload.get("review"):
                if result:
                    (pdir / result["file"]).unlink(missing_ok=True)
                if not any(out_dir.iterdir()):
                    out_dir.rmdir()
            raise
        record_export(pdir, pdir / result["file"])
        if ctl.payload.get("srt"):
            self._export_srt(ctl, pdir, project, pdir / result["file"])
        review = None
        if ctl.payload.get("review"):
            snap = write_pack(project, pdir, out_dir, pdir / result["file"], result["duration"], new_id("r"), stem,
                              music_swap=bool(ctl.payload.get("musicSwap")))
            review = {"id": snap["id"], "folder": snap["folder"], "page": snap["page"]}
        if result["missing"]:
            ctl.note(f"有 {result['missing']} 個鏡頭的畫面檔案遺失，已用文字卡代替")
        if result["empty"]:
            ctl.note(f"有 {result['empty']} 個鏡頭還沒有畫面，已用文字卡代替")
        loud = result["loudness"]
        if loud and loud["measured"] is None:
            ctl.note("混音幾乎沒有聲音，沒有調整響度")
        elif loud:
            ctl.note(f"響度從 {loud['measured']:g} 調整到 {loud['target']:g} LUFS"
                     + ("" if loud["linear"] else "（峰值太高，部分段落經過壓縮）"))
        if review:
            return {"file": result["file"], "export": result, "review": review,
                    "message": f"審稿包完成：{Path(review['folder']).name}"}
        return {"file": result["file"], "export": result, "message": f"輸出完成：{result['name']}"}

    def _export_srt(self, ctl: JobControl, pdir: Path, project: dict, video: Path) -> None:
        """The captions as <video>.srt beside the video (players load it on their own), from the same snapshot.
        A failure only adds a note: the video itself is done."""
        text = captions_srt(project)
        if not text:
            ctl.note("專案沒有字幕，沒有輸出 SRT 字幕檔")
            return
        path = video.with_suffix(".srt")
        try:
            path.write_bytes(("\ufeff" + text).encode("utf-8"))  # BOM, same as the SRT download
        except OSError as exc:
            log.warning("Writing %s failed: %s", path, exc)
            ctl.note(f"沒能寫入 SRT 字幕檔（{exc.strerror or exc}）")
            return
        record_export(pdir, path)
        ctl.note(f"已同時輸出字幕檔：{path.name}")

    def _review_stem(self, ctl: JobControl, media: Media, project: dict, pdir: Path, opts: dict, pref: str,
                     out_dir: Path, music: set[str], video_stem: str) -> str | None:
        """The cut's sound without its background music, <video>_無配樂.mp3 beside the review video, so the page
        can play a soundtrack the client tries under the voice and the shots' own sound. Not loudness-matched, so
        it keeps the mix's balance against the new music. None when it fails: the page then plays the new music
        over the video's own sound, old music and all."""
        quiet = {**project, "audio": [a for a in project.get("audio") or [] if a["id"] not in music]}
        try:
            out = render(media, quiet, pdir, {**opts, "format": "mp3", "loudness": None}, pref,
                         on_progress=lambda f: ctl.progress(0.9 + f * 0.1, "輸出去掉配樂的音軌中"),
                         cancelled=ctl.cancelled, out_dir=out_dir)
        except AppError as exc:
            if exc.status == 499:
                raise
            log.warning("Review package sound without music failed: %s", exc.message)
            ctl.note("沒能輸出去掉配樂的音軌，客戶在審稿頁試聽新配樂時會同時聽到原本的配樂")
            return None
        path = pdir / out["file"]
        return path.replace(path.with_name(f"{video_stem}_無配樂.mp3")).name

    def _prepare_package(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        full = bool(payload.get("fullBackup", False))
        # folder: a one-off place (a USB drive) the dialog picked; otherwise the project's export folder
        folder = str(payload.get("folder") or "").strip().strip('"')
        if folder and not Path(folder).is_absolute():
            raise AppError("存放位置要是完整的資料夾路徑")
        folder = folder or self._export_folder(project)
        mats = bool(payload.get("includeMaterials", False))
        if mats:  # an unplugged drive is told now, not after minutes in the queue
            materials.require(project, self._store.project_dir(project["id"]))
        return {"title": f"{'匯出專案' if full else '打包專案'}：{project['name']}", "lane": "local:export",
                "shotId": None,
                "payload": {"includeVideos": bool(payload.get("includeVideos", True)),
                            "includeExport": bool(payload.get("includeExport", True)),
                            "fullBackup": full, "includeP5": bool(payload.get("includeP5", True)),
                            "includeMaterials": mats,
                            "folder": folder}}

    # ---------------------------------------------------------------- duplicate
    # 建立副本 as a queued job: a project with 4K footage is tens of GB, minutes of copying the queue shows.
    def _prepare_duplicate(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        name = str(payload.get("name") or "").strip()[:120] or f"{project['name']}（副本）"
        size = self._store.duplicate_size(project["id"])
        return {"title": f"建立副本：{name}", "lane": "local:copy", "shotId": None,
                "payload": {"name": name, "bytes": size}}

    def _run_duplicate(self, ctl: JobControl, work: Path) -> dict:
        def tick(done: int, total: int) -> None:
            ctl.progress(done / total if total else 1.0, f"已複製 {done / (1 << 30):.1f} / {total / (1 << 30):.1f} GB")

        copy = self._store.duplicate(ctl.pid, ctl.payload.get("name") or "", on_progress=tick, cancelled=ctl.cancelled)
        return {"projectId": copy["id"], "message": f"已建立「{copy['name']}」"}

    # ---------------------------------------------------------------- mcsync (對齊機位, mcsync.py)
    def _prepare_mcsync(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        from . import mcsync
        files = mcsync.candidates(project)
        if len({f["cam"] for f in files}) < 2:
            raise AppError("素材庫裡要有兩台以上攝影機、有聲音的影片（10 秒以上）才能對齊機位")
        return {"title": f"對齊機位：{len(files)} 個檔", "lane": "local:ffmpeg", "shotId": None,
                "payload": {"mediaIds": [f["id"] for f in files], "mainCam": mcsync.main_cam(project)}}

    def _run_mcsync(self, ctl: JobControl, work: Path) -> dict:
        from . import mcsync
        np = mcsync._np()
        pdir = self._store.project_dir(ctl.pid)
        ffmpeg = self._media().require()
        project = self._store.get(ctl.pid)
        wanted = set(ctl.payload.get("mediaIds") or [])
        files = [f for f in mcsync.candidates(project) if f["id"] in wanted]
        cache = pdir / "media" / "cache" / "mcsync"
        cache.mkdir(parents=True, exist_ok=True)
        feats, levels = {}, {}
        for i, f in enumerate(files):
            ctl.check()
            ctl.progress(0.02 + 0.6 * i / max(1, len(files)), f"讀聲音 {i + 1}/{len(files)}：{project['media'][f['id']].get('name')}")
            item = project["media"][f["id"]]
            spot = cache / f"{f['id']}-{Path(item['file']).stem}.npy"
            if spot.is_file():
                env = np.load(spot)
            else:
                env = mcsync.envelope(ffmpeg, item_path(pdir, mcsync.sound_source(project, item)), ctl.cancelled)
                np.save(spot, env)
            if len(env) >= mcsync.MIN_OVERLAP * mcsync.RATE:
                feats[f["id"]] = mcsync.feature(env)
                levels[f["id"]] = mcsync.level(env)
        files = [f for f in files if f["id"] in feats]
        todo = [(o, m) for i, o in enumerate(files) for m in files[i + 1:] if o["cam"] != m["cam"]]
        pairs = []
        for k, (o, m) in enumerate(todo):
            ctl.check()
            if k % 10 == 0:
                ctl.progress(0.62 + 0.36 * k / max(1, len(todo)), f"比對聲音 {k + 1}/{len(todo)}")
            hit = mcsync.match(feats[o["id"]], feats[m["id"]])
            if hit:
                pairs.append({"o": o["id"], "m": m["id"], **hit})
        project = self._store.get(ctl.pid)
        ends = [s["t0"] + s["rate"] * float(m.get("duration") or 0) for m in project["media"].values()
                if (s := m.get("sync"))]
        base = max(ends) + mcsync.COMPONENT_GAP if ends else 0.0
        clocks = {mid: {**sync, "loud": levels[mid]}
                  for mid, sync in mcsync.solve(files, pairs, ctl.payload.get("mainCam") or "", base).items()}
        ops = [{"op": "media.update", "id": mid, "patch": {"sync": sync}} for mid, sync in clocks.items()
               if mid in project["media"] and project["media"][mid].get("sync") != sync]
        if ops:
            self._store.apply(ctl.pid, ops, origin="job", label="對齊機位")
        cams = sorted({s["cam"] for s in clocks.values()})
        alone = [project["media"][f["id"]].get("name") for f in files if f["id"] not in clocks]
        ctl.note(f"{len(clocks)} 個檔對上（{'、'.join(cams) or '無'}），{len(alone)} 個檔沒有其他機位同時錄到："
                 + "、".join(str(n) for n in alone[:12]) + ("…" if len(alone) > 12 else ""))
        return {"message": f"對齊機位完成：{len(clocks)} 個檔對上，{len(alone)} 個檔沒對上", "synced": len(clocks),
                "alone": len(alone), "pairs": len(pairs)}

    # ---------------------------------------------------------------- camcolor (對齊主機位色調, camcolor.py)
    def _prepare_camcolor(self, project: dict, shot_id: str | None, payload: dict) -> dict:
        from . import camcolor
        camcolor._np()
        expand = payload.get("expand") or "none"
        clips = camcolor.pick_clips(project, payload.get("overlays"), expand)
        opts = camcolor.clean_options(payload)
        files = {camcolor.root_item(project, o["mediaId"]).get("id") for o in clips}
        return {"title": f"對齊主機位色調：{len(clips)} 段（{len(files)} 個檔）", "lane": "local:ffmpeg", "shotId": None,
                "payload": {"overlays": [o["id"] for o in clips], "expand": expand, **opts}}

    def _run_camcolor(self, ctl: JobControl, work: Path) -> dict:
        from . import camcolor
        pdir = self._store.project_dir(ctl.pid)
        ffmpeg = self._media().require()
        project = self._store.get(ctl.pid)
        wanted = set(ctl.payload.get("overlays") or [])
        clips = sorted((o for o in camcolor.video_overlays(project) if o["id"] in wanted), key=lambda o: o["start"])
        if not clips:
            raise AppError("要比對的片段都已刪除或停用")
        out = camcolor.report_dir(pdir, ctl.id)
        camcolor.prune(pdir, ctl.id)
        ctl.progress(0.02, f"準備比對 {len(clips)} 段")
        report = camcolor.measure(project, pdir, ffmpeg, clips, camcolor.clean_options(ctl.payload), out,
                                  ctl.progress, ctl.check)
        s = report["summary"]
        return {"message": (f"色調比對完成：{s['clips']} 段，建議套用 {s['checked']} 段，不建議 {s['skip']} 段，"
                            f"已調過保留 {s['set']} 段（還沒寫入，請在對話框確認套用）"),
                "report": ctl.id, **{k: s[k] for k in ("clips", "checked", "skip", "set")}}

    def _run_package(self, ctl: JobControl, work: Path) -> dict:
        ctl.progress(0.0, "打包中")
        pdir = self._store.project_dir(ctl.pid)
        out_dir = self._export_root(ctl)
        result = build_package(self._store.get(ctl.pid), pdir, ctl.payload,
                               on_progress=lambda f: ctl.progress(f, "打包中"), cancelled=ctl.cancelled,
                               out_dir=out_dir)
        record_export(pdir, pdir / result["file"])
        if result["missing"]:
            ctl.note(f"有 {result['missing']} 個檔案找不到，沒有放進打包檔")
        for left in result["p5Left"]:
            ctl.note(f"p5 原始碼資料夾找不到或超過 2 GB，沒有放進備份：{left}")
        packed = result["materials"]
        if packed and packed["left"]:
            shown = "、".join(packed["left"][:3])
            ctl.note(f"素材夾有 {len(packed['left'])} 個檔案讀不到（使用中或已刪除），沒有放進打包檔：{shown}"
                     f"{'…' if len(packed['left']) > 3 else ''}")
        if ctl.payload.get("includeMaterials") and not packed:
            ctl.note("這個專案沒有設定素材夾，打包檔裡沒有素材夾")
        return {"file": result["file"], "package": result, "message": f"打包完成：{result['name']}"}
