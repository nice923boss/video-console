"""對齊主機位色調 (local job "camcolor", localjobs.py): match an upper-track camera's colour to the main track.

An upper-track clip and the main-track shot under it saw the same place in the same light at the same moment,
so the colour of a surface both cameras show is the camera difference. Each clip is sampled at FRACS of its
length and paired with the main shot's frame (through that shot's grade).

1. Can the two frames be compared? Detail ratio: the share of pixels with a luma gradient over DETAIL_T in the
   clip frame over the same share in the main frame. A close-up or shallow-focus frame has far less (blurred
   background) than a wide frame of the same scene; outside DETAIL_RANGE the clip is not measured on its own.
2. White balance (main grade temp / tint): white and grey things (CIELAB chroma < CMAX, L > 55, lower 55 % of
   the frame so a pale sky is not taken for white; mask "mid" uses every midtone pixel instead) must have the
   main frame's median a*/b*. Fitted per file over its comparable clips (loose then strict mask), then per clip
   pulled toward the file value. A clip that cannot be compared gets the file value; a file with no comparable
   clip gets the median of the other files of the same camera (unchecked by default).
3. Saturation (white balance block sat, one per file): grass in the lower half must have the main frame's
   median chroma.
The clip's white balance sample is made grey at its own brightness and the white balance block's temp/tint/sat
reset, so every clip starts from the camera's own picture; tone fields stay. Clips whose main temp/tint was set
(by hand or by an earlier match) are kept and only measured, unless refitHand.

Writes report.json and one picture per clip (rows: samples; columns: now | proposed | main) to
media/cache/camcolor/<job id>. Nothing is written to the project here: POST .../cam-color/apply does that, for
the clips the user ticked, only when their grade is still the one measured.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .autocolor import source_file
from .grade import LUMA, NEUTRAL_WB, clean_grade, color_matrix, is_neutral, wb_matrix, wb_neutral, wb_ranged
from .media import AS_709, NO_WINDOW
from .multicam import cam_label
from .sequence import build_sequence, overlay_speed
from .takes import find_item
from .util import AppError

W, H = 480, 270  # analysis frame
FRACS = (0.25, 0.5, 0.75)
PIX = 400  # surface pixels per sample used in the fit
FIT_ROWS = 24  # samples per file fit
CMAX = 15.0  # neutral surface: CIELAB chroma under this
COVER = {"neutral": 0.01, "mid": 0.03, "grass": 0.03}  # the surface must fill this much of both frames
TOL = 2.0  # |Δa*|, |Δb*| under this counts as matched
DETAIL_T = 0.1  # luma gradient that counts as detail
DETAIL_RANGE = (0.6, 1 / 0.6)  # clip / main detail ratio of frames that show the same thing
WORKERS = 4  # ffmpeg frame reads at a time
KEEP_RUNS = 6  # reports kept in media/cache/camcolor
MASKS = ("neutral", "mid")
EXPANDS = ("none", "file", "camera")

STATUS_LABEL = {
    "fit": "量測擬合", "file": "用整檔數值", "camera": "用同機位其他檔數值", "set": "已調過，保留", "skip": "不建議",
}


def _np() -> Any:
    try:
        import numpy as np
    except ImportError:
        raise AppError("對齊主機位色調需要 numpy：請執行「安裝相依套件.bat」或 python -m pip install numpy", 503) from None
    return np


# ---------------------------------------------------------------- pixel maths (numpy, no scipy / cv2)
def grade_pixels(grade: dict | None, x: Any) -> Any:
    """grade.grader on a float RGB array (..., 3): the white balance block, then the main grade."""
    np = _np()
    g = clean_grade(grade)
    x = np.asarray(x, np.float32)
    if is_neutral(g):
        return x
    luma = np.array(LUMA, np.float32)
    wb = g["wb"]
    if not wb_neutral(wb):
        wb = {**NEUTRAL_WB, **wb}
        t = _wb_curve(np, wb, np.clip(x @ np.array(wb_matrix(wb), np.float32).T, 0, 1))
        if wb_ranged(wb):
            lum = x @ luma
            k = (wb["mix"] * ((1 - lum) ** 2 * wb["shadows"] + 2 * lum * (1 - lum) * wb["midtones"]
                              + lum ** 2 * wb["highlights"]))[..., None]
        else:
            k = wb["mix"]
        x = x + k * (t - x)
    c = np.clip(x @ np.array(color_matrix(g), np.float32).T, 0, 1)
    sh, mid, hi, gl = g["shadows"], g["midtones"], g["highlights"], g["global"]
    chans = []
    for i, ch in enumerate("rgb"):
        lift = 0.25 * (sh[ch] + sh["bright"])
        gain = 1 + 0.5 * (hi[ch] + hi["bright"])
        power = 2 ** -(mid[ch] + mid["bright"])
        off = 0.3 * (gl[ch] + gl["bright"])
        chans.append(np.clip(np.clip(lift + np.clip(c[..., i] + off, 0, 1) * (gain - lift), 0, 1) ** power, 0, 1))
    c = np.stack(chans, -1)
    lum = (c @ luma)[..., None]
    c = np.clip(lum + gl["sat"] * (c - lum), 0, 1)
    if any(g[w]["sat"] != 1 for w in ("shadows", "midtones", "highlights")):
        lum = c @ luma
        k = ((1 - lum) ** 2 * sh["sat"] + 2 * lum * (1 - lum) * mid["sat"] + lum ** 2 * hi["sat"] - 1)[..., None]
        c = np.clip(c + k * (c - lum[..., None]), 0, 1)
    return g["mix"] * c + (1 - g["mix"]) * x


def _wb_curve(np: Any, wb: dict, x: Any) -> Any:
    blk, lift, gain, power = wb["blacks"] * 0.1, wb["lift"] * 0.25, 1 + 0.5 * wb["gain"], 2 ** -wb["gamma"]
    fill, bright, contrast = 1.2 * wb["fill"], 0.25 * wb["bright"], 2 ** wb["contrast"]
    x = np.clip((x - blk) / (1 - blk), 0, 1)
    x = np.clip(x + lift * (1 - x), 0, 1)
    x = np.clip(x * gain, 0, 1)
    x = np.clip(x ** power, 0, 1)
    x = np.clip(x + fill * x * (1 - x) ** 2, 0, 1)
    x = np.clip(x + bright, 0, 1)
    return np.clip(0.5 + (x - 0.5) * contrast, 0, 1)


def to_lab(x: Any) -> Any:
    """sRGB (0..1) to CIELAB (D65), as OpenCV's float COLOR_RGB2LAB."""
    np = _np()
    x = np.clip(np.asarray(x, np.float32), 0, 1)
    lin = np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)
    xyz = lin @ np.array([[0.412453, 0.357580, 0.180423], [0.212671, 0.715160, 0.072169],
                          [0.019334, 0.119193, 0.950227]], np.float32).T
    xyz = xyz / np.array([0.950456, 1.0, 1.088754], np.float32)
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    y = xyz[..., 1]
    lum = np.where(y > 0.008856, 116 * np.cbrt(y) - 16, 903.3 * y)
    return np.stack([lum, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def hsv8(x: Any) -> Any:
    """OpenCV's 8-bit COLOR_RGB2HSV: hue 0..180, saturation and value 0..255."""
    np = _np()
    u = (np.clip(x, 0, 1) * 255).astype(np.uint8).astype(np.float32)
    r, g, b = u[..., 0], u[..., 1], u[..., 2]
    v = u.max(-1)
    d = v - u.min(-1)
    safe = np.where(d > 0, d, 1)
    h = np.where(v == r, 60 * (g - b) / safe, np.where(v == g, 120 + 60 * (b - r) / safe, 240 + 60 * (r - g) / safe))
    h = np.where(d > 0, h, 0)
    h = np.where(h < 0, h + 360, h) / 2
    s = np.where(v > 0, d * 255 / np.where(v > 0, v, 1), 0)
    return np.stack([np.rint(h), np.rint(s), v], -1)


def surface(x: Any, kind: str, cmax: float = CMAX) -> Any:
    """Pixels of a frame that show a surface of this kind: "mid", "neutral" (white / grey) or "grass"."""
    np = _np()
    if kind == "mid":
        lum = x @ np.array(LUMA, np.float32)
        return (lum > 0.1) & (lum < 0.9)
    if kind == "neutral":
        lab = to_lab(x)
        m = (lab[..., 0] > 55) & (np.hypot(lab[..., 1], lab[..., 2]) < cmax) & (x.max(-1) < 0.96)
        m[: int(x.shape[0] * 0.45)] = False  # a pale sky reads as neutral and differs most between cameras
        return m
    hsv = hsv8(x)
    m = (hsv[..., 0] > 25) & (hsv[..., 0] < 85) & (hsv[..., 1] > 50) & (hsv[..., 2] > 40)
    m[: x.shape[0] // 2] = False
    return m


def ab(px: Any) -> tuple[float, float]:
    np = _np()
    lab = to_lab(px.reshape(-1, 3))
    return float(np.median(lab[:, 1])), float(np.median(lab[:, 2]))


def chroma(px: Any) -> float:
    np = _np()
    lab = to_lab(px.reshape(-1, 3))
    return float(np.median(np.hypot(lab[:, 1], lab[:, 2])))


def detail(x: Any) -> float:
    """Share of pixels whose luma gradient (central differences) is over DETAIL_T."""
    np = _np()
    g = np.clip(x, 0, 1) @ np.array(LUMA, np.float32)
    gx = g[1:-1, 2:] - g[1:-1, :-2]
    gy = g[2:, 1:-1] - g[:-2, 1:-1]
    return float((np.hypot(gx, gy) > DETAIL_T).mean())


def nelder_mead(f: Callable[[Any], float], simplex: list[list[float]], xatol: float, fatol: float,
                maxiter: int = 400) -> Any:
    """Nelder-Mead from a given starting simplex (the steps and stopping rule of scipy's, not adaptive)."""
    np = _np()
    sim = np.array(simplex, float)
    fs = np.array([f(p) for p in sim])
    for _ in range(maxiter):
        order = np.argsort(fs, kind="stable")
        sim, fs = sim[order], fs[order]
        if np.max(np.abs(sim[1:] - sim[0])) <= xatol and np.max(np.abs(fs[0] - fs[1:])) <= fatol:
            break
        xbar = sim[:-1].mean(0)
        xr = 2 * xbar - sim[-1]
        fr = f(xr)
        if fr < fs[0]:
            xe = 3 * xbar - 2 * sim[-1]
            fe = f(xe)
            sim[-1], fs[-1] = (xe, fe) if fe < fr else (xr, fr)
            continue
        if fr < fs[-2]:
            sim[-1], fs[-1] = xr, fr
            continue
        if fr < fs[-1]:
            xc = xbar + 0.5 * (xr - xbar)
            fc = f(xc)
            if fc <= fr:
                sim[-1], fs[-1] = xc, fc
                continue
        else:
            xc = xbar - 0.5 * (xbar - sim[-1])
            fc = f(xc)
            if fc < fs[-1]:
                sim[-1], fs[-1] = xc, fc
                continue
        for j in range(1, len(sim)):
            sim[j] = sim[0] + 0.5 * (sim[j] - sim[0])
            fs[j] = f(sim[j])
    return sim[int(np.argmin(fs))]


def golden(f: Callable[[float], float], lo: float, hi: float, xatol: float) -> float:
    """Minimum of f on [lo, hi] by golden-section search."""
    r = (5 ** 0.5 - 1) / 2
    a, b = lo, hi
    c, d = b - r * (b - a), a + r * (b - a)
    fc, fd = f(c), f(d)
    while b - a > xatol:
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - r * (b - a)
            fc = f(c)
        else:
            a, c, fc = c, d, fd
            d = a + r * (b - a)
            fd = f(d)
    return (a + b) / 2


# ---------------------------------------------------------------- grades
def proposal(grade: dict | None, temp: float, tint: float, sat: float = 0.0) -> dict:
    """The clip's grade with temp/tint set, its white balance sample made grey at the same brightness (the
    exposure gain stays) and the white balance block's temp/tint/sat boosts reset to `sat`."""
    g = clean_grade(grade)
    w = g["wb"]
    level = LUMA[0] * w["r"] + LUMA[1] * w["g"] + LUMA[2] * w["b"]
    wb = {**w, "r": level, "g": level, "b": level, "temp": 0.0, "tint": 0.0, "sat": round(sat, 2)}
    return clean_grade({**g, "temp": round(temp), "tint": round(tint, 1), "wb": wb})


def is_set(grade: dict | None) -> bool:
    """The clip's main temperature or tint is not the default: set by hand or by an earlier match."""
    g = clean_grade(grade)
    return abs(g["temp"] - 5000) > 1 or abs(g["tint"]) > 0.05


# ---------------------------------------------------------------- project
def root_item(project: dict, item_id: str | None) -> dict:
    """The take or library item a stabilized (or otherwise derived) copy came from."""
    m = find_item(project, item_id) or {}
    seen: set[str] = set()
    while m.get("parent") and m["parent"] not in seen:
        nxt = find_item(project, m["parent"])
        if not nxt:
            break
        seen.add(m["parent"])
        m = nxt
    return m


def item_name(m: dict) -> str:
    return str(m.get("name") or (m.get("source") or {}).get("name") or m.get("label") or "")


def _stem(name: str) -> str:
    return str(name or "").rsplit(".", 1)[0] or "?"


def video_overlays(project: dict) -> list[dict]:
    return [o for o in project.get("overlays") or [] if not o.get("disabled") and o.get("mediaId")
            and (find_item(project, o["mediaId"]) or {}).get("kind") == "video"]


def pick_clips(project: dict, ids: Any, expand: str = "none") -> list[dict]:
    """The enabled video clips to match: those in ids, or every clip of their files or cameras."""
    if not isinstance(ids, list) or not ids:
        raise AppError("overlays 必須是上層片段 id 清單")
    if expand not in EXPANDS:
        raise AppError(f"expand 只能是 {'、'.join(EXPANDS)}")
    pool = video_overlays(project)
    chosen = [o for o in pool if o["id"] in {str(i) for i in ids}]
    if not chosen:
        raise AppError("選取的片段裡沒有啟用中的上層影片片段", 404)
    if expand == "file":
        roots = {root_item(project, o["mediaId"]).get("id") for o in chosen}
        chosen = [o for o in pool if root_item(project, o["mediaId"]).get("id") in roots]
    elif expand == "camera":
        cams = {cam_label(item_name(root_item(project, o["mediaId"]))) for o in chosen}
        chosen = [o for o in pool if cam_label(item_name(root_item(project, o["mediaId"]))) in cams]
    return sorted(chosen, key=lambda o: o["start"])


def clean_options(payload: dict) -> dict:
    mask = payload.get("mask") or "neutral"
    if mask not in MASKS:
        raise AppError("mask 只能是 neutral 或 mid")
    return {"mask": mask, "sat": payload.get("sat", True) is not False, "refitHand": bool(payload.get("refitHand"))}


# ---------------------------------------------------------------- frames
def grab(ffmpeg: str, src: Path, t: float) -> Any:
    """One frame at W x H as float RGB 0..1 (Rec.709 matrix, as the preview shows it)."""
    np = _np()
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(src),
         "-frames:v", "1", "-an", "-sn", "-vf", f"{AS_709},scale={W}:{H}:flags=area,format=rgb24",
         "-f", "rawvideo", "-"],
        capture_output=True, timeout=120, creationflags=NO_WINDOW)
    if proc.returncode != 0 or len(proc.stdout) < W * H * 3:
        raise AppError(f"讀不到畫面：{src.name} {t:.2f} 秒", 500)
    return np.frombuffer(proc.stdout[: W * H * 3], np.uint8).reshape(H, W, 3).astype(np.float32) / 255


def write_jpeg(ffmpeg: str, img: Any, path: Path, width: int = 960) -> None:
    np = _np()
    h, w = img.shape[:2]
    data = (np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8).tobytes()
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{w}x{h}", "-i", "-", "-frames:v", "1", "-vf", f"scale={width}:-2:flags=area", "-q:v", "4",
         str(path)],
        input=data, capture_output=True, timeout=60, creationflags=NO_WINDOW)
    if proc.returncode != 0:
        raise AppError(f"無法寫出比對圖：{proc.stderr.decode('utf-8', 'replace')[-200:]}", 500)


