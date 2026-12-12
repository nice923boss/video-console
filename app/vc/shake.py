"""How much a video shot shakes, and which shots to stabilize and how (behind the auto-stabilize endpoint).

Shake is read with libvidstab's own motion search (vidstabdetect, written as an ascii motion file) on the shot's used
range scaled to WIDTH pixels: per frame the local motion fields are averaged after dropping the outer quarters (so a
person walking through counts less than the camera), summed into the camera path, and compared with that path
averaged over about half a second each side. The RMS of the difference, in percent of the picture width, is the
jitter: handheld wobble, not a pan or a push in. On the 4K event footage this was tuned on, tripod shots read
0.03-0.2 %, careful handheld 0.3-0.5 % and walking shots 0.6-1.2 %.

A shot at or past the threshold is stabilized with the camera path smoothed over about a second each side
(smoothing = round(fps)): in trials that took a 1.19 % shot to 0.16 %, where the default 15 frames left 0.57 %.
A stabilized shot is measured on the footage it was made from, and its copy is measured too (`residual`).

vidstab hides the edges the correction uncovers with one zoom for the whole copy (optzoom 1), and a shot that pans
or follows someone needs a lot of it: the smoothed path lags the real one, most at the ends, so a follow shot came
out 1.5-2.5 times as large with its subject cut off. The zoom each smoothing needs is worked out from the same
camera path (zoom_needed) and the longest smoothing of SMOOTH_STEPS that stays within body.maxZoom (MAX_ZOOM) is
used; when none does, the shot moves too much to stabilize and is left as it is (decision "pan"; a copy made
before goes back to the footage). The zoom is worked out over the range the copy renders (the used range plus
edits.STAB_HANDLE each side, edits.stab_range), as vidstab picks it over the whole copy: a pan in those handles
counts. A copy already there is checked by its own zoom (source.zoom, else worked out over its own range): one made
before the clip was trimmed can zoom far more than a new one, and is made again when past the limit.
Upper-track video clips (a second camera cut over the main one) are measured and stabilized the same way, each over
the part of its footage it plays, so the steady and the shaky parts of one long take are told apart.
body.engine "gyro" or "auto" makes the copies with Gyroflow from the camera originals (gyro.py) instead; the shake
is still measured from the picture, so the same threshold decides which shots get stabilized.
"""
from __future__ import annotations

import math
import re
import statistics
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import edits, gyro
from .autocolor import number, shot_source, source_file
from .media import Media, clean_stab
from .sequence import build_sequence, overlay_speed, video_take
from .util import AppError

WIDTH = 640  # analysis width; jitter is in percent of it, so any width reads the same
THRESHOLD = 0.3  # default jitter (percent of the picture width) from which a shot is stabilized
SMOOTH_SECONDS = 1.0  # camera path smoothing each side, in seconds of the shot's frame rate
MIN_FRAMES = 8  # fewer measured frames than this is too short to tell shake from movement
MAX_ZOOM = 10.0  # default most a stabilized copy may zoom in, in percent
SMOOTH_STEPS = (1.0, 0.5, 0.25)  # smoothing tried in turn, in seconds each side, until the zoom fits
ZOOM_CUT = 1  # percent of frames at each end of the sorted shifts that vidstab's optzoom 1 leaves out
LM = re.compile(r"\(LM (-?\d+) (-?\d+) ")
SEEN_MAX = 2048  # readings kept, so applying after a dry run does not measure the same ranges again
_seen: dict[tuple, list[tuple[float, float]]] = {}
_seen_lock = threading.Lock()


def motions(media: Media, path: Path, start: float, length: float) -> list[tuple[float, float]]:
    """Per frame (dx, dy) camera movement in pixels at WIDTH, remembered per file version and range."""
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size, round(start, 3), round(length, 3))
    with _seen_lock:
        hit = _seen.get(key)
    if hit is not None:
        return hit
    out = detect(media, path, start, length)
    with _seen_lock:
        _seen[key] = out
        while len(_seen) > SEEN_MAX:
            del _seen[next(iter(_seen))]
    return out


