"""擦除 (erase boxes): a mask mode that takes what is under a box out of every frame of a video shot, filled in from
its surroundings by LaMa inpainting (the way EditP erases text from a picture), instead of blurring it.

Erasing is rendered, not drawn live. The "erase" edit command (edits.plan) renders a copy of the part of the
footage the clip uses, plus ERASE_HANDLE seconds each side, with the shot's erase boxes taken out, and switches the
shot to it as a version labelled 擦除, as stabilize does. The copy keeps what it was made with: source["boxes"]
(the erase boxes and their paths, in the copy's own time) and source["frame"] (the output size and fit the boxes
were read in). While the shot's erase boxes still match them they are "baked": export and the preview skip them.
A shot whose erase boxes are not baked (never rendered, or changed since) exports without them, and the export
check lists it (exportcheck.py eraseStale). Switching to a copy and back moves tracked paths (masktrack.py, in
take seconds) by the copy's start, so every box stays where it was on the picture.

LaMa needs simple-lama-inpainting and a CUDA build of torch, which the app's own Python may lack, so the frames are
erased by erase_worker.py in a Python that has both (find_python; VC_LAMA_PYTHON names one).

Spike (2026-12, RTX 4050 Laptop, 720p 24 fps, boxes 245x58 and 664x48): 11 to 12 frames a second including
decoding and encoding. On moving footage the frame-to-frame change inside a box stayed near that of the picture
around it; on a locked-off shot the fill shimmered (about 1.9 times the picture's own noise) until the worker
blended each fill with the one before where the picture around the box had not changed (erase_worker.py).
"""
from __future__ import annotations

import collections
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import masktrack, originals
from .edits import _clip_at, _clips, r3
from .export import mask_box
from .media import AS_709, NO_WINDOW, TO_709, Media
from .sequence import video_take
from .store import ProjectStore
from .takes import TAKE_DIR, commit_takes, find_item, find_shot, linked, new_take, shot_label, stage_file
from .util import AppError, clamp, new_id

if TYPE_CHECKING:
    from .jobs import JobControl

log = logging.getLogger("vc.erase")

TOOL = "erase"
ERASE_HANDLE = 0.5  # seconds of footage a copy keeps beyond each end of the clip, for small re-trims
PAD = 3  # source pixels added around a box, so the soft edge of what it covers goes too
WORKER = Path(__file__).with_name("erase_worker.py")
PROBE = "import simple_lama_inpainting, torch, sys; sys.exit(0 if torch.cuda.is_available() else 3)"
_PROGRESS_RE = re.compile(r"^P (\d+) (\d+)$")
_python: str | None = None
_python_lock = threading.Lock()


# ---------------------------------------------------------------- boxes
def is_erase(take: dict | None) -> bool:
    return bool(take and (take.get("source") or {}).get("tool") == TOOL)


def erase_masks(masks: list | None) -> list[dict]:
    return [m for m in masks or [] if m.get("mode") == "erase"]


def _shift_track(track: list, dt: float) -> list:
    """A path moved dt seconds in take time; what falls before 0 folds into one point at 0 holding the offset there
    (the copy has no picture before its start, so only a re-trim back past it on the footage would miss them)."""
    pts = [[round(t + dt, 4), x, y] for t, x, y in track]
    if pts[0][0] >= 0:
        return pts
    dx, dy = masktrack.offset_at(track, -dt)
    return [[0.0, dx, dy], *(p for p in pts if p[0] > 0)]


def shift_masks(masks: list, dt: float) -> list:
    """Masks with every tracked path moved dt seconds in take time: dt = -start when the shot switches to a copy
    starting `start` seconds into its footage, +start back."""
    return [{**m, "track": _shift_track(m["track"], dt)} if m.get("track") else m for m in masks or []]


def _moved(masks: list, dt: float) -> dict:
    """The shot.update patch part for shift_masks: nothing when no mask has a path."""
    return {"masks": shift_masks(masks, dt)} if any(m.get("track") for m in masks or []) else {}