def report_dir(project_dir: Path, job_id: str) -> Path:
    if not job_id or not all(ch.isalnum() or ch in "-_" for ch in job_id):
        raise AppError("job 格式不正確")
    return project_dir / "media" / "cache" / "camcolor" / job_id


def prune(project_dir: Path, keep: str) -> None:
    """Remove all but the newest KEEP_RUNS reports (and never `keep`)."""
    base = project_dir / "media" / "cache" / "camcolor"
    if not base.is_dir():
        return
    runs = sorted((p for p in base.iterdir() if p.is_dir() and p.name != keep), key=lambda p: p.stat().st_mtime)
    for p in runs[: max(0, len(runs) - (KEEP_RUNS - 1))]:
        shutil.rmtree(p, ignore_errors=True)


def load_report(project_dir: Path, job_id: str) -> dict:
    path = report_dir(project_dir, job_id) / "report.json"
    if not path.is_file():
        raise AppError("找不到這次的色調比對報告（可能還沒跑完或已被清掉）", 404)
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- the match
def measure(project: dict, project_dir: Path, ffmpeg: str, clips_in: list[dict], opts: dict, out: Path,
            progress: Callable[[float, str], None], check: Callable[[], None]) -> dict:
    """Sample, fit and judge every clip; write pictures and report.json to out; return the report."""
    np = _np()
    rng = np.random.default_rng(0)
    mask_kind = opts["mask"]
    seq = build_sequence(project)
    out.mkdir(parents=True, exist_ok=True)

    def main_at(t: float) -> dict | None:
        return next((c for c in seq if c["start"] <= t < c["start"] + c["length"]), None)

    # 1. what to read: per clip, its samples (main shot under it at FRACS of its length)
    clips: list[dict] = []
    reads: dict[tuple[str, float], None] = {}
    for o in clips_in:
        root = root_item(project, o["mediaId"])
        rec = {"o": o, "file": root.get("id") or o["mediaId"], "name": _stem(item_name(root)),
               "cam": cam_label(item_name(root)), "samples": [], "why": None}
        src = source_file(project_dir, find_item(project, o["mediaId"]))
        for fr in FRACS:
            t = o["start"] + o["length"] * fr
            c = main_at(t)
            if not c or c["source"] != "video":
                continue
            if cam_label(item_name(root_item(project, c["take"]["id"]))) == rec["cam"]:
                rec["why"] = rec["why"] or "跟主機位是同一台攝影機"
                continue
            at = float(o.get("in") or 0) + (t - o["start"]) * overlay_speed(project, o)
            s = {"t": round(t, 3), "clipAt": (src, at), "mainAt": (source_file(project_dir, c["take"]),
                 c["in"] + (t - c["start"]) * c["speed"]), "mainGrade": c["shot"].get("grade")}
            rec["samples"].append(s)
            for k in ("clipAt", "mainAt"):
                reads[(str(s[k][0]), round(s[k][1], 3))] = None
        if not rec["samples"] and not rec["why"]:
            rec["why"] = "片段下面沒有主機位的影片鏡頭"
        clips.append(rec)

    # 2. read the frames, WORKERS at a time
    keys = list(reads)
    frames: dict[tuple[str, float], Any] = {}
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = {k: pool.submit(grab, ffmpeg, Path(k[0]), k[1]) for k in keys}
        for i, k in enumerate(keys):
            check()
            frames[k] = futures[k].result()
            if i % 4 == 0:
                progress(0.05 + 0.65 * i / max(1, len(keys)), f"讀取畫面 {i + 1}/{len(keys)}")
    for rec in clips:
        o = rec["o"]
        for s in rec["samples"]:
            s["raw"] = frames[(str(s["clipAt"][0]), round(s["clipAt"][1], 3))]
            main_raw = frames[(str(s["mainAt"][0]), round(s["mainAt"][1], 3))]
            s["main"] = grade_pixels(s["mainGrade"], main_raw)
            s["now"] = grade_pixels(o.get("grade"), s["raw"])
            s["detail"] = detail(s["raw"]) / max(detail(main_raw), 1e-3)
        ratios = [s["detail"] for s in rec["samples"]]
        rec["detail"] = round(float(np.median(ratios)), 2) if ratios else None
        rec["set"] = is_set(o.get("grade")) and not opts["refitHand"]
        rec["comparable"] = bool(ratios) and DETAIL_RANGE[0] <= rec["detail"] <= DETAIL_RANGE[1]
        if ratios and not rec["comparable"] and not rec["why"]:
            rec["why"] = (f"特寫或淺景深，跟主機位拍的不是同樣東西（細節比 {rec['detail']:.2f}）"
                          if rec["detail"] < DETAIL_RANGE[0] else f"主機位是特寫或淺景深（細節比 {rec['detail']:.2f}）")

    def picks(m: Any, raw: Any) -> Any:
        idx = np.flatnonzero(m.ravel())
        return raw.reshape(-1, 3)[rng.choice(idx, min(PIX, idx.size), replace=False)]

    def thin(rows: list) -> list:
        return [rows[i] for i in np.linspace(0, len(rows) - 1, FIT_ROWS).astype(int)] if len(rows) > FIT_ROWS else rows

    def wb_rows(recs: list[dict], param: Callable[[dict], tuple[float, float]], cmax: float) -> list[dict]:
        rows = []
        for rec in recs:
            for s in rec["samples"]:
                ma = surface(s["main"], mask_kind)
                mc = surface(grade_pixels(proposal(rec["o"].get("grade"), *param(rec)), s["raw"]), mask_kind, cmax)
                if ma.mean() >= COVER[mask_kind] and mc.mean() >= COVER[mask_kind]:
                    rows.append({"rec": rec, "pick": picks(mc, s["raw"]), "target": ab(s["main"][ma])})
        return rows

    def wb_err(p: Any, rows: list[dict], pull: tuple[float, float] | None = None) -> float:
        e = 0.0 if pull is None else 4 * (((p[0] - pull[0]) / 600) ** 2 + ((p[1] - pull[1]) / 20) ** 2) * len(rows)
        for r in rows:
            a, b = ab(grade_pixels(proposal(r["rec"]["o"].get("grade"), p[0], p[1]), r["pick"]))
            e += (a - r["target"][0]) ** 2 + (b - r["target"][1]) ** 2
        return e / len(rows)

    def wb_fit(rows: list[dict], x0: tuple[float, float], pull: tuple[float, float] | None = None) -> tuple[float, float]:
        # search in (temp / 100, tint) so one stopping rule fits both: 10 K and 0.1 of tint
        x = nelder_mead(lambda q: wb_err((q[0] * 100, q[1]), rows, pull),
                        [[x0[0] / 100, x0[1]], [x0[0] / 100 - 6, x0[1]], [x0[0] / 100, x0[1] + 10]],
                        xatol=0.1, fatol=0.005)
        return float(np.clip(x[0] * 100, 2500, 10000)), float(np.clip(x[1], -100, 100))

    # 3. fit per file
    files: dict[str, dict] = {}
    for rec in clips:
        files.setdefault(rec["file"], {"id": rec["file"], "name": rec["name"], "cam": rec["cam"], "recs": []})["recs"].append(rec)
    for n, f in enumerate(files.values()):
        check()
        progress(0.72 + 0.2 * n / max(1, len(files)), f"擬合 {f['name']}")
        fit_recs = [r for r in f["recs"] if r["comparable"] and not r["set"]]
        f["checkOnly"] = all(r["set"] for r in f["recs"])
        file_p, rows = (5000.0, 0.0), []
        for cmax in (() if f["checkOnly"] else (CMAX + 7, CMAX)):
            rows = wb_rows(fit_recs, lambda r: file_p, cmax)
            if not rows:
                break
            file_p = wb_fit(thin(rows), file_p)
        f["wbSamples"] = len(rows)
        f["value"] = (round(file_p[0]), round(file_p[1], 1)) if rows else None
        f["own"] = {}
        for rec in fit_recs:
            own = [r for r in rows if r["rec"] is rec]
            if own:
                f["own"][rec["o"]["id"]] = wb_fit(own, file_p, pull=file_p)
        f["rows"] = rows
    by_cam: dict[str, list[dict]] = {}
    for f in files.values():
        if f["value"]:
            by_cam.setdefault(f["cam"], []).append(f)
    for f in files.values():
        f["source"] = "fit" if f["value"] else None
        others = by_cam.get(f["cam"]) or []
        if not f["value"] and not f["checkOnly"] and others:
            f["value"] = (round(float(np.median([o["value"][0] for o in others]))),
                          round(float(np.median([o["value"][1] for o in others])), 1))
            f["source"] = "camera"
            f["from"] = [o["name"] for o in others]

    def grass_err(rows: list[dict], v: float) -> float:
        # the measure the report gives: grass chroma over the main camera's, on the grass the graded picture shows
        # (the mask moves with the saturation, as the eye's does), so the fit and the reported ratio agree
        err = 0.0
        for g in rows:
            x = grade_pixels(proposal(g["rec"]["o"].get("grade"), *param(g["rec"]), v), g["raw"])
            m = surface(x, "grass")
            if m.any():
                err += float(np.log(max(chroma(x[m]), 1e-3) / max(g["target"], 1e-3))) ** 2
            else:
                err += 4.0
        return err

    def param(rec: dict) -> tuple[float, float]:
        f = files[rec["file"]]
        return f["own"].get(rec["o"]["id"]) or f["value"] or (5000.0, 0.0)

    # 4. saturation on grass, one per file (comparable clips only)
    for f in files.values():
        f["sat"], f["grassSamples"] = 0.0, 0
        if not opts["sat"] or f["source"] != "fit":
            continue
        grass = []
        for rec in f["recs"]:
            if rec["set"] or not rec["comparable"]:
                continue
            for s in rec["samples"]:
                x = grade_pixels(proposal(rec["o"].get("grade"), *param(rec)), s["raw"])
                mg, ma = surface(x, "grass"), surface(s["main"], "grass")
                if mg.mean() >= COVER["grass"] and ma.mean() >= COVER["grass"]:
                    grass.append({"rec": rec, "raw": s["raw"][::2, ::2], "target": chroma(s["main"][ma])})
        f["grassSamples"] = len(grass)
        if grass:
            fit_g = thin(grass)
            f["sat"] = round(float(golden(lambda v: grass_err(fit_g, v), -0.6, 0.6, 0.01)), 2)
    for f in files.values():
        if f["source"] == "camera":
            f["sat"] = round(float(np.median([o["sat"] for o in by_cam[f["cam"]]])), 2)

    # 5. proposals, residuals on the same pixels before and after, pictures
    med = (lambda v: [round(float(x), 2) for x in np.median(np.array(v), 0)] if len(v) else None)
    report_files = []
    done = 0
    for f in files.values():
        d_now, d_new, c_now, c_new, out_clips = [], [], [], [], []
        for rec in f["recs"]:
            check()
            o = rec["o"]
            old = clean_grade(o.get("grade"))
            status, reason, new = _judge(rec, f, files, opts)
            if new is None and status in ("fit", "file", "camera"):
                new = proposal(old, *param(rec), f["sat"])
            cd_now, cd_new = [], []
            for s in rec["samples"]:
                s["new"] = grade_pixels(new, s["raw"]) if new else s["now"]
                m, ma = surface(s["new"], mask_kind), surface(s["main"], mask_kind)
                if m.mean() >= COVER[mask_kind] and ma.mean() >= COVER[mask_kind]:
                    ta, ca, na = ab(s["main"][ma]), ab(s["now"][m]), ab(s["new"][m])
                    cd_now.append([ca[0] - ta[0], ca[1] - ta[1]])
                    cd_new.append([na[0] - ta[0], na[1] - ta[1]])
                if rec["comparable"]:
                    mg, mga = surface(s["new"], "grass"), surface(s["main"], "grass")
                    if mg.mean() >= COVER["grass"] and mga.mean() >= COVER["grass"]:
                        ga = chroma(s["main"][mga])
                        c_now.append(chroma(s["now"][mg]) / ga)
                        c_new.append(chroma(s["new"][mg]) / ga)
            if rec["comparable"]:
                d_now += cd_now
                d_new += cd_new
            if not rec["comparable"]:
                cd_now, cd_new = [], []
            now_d, new_d = med(cd_now), med(cd_new)
            if status == "fit" and now_d and new_d and _norm(new_d) > _norm(now_d) + 0.5:
                status, reason, new = "skip", "擬合後殘差沒有變小", None
            offer = new is not None and status not in ("set", "skip")
            image = None
            if rec["samples"]:
                rows = [np.concatenate([s["now"], s["new"] if offer else s["now"], s["main"]], 1)
                        for s in rec["samples"]]
                image = f"{o['id']}.jpg"
                write_jpeg(ffmpeg, np.concatenate(rows, 0), out / image)
            done += 1
            progress(0.92 + 0.07 * done / max(1, len(clips)), f"比對圖 {done}/{len(clips)}")
            out_clips.append({
                "id": o["id"], "start": round(o["start"], 3), "length": round(o["length"], 3), "status": status,
                "label": STATUS_LABEL[status], "reason": reason, "check": status in ("fit", "file"),
                "detail": rec["detail"], "times": [s["t"] for s in rec["samples"]],
                "was": {"temp": old["temp"], "tint": old["tint"], "sat": old["wb"]["sat"]},
                "set": {"temp": new["temp"], "tint": new["tint"], "sat": new["wb"]["sat"]} if offer else None,
                "now": now_d, "after": med(cd_new) if offer else now_d, "image": image,
                "old": old, "grade": new if offer else None,
            })
        report_files.append({
            "id": f["id"], "name": f["name"], "camera": f["cam"], "checkOnly": f["checkOnly"], "source": f["source"],
            "from": f.get("from"), "temp": f["value"][0] if f["value"] else None,
            "tint": f["value"][1] if f["value"] else None, "sat": f["sat"],
            "samples": sum(len(r["samples"]) for r in f["recs"]), "wbSamples": f["wbSamples"],
            "grassSamples": f["grassSamples"], "now": med(d_now), "after": med(d_new),
            "grassNow": med([[x] for x in c_now])[0] if c_now else None,
            "grassAfter": med([[x] for x in c_new])[0] if c_new else None,
            "clips": out_clips,
        })
    report = {"version": 1, "options": opts, "mask": mask_kind, "tol": TOL, "files": report_files,
              "summary": _summary(report_files)}
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return report