def detect(media: Media, path: Path, start: float, length: float) -> list[tuple[float, float]]:
    """Per frame (dx, dy) camera movement in pixels at WIDTH, from vidstabdetect's local motion fields."""
    detect = f"scale={WIDTH}:-2,vidstabdetect=shakiness=5:accuracy=15:fileformat=ascii:result=m.trf"
    with tempfile.TemporaryDirectory(prefix="vc-shake-") as tmp:
        media.run([*media.hw_decode(), "-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.05, length):.3f}",
                   "-i", str(path), "-vf", detect, "-an", "-sn", "-f", "null", "-"], timeout=900, cwd=tmp)
        text = (Path(tmp) / "m.trf").read_text("latin-1")
    out: list[tuple[float, float]] = []
    for line in text.splitlines():
        if not line.startswith("Frame"):
            continue
        fields = [(int(m[1]), int(m[2])) for m in LM.finditer(line)]
        if len(fields) < 4:
            out.append((0.0, 0.0))
            continue
        xs, ys = sorted(f[0] for f in fields), sorted(f[1] for f in fields)
        q = len(xs) // 4
        out.append((statistics.fmean(xs[q:len(xs) - q]), statistics.fmean(ys[q:len(ys) - q])))
    return out


def jitter(mv: list[tuple[float, float]], fps: float) -> dict:
    """{jitter, speed} in percent of the picture width: the RMS of the camera path off its ±0.5 s average (a
    steady pan or push reads 0), and the average movement per frame (high for a pan, low for a held shot)."""
    n = len(mv)
    if not n:
        return {"jitter": 0.0, "speed": 0.0}
    k = max(2, round(fps * 0.5))
    px, py, x, y = [], [], 0.0, 0.0
    for dx, dy in mv:
        x, y = x + dx, y + dy
        px.append(x)
        py.append(y)

    def smooth(p: list[float]) -> list[float]:
        # the window shrinks evenly at the ends: a lopsided one would read a steady pan as shake there
        return [statistics.fmean(p[i - m:i + m + 1]) for i in range(n) for m in [min(k, i, n - 1 - i)]]

    sx, sy = smooth(px), smooth(py)
    rms = math.sqrt(sum((px[i] - sx[i]) ** 2 + (py[i] - sy[i]) ** 2 for i in range(n)) / n)
    speed = statistics.fmean(math.hypot(dx, dy) for dx, dy in mv)
    return {"jitter": round(100 * rms / WIDTH, 3), "speed": round(100 * speed / WIDTH, 3)}


def zoom_needed(mv: list[tuple[float, float]], smoothing: int, height: float) -> float:
    """The zoom in percent vidstabtransform's optzoom 1 picks for this camera path (pixels at WIDTH; the picture
    is `height` pixels tall there): the path minus its gaussian average over `smoothing` frames each side (sigma
    half of that, the window cut short at the ends, 0 a fixed camera), then twice the largest shift left once
    ZOOM_CUT percent of frames are dropped at each end, as a share of the width or the height. On eight handheld
    and follow shots (24 settings) this was within 1 point of vidstab's own "Final zoom" read from the same motion
    file, 2 points once (4.2 for 6.4 %); vidstab stops at 60 %, this does not."""
    n = len(mv)
    if n < 2:
        return 0.0
    px, py, x, y = [], [], 0.0, 0.0
    for dx, dy in mv:
        x, y = x + dx, y + dy
        px.append(x)
        py.append(y)
    if smoothing > 0:
        kernel = [math.exp(-((k - smoothing) ** 2) / (smoothing / 2) ** 2) for k in range(2 * smoothing + 1)]

        def off(p: list[float]) -> list[float]:
            out = []
            for i in range(n):
                lo, hi = max(0, i - smoothing), min(n, i + smoothing + 1)
                w = kernel[lo - i + smoothing:hi - i + smoothing]
                out.append(p[i] - sum(a * b for a, b in zip(w, p[lo:hi])) / sum(w))
            return out

        px, py = off(px), off(py)
    cut = n * ZOOM_CUT // 100

    def reach(p: list[float]) -> float:
        o = sorted(p)
        return max(o[n - cut - 1], abs(o[cut]), 0.0)

    return round(100 * max(2 * reach(px) / WIDTH, 2 * reach(py) / max(1.0, height)), 1)


def smoothings(fps: float, extra: dict | None) -> list[int]:
    """The smoothing values to try, longest first: the one in `extra` alone when it sets one (0 with tripod),
    else SMOOTH_STEPS at this frame rate."""
    if extra and extra.get("tripod"):
        return [0]
    if extra and extra.get("smoothing") is not None:
        return [clean_stab({"smoothing": extra["smoothing"]})["smoothing"]]
    return list(dict.fromkeys(max(1, round(fps * sec)) for sec in SMOOTH_STEPS))