def snapshot(masks: list | None) -> list[dict]:
    """What a render takes from the masks: each erase box and its path."""
    return [{"x": m["x"], "y": m["y"], "w": m["w"], "h": m["h"], "track": m.get("track") or []}
            for m in erase_masks(masks)]


def frame_of(project: dict) -> list:
    """The output size and fit the boxes are read in (export.py fits every clip this way)."""
    s = project.get("settings") or {}
    fit = s.get("fit") if s.get("fit") in ("contain", "cover") else "contain"
    return [int(s.get("width") or 1920), int(s.get("height") or 1080), fit]


def _near(a: Any, b: Any, tol: float) -> bool:
    return abs(float(a) - float(b)) <= tol


def same_boxes(a: list, b: list) -> bool:
    """Whether two snapshots are the same boxes, within rounding (web/js/lib/masks.js sameErase matches)."""
    if len(a) != len(b):
        return False
    for p, q in zip(a, b):
        if not all(_near(p[k], q[k], 1e-4) for k in ("x", "y", "w", "h")):
            return False
        tp, tq = p.get("track") or [], q.get("track") or []
        if len(tp) != len(tq) or not all(_near(u, v, 2e-3) for r, s in zip(tp, tq) for u, v in zip(r, s)):
            return False
    return True


def is_baked(project: dict, shot: dict) -> bool:
    """Whether the shot plays an erased copy made with exactly its current erase boxes."""
    take = video_take(project, shot)
    src = (take or {}).get("source") or {}
    return (is_erase(take) and src.get("frame") == frame_of(project)
            and same_boxes(snapshot(shot.get("masks")), src.get("boxes") or []))


def needs_render(project: dict, shot: dict) -> bool:
    """Erase boxes the shot's picture does not have erased yet (they export as nothing)."""
    return bool(erase_masks(shot.get("masks"))) and not is_baked(project, shot)


# ---------------------------------------------------------------- the edit command
def _copy(pool: dict, parent_id: str, t_in: float, end: float, masks: list, frame: list) -> dict | None:
    """The newest erased copy of parent_id covering [t_in, end] made with these boxes."""
    fits = []
    for x in pool.values():
        src = x.get("source") or {}
        start = float(src.get("start") or 0.0)
        if (x.get("parent") == parent_id and is_erase(x) and x.get("kind") == "video" and x.get("duration")
                and start <= t_in + 1e-3 and float(src.get("end") or 0.0) >= end - 1e-3 and src.get("frame") == frame
                and same_boxes(snapshot(shift_masks(masks, -start)), src.get("boxes") or [])):
            fits.append(x)
    return fits[-1] if fits else None


def command(project: dict, shot_id: str | None = None, t: float | None = None, on: bool | None = None) -> dict:
    """Switch the shot to a copy with its erase boxes taken out (or back). on None toggles, True makes sure the
    picture is erased with the current boxes (a copy made with other boxes goes back to its footage first), False
    goes back. When no copy fits, an "erase" job renders the clip's range plus ERASE_HANDLE seconds each side."""
    shot = (next((s for s in project["shots"] if s["id"] == shot_id), None) if shot_id
            else (_clip_at(_clips(project), t) or {}).get("shot") if t is not None else None)
    take = shot and video_take(project, shot)
    if not take:
        raise AppError("擦除只能用在影片鏡頭")
    takes = project.get("takes") or {}
    masks = shot.get("masks") or []
    t_in, t_out = float(shot.get("trimIn") or 0.0), shot.get("trimOut")
    lead: list[dict] = []
    if is_erase(take):
        parent = takes.get(take.get("parent"))
        if not parent:
            raise AppError("找不到擦除前的原始影片")
        start = float(take["source"].get("start") or 0.0)
        out = start + float(t_out if t_out is not None else take["duration"])
        reaches_end = t_out is None and out >= float(parent.get("duration") or 0.0) - 1e-3
        back = {"op": "shot.update", "id": shot["id"],
                "patch": {"activeVideo": parent["id"], "trimIn": r3(start + t_in),
                          "trimOut": None if reaches_end else r3(out), **_moved(masks, start)}}
        baked = is_baked(project, shot)
        if on is False or (on is None and (baked or not erase_masks(masks))):
            return {"ops": [back], "label": "取消擦除"}
        if baked:
            return {"ops": [], "label": "擦除"}
        take, t_in, t_out, masks, lead = parent, start + t_in, back["patch"]["trimOut"], shift_masks(masks, start), [back]
    elif on is False:
        raise AppError("這個鏡頭沒有擦除")
    if not erase_masks(masks):
        raise AppError("這個鏡頭沒有擦除框：先在「遮罩」加一個框，方式選「擦除」")
    dur = float(take["duration"])
    end = float(t_out) if t_out is not None else dur
    have = _copy(takes, take["id"], t_in, end, masks, frame_of(project))
    if have:
        start = float(have["source"].get("start") or 0.0)
        patch = {"activeVideo": have["id"], "trimIn": r3(max(0.0, t_in - start)),
                 "trimOut": r3(min(end - start, float(have["duration"]))) if t_out is not None else None,
                 **_moved(masks, -start)}
        return {"ops": [{"op": "shot.update", "id": shot["id"], "patch": patch}], "label": "擦除"}
    payload = {"source": take["id"], "from": r3(max(0.0, t_in - ERASE_HANDLE)), "to": r3(min(dur, end + ERASE_HANDLE))}
    return {"ops": lead, "label": "擦除", "job": {"kind": "erase", "shotId": shot["id"], "payload": payload}}


