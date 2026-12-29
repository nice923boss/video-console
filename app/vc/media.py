"""ffmpeg discovery plus the small media operations the app needs.

Everything shells out to ffmpeg (no ffprobe needed: stream info is parsed from `ffmpeg -i`).
"""
from __future__ import annotations

import array
import collections
import logging
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from . import spill
from .util import AppError

log = logging.getLogger("vc.media")

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
WEB_VIDEO_CODECS = {"h264", "vp8", "vp9", "av1"}
WEB_PIX_FMTS = {"yuv420p", "yuvj420p"}
# ffmpeg's own VP8/VP9 decoders drop the transparency a WebM carries beside the picture; libvpx keeps it.
ALPHA_DECODERS = {"vp8": "libvpx", "vp9": "libvpx-vp9"}
WAVE_RATE = 4000  # samples per second of the mono 16-bit audio the waveform envelope is computed from
# Envelope peaks per second: 10 ms each, so the timeline wave shows syllables at any zoom (a fixed 1000 a file
# left a 20-minute talk at one peak a second). takes.WAVE_SUFFIX names the files made at this rate.
WAVE_PEAKS_PER_SEC = 100
# Filmstrips of files longer than this decode only the keyframes: 8 tiles of a 12-minute 4K file are minutes
# apart, a keyframe is a few seconds from any of them, and decoding every frame took over 3 minutes (past the
# timeout, so the filmstrip was never made and the backfill tried again, at full CPU, on every launch).
STRIP_KEYFRAMES_AFTER = 60.0

QUALITY = {
    "high": {"crf": 18, "x264": "slow", "cq": 19, "nv": "p6", "abr": "192k"},
    "standard": {"crf": 21, "x264": "medium", "cq": 23, "nv": "p5", "abr": "160k"},
    # Small files for upload and hand-off, the common web-delivery x264 setting (HandBrake's Fast 1080p30:
    # RF 22, fast, Main, AAC 160k) made straight from the render instead of re-encoding a finished export.
    # NVENC at cq 26 lands on the same size and SSIM as x264 at RF 22 (measured on 10 s of 4K night-market
    # footage: 25.1 MB / 0.9756 against 24.3 MB / 0.9752), so the GPU encodes it too.
    "compact": {"crf": 22, "x264": "fast", "cq": 26, "nv": "p5", "abr": "160k", "profile": "main"},
    "draft": {"crf": 26, "x264": "veryfast", "cq": 28, "nv": "p2", "abr": "128k"},
}

# Colour (QA-04): browsers and players read HD video without colour tags as BT.709, so the app does too.
# Video read into pictures is taken as BT.709 (AS_709); pictures written as video use the BT.709 matrix
# (TO_709) and are tagged to match (TAGS_709). AS_709's scale converts to RGB itself when a later filter needs it
# (lut3d): ffmpeg may put its own conversion before setparams, reading an untagged file as BT.601.
AS_709 = "setparams=colorspace=bt709,scale=in_color_matrix=bt709"
TO_709 = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv"
TAGS_709 = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]


def lut_filter(cube: str, alpha: bool = False) -> str:
    """lut3d on planar 16-bit RGB: left to choose, ffmpeg fed it packed rgb24, which took about twice the CPU per
    frame (4K export measure) and rounded the picture to 8 bits on the way in. alpha keeps a see-through picture's
    alpha plane."""
    return f"format={'gbrap16le' if alpha else 'gbrp16le'},lut3d=file={cube}:interp=tetrahedral"