def settings_for(fps: float, extra: dict | None = None) -> dict:
    """The stabilize settings for a shaky shot at this frame rate, with `extra` (STAB_DEFAULTS keys) on top."""
    return clean_stab({"smoothing": max(1, round(fps * SMOOTH_SECONDS)), **(extra or {})})


def _upper(project: dict, clip_id: str) -> dict | None:
    return next((o for o in project.get("overlays") or [] if o.get("id") == clip_id), None)


def _upper_video(project: dict, ov: dict) -> dict | None:
    """The video an upper-track clip plays, when it is camera footage (not a transparent graphic)."""
    item = (project.get("media") or {}).get(ov.get("mediaId") or "") or {}
    ok = item.get("kind") == "video" and item.get("duration") and not item.get("alphaCodec")
    return item if ok else None


def measure(media: Media, project_dir: Path, project: dict, clip_id: str, extra: dict | None = None) -> dict:
    """Jitter of the used range of a video shot or upper-track video clip (`overlay` true) (on the original footage
    when it is stabilized, plus `residual`, the stabilized copy's own jitter), `zooms`: the zoom each smoothing to
    try (smoothings) needs over the range a new copy renders (edits.stab_range), and for a copy already there
    `zoomNow`, its own zoom (None when not one zoom for the whole copy)."""
    ov = _upper(project, clip_id)
    if ov:
        take = _upper_video(project, ov)
        if not take:
            raise AppError("防抖只能用在影片片段")
        owner, pool = ov, project.get("media") or {}
        t_in, speed, length = float(ov.get("in") or 0.0), overlay_speed(project, ov), float(ov.get("length") or 0.0)
    else:
        owner, take, t_in, speed, length = shot_source(project, clip_id)
        if take.get("kind") != "video":
            raise AppError("防抖只能用在影片鏡頭")
        pool = project.get("takes") or {}
    left = float(take.get("duration") or 0.0) - t_in  # an upper clip may run past its footage's end
    span = max(0.05, min(length * speed, left) if left > 0 else length * speed)
    out: dict = {"id": owner["id"], "name": owner.get("name") or "", **({"overlay": True} if ov else {}),
                 "stabilized": (take.get("source") or {}).get("tool") == "stabilize"}
    source, at = take, t_in
    if out["stabilized"]:
        source = pool.get(take.get("parent"))
        if not source:
            raise AppError("找不到防抖前的原始影片")
        at = float(take["source"].get("start") or 0.0) + t_in
    path = source_file(project_dir, source)
    lo, hi = edits.stab_range(at, at + span, float(source.get("duration") or 0.0) or at + span)
    whole = motions(media, path, lo, hi - lo)
    fps = len(whole) / (hi - lo) if len(whole) >= MIN_FRAMES else float(source.get("fps") or 30)
    first = min(len(whole), max(0, round((at - lo) * fps)))
    mv = whole[first:first + max(1, round(span * fps))]
    out.update({**jitter(mv, fps), "frames": len(mv), "fps": round(fps, 3)})
    w, h = float(source.get("width") or 0), float(source.get("height") or 0)
    height = WIDTH * h / w if w and h else WIDTH * 9 / 16
    out["zooms"] = [{"smoothing": s, "zoom": zoom_needed(whole, s, height)} for s in smoothings(fps, extra)]
    if out["stabilized"]:
        out["residual"] = jitter(motions(media, source_file(project_dir, take), t_in, span), fps)["jitter"]
        made = take["source"]
        out["settings"] = st = clean_stab(made.get("settings"))
        zoom = made.get("zoom")
        if zoom is None and st["engine"] == "vidstab" and st["optzoom"] == 1:
            c0, c1 = float(made.get("start") or 0.0), float(made.get("end") or 0.0)
            own = whole if abs(c0 - lo) <= 1e-3 and abs(c1 - hi) <= 1e-3 else motions(media, path, c0, c1 - c0)
            zoom = zoom_needed(own, st["smoothing"], height) + st["zoom"]
        out["zoomNow"] = None if zoom is None else round(float(zoom), 1)
    return out


ENGINES = ("vidstab", "gyro", "auto")  # auto: gyro where the camera original is found, else vidstab


def _gyro_original(media: Media, project: dict, folder: str, row: dict) -> str:
    """Path of the camera original of a measured clip's footage (the parent of a stabilized copy); raises why not."""
    if row.get("overlay"):
        pool = project.get("media") or {}
        take = pool[_upper(project, row["id"])["mediaId"]]
    else:
        pool = project.get("takes") or {}
        take = video_take(project, next(s for s in project["shots"] if s["id"] == row["id"]))
    if (take.get("source") or {}).get("tool") == "stabilize":
        take = pool.get(take.get("parent")) or take
    return str(gyro.locate(media, folder, take))