# ---------------------------------------------------------------- the job (localjobs.py hands over)
def _num(payload: dict, key: str, default: float) -> float:
    v = payload.get(key)
    if v is None or v == "":
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise AppError("數值格式不正確")
    try:
        return float(v)
    except ValueError:
        raise AppError("數值格式不正確") from None


def prepare(project: dict, shot_id: str | None, payload: dict) -> dict:
    """The job takes the shot's erase boxes as they are now (the shot must be playing the footage it erases)."""
    index, shot = find_shot(project, shot_id)
    item = find_item(project, payload.get("source") or shot.get("activeVideo"))
    if not item or item.get("kind") != "video" or not item.get("duration"):
        raise AppError("擦除需要影片")
    if shot.get("activeVideo") != item["id"]:
        raise AppError("鏡頭目前沒有使用這段影片：請在鏡頭上重新按「擦除」")
    boxes = snapshot(shot.get("masks"))
    if not boxes:
        raise AppError("這個鏡頭沒有擦除框")
    dur = float(item["duration"])
    start = clamp(_num(payload, "from", 0.0), 0.0, dur)
    end = clamp(_num(payload, "to", dur), 0.0, dur)
    if end - start < 0.1:
        raise AppError("擦除的範圍太短")
    return {"title": f"擦除：{shot_label(index, shot)}", "lane": "local:ffmpeg", "shotId": shot["id"],
            "payload": {"source": item["id"], "from": r3(start), "to": r3(end), "boxes": boxes,
                        "frame": frame_of(project)}}