def _norm(d: list[float]) -> float:
    return (d[0] ** 2 + d[1] ** 2) ** 0.5


def _judge(rec: dict, f: dict, files: dict, opts: dict) -> tuple[str, str | None, dict | None]:
    """(status, reason, grade to keep instead of a proposal) of one clip."""
    old = clean_grade(rec["o"].get("grade"))
    if rec["set"]:
        return "set", "色溫或色調已調過（手調或先前套用過），只量測不改；要重新擬合請勾「已調過的也重新擬合」", old
    if not rec["samples"]:
        return "skip", rec["why"], old
    if not f["value"]:
        why = rec["why"] or "兩機沒有同時拍到白色或灰色物體"
        return "skip", f"{why}；這個檔也沒有其他能直接比的段", old
    if f["source"] == "camera":
        return "camera", (f"這個檔沒有能直接比的段（{rec['why'] or '沒有白灰樣本'}），用同機位 "
                          f"{'、'.join(f['from'])} 的數值，未直接驗證"), None
    if rec["o"]["id"] in f["own"]:
        return "fit", None, None
    return "file", f"{rec['why'] or '兩機沒有同時拍到白色或灰色物體'}，用同檔其他段的數值", None


def _summary(files: list[dict]) -> dict:
    out: dict[str, int] = {k: 0 for k in STATUS_LABEL}
    for f in files:
        for c in f["clips"]:
            out[c["status"]] += 1
    out["clips"] = sum(len(f["clips"]) for f in files)
    out["checked"] = sum(1 for f in files for c in f["clips"] if c["check"])
    return out