def _uppers(project: dict, wanted: object) -> list[str]:
    """Ids of the upper-track clips to measure: true is every video clip of camera footage that shows (not
    disabled, on a shown layer), a list names them."""
    if wanted is True:
        shown = {ly.get("id") for ly in project.get("layers") or [] if not ly.get("hidden")}
        return [o["id"] for o in project.get("overlays") or []
                if not o.get("disabled") and o.get("layer") in shown and _upper_video(project, o)]
    if not isinstance(wanted, list):
        raise AppError("overlays 要是上層片段 id 清單，或 true（全部上層影片片段）")
    ids = list(dict.fromkeys(str(i) for i in wanted))
    missing = [i for i in ids if not (_upper(project, i) and _upper_video(project, _upper(project, i)))]
    if missing:
        raise AppError(f"找不到上層影片片段：{'、'.join(missing)}", 404)
    return ids


def _fit(r: dict, want: dict, limit: float) -> tuple[dict, float] | None:
    """want with the longest smoothing tried whose zoom (plus want's extra zoom) is within limit, and that zoom;
    None when none is. Only vidstab with one zoom for the whole copy (optzoom 1) is predicted: anything else fits."""
    if want["engine"] != "vidstab" or want["optzoom"] != 1:
        return want, None
    for z in r["zooms"]:
        total = round(z["zoom"] + want["zoom"], 1)
        if total <= limit:
            return {**want, "smoothing": z["smoothing"]}, total
    return None