# Ken Burns presets: zoom, x, y expressions for zoompan; {e} is an eased 0..1 progress value.
KENBURNS = {
    "zoom_in": ("1+0.18*{e}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "zoom_out": ("1.18-0.18*{e}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "pan_left": ("1.15", "(iw-iw/zoom)*(1-{e})", "ih/2-(ih/zoom/2)"),
    "pan_right": ("1.15", "(iw-iw/zoom)*{e}", "ih/2-(ih/zoom/2)"),
    "pan_up": ("1.15", "iw/2-(iw/zoom/2)", "(ih-ih/zoom)*(1-{e})"),
    "pan_down": ("1.15", "iw/2-(iw/zoom/2)", "(ih-ih/zoom)*{e}"),
    "zoom_in_left": ("1+0.2*{e}", "(iw-iw/zoom)*0.15*(1-{e})", "ih/2-(ih/zoom/2)"),
    "zoom_in_right": ("1+0.2*{e}", "(iw-iw/zoom)*(0.85+0.15*{e})", "ih/2-(ih/zoom/2)"),
    "static": ("1", "0", "0"),
}
KENBURNS_LABELS = {
    "zoom_in": "緩慢推近",
    "zoom_out": "緩慢拉遠",
    "pan_left": "向左平移",
    "pan_right": "向右平移",
    "pan_up": "向上平移",
    "pan_down": "向下平移",
    "zoom_in_left": "推近並偏左",
    "zoom_in_right": "推近並偏右",
    "static": "靜止",
    "handheld": "模擬手持",
    "custom": "自訂起訖框",
}
# Where a custom move starts and ends when the job leaves a side out: the whole picture, then a gentle push in.
KENBURNS_FRAME_DEFAULTS = ({"x": 0.5, "y": 0.5, "zoom": 1.0}, {"x": 0.5, "y": 0.5, "zoom": 1.18})


def kenburns_custom(start: dict, end: dict) -> tuple[str, str, str]:
    """zoompan zoom, x, y for a move from one framing to another. A framing is {"x", "y", "zoom"}: the centre of the
    view as a share of the picture's width and height, and how far in (1 is the whole picture). The view is kept
    inside the picture, so a centre near an edge stops where the edge does."""
    z0, z1 = start["zoom"], end["zoom"]
    z = f"{z0:.5f}+({z1 - z0:.5f})*{{e}}"

    def axis(a: str, size: str) -> str:
        c0, c1 = start[a], end[a]
        return f"max(0,min({size}-{size}/zoom,({c0:.5f}+({c1 - c0:.5f})*{{e}})*{size}-{size}/zoom/2))"

    return z, axis("x", "iw"), axis("y", "ih")


# Handheld: the still is held at one framing (a shot size) while the view drifts and turns a little, as a camera in
# someone's hands does. Numbers are (default, low, high).
HANDHELD_NUMBERS: dict[str, tuple[float, float, float]] = {
    "amount": (1.0, 0.0, 5.0),    # how far the view sways, in percent of the frame's width (1 is 19 px at 1080p)
    "speed": (1.0, 0.1, 4.0),     # 1 is a calm hand: the slowest sway takes about five seconds there and back
    "rotation": (0.3, 0.0, 3.0),  # the most the view turns either way, in degrees
    "seed": (1, 0, 9999),         # which sway: two shots with different seeds never move alike
}
HANDHELD_FRAME_DEFAULT = {"x": 0.5, "y": 0.5, "zoom": 1.0}
HANDHELD_Y_SHARE = 0.6  # the up-and-down sway is this share of the side-to-side one, as a held camera's is
# Each wobble is a sum of sines at unrelated frequencies (Hz at speed 1) and weights that add up to 1, so it stays
# within -1..1 and never visibly repeats.
HANDHELD_WAVES = {"x": ((0.21, 0.6), (0.47, 0.28), (1.13, 0.12)),
                  "y": ((0.17, 0.6), (0.53, 0.28), (1.31, 0.12)),
                  "r": ((0.13, 0.7), (0.37, 0.3))}


def handheld_wobble(axis: str, seed: int, speed: float) -> str:
    """An expression of {t} (seconds) in -1..1: the axis's sines with phases and a few percent of frequency drawn
    from seed."""
    rng = random.Random(f"{seed}:{axis}")
    parts = []
    for freq, weight in HANDHELD_WAVES[axis]:
        f = freq * speed * rng.uniform(0.92, 1.08)
        parts.append(f"{weight:.4f}*sin({2 * math.pi * f:.6f}*{{t}}+{rng.uniform(0, 2 * math.pi):.5f})")
    return "+".join(parts)


def handheld_plan(frame: dict, shake: dict, width: int, height: int) -> dict:
    """Where a handheld view sits. `zoom` is the framing's, raised when needed so the turned, swaying view never
    reaches past the picture's edge (no black corners); the centre is pulled in from an edge for the same reason.
    `x`, `y` are the centre and `sx`, `sy` the most it sways, as shares of the picture; `r` the most it turns
    (radians)."""
    a = shake["amount"] / 100
    r = math.radians(shake["rotation"])
    ky = HANDHELD_Y_SHARE * width / height  # vertical sway as a share of the view's height, per unit of a
    # the turned view's reach either way, as a share of the picture at zoom 1
    ex = math.cos(r) + height / width * math.sin(r)
    ey = math.cos(r) + width / height * math.sin(r)
    need = max(ex + 2 * a, ey + 2 * a * ky)
    zoom = max(frame["zoom"], need + 0.002 if need > 1 else 1.0)
    sx, sy = a / zoom, a * ky / zoom

    def centre(c: float, reach: float, sway: float) -> float:
        return min(max(c, reach / (2 * zoom) + sway), 1 - reach / (2 * zoom) - sway)

    return {"zoom": zoom, "x": centre(frame["x"], ex, sx), "y": centre(frame["y"], ey, sy), "sx": sx, "sy": sy,
            "r": r}


def handheld_shake(values: dict | None) -> dict:
    """The handheld numbers with defaults for what values leaves out (the job validates the ranges)."""
    values = values or {}
    return {k: values[k] if values.get(k) is not None else default
            for k, (default, _low, _high) in HANDHELD_NUMBERS.items()}


def handheld_corners(handheld: dict, width: int, height: int, fps: int) -> list[str]:
    """perspective x0, y0 .. x3, y3 (sense=source) for a handheld move: the corners of the turned, swaying view on
    the picture (W x H, the filter's input), top left, top right, bottom left, bottom right. perspective samples
    between pixels, so a sway slower than a pixel a frame still moves smoothly (zoompan only steps whole pixels).
    handheld is {"frame": {x, y, zoom}, "amount", "speed", "rotation", "seed"}; the view keeps one size."""
    frame = handheld.get("frame") or HANDHELD_FRAME_DEFAULT
    shake = handheld_shake(handheld)
    hp = handheld_plan(frame, shake, width, height)
    seed, speed = int(shake["seed"]), shake["speed"]
    t = f"(in/{fps})"
    cx = f"(({hp['x']:.6f}+{hp['sx']:.7f}*({handheld_wobble('x', seed, speed)}))*W)".replace("{t}", t)
    cy = f"(({hp['y']:.6f}+{hp['sy']:.7f}*({handheld_wobble('y', seed, speed)}))*H)".replace("{t}", t)
    hw, hh = f"(W/{2 * hp['zoom']:.6f})", f"(H/{2 * hp['zoom']:.6f})"
    if hp["r"] > 0:
        a = f"({hp['r']:.7f}*({handheld_wobble('r', seed, speed)}))".replace("{t}", t)
        cos, sin = f"cos{a}", f"sin{a}"
    else:
        cos, sin = "1", "0"
    out = []
    for u, v in (("-", "-"), ("+", "-"), ("-", "+"), ("+", "+")):
        out.append(f"{cx}{u}{hw}*{cos}-({v}{hh})*{sin}")
        out.append(f"{cy}{u}{hw}*{sin}{v}{hh}*{cos}")
    return out


# Stabilize (libvidstab) settings a stabilized copy is rendered with; they are stored on the copy as
# source.settings. Numbers are (default, low, high); a copy made before settings existed used exactly the defaults.
STAB_NUMBERS: dict[str, tuple[float, float, float]] = {
    "shakiness": (5, 1, 10),       # detect: how shaky / how fast the camera moves (higher is slower to measure)
    "accuracy": (15, 1, 15),       # detect: never below shakiness
    "stepsize": (6, 1, 32),        # detect: search step in pixels
    "mincontrast": (0.25, 0, 1),   # detect: fields with less contrast are ignored
    "smoothing": (15, 0, 300),     # transform: frames each side averaged into the camera path (0: a fixed camera)
    "zoom": (0, -100, 100),        # transform: extra zoom in percent (negative zooms out)
    "zoomspeed": (0.25, 0, 5),     # transform: optzoom 2 only, the most it zooms per frame in percent
    "maxshift": (-1, -1, 500),     # transform: the most a frame may move in pixels (-1: no limit)
    "maxangle": (-1, -1, 3.14),    # transform: the most a frame may turn in radians (-1: no limit)
    "sharpen": (0.8, 0, 2),        # unsharp luma amount after the transform (0: none); chroma gets half
    "gyroSmooth": (0.5, 0.05, 1),  # engine "gyro" only: Gyroflow's smoothness (its own default is 0.5)
}
STAB_INTS = {"shakiness", "accuracy", "stepsize", "smoothing", "maxshift"}
STAB_CHOICES: dict[str, tuple] = {
    "optzoom": (1, (0, 1, 2)),     # 0: zoom only by `zoom`, 1: one zoom that hides every edge, 2: zoom follows the shake
    "crop": ("keep", ("keep", "black")),  # what fills the edges the shift uncovers: the previous frame, or black
    "optalgo": ("opt", ("opt", "gauss", "avg")),
    "interpol": ("bilinear", ("no", "linear", "bilinear", "bicubic")),
    # vidstab: ffmpeg's libvidstab follows the picture; gyro: Gyroflow follows the camera's own gyro data (gyro.py)
    "engine": ("vidstab", ("vidstab", "gyro")),
}
STAB_FLAGS = {"tripod": False, "relative": True}  # tripod: lock to the first frame, as if on a tripod
STAB_DEFAULTS: dict = {**{k: v[0] for k, v in STAB_NUMBERS.items()}, **{k: v[0] for k, v in STAB_CHOICES.items()},
                       **STAB_FLAGS}
GYRO_KEYS = {"engine", "gyroSmooth"}  # all that a gyro copy is made with; vidstab uses every other key


def clean_stab(raw: object) -> dict:
    """Every stabilize setting, filled from STAB_DEFAULTS and clamped. None means the defaults; an unknown key or
    a value that is not one of a choice's options is an error, so a typo does not quietly render with defaults."""
    if raw is None:
        return dict(STAB_DEFAULTS)
    if not isinstance(raw, dict):
        raise AppError("防抖設定 settings 要是物件")
    unknown = sorted(set(raw) - set(STAB_DEFAULTS))
    if unknown:
        raise AppError(f"防抖設定沒有 {', '.join(unknown)}；可用：{', '.join(STAB_DEFAULTS)}")
    out = dict(STAB_DEFAULTS)
    for key, value in raw.items():
        if value is None:
            continue
        if key in STAB_NUMBERS:
            _, low, high = STAB_NUMBERS[key]
            try:
                num = min(high, max(low, float(value)))
            except (TypeError, ValueError):
                raise AppError(f"防抖設定 {key} 要是數字") from None
            out[key] = int(round(num)) if key in STAB_INTS else round(num, 4)
        elif key in STAB_CHOICES:
            options = STAB_CHOICES[key][1]
            pick = int(value) if key == "optzoom" and isinstance(value, (int, float)) and not isinstance(value, bool) \
                else value
            if pick not in options:
                raise AppError(f"防抖設定 {key} 只能是 {' / '.join(str(o) for o in options)}")
            out[key] = pick
        else:
            out[key] = bool(value)
    out["accuracy"] = max(out["accuracy"], out["shakiness"])
    # The keys the other engine ignores go back to their defaults, so two copies made the same way compare equal.
    gyro = out["engine"] == "gyro"
    return {k: v if (k in GYRO_KEYS) == gyro or k == "engine" else STAB_DEFAULTS[k] for k, v in out.items()}


def stab_filters(settings: dict) -> tuple[str, str]:
    """The vidstabdetect and vidstabtransform (+ unsharp) filter strings for cleaned settings; the motion file is
    stab.trf in the working directory."""
    s = settings
    tripod = ":tripod=1" if s["tripod"] else ""
    detect = (f"vidstabdetect=shakiness={s['shakiness']}:accuracy={s['accuracy']}:stepsize={s['stepsize']}"
              f":mincontrast={s['mincontrast']:g}{tripod}:result=stab.trf")
    transform = (f"copy,vidstabtransform=input=stab.trf:smoothing={s['smoothing']}:optalgo={s['optalgo']}"
                 f":maxshift={s['maxshift']}:maxangle={s['maxangle']:g}:crop={s['crop']}"
                 f":relative={int(s['relative'])}:zoom={s['zoom']:g}:optzoom={s['optzoom']}"
                 f":zoomspeed={s['zoomspeed']:g}:interpol={s['interpol']}{tripod}")
    if s["sharpen"] > 0:
        transform += f",unsharp=5:5:{s['sharpen']:g}:3:3:{s['sharpen'] / 2:g}"
    return detect, transform


def find_ffmpeg(configured: str = "", tools_dir: Path | None = None) -> str | None:
    """Locate ffmpeg: configured path, PATH, the imageio-ffmpeg wheel, the copy the settings page installed into
    `tools_dir`, then common install spots."""
    candidates: list[str] = []
    if configured:
        candidates.append(configured)
    found = shutil.which("ffmpeg")
    if found:
        candidates.append(found)
    try:
        import imageio_ffmpeg  # type: ignore

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception as exc:  # noqa: BLE001 - optional dependency, any failure just means "not here"
        log.debug("imageio_ffmpeg unavailable: %s", exc)
    if tools_dir is not None:
        candidates.append(str(tools_dir / "ffmpeg" / "ffmpeg.exe"))
    local = os.environ.get("LOCALAPPDATA", "")
    candidates += [
        r"C:\ffmpeg\bin\ffmpeg.exe",
        os.path.join(local, "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
        os.path.expanduser(r"~\scoop\shims\ffmpeg.exe"),
        r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def image_size(path: Path) -> tuple[int, int] | None:
    """Read width/height from PNG, JPEG, WebP, GIF or BMP headers without decoding."""
    try:
        with open(path, "rb") as f:
            head = f.read(32)
            if head.startswith(b"\x89PNG\r\n\x1a\n"):
                w, h = struct.unpack(">II", head[16:24])
                return w, h
            if head[:6] in (b"GIF87a", b"GIF89a"):
                w, h = struct.unpack("<HH", head[6:10])
                return w, h
            if head[:2] == b"BM":
                w, h = struct.unpack("<ii", head[18:26])
                return w, abs(h)
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                data = head + f.read(16)
                chunk = data[12:16]
                if chunk == b"VP8 ":
                    w, h = struct.unpack("<HH", data[26:30])
                    return w & 0x3FFF, h & 0x3FFF
                if chunk == b"VP8L":
                    bits = int.from_bytes(data[21:25], "little")
                    return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
                if chunk == b"VP8X":
                    return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
                return None
            if head[:2] == b"\xff\xd8":
                f.seek(2)
                while True:
                    b = f.read(1)
                    while b and b != b"\xff":
                        b = f.read(1)
                    while b == b"\xff":
                        b = f.read(1)
                    if not b:
                        return None
                    marker = b[0]
                    if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                        continue
                    seg_len = struct.unpack(">H", f.read(2))[0]
                    if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        f.read(1)
                        h, w = struct.unpack(">HH", f.read(4))
                        return w, h
                    f.seek(seg_len - 2, 1)
    except (OSError, struct.error):
        return None
    return None


def parse_probe(text: str) -> dict:
    """Parse the stream summary ffmpeg prints for `-i file`."""
    info: dict = {
        "duration": None,
        "width": None,
        "height": None,
        "fps": None,
        "hasVideo": False,
        "hasAudio": False,
        "vcodec": None,
        "pixfmt": None,
        "acodec": None,
        "audioStreams": 0,
        "alpha": False,
        "range": None,
        "transfer": None,
    }
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        info["duration"] = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 3)
    for line in text.splitlines():
        if "Stream #" not in line:
            continue
        if "Video:" in line and not info["hasVideo"] and "attached pic" not in line:
            info["hasVideo"] = True
            mv = re.search(r"Video: ([^\s,]+)[^,]*, ([a-z0-9_]+)", line)
            if mv:
                info["vcodec"], info["pixfmt"] = mv.group(1), mv.group(2)
            # "yuv422p10le(pc, bt709/bt709/arib-std-b67, progressive)": range, then matrix/primaries/transfer
            # (one name when all three agree); logcolor.py reads the transfer
            mc = re.search(r"Video: [^,]*?, [a-z0-9_]+\(([^)]*)\)", line)
            for part in (mc.group(1).split(", ") if mc else []):
                if part in ("tv", "pc"):
                    info["range"] = part
                elif re.match(r"^[a-z0-9-]+(/[a-z0-9-]+/[a-z0-9-]+)?$", part) and part not in ("progressive", "tt",
                                                                                                "bb", "tb", "bt"):
                    info["transfer"] = part.split("/")[-1]
            md = re.search(r", (\d{2,5})x(\d{2,5})", line)
            if md:
                info["width"], info["height"] = int(md.group(1)), int(md.group(2))
            mf = re.search(r", (\d+(?:\.\d+)?) fps", line) or re.search(r", (\d+(?:\.\d+)?) tbr", line)
            if mf:
                info["fps"] = float(mf.group(1))
        elif "Audio:" in line:
            info["audioStreams"] += 1
            if not info["hasAudio"]:
                info["hasAudio"] = True
                ma = re.search(r"Audio: ([^\s,]+)", line)
                info["acodec"] = ma.group(1) if ma else None
    rot = re.search(r"rotation of (-?\d+(?:\.\d+)?) degrees", text)
    info["rotation"] = float(rot.group(1)) if rot else 0.0  # what ffmpeg prints; spill.py turns movie= by it
    if rot and info["width"] and abs(round(float(rot.group(1)))) % 180 == 90:
        info["width"], info["height"] = info["height"], info["width"]
    # A WebM tags a VP8/VP9 stream that carries a transparency plane with alpha_mode 1.
    info["alpha"] = info["vcodec"] in ALPHA_DECODERS and bool(re.search(r"^\s*alpha_mode\s*:\s*1\s*$", text, re.M))
    return info


def _strip_input(duration: float) -> list[str]:
    """Input options of a filmstrip run: keyframes only for a long file (STRIP_KEYFRAMES_AFTER); the video
    decoder only, so the waveform read in the same run still gets every audio frame."""
    return ["-skip_frame:v", "nokey"] if duration > STRIP_KEYFRAMES_AFTER else []


def _envelope(pcm: bytes, log_text: str) -> tuple[list[int], float, float]:
    """(peaks 0..100 at WAVE_PEAKS_PER_SEC a second, duration, level) from mono s16le audio at WAVE_RATE and
    ffmpeg's volumedetect log."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    n = len(samples)
    if n == 0:
        return [0] * 10, 0.0, 0.0
    per = WAVE_RATE // WAVE_PEAKS_PER_SEC
    peaks = []
    for i in range(0, n, per):
        chunk = samples[i : i + per]
        peaks.append(max(max(chunk), -min(chunk)))
    top = max(peaks) or 1
    m = re.search(r"max_volume:\s*(-?[\d.]+) dB", log_text)
    level = 10 ** (float(m.group(1)) / 20) if m else top / 32768
    return [round(p * 100 / top) for p in peaks], round(n / WAVE_RATE, 3), round(level, 4)


class Media:
    def __init__(self, exe: str | None):
        self.exe = exe
        self._encoders: dict[str, bool] = {}
        self._filters: set[str] | None = None
        self._hwaccels: set[str] | None = None
        self._lock = threading.Lock()
        self._version: str | None = None

    @property
    def available(self) -> bool:
        return bool(self.exe)

    def require(self) -> str:
        if not self.exe:
            raise AppError("找不到 ffmpeg：請到「設定 › 依賴元件」按「一鍵安裝」，或在「設定 › 影片輸出」指定 ffmpeg.exe", 503)
        return self.exe

    # ------------------------------------------------------------ process helpers
    def _base(self, loglevel: str = "error") -> list[str]:
        return [self.require(), "-hide_banner", "-nostdin", "-loglevel", loglevel, "-y"]

    def run(self, args: list[str], timeout: float = 600, cwd: str | Path | None = None) -> None:
        cmd = self._base() + args
        log.debug("ffmpeg %s", " ".join(args))
        try:
            proc = subprocess.run(
                cmd, capture_output=True, timeout=timeout, cwd=cwd, creationflags=NO_WINDOW
            )
        except subprocess.TimeoutExpired:
            raise AppError("ffmpeg 執行逾時", 500) from None
        if proc.returncode != 0:
            raise self._error(proc.stderr.decode("utf-8", "replace"))

    def run_progress(
        self,
        args: list[str],
        total: float,
        on_progress: Callable[[float], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        cwd: str | Path | None = None,
        timeout: float = 6 * 3600,
        stall: float = 180,
        loglevel: str = "error",
    ) -> str:
        """Run ffmpeg with `-progress pipe:1`, reporting 0..1 and honouring cancellation; returns the last
        lines ffmpeg logged (at `loglevel`, so "info" keeps a filter's closing report such as loudnorm's).

        A run whose output time stops advancing for `stall` seconds is killed (a stuck hardware
        encoder or filtergraph would otherwise block the queue forever).
        """
        cmd = self._base(loglevel) + ["-progress", "pipe:1", "-nostats"] + args
        log.debug("ffmpeg %s", " ".join(args))
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                cwd=cwd,
                creationflags=NO_WINDOW,
            )
        except OSError as exc:
            if getattr(exc, "winerror", None) != 206:
                raise
            log.error("ffmpeg command line too long: %d chars, %d inputs",
                      len(subprocess.list2cmdline(cmd)), args.count("-i"))
            raise AppError("ffmpeg 指令超過 Windows 的長度上限：時間軸上的片段太多，請合併或刪減部分片段後再試", 500) from None
        tail: collections.deque[str] = collections.deque(maxlen=40)

        def pump_stderr() -> None:
            assert proc.stderr is not None
            for raw in proc.stderr:
                tail.append(raw.decode("utf-8", "replace").rstrip())

        reader = threading.Thread(target=pump_stderr, daemon=True)
        reader.start()
        deadline = time.time() + timeout
        killed = ""
        last_sec = -1.0
        last_advance = time.time()

        def watchdog() -> None:
            nonlocal killed
            while proc.poll() is None:
                if cancelled and cancelled():
                    killed = "cancel"
                elif time.time() > deadline:
                    killed = "timeout"
                elif time.time() - last_advance > stall:
                    killed = "stall"
                if killed:
                    proc.kill()
                    return
                time.sleep(0.25)

        threading.Thread(target=watchdog, daemon=True).start()
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("ascii", "replace").strip()
            # out_time_ms is (despite its name) also microseconds; N/A appears before the first frame.
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    sec = int(line.split("=", 1)[1]) / 1_000_000
                except ValueError:
                    continue
                if sec > last_sec:
                    last_sec, last_advance = sec, time.time()
                    if on_progress and total > 0:
                        on_progress(max(0.0, min(1.0, sec / total)))
        proc.wait()
        reader.join(timeout=2)
        if killed == "cancel":
            raise AppError("已取消", 499)
        if killed == "timeout":
            raise AppError("ffmpeg 執行逾時", 500)
        if killed == "stall":
            log.warning("ffmpeg stalled at %.1fs: %s", last_sec, "\n".join(list(tail)[-10:]))
            raise AppError(f"ffmpeg 超過 {int(stall)} 秒沒有進度，已中止", 500, detail="\n".join(tail))
        if proc.returncode != 0:
            raise self._error("\n".join(tail))
        if on_progress:
            on_progress(1.0)
        return "\n".join(tail)

    @staticmethod
    def _error(stderr: str) -> AppError:
        lines = [ln for ln in stderr.strip().splitlines() if ln.strip()]
        last = lines[-1] if lines else "未知錯誤"
        log.warning("ffmpeg failed: %s", "\n".join(lines[-15:]))
        return AppError(f"ffmpeg 處理失敗：{last[:300]}", 500, detail="\n".join(lines[-15:]))

    # ------------------------------------------------------------ info
    def version(self) -> str:
        if self._version is None:
            if not self.exe:
                return ""
            try:
                out = subprocess.run(
                    [self.exe, "-hide_banner", "-version"], capture_output=True, timeout=20, creationflags=NO_WINDOW
                ).stdout.decode("utf-8", "replace")
                m = re.search(r"ffmpeg version (\S+)", out)
                self._version = m.group(1) if m else "unknown"
            except (OSError, subprocess.TimeoutExpired):
                self._version = "unknown"
        return self._version

    def major_version(self) -> int:
        m = re.match(r"n?(\d+)", self.version())
        return int(m.group(1)) if m else 0

    def fit_inputs(self, inputs: list[list[str]], graph: str, tail: list[str], cwd: Path,
                   loglevel: str = "error") -> tuple[list[str], str]:
        """The input args and filtergraph for run_progress(inputs + tail): when so many inputs would make the
        command line too long for Windows, some move into the graph (spill.py). cwd is where ffmpeg runs."""
        fixed = self._base(loglevel) + ["-progress", "pipe:1", "-nostats"] + tail
        return spill.fit_inputs(inputs, graph, fixed, lambda f: self.probe(Path(cwd) / f).get("rotation", 0.0))

    def filter_script_args(self, script: Path) -> list[str]:
        """Pass a long filtergraph through a file (keeps the command line short)."""
        if self.major_version() >= 7:
            return ["-/filter_complex", str(script)]
        return ["-filter_complex_script", str(script)]

    def probe(self, path: Path) -> dict:
        exe = self.require()
        try:
            proc = subprocess.run(
                [exe, "-hide_banner", "-nostdin", "-i", str(path)],
                capture_output=True,
                timeout=60,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise AppError("讀取媒體資訊逾時", 500) from None
        info = parse_probe(proc.stderr.decode("utf-8", "replace"))
        if not info["hasVideo"] and not info["hasAudio"]:
            raise AppError("無法讀取這個媒體檔（格式不支援或檔案損毀）", 415)
        return info

    def has_encoder(self, name: str) -> bool:
        with self._lock:
            if name in self._encoders:
                return self._encoders[name]
        ok = False
        if self.exe:
            try:
                proc = subprocess.run(
                    [self.exe, "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                     "color=c=black:s=320x240:d=0.2", "-frames:v", "3", "-c:v", name, "-f", "null", "-"],
                    capture_output=True,
                    timeout=30,
                    creationflags=NO_WINDOW,
                )
                ok = proc.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
        with self._lock:
            self._encoders[name] = ok
        log.info("Encoder %s %s", name, "available" if ok else "unavailable")
        return ok

    def has_filter(self, name: str) -> bool:
        """Whether this ffmpeg build has a filter (libvidstab's are left out of some builds)."""
        with self._lock:
            names = self._filters
        if names is None:
            names = set()
            if self.exe:
                try:
                    proc = subprocess.run([self.exe, "-hide_banner", "-nostdin", "-filters"], capture_output=True,
                                          timeout=30, creationflags=NO_WINDOW)
                    rows = (line.split() for line in proc.stdout.decode("utf-8", "replace").splitlines())
                    names = {row[1] for row in rows if len(row) > 2}
                except (OSError, subprocess.TimeoutExpired) as exc:
                    log.warning("Listing ffmpeg filters failed: %s", exc)
            with self._lock:
                self._filters = names
        return name in names

    def hw_decode(self) -> list[str]:
        """Input options that decode on the NVIDIA GPU (NVDEC) when this ffmpeg can, else []: offered only when
        h264_nvenc encodes, which shows the driver works. Frames come back to system memory, so the filters after
        it are unchanged; a stream NVDEC cannot take (H.264 4:2:2 10-bit) ffmpeg decodes in software by itself.
        On a 4K59.94 clip the shake reading went from about 11 CPU cores to 3."""
        with self._lock:
            known = self._hwaccels
        if known is None:
            known = set()
            if self.exe and self.has_encoder("h264_nvenc"):
                try:
                    proc = subprocess.run([self.exe, "-hide_banner", "-nostdin", "-hwaccels"], capture_output=True,
                                          timeout=30, creationflags=NO_WINDOW)
                    known = {line.strip() for line in proc.stdout.decode("utf-8", "replace").splitlines()[1:]}
                except (OSError, subprocess.TimeoutExpired) as exc:
                    log.warning("Listing ffmpeg hardware decoders failed: %s", exc)
            with self._lock:
                self._hwaccels = known
        return ["-hwaccel", "cuda"] if "cuda" in known else []

    def pick_encoder(self, preference: str = "auto") -> str:
        if preference not in ("auto", "", None):
            if preference == "libx264" or self.has_encoder(preference):
                return preference
            log.warning("Encoder %s unavailable, falling back", preference)
        for name in ("h264_nvenc", "h264_amf", "h264_qsv"):
            if self.has_encoder(name):
                return name
        return "libx264"

    @staticmethod
    def encoder_args(encoder: str, quality: str = "high", maxrate: int = 0) -> list[str]:
        """maxrate (kbps) caps the video bitrate: x264 and NVENC keep their quality target under the cap;
        AMF and Quick Sync have no capped constant-quality mode here, so they switch to VBR at that rate."""
        q = QUALITY.get(quality, QUALITY["high"])
        cap = ["-maxrate", f"{maxrate}k", "-bufsize", f"{maxrate * 2}k"] if maxrate else []
        if encoder == "h264_nvenc":
            return ["-c:v", "h264_nvenc", "-preset", q["nv"], "-tune", "hq", "-rc", "vbr", "-cq", str(q["cq"]),
                    "-b:v", "0", *cap, "-pix_fmt", "yuv420p", "-profile:v", q.get("profile", "high")]
        if encoder == "h264_amf":
            rate = ["-rc", "vbr_peak", "-b:v", f"{maxrate}k", *cap] if maxrate else [
                "-rc", "cqp", "-qp_i", str(q["cq"]), "-qp_p", str(q["cq"] + 2)]
            return ["-c:v", "h264_amf", "-quality", "quality", *rate, "-pix_fmt", "yuv420p"]
        if encoder == "h264_qsv":
            rate = ["-b:v", f"{maxrate}k", *cap] if maxrate else ["-global_quality", str(q["cq"])]
            return ["-c:v", "h264_qsv", *rate, "-pix_fmt", "nv12"]
        return ["-c:v", "libx264", "-preset", q["x264"], "-crf", str(q["crf"]), *cap, "-pix_fmt", "yuv420p",
                "-profile:v", q.get("profile", "high")]

    # ------------------------------------------------------------ operations
    def thumbnail(self, src: Path, dst: Path, width: int = 384, at: float | None = None) -> None:
        args: list[str] = []
        if at:
            args += ["-ss", f"{at:.3f}"]
        args += ["-i", str(src), "-frames:v", "1", "-an", "-sn",
                 "-vf", f"scale='min({width},iw)':-2:flags=lanczos", "-q:v", "4", str(dst)]
        self.run(args, timeout=120)

    def strip(self, src: Path, dst: Path, duration: float, count: int = 8) -> None:
        """Filmstrip sprite (count frames side by side) used for timeline thumbnails and scrubbing."""
        rate = max(0.01, count / max(0.1, duration))
        self.run([*_strip_input(duration), "-i", str(src), "-an", "-sn", "-vf",
                  f"fps={rate:.6f},scale=160:-2:flags=bilinear,tile={count}x1",
                  "-frames:v", "1", "-q:v", "5", str(dst)], timeout=180)

    def strip_and_waveform(self, src: Path, strip: Path, duration: float,
                           count: int = 8) -> tuple[list[int], float, float]:
        """strip() and waveform() of a video with sound as two outputs of one ffmpeg run, so the file is
        read once (GAPS #143). Returns what waveform() returns; the filmstrip is written to `strip`."""
        exe = self.require()
        rate = max(0.01, count / max(0.1, duration))
        try:
            proc = subprocess.run(
                [exe, "-hide_banner", "-nostdin", "-loglevel", "info", "-y", *_strip_input(duration), "-i", str(src),
                 "-map", "0:v:0", "-vf", f"fps={rate:.6f},scale=160:-2:flags=bilinear,tile={count}x1",
                 "-frames:v", "1", "-q:v", "5", str(strip),
                 "-map", "0:a:0", "-af", "volumedetect", "-ac", "1", "-ar", str(WAVE_RATE), "-f", "s16le", "-"],
                capture_output=True,
                timeout=300,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise AppError("分析影片縮圖與波形逾時", 500) from None
        if proc.returncode != 0 or not strip.is_file():
            raise self._error(proc.stderr.decode("utf-8", "replace"))
        return _envelope(proc.stdout, proc.stderr.decode("utf-8", "replace"))

    def waveform(self, src: Path) -> tuple[list[int], float, float]:
        """Peak envelope (0..100) for drawing audio clips; returns (peaks, duration, level). level is the
        file's loudest sample as a fraction of full scale, measured before the envelope is downmixed and
        resampled (which lowers peaks), so the timeline can mark where a clip's gain makes it clip."""
        exe = self.require()
        try:
            proc = subprocess.run(
                [exe, "-hide_banner", "-nostdin", "-loglevel", "info", "-i", str(src), "-vn", "-af", "volumedetect",
                 "-ac", "1", "-ar", str(WAVE_RATE), "-f", "s16le", "-"],
                capture_output=True,
                timeout=300,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise AppError("分析音訊波形逾時", 500) from None
        if proc.returncode != 0:
            raise self._error(proc.stderr.decode("utf-8", "replace"))
        return _envelope(proc.stdout, proc.stderr.decode("utf-8", "replace"))

    def pcm16(self, src: Path, rate: int = 16000) -> bytes:
        """The first audio stream as mono 16-bit little-endian samples at `rate` (chartimes.char_times)."""
        exe = self.require()
        try:
            proc = subprocess.run(
                [exe, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1",
                 "-ar", str(rate), "-f", "s16le", "-"],
                capture_output=True,
                timeout=300,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise AppError("分析配音逐字時間逾時", 500) from None
        if proc.returncode != 0:
            raise self._error(proc.stderr.decode("utf-8", "replace"))
        return proc.stdout

    def last_frame(self, src: Path, dst: Path) -> None:
        self.run(["-sseof", "-0.5", "-i", str(src), "-an", "-vf", AS_709, "-update", "1", str(dst)], timeout=120)
        if not dst.exists():
            self.run(["-i", str(src), "-an", "-vf", AS_709, "-update", "1", str(dst)], timeout=300)

    def frame_at(self, src: Path, at: float, dst: Path, decoder: str | None = None) -> None:
        """decoder: an ALPHA_DECODERS entry to keep a transparent WebM's alpha in the PNG."""
        self.run(["-ss", f"{max(0.0, at):.3f}", *(["-c:v", decoder] if decoder else []), "-i", str(src), "-frames:v", "1",
                  "-an", "-vf", AS_709, str(dst)], timeout=120)

    def rgb_frame(self, src: Path, at: float, width: int) -> bytes:
        """One frame `width` pixels wide as raw 8-bit RGB (rows of width * 3 bytes), for colour analysis."""
        exe = self.require()
        try:
            proc = subprocess.run(
                [exe, "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{max(0.0, at):.3f}", "-i", str(src),
                 "-frames:v", "1", "-an", "-sn", "-vf", f"{AS_709},scale={width}:-2:flags=area,format=rgb24",
                 "-f", "rawvideo", "-"],
                capture_output=True,
                timeout=120,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise AppError("讀取畫面逾時", 500) from None
        if proc.returncode != 0:
            raise self._error(proc.stderr.decode("utf-8", "replace"))
        return proc.stdout

    def kenburns(
        self,
        src: Path,
        dst: Path,
        width: int,
        height: int,
        fps: int,
        duration: float,
        preset: str,
        cancelled: Callable[[], bool] | None = None,
        on_progress: Callable[[float], None] | None = None,
        frames: tuple[dict, dict] | None = None,
        handheld: dict | None = None,
    ) -> None:
        """Animate a still with a slow zoom/pan (local camera move, no AI model needed). preset "custom" moves from
        frames[0] to frames[1] (kenburns_custom framings; KENBURNS_FRAME_DEFAULTS when None); "handheld" holds
        handheld["frame"] and sways by handheld's HANDHELD_NUMBERS (handheld_corners)."""
        count = max(2, round(duration * fps))
        if preset == "handheld":
            # the picture at twice the output, repeated, then the view cut out of it between pixels and brought down
            sw, sh = width * 2, height * 2
            corners = handheld_corners(handheld or {}, sw, sh, fps)
            names = ("x0", "y0", "x1", "y1", "x2", "y2", "x3", "y3")
            persp = ":".join(f"{k}='{v}'" for k, v in zip(names, corners))
            vf = (
                f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,crop={sw}:{sh},"
                f"loop=loop={count - 1}:size=1,setpts=N/({fps}*TB),"
                f"perspective={persp}:interpolation=cubic:eval=frame,"
                f"scale={width}:{height}:flags=lanczos,{TO_709}"
            )
            inputs = ["-framerate", str(fps), "-i", str(src)]
        else:
            if preset == "custom":
                z, x, y = kenburns_custom(*(frames or KENBURNS_FRAME_DEFAULTS))
            else:
                z, x, y = KENBURNS.get(preset, KENBURNS["zoom_in"])
            n1 = count - 1
            ease = f"(on/{n1})*(on/{n1})*(3-2*(on/{n1}))"
            z, x, y = (part.replace("{e}", ease) for part in (z, x, y))
            sw, sh = width * 3, height * 3
            vf = (
                f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,crop={sw}:{sh},"
                f"zoompan=z='{z}':x='{x}':y='{y}':d={count}:s={width}x{height}:fps={fps},{TO_709}"
            )
            inputs = ["-i", str(src)]
        args = [*inputs, "-vf", vf, "-frames:v", str(count), "-r", str(fps), "-an",
                *self.encoder_args("libx264", "high"), *TAGS_709, "-movflags", "+faststart", str(dst)]
        self.run_progress(args, count / fps, on_progress, cancelled, timeout=1800)

    def reverse(
        self,
        src: Path,
        dst: Path,
        duration: float,
        has_audio: bool,
        cancelled: Callable[[], bool] | None = None,
        on_progress: Callable[[float], None] | None = None,
        piece: float = 5.0,
    ) -> None:
        """Play a video backwards (sound too). The reverse filter holds every frame in memory, so the video is
        reversed a few seconds at a time and the pieces are joined last to first."""
        work = dst.parent
        count = max(1, math.ceil(duration / piece - 1e-6))
        names: list[str] = []
        for i in range(count):
            if cancelled and cancelled():
                raise AppError("已取消", 499)
            name = f"rev-{i:04d}.mp4"
            args = ["-ss", f"{i * piece:.3f}", "-t", f"{piece:.3f}", "-i", str(src), "-vf", "reverse",
                    *self.encoder_args("libx264", "high")]
            args += ["-af", "areverse", "-c:a", "aac", "-b:a", "192k"] if has_audio else ["-an"]
            self.run([*args, str(work / name)], timeout=1800)
            names.insert(0, name)
            if on_progress:
                on_progress((i + 1) / (count + 1))
        (work / "rev-list.txt").write_text("".join(f"file '{n}'\n" for n in names), encoding="utf-8")
        self.run(["-f", "concat", "-safe", "0", "-i", "rev-list.txt", "-c", "copy", "-movflags", "+faststart",
                  dst.name], timeout=1800, cwd=work)

    def stabilize(
        self,
        src: Path,
        dst: Path,
        start: float,
        length: float,
        has_audio: bool,
        cancelled: Callable[[], bool] | None = None,
        on_progress: Callable[[float], None] | None = None,
        settings: dict | None = None,
    ) -> float | None:
        """Steady [start, start + length) of a shaky video with libvidstab: a first pass measures the camera's
        shake, a second smooths it away and (by default) zooms in just enough to hide the moving edges; settings
        are the STAB_DEFAULTS keys (clean_stab). Returns how far the copy is zoomed in, in percent (None when the
        zoom follows the shake, optzoom 2, or could not be read). The motion file
        is named relative to dst's folder (the working directory), as filter options cannot take a Windows path.
        "copy" hands vidstabtransform a fresh frame every time: given a mix of writable and shared decoder frames
        it keeps reading a released buffer, and every second or so a frame from further on shows up."""
        if not self.has_filter("vidstabdetect") or not self.has_filter("vidstabtransform"):
            raise AppError("這個 ffmpeg 沒有防抖濾鏡（libvidstab）：請到「設定 › 影片輸出」指定含 libvidstab 的 ffmpeg.exe", 501)
        def part(base: float, share: float) -> Callable[[float], None] | None:
            return (lambda f: on_progress(base + f * share)) if on_progress else None

        s = clean_stab(settings)
        detect, transform = stab_filters(s)
        work = dst.parent
        hw = self.hw_decode()
        cut = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(src)]
        self.run_progress([*hw, *cut, "-vf", detect, "-an", "-f", "null", "-"], length, part(0.0, 0.35), cancelled,
                          cwd=work)
        zoom = float(s["zoom"]) if s["optzoom"] == 0 else None
        if s["optzoom"] == 1:
            info = self.probe(src)
            zoom = self.stab_zoom(work, transform, int(info.get("width") or 0), int(info.get("height") or 0))
        audio = ["-c:a", "aac", "-b:a", "192k"] if has_audio else ["-an"]
        # libvidstab has no GPU version and sets the pace either way; a hardware encoder takes the 4K encode off
        # the CPU (4K59.94: x264 slow kept 3.7 cores busy, NVENC 1.4, at about the import file's bitrate). A failed
        # one is retried with x264, decoding in software too.
        encoder = self.pick_encoder("auto")
        while True:
            args = [*(hw if encoder != "libx264" else []), *cut, "-vf", transform,
                    *self.encoder_args(encoder, "high"), *audio, "-movflags", "+faststart", dst.name]
            try:
                self.run_progress(args, length, part(0.35, 0.65), cancelled, cwd=work)
                return zoom
            except AppError as exc:
                if exc.status == 499 or encoder == "libx264":
                    raise
                log.warning("Stabilizing %s with %s failed (%s); retrying with libx264", src.name, encoder,
                            exc.message)
                dst.unlink(missing_ok=True)
                encoder = "libx264"

    def stab_zoom(self, work: Path, transform: str, width: int, height: int) -> float | None:
        """The zoom in percent vidstabtransform settles on for the motion file in work, at this picture size. It
        is worked out from the motion file alone and logged only at verbose ("Final zoom"), so a 0.1 s black
        clip of the same size reads it in well under a second. None (logged) when it cannot be read."""
        step = next(p for p in transform.split(",") if p.startswith("vidstabtransform="))
        if width <= 0 or height <= 0:
            log.warning("Stabilize zoom not read: picture size unknown")
            return None
        cmd = self._base("verbose") + ["-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r=30:d=0.1",
                                       "-vf", step, "-f", "null", "-"]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120, cwd=work, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            log.warning("Stabilize zoom not read: ffmpeg timed out")
            return None
        found = re.findall(r"Final zoom: (-?[\d.]+)", proc.stderr.decode("utf-8", "replace"))
        if proc.returncode != 0 or not found:
            log.warning("Stabilize zoom not read (ffmpeg exit %s)", proc.returncode)
            return None
        return round(float(found[-1]), 1)

    def to_web_video(self, src: Path, dst: Path, cancelled: Callable[[], bool] | None = None,
                     colour: str | None = None, on_progress: Callable[[float], None] | None = None,
                     size: tuple[int, int] | None = None) -> None:
        """Turn a video the browser cannot play into an H.264 MP4 it can. When only the container is the problem
        (a camera's MXF, a MOV or MKV holding 8-bit 4:2:0 H.264) the picture is copied as it is: fast, and the
        full resolution is kept. Otherwise (HEVC, ProRes, 10-bit, 4:2:2...), or when the copy fails, it is
        re-encoded. Of several audio tracks the loudest is kept: cameras record up to four mono channels, often
        with only one live microphone, and ffmpeg on its own would take the first.

        colour: a filter chain that ends in RGB (logcolor.video_filter) whose LUT file sits in dst's folder; the
        picture is then always re-encoded through it and converted to 4:2:0 BT.709.
        size: a preview copy (originals.py) at that size, always re-encoded at "standard" quality, since the
        export reads the camera original; a colour chain brings its own scaling (video_filter's size)."""
        info = self.probe(src)
        total = info["duration"] or 1.0
        audio = ["-c:a", "aac", "-b:a", "160k"] if info["hasAudio"] else ["-an"]
        picked = []
        if info["audioStreams"] > 1:
            picked = ["-map", "0:V:0", "-map", f"0:a:{self.loudest_audio(src, info['audioStreams'])}"]
        if colour is None and size is None and self.web_copyable(info):
            maps = picked or ["-map", "0:V:0", *(["-map", "0:a:0"] if info["hasAudio"] else [])]
            try:
                self.run_progress(["-i", str(src), *maps, "-c:v", "copy", *audio, "-movflags", "+faststart",
                                   str(dst)], total, None, cancelled, timeout=3600)
                return
            except AppError as exc:
                if exc.status == 499:
                    raise
                log.warning("Copying the picture of %s into MP4 failed, re-encoding: %s", src.name, exc.message)
                dst.unlink(missing_ok=True)
        vf, tags = (f"scale={size[0]}:{size[1]}:flags=bilinear" if size else "scale=trunc(iw/2)*2:trunc(ih/2)*2"), []
        if colour:
            vf, tags = f"{colour},{TO_709}", TAGS_709
        # A hardware encoder takes a 4K clip about twice as fast as x264 (the 10-bit decode and the LUT then set
        # the pace); it gets "high" when this file is what the edit and its export read. A failed one (no
        # driver, a frame too large for it) is retried with x264.
        encoder = self.pick_encoder("auto")
        while True:
            quality = "standard" if encoder == "libx264" or size else "high"
            args = ["-i", str(src), *picked, *self.encoder_args(encoder, quality), "-vf", vf, *tags, *audio,
                    "-movflags", "+faststart", dst.name]
            try:
                self.run_progress(args, total, on_progress, cancelled, cwd=dst.parent, timeout=6 * 3600)
                return
            except AppError as exc:
                if exc.status == 499 or encoder == "libx264":
                    raise
                log.warning("Transcoding %s with %s failed (%s); retrying with libx264", src.name, encoder,
                            exc.message)
                dst.unlink(missing_ok=True)
                encoder = "libx264"

    def extract_audio(self, src: Path, dst: Path, on_progress: Callable[[float], None] | None = None,
                      cancelled: Callable[[], bool] | None = None) -> None:
        """Write a video's sound as an AAC .m4a whose time 0 is the video's time 0: first_pts=0 pads a sound that
        starts after the picture, so it stays where it was heard. Of several audio tracks the loudest, as
        to_web_video keeps. Always re-encoded: a copy would carry the video's own start offsets along."""
        info = self.probe(src)
        if not info["hasAudio"]:
            raise AppError("這個影片沒有聲音軌，沒有加入音軌", 415)
        pick = self.loudest_audio(src, info["audioStreams"]) if info["audioStreams"] > 1 else 0
        self.run_progress(["-i", str(src), "-map", f"0:a:{pick}", "-vn", "-sn", "-dn", "-map_metadata", "-1",
                           "-af", "aresample=48000:first_pts=0", "-c:a", "aac", "-b:a", "256k",
                           "-movflags", "+faststart", str(dst)], info["duration"] or 1.0, on_progress, cancelled,
                          timeout=3600)

    def loudest_audio(self, src: Path, count: int, window: float = 30.0) -> int:
        """Which audio track (0-based among the audio streams) has the highest mean volume over the first `window`
        seconds; the first one when they tie or none can be measured."""
        exe = self.require()
        levels: list[float] = []
        for i in range(count):
            try:
                proc = subprocess.run(
                    [exe, "-hide_banner", "-nostdin", "-loglevel", "info", "-t", f"{window:g}", "-i", str(src),
                     "-map", f"0:a:{i}", "-af", "volumedetect", "-f", "null", "-"],
                    capture_output=True,
                    timeout=300,
                    creationflags=NO_WINDOW,
                )
            except subprocess.TimeoutExpired:
                raise AppError("分析音軌音量逾時", 500) from None
            m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", proc.stderr.decode("utf-8", "replace"))
            levels.append(float(m.group(1)) if m else -999.0)
        best = max(range(count), key=lambda i: levels[i]) if count else 0
        log.info("Audio tracks of %s, mean dB %s: keeping track %d", src.name, levels, best)
        return best

    @staticmethod
    def web_copyable(info: dict) -> bool:
        """The picture itself is one the browser plays, so only the container needs changing."""
        return (info.get("vcodec") or "") in WEB_VIDEO_CODECS and (info.get("pixfmt") or "yuv420p") in WEB_PIX_FMTS

    @staticmethod
    def web_playable(info: dict, path: Path) -> bool:
        return path.suffix.lower() in (".mp4", ".m4v", ".webm") and Media.web_copyable(info)