def run(store: ProjectStore, media: Media, ctl: "JobControl", work: Path) -> dict:
    p = ctl.payload
    project = store.get(ctl.pid)
    pdir = store.project_dir(ctl.pid)
    item = find_item(project, p["source"])
    if not item:
        raise AppError("來源影片已被刪除", 410)
    media.require()
    python = find_python()
    start, end = float(p["from"]), float(p["to"])
    out = work / "erase.mp4"
    # From the camera original the import kept, cut to the range: the copy then starts at 0, so do the boxes' paths.
    src, at = originals.master_copy(media, pdir, item, work, start, end - start, ctl.cancelled,
                                    lambda f: ctl.progress(0.02 + f * 0.2, "讀取原檔"))
    boxes = p["boxes"] if at == start else shift_masks(p["boxes"], at - start)
    render(media, python, src, out, at, end - start, item, boxes, p["frame"], work,
           ctl.cancelled, lambda f: ctl.progress(0.02 + f * 0.9, "擦除"))
    ctl.check()
    tid = new_id("t")
    staged = stage_file(media, pdir, out, TAKE_DIR, tid, cancelled=ctl.cancelled, on_progress=ctl.progress)
    source = {"backend": "local", "tool": TOOL, "from": item["id"], "start": start, "end": end,
              "boxes": shift_masks(p["boxes"], -start), "frame": p["frame"]}
    take = new_take(ctl.shot_id, staged, take_id=tid, job_id=ctl.id, parent=item["id"], label="擦除",
                    source=source, prompt=item.get("prompt") or "", negative=item.get("negative") or "")
    # The shot switches to the copy (trims and paths shifted by start) unless, while it rendered, it moved to
    # another version, was re-trimmed past the copy or had its erase boxes changed: then it is only a version.
    now = store.get(ctl.pid)
    shot = next((s for s in now["shots"] if s["id"] == ctl.shot_id), None)
    t_in, t_out = (float(shot.get("trimIn") or 0.0), shot.get("trimOut")) if shot else (0.0, None)
    last = float(t_out) if t_out is not None else float(item["duration"])
    if (shot and shot.get("activeVideo") == item["id"] and t_in >= start - 1e-3 and last <= end + 1e-3
            and frame_of(now) == p["frame"] and same_boxes(snapshot(shot.get("masks")), p["boxes"])):
        dur = float(staged.get("duration") or end - start)
        extra = {"trimIn": round(max(0.0, t_in - start), 3),
                 "trimOut": round(min(last - start, dur), 3) if t_out is not None else None,
                 **_moved(shot.get("masks") or [], -start)}
        commit_takes(store, ctl.pid, [take], "activeVideo", extra, link=linked(ctl))
    else:
        commit_takes(store, ctl.pid, [take], link=linked(ctl))
    return {"takeIds": [tid], "message": "擦除完成"}


def frame_boxes(boxes: list, n: int, fps: float, start: float, sw: int, sh: int, frame: list) -> list:
    """Each frame's boxes in source pixels [x1, y1, x2, y2]: the box as export.py places it in the output frame
    (mask_box, moved along its path at take time start + k / fps), taken back through the fit to the footage."""
    w, h, fit = frame
    s = (min if fit == "contain" else max)(w / sw, h / sh)
    ox, oy = (w - sw * s) / 2, (h - sh * s) / 2
    rows = []
    for k in range(n):
        t = start + k / fps
        row = []
        for b in boxes:
            cw, ch, cx, cy = mask_box(b, w, h)
            if b.get("track"):
                dx, dy = masktrack.offset_at(b["track"], t)
                cx, cy = clamp(cx + dx * w, 0, w - cw), clamp(cy + dy * h, 0, h - ch)
            x1, y1 = max(0, math.floor((cx - ox) / s) - PAD), max(0, math.floor((cy - oy) / s) - PAD)
            x2, y2 = min(sw, math.ceil((cx + cw - ox) / s) + PAD), min(sh, math.ceil((cy + ch - oy) / s) + PAD)
            if x2 - x1 >= 2 and y2 - y1 >= 2:
                row.append([x1, y1, x2, y2])
        rows.append(row)
    return rows


def render(media: Media, python: str, src: Path, dst: Path, start: float, length: float, item: dict, boxes: list,
           frame: list, work: Path, cancelled: Callable[[], bool], on_progress: Callable[[float], None]) -> None:
    """dst: [start, start + length) of src at its own size and frame rate with the boxes erased, and its sound."""
    info = media.probe(src)
    sw, sh = int(info.get("width") or 0) // 2 * 2, int(info.get("height") or 0) // 2 * 2
    if sw < 16 or sh < 16:
        raise AppError("讀不到影片的畫面大小")
    fps = float(item.get("fps") or info.get("fps") or 30.0)
    n = max(1, round(length * fps))
    exe = media.require()
    base = [exe, "-hide_banner", "-nostdin", "-loglevel", "error"]
    decode = [*base, "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(src), "-an", "-sn",
              "-vf", f"fps={fps:.6f},crop={sw}:{sh}:0:0,{AS_709},format=rgb24", "-f", "rawvideo", "-"]
    encode = [*base, "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{sw}x{sh}", "-framerate", f"{fps:.6f}",
              "-i", "-"]
    if item.get("hasAudio"):
        encode += ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(src), "-map", "0:v:0", "-map", "1:a:0",
                   "-c:a", "aac", "-b:a", "192k"]
    else:
        encode += ["-map", "0:v:0", "-an"]
    encode += ["-vf", TO_709, *media.encoder_args("libx264", "high"), "-t", f"{length:.3f}",
               "-movflags", "+faststart", str(dst)]
    job = {"decode": decode, "encode": encode, "width": sw, "height": sh, "frames": n,
           "boxes": frame_boxes(boxes, n, fps, start, sw, sh, frame)}
    spec = work / "erase_job.json"
    spec.write_text(json.dumps(job), encoding="utf-8")
    run_worker([python, str(WORKER), str(spec)], cancelled, lambda k, m: on_progress(min(1.0, k / max(1, m))))
    if not dst.is_file():
        raise AppError("擦除沒有產生影片", 500)