def auto_stabilize(media: Media, project_dir: Path, project: dict, body: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """Measure the video shots in body.ids and the upper-track video clips in body.overlays (a list, or true for all
    of them) and stabilize those at or past body.threshold, by body.engine (ENGINES; body.gyroFolder also sets the
    project's camera folder), with the longest smoothing whose zoom stays within body.maxZoom percent (MAX_ZOOM);
    a shot no smoothing fits is left alone, its earlier copy switched back to the footage (decision "pan").
    Given neither, every video shot in the sequence and every upper-track video clip;
    overlays alone measures no shots, ids alone no upper clips, overlays false no upper clips. Returns (shot and
    overlay ops, stabilize jobs to queue, per-clip report; an upper clip's entry has overlay true)."""
    if not media.has_filter("vidstabdetect") or not media.has_filter("vidstabtransform"):
        raise AppError("這個 ffmpeg 沒有防抖濾鏡（libvidstab）：請到「設定 › 影片輸出」指定含 libvidstab 的 ffmpeg.exe", 501)
    threshold = min(5.0, max(0.05, number(body.get("threshold") or THRESHOLD, "threshold")))
    limit = min(100.0, max(0.0, number(body["maxZoom"] if body.get("maxZoom") is not None else MAX_ZOOM, "maxZoom")))
    extra = body.get("settings")
    if extra is not None and not isinstance(extra, dict):
        raise AppError("防抖設定 settings 要是物件")
    clean_stab(extra)  # a typo in settings is an error before anything is measured
    engine = str(body.get("engine") or "vidstab")
    if engine not in ENGINES:
        raise AppError(f"engine 只能是 {'、'.join(ENGINES)}")
    saved = str((project.get("settings") or {}).get("gyroFolder") or "")
    folder = str(body["gyroFolder"]).strip() if body.get("gyroFolder") is not None else saved
    if engine == "gyro":
        gyro.require()
    if engine == "auto" and gyro.find() is None:
        engine, fallback = "vidstab", "（沒有安裝 Gyroflow，用畫面分析）"
    else:
        fallback = ""
    ids = body.get("ids")
    if ids is not None and not isinstance(ids, list):
        raise AppError("ids 必須是鏡頭 id 清單")
    wanted = body.get("overlays")
    if wanted is None:
        wanted = not ids
    uppers = _uppers(project, wanted) if wanted not in (False, []) else []
    clips = [] if isinstance(wanted, list) and wanted and not ids else [
        c for c in build_sequence(project, include_all=bool(ids))
        if c["source"] != "empty" and c["take"].get("kind") == "video"]
    if ids:
        wanted = {str(i) for i in ids}
        clips = [c for c in clips if c["shot"]["id"] in wanted]
        missing = wanted - {c["shot"]["id"] for c in clips}
        if missing:
            raise AppError(f"找不到影片鏡頭：{'、'.join(sorted(missing))}", 404)
    if not clips and not uppers:
        raise AppError("沒有影片鏡頭可以防抖")
    with ThreadPoolExecutor(max_workers=3) as pool:
        readings = list(pool.map(lambda cid: measure(media, project_dir, project, cid, extra),
                                 [c["shot"]["id"] for c in clips] + uppers))

    ops: list[dict] = []
    if folder != saved:
        ops.append({"op": "project.update", "patch": {"settings": {"gyroFolder": folder}}})
    jobs: list[dict] = []
    report: list[dict] = []
    for r in readings:
        row = {**r, "threshold": threshold, "maxZoom": limit}
        if r["frames"] < MIN_FRAMES:
            row.update(decision="short", reason=f"只有 {r['frames']} 格，太短，無法判斷晃動")
        elif r["jitter"] < threshold:
            now = r.get("zoomNow")
            kept = ("" if not r["stabilized"] else f"，保留現有防抖（放大 {now:.0f}%，超過上限 {limit:g}%）"
                    if now is not None and now > limit else "，保留現有防抖")
            row.update(decision="steady", reason=f"晃動 {r['jitter']:.2f}%，低於門檻 {threshold:.2f}%{kept}")
        else:
            want, note = settings_for(r["fps"], extra), fallback
            if engine != "vidstab":
                try:
                    row["original"] = _gyro_original(media, project, folder, r)
                    want = clean_stab({**(extra or {}), "engine": "gyro"})
                except AppError as exc:
                    if engine == "gyro":
                        report.append({**row, "decision": "nogyro", "reason": exc.message})
                        continue
                    note = f"（{exc.message}，改用畫面分析）"
            fit = _fit(r, want, limit)
            if fit is None:
                least = r["zooms"][-1]
                row.update(decision="pan", zoom=round(least["zoom"] + want["zoom"], 1),
                           reason=f"晃動 {r['jitter']:.2f}%，但鏡頭在搖或跟拍：平滑前後各 {least['smoothing']} 格"
                                  f"仍要放大 {least['zoom'] + want['zoom']:.0f}%，超過上限 {limit:g}%，不防抖")
                if r["stabilized"]:
                    plan = (edits.stabilize_overlay if r.get("overlay") else edits.stabilize)(project, r["id"], on=False)
                    ops += plan["ops"]
                    row["reason"] += "，取消現有防抖"
                report.append(row)
                continue
            want, zoom = fit
            row["settings"] = want
            shorter = ""
            if zoom is not None:
                row["zoom"] = zoom
                first = r["zooms"][0]
                if first["smoothing"] != want["smoothing"]:
                    shorter = (f"（前後各 {first['smoothing']} 格要放大 {first['zoom'] + want['zoom']:.0f}%，"
                               f"超過上限 {limit:g}%）")
            how = (f"陀螺儀防抖，平滑度 {want['gyroSmooth']:g}" if want["engine"] == "gyro"
                   else f"防抖，平滑前後各 {want['smoothing']} 格{shorter}"
                        + (f"，預估放大 {zoom:.0f}%" if zoom is not None else ""))
            now = r.get("zoomNow")
            over = now is not None and now > limit
            plan = None
            if not (r["stabilized"] and r.get("settings") == want and not over):
                plan = (edits.stabilize_overlay if r.get("overlay") else edits.stabilize)(
                    project, r["id"], on=True, settings=want, renew=True)
            if plan is None or not (plan["ops"] or plan.get("job")):
                if now is not None:
                    row["zoom"] = now
                size = "" if now is None else f"，放大 {now:.0f}%" + (f"，超過上限 {limit:g}%" if over else "")
                row.update(decision="done", reason=f"晃動 {r['jitter']:.2f}%，已用這組設定防抖"
                                                   f"（剩 {r['residual']:.2f}%{size}）{note}")
            else:
                ops += plan["ops"]
                if plan.get("job"):
                    jobs.append(plan["job"])
                again = ("" if not r["stabilized"] else "，改用陀螺儀重做" if want["engine"] == "gyro"
                         and r["settings"]["engine"] != "gyro" else f"，現有防抖放大 {now:.0f}%，重做" if over
                         else "，重做防抖")
                row.update(decision="stabilize", job=bool(plan.get("job")),
                           reason=f"晃動 {r['jitter']:.2f}%，達門檻 {threshold:.2f}%：{how}{again}{note}")
        report.append(row)
    return ops, jobs, report
