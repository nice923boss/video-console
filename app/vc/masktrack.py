"""Mask tracking (GR-12): a blur or mosaic box that follows what it covers as a handheld camera drifts.

The box's picture at one frame is the template; every frame of the clip (and a little either side) is searched
for it near where it was the frame before, forwards and backwards from that frame, by normalised
cross-correlation (OpenCV). The path is stored on the mask as `track`: [take seconds, dx, dy] points, offsets
from the box's own x, y as shares of the output frame, simplified to straight runs within about half a pixel.
Export (export.py _mask_chains) and the preview (web/js/lib/masks.js) move the box along it, so dragging the box
afterwards moves the whole path with it.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any

from .media import AS_709, NO_WINDOW, Media
from .sequence import build_sequence
from .takes import item_path
from .util import AppError

log = logging.getLogger(__name__)

WIDTH = 960  # analysis width in pixels; the frame is fitted to the output first, as export.py fits the clip
MARGIN = 0.5  # seconds tracked beyond each end of the clip, so trimming a little later keeps a path
MIN_SCORE = 0.45  # below this a frame is a lost match: the box holds the last good place
TOLERANCE = 0.5  # simplification tolerance in analysis pixels
MAX_POINTS = 4000  # opfields.py caps a stored track at this many points


def offset_at(track: list, t: float) -> tuple[float, float]:
    """(dx, dy) of a track at take time t: straight between points, held before the first and after the last."""
    if not track:
        return 0.0, 0.0
    if t <= track[0][0]:
        return track[0][1], track[0][2]
    for (t0, x0, y0), (t1, x1, y1) in zip(track, track[1:]):
        if t <= t1:
            k = (t - t0) / (t1 - t0) if t1 > t0 else 1.0
            return x0 + (x1 - x0) * k, y0 + (y1 - y0) * k
    return track[-1][1], track[-1][2]


def track_pos(base: int, track: list, axis: int, size: int, hi: int, t_in: float, speed: float) -> str:
    """ffmpeg expression of a tracked box corner (masktrack.py, axis 1 = x, 2 = y): base pixels plus the path's
    offset at take time t_in + t * speed, one ramp per stretch between points, kept even and inside 0..hi."""
    take = f"({t_in:.4f}+t*{speed:.4f})"
    expr = f"{base + track[0][axis] * size:.2f}"
    for (t0, *a), (t1, *b) in zip(track, track[1:]):
        d = (b[axis - 1] - a[axis - 1]) * size
        if abs(d) < 0.01 or t1 <= t0:
            continue
        expr += f"+{d:.2f}*clip(({take}-{t0:.4f})/{t1 - t0:.4f},0,1)"
    return f"'2*floor(clip({expr},0,{hi})/2)'"


def simplify(points: list[tuple[float, float, float]], tol: float) -> list[tuple[float, float, float]]:
    """Ramer-Douglas-Peucker on (t, x, y): drop points that a straight run between their neighbours places
    within tol (in x and y units) at their time."""
    if len(points) < 3:
        return list(points)
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        ta, xa, ya = points[a]
        tb, xb, yb = points[b]
        worst, at = 0.0, -1
        for i in range(a + 1, b):
            t, x, y = points[i]
            k = (t - ta) / (tb - ta) if tb > ta else 0.0
            d = max(abs(x - (xa + (xb - xa) * k)), abs(y - (ya + (yb - ya) * k)))
            if d > worst:
                worst, at = d, i
        if worst > tol:
            keep[at] = True
            stack += [(a, at), (at, b)]
    return [p for p, k in zip(points, keep) if k]


def _kit() -> Any:
    try:
        import cv2
        import numpy as np
    except ImportError as e:
        raise AppError("遮罩追蹤需要 OpenCV（python -m pip install opencv-python-headless numpy）", 500) from e
    return cv2, np


def _frames(media: Media, src: Path, start: float, length: float, fps: float, fit: str, w: int, h: int, aw: int,
            ah: int) -> list[bytes]:
    """Grey frames of src from `start` for `length` seconds at a steady fps (phones record a varying rate, so
    frame i is at start + i / fps), fitted to w x h and scaled to aw x ah."""
    from .export import _fit_filter

    exe = media.require()
    vf = f"fps={fps:.4f},{AS_709},{_fit_filter(fit, w, h)},scale={aw}:{ah}:flags=area,format=gray"
    proc = subprocess.Popen([exe, "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{start:.3f}",
                             "-i", str(src), "-t", f"{length:.3f}", "-an", "-sn", "-vf", vf, "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=NO_WINDOW)
    size = aw * ah
    frames = []
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        frames.append(buf)
    err = proc.stderr.read().decode("utf-8", "replace")
    proc.wait()
    if proc.returncode != 0 or not frames:
        raise AppError(f"讀不到鏡頭畫面：{err.strip()[-300:] or src.name}", 500)
    return frames


def track_mask(media: Media, project_dir: Path, project: dict, shot_id: str, index: int, t: float) -> dict:
    """The path of mask `index` of shot `shot_id`, its template cut at clip time t (seconds into the clip).
    Returns {"track", "points", "frames", "lost", "score"}; changes nothing."""
    cv2, np = _kit()
    clip = next((c for c in build_sequence(project, include_all=True) if c["shot"]["id"] == shot_id), None)
    if not clip:
        raise AppError("找不到這個鏡頭", 404)
    masks = clip["shot"].get("masks") or []
    if not 0 <= index < len(masks):
        raise AppError("找不到這個遮罩", 404)
    if clip["source"] != "video":
        raise AppError("只有影片鏡頭可以追蹤（圖片不會動）")
    take = clip["take"]
    src = item_path(project_dir, take)
    if not src.is_file():
        raise AppError("找不到鏡頭的影片檔", 404)
    m = masks[index]
    w, h = int(project["settings"]["width"]), int(project["settings"]["height"])
    fit = project["settings"].get("fit") or "contain"
    if fit not in ("contain", "cover"):
        fit = "contain"
    aw = WIDTH if w >= WIDTH else w
    ah = max(2, round(h * aw / w / 2) * 2)
    fps = float(take.get("fps") or 30) or 30.0
    duration = float(take.get("duration") or clip["out"])
    start = max(0.0, clip["in"] - MARGIN)
    end = min(duration, clip["out"] + MARGIN)
    raw = _frames(media, src, start, end - start, fps, fit, w, h, aw, ah)
    grey = [np.frombuffer(b, np.uint8).reshape(ah, aw) for b in raw]
    times = [start + i / fps for i in range(len(grey))]

    ref_time = clip["in"] + max(0.0, min(t, clip["length"])) * clip["speed"]
    ref = min(range(len(grey)), key=lambda i: abs(times[i] - ref_time))
    bx = min(max(0, round(m["x"] * aw)), aw - 4)
    by = min(max(0, round(m["y"] * ah)), ah - 4)
    bw = max(4, min(round(m["w"] * aw), aw - bx))
    bh = max(4, min(round(m["h"] * ah), ah - by))
    template = grey[ref][by:by + bh, bx:bx + bw]
    if float(template.std()) < 2.0:
        raise AppError("遮罩框裡的畫面太平，找不到可以追的細節；把框對準要遮的東西再追蹤")
    pad = max(16, round(0.6 * max(bw, bh)))

    pos: list[tuple[int, int]] = [(bx, by)] * len(grey)
    score = [1.0] * len(grey)

    def run(order) -> None:
        px, py = bx, by
        for i in order:
            x0, y0 = max(0, px - pad), max(0, py - pad)
            x1, y1 = min(aw, px + bw + pad), min(ah, py + bh + pad)
            res = cv2.matchTemplate(grey[i][y0:y1, x0:x1], template, cv2.TM_CCOEFF_NORMED)
            _, best, _, loc = cv2.minMaxLoc(res)
            if best >= MIN_SCORE:
                px, py = x0 + loc[0], y0 + loc[1]
            pos[i] = (px, py)
            score[i] = best

    run(range(ref, len(grey)))
    run(range(ref, -1, -1))
    lost = sum(1 for s in score if s < MIN_SCORE)

    # A 5-frame median takes out single-frame jumps without lagging behind the camera.
    arr = np.array(pos, float)
    smooth = [np.median(arr[max(0, i - 2):i + 3], axis=0) for i in range(len(arr))]
    points = [(round(times[i], 3), float(smooth[i][0] - bx), float(smooth[i][1] - by)) for i in range(len(arr))]
    points = simplify(points, TOLERANCE)
    if len(points) > MAX_POINTS:
        points = points[:: -(-len(points) // MAX_POINTS)]
    track = [[p[0], round(p[1] / aw, 5), round(p[2] / ah, 5)] for p in points]
    log.info("遮罩追蹤 %s #%d：%d 格、%d 點、%d 格跟丟", shot_id, index, len(grey), len(track), lost)
    return {"track": track, "points": len(track), "frames": len(grey), "lost": lost,
            "score": round(float(min(score)), 3)}