# ---------------------------------------------------------------- the worker's Python
def _interpreters() -> list[str]:
    """Pythons to try: VC_LAMA_PYTHON, this one (its console twin), the py launcher's list, python on PATH."""
    found = []
    env = os.environ.get("VC_LAMA_PYTHON", "").strip().strip('"')
    if env:
        found.append(env)
    exe = Path(sys.executable)
    found.append(str(exe.with_name(exe.name.replace("pythonw", "python"))))
    try:
        proc = subprocess.run(["py", "-0p"], capture_output=True, timeout=30, creationflags=NO_WINDOW)
        for line in proc.stdout.decode("utf-8", "replace").splitlines():
            m = re.search(r"([A-Za-z]:\\.*\.exe)\s*$", line)
            if m:
                found.append(m.group(1))
    except (OSError, subprocess.TimeoutExpired):
        pass
    which = shutil.which("python")
    if which:
        found.append(which)
    return list(dict.fromkeys(found))


def find_python() -> str:
    """A Python with simple-lama-inpainting and CUDA torch, found once and remembered (a miss is not, so
    installing one and erasing again works without a restart)."""
    global _python
    with _python_lock:
        if _python:
            return _python
        tried = []
        for exe in _interpreters():
            try:
                proc = subprocess.run([exe, "-c", PROBE], capture_output=True, timeout=180, creationflags=NO_WINDOW)
                code: Any = proc.returncode
            except (OSError, subprocess.TimeoutExpired) as exc:
                code = type(exc).__name__
            log.info("LaMa Python %s: %s", exe, code)
            if code == 0:
                _python = exe
                return exe
            tried.append(f"{exe}（{'torch 沒有 CUDA' if code == 3 else '沒有 LaMa'}）")
        raise AppError("找不到可以擦除的 Python：需要裝好 simple-lama-inpainting 與 CUDA 版 torch。"
                       "請設定環境變數 VC_LAMA_PYTHON 指向那個 python.exe，再重新啟動 Video Console。"
                       f"試過：{'、'.join(tried) or '無'}", 503)


def run_worker(cmd: list[str], cancelled: Callable[[], bool], on_frames: Callable[[int, int], None],
               timeout: float = 6 * 3600) -> None:
    """Run erase_worker.py, reporting its "P done total" lines; a non-zero exit is an error with its last line."""
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=NO_WINDOW, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    tail: collections.deque[str] = collections.deque(maxlen=40)

    def pump() -> None:
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            match = _PROGRESS_RE.match(line)
            if match:
                on_frames(int(match[1]), int(match[2]))
            elif line:
                tail.append(line)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    deadline = time.time() + timeout
    while True:
        try:
            proc.wait(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if cancelled() or time.time() > deadline:
                proc.kill()
                proc.wait()
                raise AppError("已取消", 499) if cancelled() else AppError("擦除逾時", 500)
    reader.join(timeout=5)
    if proc.returncode == 0:
        return
    log.warning("Erase worker failed (%s): %s", proc.returncode, "\n".join(tail))
    raise AppError(f"擦除失敗（結束代碼 {proc.returncode}）：{(list(tail) or ['沒有錯誤訊息'])[-1][:300]}", 500)