# ---------------------------------------------------------------- apply
def apply_ops(project: dict, report: dict, ids: Any) -> tuple[list[dict], list[dict]]:
    """overlay.update ops for the ticked clips whose grade is still the one measured; (ops, skipped)."""
    if not isinstance(ids, list):
        raise AppError("ids 必須是上層片段 id 清單")
    clips = {c["id"]: c for f in report["files"] for c in f["clips"]}
    by_id = {o.get("id"): o for o in project.get("overlays") or []}
    ops, skipped = [], []
    for oid in dict.fromkeys(str(i) for i in ids):
        c, o = clips.get(oid), by_id.get(oid)
        if not c:
            skipped.append({"id": oid, "reason": "不在這次的比對報告裡"})
        elif not o:
            skipped.append({"id": oid, "reason": "片段已刪除"})
        elif not c.get("grade") or c["status"] == "set":
            skipped.append({"id": oid, "reason": "這段沒有建議值"})
        elif is_applied(project, c):
            skipped.append({"id": oid, "reason": "已經是建議值"})
        elif stale_reason(project, c):
            skipped.append({"id": oid, "reason": stale_reason(project, c)})
        else:
            ops.append({"op": "overlay.update", "id": oid, "patch": {"grade": c["grade"]}})
    return ops, skipped


def is_applied(project: dict, clip: dict) -> bool:
    """The clip already carries the suggested grade (applied from this report, or it was already there)."""
    o = next((x for x in project.get("overlays") or [] if x.get("id") == clip["id"]), None)
    return bool(o is not None and clip.get("grade") and clip["status"] != "set"
                and clean_grade(o.get("grade")) == clean_grade(clip["grade"]))


def stale_reason(project: dict, clip: dict) -> str | None:
    """Why a clip of a report can no longer be applied as measured (deleted, or its grade changed since)."""
    o = next((x for x in project.get("overlays") or [] if x.get("id") == clip["id"]), None)
    if o is None:
        return "片段已刪除"
    if clean_grade(o.get("grade")) != clip.get("old"):
        return "量測後調色又改過，請重新比對"
    return None


def public(report: dict, project: dict | None = None) -> dict:
    """The report without the full grades (what the dialog and the assistant read). With the project, a clip that
    already carries its suggestion gets "applied": true, and one whose grade changed otherwise after the
    measurement gets "stale" (the reason); neither is offered any more."""
    def clip(c: dict) -> dict:
        out = {k: v for k, v in c.items() if k not in ("old", "grade")}
        if project is None:
            return out
        if is_applied(project, c):
            return {**out, "applied": True, "check": False}
        why = stale_reason(project, c)
        return {**out, "stale": why, "check": False} if why else out
    return {**report, "files": [{**f, "clips": [clip(c) for c in f["clips"]]} for f in report["files"]]}
