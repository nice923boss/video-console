"""Render the edit sequence into one MP4, plus the plain-text exports (SRT captions, shot list CSV).

The whole edit is a single ffmpeg filtergraph: every clip is normalised to the project size and
frame rate, runs joined by transitions are chained with xfade, runs are concatenated, picture-in-picture
clips are overlaid track by track, captions and placeholder slates are burnt in through one ASS file,
and all audio is mixed with amix.
ffmpeg runs with the project folder as working directory so inputs are short relative paths.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
import shutil
import time
from fractions import Fraction
from pathlib import Path
from typing import Callable

from . import maskstickers, masktrack, originals
from .captions import ass_text as _ass_text
from .captions import ass_time as _ass_time
from .captions import caption_ass, shown_captions
from .compressor import dyn_job, ensure_dyn
from .cover import covered_spans, hidden_frames, uncovered
from .duck import duck_db, duck_expr, voice_spans
from .exportdir import file_ref, unique_path
from .framegrid import clip_frames, frame_at, frame_bounds, frame_rate, frames_per_second
from .grade import build_cube, clean_grade, is_neutral
from .keyframes import expr as kf_expr
from .keyframes import source_keys, take_keys
from .keyframes import steps as kf_steps
from .media import ALPHA_DECODERS, AS_709, TAGS_709, TO_709, Media, lut_filter
from .overlayshape import backdrop, framed, shape_overlay
from .personlayer import frames_on, person_fades, person_layer, retreat_frames, split_frames
from .sequence import VOICE_TRACK, XFADE_NAMES, audio_media, audio_track, build_sequence, overlay_speed, total_duration
from .transform import reframe_size, transform_filter
from .util import AppError, safe_filename
from .voiceclean import ensure_stems, mix_lines, shot_sound, stems_for

# Decoder threads per video input. ffmpeg opens every input when it starts and each decoder took a thread and a
# frame buffer per core: a hundred clips held tens of GB at once and the export ran paging. On a 539-input project
# (60 s of it) 2 threads cut the peak from 33 to 17 GB and the time from 220 to 196 s; 4 were no faster.
DECODE_THREADS = ["-threads", "2"]
# Seconds of an overlay clip a segment keeps before its first frame: its latest frame at or before that frame shows.
SKIP_MARGIN = 2.0

log = logging.getLogger("vc.export")

SLATE_COLOR = "0x15171a"
# The export works in BT.709 (QA-04): browsers and players read HD video without colour tags as BT.709, so
# that is how the preview shows video clips. Video sources are taken as BT.709 (AS_709) and every picture,
# slate and graded frame is converted to YUV with the BT.709 matrix (TO_709); the file is tagged to match (media.py).
CAPTION_FONT = "Microsoft JhengHei"
# Sound-only exports (for a voice actor or a podcast): the mix alone, without rendering the picture.
AUDIO_CODECS = {
    "wav": ["-c:a", "pcm_s16le"],
    "mp3": ["-c:a", "libmp3lame", "-b:a", "320k"],
}
# Loudness targets the mix can be brought to (EX-01), in LUFS: YouTube and streaming play back at -14, podcasts at -16.
LOUDNESS_TARGETS = (-14.0, -16.0)


def export_options(project: dict, settings_export: dict, overrides: dict | None) -> dict:
    """Merge app export defaults, project fades and per-job overrides into one option dict."""
    opts = {
        "quality": settings_export.get("quality", "high"),
        "encoder": "auto",
        "burnCaptions": bool(settings_export.get("burnCaptions", False)),
        "captionSize": int(settings_export.get("captionSize", 52)),
        "fadeIn": float(project["settings"].get("fadeIn") or 0.0),
        "fadeOut": float(project["settings"].get("fadeOut") or 0.0),
        "clipAudio": True,
        "fit": project["settings"].get("fit") or "contain",
        "format": "mp4",
        # A platform preset (YouTube, Reels...): the output size, scaled from the project size at the very end,
        # and a video bitrate cap in kbps. None and 0 keep the project size and the quality's own rate.
        "size": None,
        "maxrate": 0,
        # One of LOUDNESS_TARGETS to normalise the mix to; None (the default) leaves its level as mixed.
        "loudness": None,
        # 分段平行輸出 (segments.py): a timeline of two minutes or more renders as segments side by side.
        "segmented": bool(settings_export.get("segmented", True)),
    }
    for key, value in (overrides or {}).items():
        if key in opts and value is not None:
            opts[key] = value
    if opts["quality"] not in ("high", "standard", "compact", "draft"):
        opts["quality"] = "high"
    if opts["fit"] not in ("contain", "cover"):
        opts["fit"] = "contain"
    if opts["format"] not in ("mp4", *AUDIO_CODECS):
        opts["format"] = "mp4"
    opts["captionSize"] = max(16, min(160, int(opts["captionSize"])))
    opts["fadeIn"] = max(0.0, min(10.0, float(opts["fadeIn"])))
    opts["fadeOut"] = max(0.0, min(10.0, float(opts["fadeOut"])))
    if opts["size"]:
        try:
            sw, sh = (int(v) for v in opts["size"])
        except (TypeError, ValueError):
            raise AppError("輸出尺寸格式不正確") from None
        if not (16 <= sw <= 7680 and 16 <= sh <= 7680):
            raise AppError("輸出尺寸要在 16 到 7680 之間")
        opts["size"] = [sw // 2 * 2, sh // 2 * 2]
    else:
        opts["size"] = None
    opts["maxrate"] = max(0, min(200000, int(opts["maxrate"] or 0)))
    if opts["loudness"] is not None:
        try:
            opts["loudness"] = float(opts["loudness"])
        except (TypeError, ValueError):
            raise AppError("響度目標格式不正確") from None
        if opts["loudness"] not in LOUDNESS_TARGETS:
            raise AppError("響度目標只能是 -14 或 -16 LUFS")
    return opts


def native_size(project: dict, opts: dict) -> tuple[dict, dict]:
    """An output size of the project's own shape (EX-12) becomes the size the whole edit is laid out at, so a
    sharper source (an upscaled take) is fitted straight to it instead of to the smaller project size first.
    Positions are fractions of the frame and captions follow the frame height, so the layout stays the same.
    Another shape keeps the scale of the finished picture, where the fit choice adds bars or crops."""
    size = opts.get("size")
    s = project["settings"]
    if not size or abs(size[0] / size[1] - int(s["width"]) / int(s["height"])) > 0.01:
        return project, opts
    return {**project, "settings": {**s, "width": size[0], "height": size[1]}}, {**opts, "size": None}


# ---------------------------------------------------------------- ASS (captions + slates)
_ASS_ALIGN = {"bottom": 2, "middle": 5, "top": 8}


def build_ass(project: dict, clips: list[dict], opts: dict, width: int, height: int) -> str | None:
    """ASS script with burnt-in captions (optional) and slates for shots that have no picture."""
    play_y = 1080
    play_x = max(1, round(play_y * width / height))
    size = opts["captionSize"]
    events: list[str] = []
    # Slates use the shot numbers of the shot list (not the sequence position), so they match the app.
    numbers = {s["id"]: i for i, s in enumerate(project.get("shots") or [], start=1)}
    tracks = project.get("tracks") or {}
    covered = covered_spans(project)
    for n, clip in enumerate(clips, start=1):
        # A hidden picture track hides its slates too, as the preview does.
        if clip["source"] in ("video", "image") or tracks.get("videoHidden") or clip["shot"].get("pictureHidden"):
            continue
        name = (clip["shot"].get("name") or "").strip()
        number = numbers.get(clip["shot"]["id"], n)
        state = "畫面檔案遺失" if clip["source"] == "missing" else "尚未產生畫面"
        text = (
            "{\\fad(200,200)}" + _ass_text(f"#{number}\u3000{name}" if name else f"鏡頭 {number}")
            + "\\N{\\fs40\\alpha&H40&}" + _ass_text(state)
        )
        # Keep the slate text off the frames where a transition still shows the neighbouring clip
        # (cut transitions have duration 0).
        start = clip["start"] + (clips[n - 2]["transition"]["duration"] if n > 1 else 0.0)
        end = clip["start"] + clip["length"] - clip["transition"]["duration"]
        if end - start < 0.3:
            start, end = clip["start"], clip["start"] + clip["length"]
        # Not over upper-track clips that hide the whole frame (the ASS is burnt in above them).
        for a, b in uncovered(start, end, covered):
            if b - a >= 0.2:
                events.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Slate,,0,0,0,,{text}")
    burn: list[dict] = []
    if opts["burnCaptions"]:
        burn = [cap for cap in shown_captions(project)
                if (cap.get("text") or "").strip() and float(cap.get("end", 0)) > float(cap.get("start", 0))
                and not cap.get("disabled")]
    caption_styles, caption_events = caption_ass(project, burn, play_x, size)
    events += caption_events
    if not events:
        return None
    outline = max(2, round(size / 14))
    margin_v = round(play_y * 0.06)
    fmt = (
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding"
    )

    def style(name: str, fontsize: int, colour: str, align: int, bold: int = 1) -> str:
        return (
            f"Style: {name},{CAPTION_FONT},{fontsize},{colour},&H00FFFFFF,&H00000000,&H96000000,{bold},0,0,0,"
            f"100,100,0,0,1,{outline},1,{align},80,80,{margin_v},1"
        )

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_x}",
        f"PlayResY: {play_y}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        fmt,
        *caption_styles,
        style("Slate", 64, "&H00D9DEE3", _ASS_ALIGN["middle"], bold=0),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- filtergraph
def _fit_filter(fit: str, w: int, h: int, pad: str = "black") -> str:
    if fit == "cover":
        return f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}"
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={pad}"
    )


def chroma_key(chroma: dict) -> str:
    """ffmpeg chromakey for a cleaned colour key (opfields._chroma), shared by shots and upper-track clips."""
    return (f"chromakey=color=0x{chroma['color'][1:]}:similarity={float(chroma['similarity']):.3f}:"
            f"blend={float(chroma['blend']):.3f}")


MASK_BLUR = 0.04  # blur radius at strength 1, a fraction of the frame height (web/js/lib/masks.js matches)
MASK_BLOCK = 0.06  # mosaic block at strength 1, a fraction of the frame height


def _even(v: float) -> int:
    return int(round(v / 2)) * 2


def mask_box(m: dict, w: int, h: int) -> tuple[int, int, int, int]:
    """A mask's crop in frame pixels, (width, height, x, y), even for yuv420p and inside the frame."""
    cw, ch = max(4, _even(m["w"] * w)), max(4, _even(m["h"] * h))
    return cw, ch, min(_even(m["x"] * w), w - cw), min(_even(m["y"] * h), h - ch)


def _mask_chains(label: str, masks: list[dict], w: int, h: int, t_in: float = 0.0, speed: float = 1.0,
                 sticker: Callable[[dict, int, int], int | None] | None = None) -> list[str]:
    """Blur, mosaic, picture or text boxes (GR-12) over [label + "m"], a clip fitted to the frame, writing [label].
    A blur or mosaic box is cut out, blurred or pixelated, and laid back in place; a picture or text box lays the
    input sticker(mask, width, height) returns (its PNG, maskstickers.py) over the box at its opacity, or nothing
    when that gives None. Later boxes see the earlier ones. A tracked box (masktrack.py) moves along its path, read
    at take time t_in + t * speed."""
    chains = []
    cur = f"{label}m"
    for k, m in enumerate(masks):
        cw, ch, cx, cy = mask_box(m, w, h)
        track = m.get("track") or []
        if track:
            cx = masktrack.track_pos(cx, track, 1, w, w - cw, t_in, speed)
            cy = masktrack.track_pos(cy, track, 2, h, h - ch, t_in, speed)
        out = label if k == len(masks) - 1 else f"{label}m{k}"
        if m["mode"] in ("image", "text"):
            idx = sticker(m, cw, ch) if sticker else None
            if idx is None:
                chains.append(f"[{cur}]null[{out}]")
            else:
                chains.append(f"[{idx}:v]format=rgba,colorchannelmixer=aa={m['strength']:.3f},"
                              f"scale=out_color_matrix=bt709:out_range=tv,format=yuva420p[{label}f{k}]")
                chains.append(f"[{cur}][{label}f{k}]overlay={cx}:{cy}[{out}]")
            cur = out
            continue
        if m["mode"] == "mosaic":
            # Blocks of b pixels from the box's corner: averaged down, blown up square, cut back to the box.
            b = max(2, round(m["strength"] * h * MASK_BLOCK))
            sw, sh = -(-cw // b), -(-ch // b)
            fx = f"scale={sw}:{sh}:flags=area,scale={sw * b}:{sh * b}:flags=neighbor,crop={cw}:{ch}:0:0"
        else:
            # boxblur's chroma planes are half the box, and its radius may be at most half a plane.
            r = max(1, min(round(m["strength"] * h * MASK_BLUR), min(cw, ch) // 4))
            fx = f"boxblur={r}:2"
        chains.append(f"[{cur}]split[{label}b{k}][{label}c{k}]")
        chains.append(f"[{label}c{k}]crop={cw}:{ch}:{cx}:{cy},{fx}[{label}f{k}]")
        chains.append(f"[{label}b{k}][{label}f{k}]overlay={cx}:{cy}[{out}]")
        cur = out
    return chains


def prepare_clips(project: dict, project_dir: Path) -> list[dict]:
    """The sequence's clips, with clips whose picture file vanished marked as 'missing'."""
    clips = build_sequence(project)
    if not clips:
        raise AppError("序列裡沒有任何鏡頭可以輸出（請確認鏡頭有勾選「放入序列」）")
    for clip in clips:
        take = clip["take"]
        if clip["source"] != "empty" and not (take and (project_dir / take["file"]).is_file()):
            clip["source"] = "missing"
    return clips


def _plan_overlays(project: dict, project_dir: Path, label: str, total: float, opts: dict,
                   inputs: list[list[str]], graph: list[str], picture: bool = True,
                   window: tuple[int, int] | None = None,
                   persons: tuple[str, list[tuple[str, list[tuple[int, int]]]]] | None = None,
                   luts: dict[str, str] | None = None,
                   ) -> tuple[str, list[tuple[int, float, float, str, float]]]:
    """Lay the picture-in-picture clips over the picture, bottom track first (a higher track covers a lower
    one). Returns the new picture label and (input, start, length, volume expression, speed) for each clip whose
    sound plays. A video at speed s reads length * s seconds of its file from "in". Keyframed position, size, opacity and rotation follow the timeline time t (T in geq).
    With picture False only the clips whose sound plays are opened and nothing is laid over. With a window (first,
    end) output frame only the clips covering one of those frames are laid, and no sound is opened. luts maps an
    overlay id to the cube file of its own grade, applied to its source before it is keyed, sized and cropped, so it
    grades that clip alone."""
    w, h, fps = int(project["settings"]["width"]), int(project["settings"]["height"]), float(project["settings"]["fps"])
    all_media = project.get("media") or {}
    sounds: list[tuple[int, float, float, str, float]] = []
    for layer in project.get("layers") or []:
        for item in project.get("overlays") or []:
            media = all_media.get(item.get("mediaId") or "")
            if (item.get("layer") != layer.get("id") or not media or media.get("kind") not in ("image", "video")
                    or item.get("disabled")):
                continue
            item = framed(item, media, w, h)
            start = float(item.get("start") or 0.0)
            length = min(float(item.get("length") or 0.0), total - start)
            keyed = {k for kf in item.get("keyframes") or [] for k in kf if k != "t"}
            volume = float(item.get("volume", 1.0))
            speed = overlay_speed(project, item)
            # Hiding a track only hides its picture and muting only silences it, as in the preview.
            loud = (opts["clipAudio"] and media["kind"] == "video" and bool(media.get("hasAudio"))
                    and not layer.get("muted") and (volume > 0 or "volume" in keyed)) and not window
            if length <= 0.05 or (layer.get("hidden") and not loud) or not (project_dir / media["file"]).is_file():
                continue
            if not picture and not loud:
                continue
            if window and not (frame_at(start, fps) < window[1] and window[0] < frame_at(start + length, fps)):
                continue  # covers no frame of the segment
            still = media["kind"] == "image"
            # A video's picture comes from its camera original when the import kept one (originals.py), its sound
            # from the file, then a second input. Shown no wider than the frame and not keyed (the key wants the
            # file's own pixels), its restore may scale it down to cover the frame first.
            widest = max([float(item.get("w") or 0.35),
                          *(float(kf["w"]) for kf in item.get("keyframes") or [] if "w" in kf)])
            small = (w, h) if widest <= 1 and not (item.get("chroma") or {}).get("on") else None
            src, as_709 = (originals.picture_source(project_dir, media, small)
                           if picture and not still and not layer.get("hidden") else (media["file"], AS_709))
            span = [*DECODE_THREADS, "-ss", f"{float(item.get('in') or 0.0):.3f}", "-t", f"{length * speed:.3f}"]
            if still:
                # One frame, decoded once; loop() below repeats it (an image read with -loop 1 was decoded anew,
                # and every filter ran again, for each frame it covers).
                inputs.append(["-threads", "1", "-i", media["file"]])
            else:
                decoder = ALPHA_DECODERS.get(media.get("alphaCodec") or "")
                inputs.append([*span, *(["-c:v", decoder] if decoder else []), "-i", src])
            idx = len(inputs) - 1
            if loud:
                if src != media["file"]:
                    inputs.append([*span, "-i", media["file"]])
                sounds.append((len(inputs) - 1, start, length, kf_expr(item, "volume", "t", 0.0, 1.0), speed))
            if layer.get("hidden") or not picture:
                continue
            # The clip covers the frames from frame_at(start) to frame_at(end), the same frames the cuts below land
            # on; before and after them the overlay passes the picture through unchanged. Its first frame sits half
            # a frame before the first frame it covers: laid even a hair late, that frame would show the shot below.
            on, off = frame_bounds(start, start + length, fps)
            # A segment starting well inside the clip drops its earlier frames before the filters that cost per
            # frame, keeping a margin for the latest frame at or before the segment's first (overlay shows that).
            # It still decodes them: an -ss nearer the segment would no longer land on the same frames.
            seg_start = window[0] / frames_per_second(fps) if window else 0.0
            skip = seg_start - SKIP_MARGIN > on
            pts = "PTS-STARTPTS" if speed == 1 else f"(PTS-STARTPTS)/{speed:.4f}"
            chroma = item.get("chroma") or {}
            # Keyed on the clip's own pixels, before scaling blurs the edge of the colour.
            key = [chroma_key(chroma)] if chroma.get("on") else []
            # Its own grade first, on the file's pixels as a shot's (shot_luts), so the key sees the graded colour.
            if luts and item.get("id") in luts:
                # A still may be see-through (a PNG) and is graded once; a video only with alphaCodec (cover.py).
                key = [lut_filter(luts[item["id"]], alpha=still or bool(media.get("alphaCodec"))), *key]
            moving = bool(keyed & {"w", "rotation"})  # a size or a turn that changes from frame to frame
            fade_first, fade_last = [], []
            if "opacity" in keyed:
                op = kf_expr(item, "opacity", "T", start, 1.0)
                if moving:
                    # geq keeps the frame size it first saw, so it runs before a changing scale.
                    fade_first = ["format=rgba", f"geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='alpha(X,Y)*({op})'"]
                else:
                    # A fixed size: the fade runs on the sized picture, often a fraction of the file's pixels.
                    fade_last = [f"geq=lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':a='alpha(X,Y)*({op})'"]
            shape = shape_overlay(item, media, w, h, start, keyed)
            if shape:
                size = shape[0]
            elif "w" in keyed:
                size = [f"scale=w='max(2,2*trunc({w}*({kf_expr(item, 'w', 't', start, 0.35)})/2))':h=-2:"
                        "eval=frame:flags=lanczos", "setsar=1"]
            else:
                size = [f"scale={max(2, round(w * float(item.get('w') or 0.35) / 2) * 2)}:-2:flags=lanczos"]
            pad = backdrop(item, w, h)  # a shrunk 滿版 clip brings its own colour around it, laid at 0, 0
            opacity = float(item.get("opacity", 1.0))
            # As TO_709, keeping alpha. Only the opacity mixer needs packed RGBA: converting to it unasked cost a
            # full-frame pass per frame on every clip.
            mixer = ["format=rgba", f"colorchannelmixer=aa={opacity:.3f}"] if opacity < 1 and "opacity" not in keyed else []
            look = [*mixer, "scale=out_color_matrix=bt709:out_range=tv", "format=yuva420p"]
            if still:
                # The filters that give every frame the same picture run once, before loop() repeats it, as many
                # frames as -loop 1 -t length gave; what changes over time runs on each frame after it.
                rate = Fraction(frame_rate(fps))
                frames = max(1, math.ceil(float(f"{length:.3f}") * rate - 1e-6))
                timing = [f"loop=loop={frames - 1}:size=1:start=0", f"settb={1 / rate}", f"setpts=N+{on:.3f}/TB",
                          *([f"trim=start_pts={window[0] - 2}"] if skip else [])]
                once, each = (key, [*fade_first, *size, *pad, *look]) if moving else ([*key, *size, *pad, *look],
                                                                                         fade_last)
                # A scale keeps a pool of a thread per core to the end of the export; for one frame it only waits.
                once = [f"{f}:threads=1" if f.startswith("scale=") else f for f in once]
                chain = [*once, *timing, *each]
            else:
                # overlay takes the latest clip frame at or before each timeline frame, so a clip faster than the
                # timeline drops the rest after every filter ran on them. fps round=up keeps those same frames
                # (ceil(t * rate) <= n exactly when t <= n / rate) and drops the rest before the filters.
                chain = [f"setpts={pts}+{on:.3f}/TB", *([f"trim=start={seg_start - SKIP_MARGIN:.3f}"] if skip else []),
                         f"fps={frame_rate(fps)}:round=up", as_709, *key, *fade_first, *size, *pad, *look, *fade_last]
            if pad:
                x, y = 0, 0
            elif shape:
                x, y = shape[1], shape[2]
            elif keyed & {"x", "y"}:
                x = f"'{w}*({kf_expr(item, 'x', 't', start)})'"
                y = f"'{h}*({kf_expr(item, 'y', 't', start)})'"
            else:
                x, y = round(w * float(item.get("x") or 0.0)), round(h * float(item.get("y") or 0.0))
            graph.append(f"[{idx}:v]{','.join(chain)}[pip{idx}]")
            # Conformed like FCPX: every timeline frame in [start, end) shows the clip's latest frame, the last
            # held to the end (eof_action=pass let a 29.97 fps clip on 30 fps leave a frame of the picture below).
            graph.append(f"[{label}][pip{idx}]overlay=x={x}:y={y}:eof_action=repeat:"
                         f"enable='gte(t,{on:.3f})*lt(t,{off:.3f})'[pv{idx}]")
            label = f"pv{idx}"
        if persons and picture and layer.get("id") == persons[0]:
            # Keyed presenters over this track (plan_export), a later clip over the one it fades in over.
            for person, above in persons[1]:
                graph.append(f"[{label}][{person}]overlay=0:0:eof_action=pass:"
                             f"enable='{frames_on(above, frames_per_second(fps))}'[{person}o]")
                label = f"{person}o"
    return label, sounds


def active_adjustments(project: dict, total: float) -> list[tuple[float, float, dict]]:
    """(start, end, grade) of each adjustment layer that changes the picture, in timeline order.

    A keyframed grade becomes a run of short spans, each holding the grade at its middle (see kf_steps)."""
    if (project.get("tracks") or {}).get("adjustHidden"):
        return []
    out = []
    for item in project.get("adjustments") or []:
        start = float(item.get("start") or 0.0)
        end = min(start + float(item.get("length") or 0.0), total)
        if item.get("hidden") or end - start <= 0.01:
            continue
        for a, b, grade in kf_steps(item, "grade", start, end, float(project["settings"]["fps"])):
            grade = clean_grade(grade)
            if b - a > 0.001 and not is_neutral(grade):
                out.append((a, b, grade))
    return sorted(out, key=lambda span: span[0])


def adjust_fades(project: dict, total: float, fps: float) -> list[tuple[float, float, float, dict]]:
    """(start, on, off, item) of each adjustment layer that dims the picture under it (opacity below 1, or opacity
    keyframes), in timeline order; on and off are the frame bounds of its span (frame_bounds)."""
    if (project.get("tracks") or {}).get("adjustHidden"):
        return []
    out = []
    for item in project.get("adjustments") or []:
        start = float(item.get("start") or 0.0)
        end = min(start + float(item.get("length") or 0.0), total)
        if item.get("hidden") or end - start <= 0.01:
            continue
        if has_opacity_keys(item) or float(item.get("opacity", 1.0)) < 1:
            on, off = frame_bounds(start, end, fps)
            if off > on:
                out.append((start, on, off, item))
    return sorted(out, key=lambda x: x[0])


def adjust_fade_filter(item: dict, start: float, on: float, off: float) -> str:
    """geq scaling everything under an adjustment layer toward black by its opacity (keyframes in seconds into the
    layer; t and T are timeline seconds here), on the frames of the layer where it is below 1."""
    if has_opacity_keys(item):
        # A span from the layer's head or to its tail takes the layer's first or last frame with it.
        length = off - start
        spans = [(on if a <= 1e-6 else max(start + a, on), off if b >= length - 1e-6 else min(start + b, off))
                 for a, b in _fading_spans(item, length)]
        spans = [(a, b) for a, b in spans if b > a]
    else:
        spans = [(on, off)]
    op = kf_expr(item, "opacity", "T", start, 1.0)
    enable = "+".join(f"gte(t,{a - 0.0005:.4f})*lt(t,{b - 0.0005:.4f})" for a, b in spans) or "0"
    body = f"lum='16+(lum(X,Y)-16)*({op})':cb='128+(cb(X,Y)-128)*({op})':cr='128+(cr(X,Y)-128)*({op})'"
    return f"geq={body}:enable='{enable}'"


def shot_grades(clips: list[dict]) -> list[tuple[int, dict]]:
    """(clip index, grade) of each shown video or still clip whose own grade changes the picture (GR-01)."""
    out = []
    for i, clip in enumerate(clips):
        shot = clip["shot"]
        if (clip["source"] in ("video", "image") and not shot.get("disabled") and not shot.get("pictureHidden")
                and shot.get("grade")):
            grade = clean_grade(shot["grade"])
            if not is_neutral(grade):
                out.append((i, grade))
    return out


def overlay_grades(project: dict) -> list[tuple[str, dict]]:
    """(overlay id, grade) of each upper-track clip whose own grade changes its picture."""
    out = []
    for item in project.get("overlays") or []:
        if item.get("grade") and not item.get("disabled"):
            grade = clean_grade(item["grade"])
            if not is_neutral(grade):
                out.append((str(item["id"]), grade))
    return out


def _atempo(speed: float) -> str:
    """Filters (with a trailing comma) that play sound at speed without changing its pitch."""
    if abs(speed - 1) < 1e-6:
        return ""
    if speed < 0.5:  # one atempo goes no lower than half speed
        return f"atempo={math.sqrt(speed):.4f}," * 2
    return f"atempo={speed:.4f},"


def _dyn_job(project: dict, project_dir: Path, item: dict, speed: float) -> dict | None:
    """The 壓縮器 render of a clip's sound (compressor.py): its span at its speed, then the compressor."""
    return dyn_job(project, project_dir, item, speed, _atempo(speed))


def _dyn_file(project: dict, project_dir: Path, item: dict, speed: float) -> str | None:
    """That render's file once render() has made it, else None (the clip then plays without the compressor)."""
    job = _dyn_job(project, project_dir, item, speed)
    return job["file"] if job and (project_dir / job["file"]).is_file() else None


def _burn_captions(ass_rel: str, fps: float) -> str:
    """The ass filter on frames from the frame clock. It reads a frame's millisecond as (long long)(pts * tb * 1000), and
    on the 1/fps clock that product falls a hair short on some whole milliseconds (frame 111 at 30 fps reads 3699): a
    caption ending at 3.70 s stayed a frame longer. A clock of half the frames' smallest millisecond step, one tick late,
    reads every frame's floor exactly (checked to 10 hours at 24 to 60 fps); settb then rounds back to the frame clock."""
    rate = Fraction(frame_rate(fps))
    tick = 2000 * (Fraction(1000) / rate).denominator
    return f"settb=1/{tick},setpts=PTS+1,ass=filename={ass_rel},settb={1 / rate}"


def plan_export(project: dict, project_dir: Path, clips: list[dict], opts: dict, ass_rel: str | None = None,
                luts: list[tuple[float, float, str]] | None = None, shot_luts: dict[int, str] | None = None,
                overlay_luts: dict[str, str] | None = None, window: tuple[int, int] | None = None) -> dict:
    """Build ffmpeg inputs and the filtergraph text for already prepared clips.

    luts holds (start, end, cube file) per adjustment layer; each grades the picture with its upper
    tracks during its span, before captions are burnt in (after, when the project's gradeCaptions is on).
    shot_luts maps a clip index to the cube file of its shot's own grade, applied to that clip's source
    before it is fitted to the frame, so letterbox bars stay black. overlay_luts does the same for upper-track
    clips by overlay id (_plan_overlays).

    window (first, end) plans only those output frames, picture only, for one segment of a segmented export
    (segments.py): both ends fall where a run of clips joined by transitions starts (or the timeline ends), so the
    segment's clips are planned as in the whole graph and its frames come out the same."""
    total = total_duration(clips)
    w, h, fps = int(project["settings"]["width"]), int(project["settings"]["height"]), float(project["settings"]["fps"])
    inputs: list[list[str]] = []
    graph: list[str] = []
    video_index: dict[int, int] = {}
    frames, rate = clip_frames(clips, total, fps), frames_per_second(fps)
    all_media = project.get("media") or {}
    # Runs of clips joined by transitions become xfade chains; runs are then concatenated.
    runs = clip_runs(clips)
    if window:
        runs = [run for run in runs if window[0] <= frames[run[0]][0] < window[1]]
    shown = {i for run in runs for i in run}
    lift = person_layer(project)
    retreats = retreat_frames(project, lift, total) if lift else []
    persons: list[tuple[str, list[tuple[int, int]]]] = []  # (label, output frames it shows over the upper tracks)
    # Output frames an opaque full-frame upper-track clip paints over (in a segment, only the segment's: the clips
    # laid there cover all of them): the picture track's filters skip them below.
    covered = [(max(a, window[0]), min(b, window[1])) for a, b in hidden_frames(project, project_dir, total)
               if a < window[1] and window[0] < b] if window else hidden_frames(project, project_dir, total)

    fade_after: dict[int, str] = {}  # clip index: the opacity keyframes' filter on its finished frame
    for i, clip in enumerate(clips):
        if i not in shown:
            continue
        length = clip["length"]
        speed = float(clip.get("speed") or 1.0)
        disabled = bool(clip["shot"].get("disabled"))
        # A hidden picture is black too, but a video clip's sound still plays (the file stays its input).
        hidden = not disabled and bool(clip["shot"].get("pictureHidden"))
        n = frames[i][1] - frames[i][0]
        # The clip's own frames (k is output frame frames[i][0] + k) that no upper-track clip paints over.
        shown_k = [(a - frames[i][0], b - frames[i][0]) for a, b in uncovered(*frames[i], covered)]
        if (n > 0 and not shown_k and clip["source"] in ("video", "image") and not disabled
                and not (clip["shot"].get("chroma") or {}).get("on")):
            # Painted over from its first frame to its last: black frames take its place, its file not even
            # decoded for the picture. Its sound still plays from the file (_plan_audio). A keyed shot may lift its
            # person over the upper tracks (personlayer.py), so it keeps its picture.
            if not window and _clip_sounds(clip):
                inputs.append([*DECODE_THREADS, "-ss", f"{clip['in']:.3f}", "-t", f"{length * speed:.3f}",
                               "-i", clip["take"]["file"]])
                video_index[i] = len(inputs) - 1
            inputs.append(["-f", "lavfi", "-t", f"{length:.3f}", "-i", f"color=c=black:s={w}x{h}:r={frame_rate(fps)}"])
            graph.append(f"[{len(inputs) - 1}:v]setsar=1,fps={frame_rate(fps)},{TO_709},"
                         f"tpad=stop_mode=clone:stop_duration={length:.3f},trim=end_frame={n}[v{i}]")
            video_index.setdefault(i, len(inputs) - 1)
            continue
        visible = clip["source"] in ("video", "image") and not (disabled or hidden)
        # A reframed shot (二次構圖) is fitted larger than the frame, as far as its file has the detail, and its
        # transform crops that straight to the frame (transform.reframe_size).
        fw, fh = reframe_size(clip["shot"], clip["take"], opts["fit"], w, h) if visible else (w, h)
        src, as_709 = None, AS_709
        if disabled or (hidden and clip["source"] != "video"):
            # A disabled shot keeps its place on the timeline as black and silence.
            inputs.append(["-f", "lavfi", "-t", f"{length:.3f}", "-i", f"color=c=black:s={w}x{h}:r={frame_rate(fps)}"])
        elif clip["source"] == "video":
            # The picture from the camera original when the import kept one (originals.py); a hidden picture
            # only needs the file's sound.
            # fit (below) scales it to the frame (fw x fh) next, so its restore may scale it down to cover that first.
            src, as_709 = (clip["take"]["file"], AS_709) if hidden else originals.picture_source(project_dir,
                                                                                                    clip["take"],
                                                                                                    (fw, fh))
            inputs.append([*DECODE_THREADS, "-ss", f"{clip['in']:.3f}", "-t", f"{length * speed:.3f}", "-i", src])
        elif clip["source"] == "image":
            inputs.append(["-loop", "1", "-framerate", frame_rate(fps), "-t", f"{length:.3f}", "-i", clip["take"]["file"]])
        else:
            inputs.append(["-f", "lavfi", "-t", f"{length:.3f}", "-i", f"color=c={SLATE_COLOR}:s={w}x{h}:r={frame_rate(fps)}"])
        idx = len(inputs) - 1
        video_index[i] = idx
        if src and src != clip["take"]["file"] and not window and _clip_sounds(clip):
            # Its sound, from the file: video_index is where _plan_audio reads a clip's sound.
            inputs.append([*DECODE_THREADS, "-ss", f"{clip['in']:.3f}", "-t", f"{length * speed:.3f}",
                           "-i", clip["take"]["file"]])
            video_index[i] = len(inputs) - 1
        # setpts must come before fps: after setpts the link has no constant rate and xfade rejects it.
        pts = "PTS-STARTPTS" if speed == 1 or disabled else f"(PTS-STARTPTS)/{speed:.4f}"
        lut = f"{lut_filter(shot_luts[i])}," if shot_luts and i in shot_luts else ""
        if clip["source"] == "video":
            lut = f"{as_709},{lut}"
        # Masks sit on the fitted frame, so a box drawn over the preview lands on the same pixels. Erase boxes draw
        # nothing: the shot plays a copy with them taken out (erase.py), or they wait for one (exportcheck eraseStale).
        masks = ([m for m in clip["shot"].get("masks") or [] if m.get("mode") != "erase"]
                 if clip["source"] in ("video", "image") and not (disabled or hidden) else [])

        def sticker(m: dict, cw: int, ch: int, length: float = length) -> int | None:
            rel = maskstickers.sticker(project_dir, m, all_media, cw, ch)
            if rel is None:
                return None
            inputs.append(["-loop", "1", "-framerate", frame_rate(fps), "-t", f"{length:.3f}", "-i", rel])
            return len(inputs) - 1

        black = "drawbox=c=black:t=fill," if hidden and clip["source"] == "video" else ""
        # Opacity, move, scale, rotate, trim and distort (ED-30) work on the fitted, masked frame, so the boxes move
        # with the picture, as the preview's matrix3d carries them.
        # A keyed shot (green screen) loses its key colour after it is fitted and masked; what it leaves open,
        # including the bars of a contained fit, which are padded in the key colour, shows its backdrop picture
        # (or black). The transform then moves the keyed person alone, over a backdrop that stays put.
        chroma = clip["shot"].get("chroma") or {}
        keyed = visible and bool(chroma.get("on"))
        # An unkeyed shot with a backdrop that its transform crops, shrinks or moves goes the same way, unkeyed:
        # what the transform leaves uncovered shows the backdrop instead of black (a boxed lecturer cut out of an
        # old recording, set beside new slides on the course backdrop).
        # Opacity keyframes (淡入、淡出) replace the transform's opacity: they scale the finished frame toward black
        # below (or a backed shot's alpha), frame by frame.
        fading = visible and has_opacity_keys(clip["shot"])
        shot_t = picture_transform(clip["shot"])
        backed = keyed or (visible and bool(clip["shot"].get("backdrop"))
                           and (fading or bool(transform_filter(shot_t, w, h))))
        tf = transform_filter(shot_t, w, h, alpha=backed, picture=(fw, fh)) if visible else ""
        # ED-32: a slowed shot set to 補幀 gets in-between frames by motion interpolation instead of repeated ones,
        # made on the fitted frame (output size, whatever the file's).
        smooth = (f"minterpolate=fps={frame_rate(fps)}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1,"
                  if visible and clip["source"] == "video" and speed < 1 and clip["shot"].get("smoothSlow") else "")
        fit = _fit_filter(opts['fit'], fw, fh, '0x' + chroma['color'][1:] if keyed else 'black')
        hold = f"tpad=stop_mode=clone:stop_duration={length:.3f},trim=end_frame={n}"
        base = (f"[{idx}:v]setpts={pts},{lut}{fit},"
                f"{black}setsar=1,{smooth}fps={frame_rate(fps)},{TO_709},{hold}")
        # Partly painted over: the clip's frames are counted out first (fps, as the timeline takes them), only the
        # ones that show (and the first and last, which fix where the clip starts and ends) go through its filters,
        # and each of them is held over the painted-over frames after it, so the clip still gives n frames. The
        # filters work frame by frame and masks follow the frame time, so the frames that show come out the same.
        # A keyed or backed shot may show over the upper tracks, and interpolation reads its neighbours: not those.
        thin = (clip["source"] in ("video", "image") and not disabled and not backed and not smooth
                and sum(b - a for a, b in shown_k) < n)
        if thin:
            keep = [(a, b - 1) for a, b in shown_k]
            if keep[0][0] > 0:
                keep.insert(0, (0, 0))
            if keep[-1][1] < n - 1:
                keep.append((n - 1, n - 1))
            pick = "+".join(f"between(n,{a},{b})" for a, b in keep)
            base = (f"[{idx}:v]setpts={pts},fps={frame_rate(fps)},{hold},select='{pick}',{lut}{fit},"
                    f"{black}setsar=1,{TO_709}")
        if backed:
            graph.append(f"{base}[v{i}p{'m' if masks else ''}]")
            graph.extend(_mask_chains(f"v{i}p", masks, w, h, clip["in"], speed, sticker))
            key = f"{chroma_key(chroma)}," if keyed else ""
            alpha = f",{opacity_filter(clip['shot'], length, alpha=True)}" if fading else ""
            graph.append(f"[v{i}p]{key}format=yuva420p{f',{tf}' if tf else ''}{alpha}[v{i}k]")
            back = all_media.get(clip["shot"].get("backdrop") or "")
            if back and back.get("kind") == "image" and (project_dir / back["file"]).is_file():
                inputs.append(["-loop", "1", "-framerate", frame_rate(fps), "-t", f"{length:.3f}", "-i", back["file"]])
                fit_back = f"{_fit_filter('cover', w, h)},"
            else:
                inputs.append(["-f", "lavfi", "-t", f"{length:.3f}", "-i", f"color=c=black:s={w}x{h}:r={frame_rate(fps)}"])
                fit_back = ""
            back_chain = (f"[{len(inputs) - 1}:v]{fit_back}setsar=1,fps={frame_rate(fps)},{TO_709},"
                          f"tpad=stop_mode=clone:stop_duration={length:.3f},trim=end_frame={n}")
            # only a keyed person lifts over the upper tracks (personlayer.py); a boxed unkeyed shot stays put
            above, behind = split_frames(*frames[i], retreats) if lift and keyed else ([], [])
            if not above:
                graph.append(f"{back_chain}[v{i}b]")
                graph.append(f"[v{i}b][v{i}k]overlay=0:0,{TO_709}[v{i}]")
                continue
            # The person shows over the upper track tracks.personAbove names (personlayer.py): the picture track
            # keeps the backdrop alone, and the person, on the timeline's clock, goes over that track in
            # _plan_overlays. Where a 滿版 clip sends it back (behind) it stays over its backdrop here, never both.
            person = f"v{i}k"
            if behind:
                graph.append(f"[v{i}k]split[v{i}k1][v{i}k2]")
                graph.append(f"{back_chain}[v{i}b]")
                graph.append(f"[v{i}b][v{i}k1]overlay=0:0:enable='{frames_on(behind, rate, frames[i][0])}',"
                             f"{TO_709}[v{i}]")
                person = f"v{i}k2"
            else:
                graph.append(f"{back_chain}[v{i}]")
            fades = person_fades(clips, frames, i, rate)
            graph.append(f"[{person}]{fades}settb={1 / Fraction(frame_rate(fps))},setpts=N+{frames[i][0]}[pk{i}]")
            persons.append((f"pk{i}", above))
            continue
        if fading:
            fade_after[i] = opacity_filter(clip["shot"], length)
        out = f"v{i}s" if thin else f"v{i}"
        main = f"v{i}t" if tf and masks else out
        graph.append(f"{base}{f',{tf}' if tf and not masks else ''}[{main}{'m' if masks else ''}]")
        graph.extend(_mask_chains(main, masks, fw, fh, clip["in"], speed, sticker))
        if tf and masks:
            graph.append(f"[{main}]{tf}[{out}]")
        if thin:
            graph.append(f"[{out}]fps={frame_rate(fps)},{hold}[v{i}]")

    vl = {i: f"v{i}" for i in shown}  # each clip's finished picture
    for i, flt in fade_after.items():
        graph.append(f"[{vl[i]}]{flt}[v{i}f]")
        vl[i] = f"v{i}f"
    last = len(clips) - 1
    if clips and last in shown and clips[last].get("ending"):
        n_last = frames[last][1] - frames[last][0]
        vl[last] = _plan_ending(clips[last]["ending"], vl[last], last, n_last, rate, w, h, fps, inputs, graph)

    run_labels: list[str] = []
    for r, run in enumerate(runs):
        label = vl[run[0]]
        for i in run[1:]:
            trans = clips[i - 1]["transition"]
            out = f"x{i}"
            graph.append(
                f"[{label}][{vl[i]}]xfade=transition={XFADE_NAMES[trans['type']]}:duration={(frames[i - 1][1] - frames[i][0]) / rate:.4f}:"
                f"offset={(frames[i][0] - frames[run[0]][0]) / rate:.4f}[{out}]"
            )
            label = out
        run_labels.append(label)
    if len(run_labels) == 1:
        joined = run_labels[0]
    else:
        graph.append("".join(f"[{lb}]" for lb in run_labels) + f"concat=n={len(run_labels)}:v=1:a=0[vjoin]")
        joined = "vjoin"
    # The frames on the timeline's clock, frame N at exactly N / fps (a segment counts from its first frame), so
    # overlays, captions, grades and fades meet them there. concat hands on microseconds and sums its runs' rounded
    # lengths: a frame on a tenth of a second could read a millisecond early, and libass showed a caption ending
    # there a frame too long, and one starting there a frame late.
    graph.append(f"[{joined}]settb={1 / Fraction(frame_rate(fps))},setpts=N+{window[0] if window else 0}[vclock]")
    joined = "vclock"
    tracks = project.get("tracks") or {}
    if tracks.get("videoHidden"):
        graph.append(f"[{joined}]drawbox=c=black:t=fill[vhide]")
        joined = "vhide"
    joined, pip_sounds = _plan_overlays(project, project_dir, joined, total, opts, inputs, graph, window=window,
                                        persons=(lift, persons) if persons else None, luts=overlay_luts)
    graded_caps = bool(ass_rel and project["settings"].get("gradeCaptions"))
    if graded_caps:
        graph.append(f"[{joined}]{_burn_captions(ass_rel, fps)}[caps]")
        joined = "caps"
    for i, (start, end, rel) in enumerate(luts or []):
        on, off = frame_bounds(start, end, fps)
        if window and not (frame_at(start, fps) < window[1] and window[0] < frame_at(end, fps)):
            continue
        graph.append(f"[{joined}]{lut_filter(rel)}:enable='gte(t,{on:.3f})*lt(t,{off:.3f})'[adj{i}]")
        joined = f"adj{i}"
    for i, (start, on, off, item) in enumerate(adjust_fades(project, total, fps)):
        if window and not (frame_at(on, fps) < window[1] and window[0] < frame_at(off, fps)):
            continue
        graph.append(f"[{joined}]{adjust_fade_filter(item, start, on, off)}[adjo{i}]")
        joined = f"adjo{i}"

    post: list[str] = []
    if ass_rel and not graded_caps:
        post.append(_burn_captions(ass_rel, fps))
    if opts["fadeIn"] > 0:
        post.append(f"fade=t=in:st=0:d={opts['fadeIn']:.3f}")
    if opts["fadeOut"] > 0:
        post.append(f"fade=t=out:st={max(0.0, total - opts['fadeOut']):.3f}:d={opts['fadeOut']:.3f}")
    out_w, out_h = opts.get("size") or (w, h)
    if (out_w, out_h) != (w, h):
        post.append(f"{_fit_filter(opts['fit'], out_w, out_h)},setsar=1")
    post.append(TO_709)
    if window:
        post.append("setpts=PTS-STARTPTS")  # each segment file starts at 0; joined they line up again
    graph.append(f"[{joined}]{','.join(post)}[vout]")

    if not window:
        _plan_audio(project, project_dir, clips, opts, total, inputs, graph, video_index, pip_sounds)

    return {
        "clips": clips,
        "inputs": inputs,
        "graph": ";\n".join(graph),
        "total": total,
        "width": out_w,
        "height": out_h,
        "fps": fps,
        "window": window,
        "missing": sum(1 for c in clips if c["source"] == "missing"),
        "empty": sum(1 for c in clips if c["source"] == "empty"),
    }


def has_opacity_keys(shot: dict) -> bool:
    """Whether the shot's picture fades by keyframes (shot.keyframes with opacity)."""
    return any("opacity" in k for k in shot.get("keyframes") or [])


def picture_transform(shot: dict) -> dict | None:
    """The shot's transform as its filters apply it: opacity keyframes take the place of its fixed opacity."""
    t = shot.get("transform")
    return {**t, "opacity": 1.0} if t and has_opacity_keys(shot) else t


def _fading_spans(shot: dict, length: float) -> list[tuple[float, float]]:
    """Seconds into the clip where its keyed opacity is below 1, as merged (from, to) spans."""
    pts = [(float(k["t"]), float(k["opacity"])) for k in shot.get("keyframes") or [] if "opacity" in k]
    spans: list[tuple[float, float]] = []
    if pts[0][1] < 1:
        spans.append((0.0, pts[0][0]))
    spans += [(t0, t1) for (t0, v0), (t1, v1) in zip(pts, pts[1:]) if min(v0, v1) < 1]
    if pts[-1][1] < 1:
        spans.append((pts[-1][0], max(length, pts[-1][0])))
    merged: list[tuple[float, float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 1e-6:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def opacity_filter(shot: dict, length: float, alpha: bool = False) -> str:
    """geq scaling a clip's frame toward black by its opacity keyframes (T is seconds into the clip), as the
    preview's picture over its black slot; with alpha (a backed shot, yuva420p) it scales the alpha instead. It
    runs only on the frames where the opacity is below 1."""
    spans = _fading_spans(shot, length)
    if not spans:
        return "null"
    op = kf_expr(shot, "opacity", "T", 0.0, 1.0)
    enable = "+".join(f"between(t,{a - 0.0005:.4f},{b + 0.0005:.4f})" for a, b in spans)
    if alpha:
        body = f"lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':a='alpha(X,Y)*({op})'"
    else:
        body = f"lum='16+(lum(X,Y)-16)*({op})':cb='128+(cb(X,Y)-128)*({op})':cr='128+(cr(X,Y)-128)*({op})'"
    return f"geq={body}:enable='{enable}'"


def _plan_ending(ending: dict, label: str, i: int, n: int, rate: float, w: int, h: int, fps: float,
                 inputs: list[list[str]], graph: list[str]) -> str:
    """The last clip's transition, with no clip after it: its last frames go into black (white for 白色過場)
    over the transition's duration, the clip keeping its n frames. 交叉淡化 and 黑色過場 fade to black, 白色過場
    to white; 向左擦除 and 向左滑動 bring in black with xfade. Returns the new label of the clip's picture."""
    m = max(1, min(n, round(float(ending["duration"]) * rate)))
    st, d = (n - m) / rate, m / rate
    kind = ending["type"]
    if kind in ("crossfade", "fade_black", "fade_white"):
        color = "white" if kind == "fade_white" else "black"
        graph.append(f"[{label}]fade=t=out:st={st:.4f}:d={d:.4f}:color={color}[v{i}end]")
        return f"v{i}end"
    inputs.append(["-f", "lavfi", "-t", f"{d + 1:.3f}", "-i", f"color=c=black:s={w}x{h}:r={frame_rate(fps)}"])
    graph.append(f"[{len(inputs) - 1}:v]setsar=1,fps={frame_rate(fps)},{TO_709},trim=end_frame={m}[v{i}eb]")
    graph.append(f"[{label}][v{i}eb]xfade=transition={XFADE_NAMES[kind]}:duration={d:.4f}:offset={st:.4f},"
                 f"trim=end_frame={n}[v{i}end]")
    return f"v{i}end"


def clip_runs(clips: list[dict]) -> list[list[int]]:
    """The clip indices of each run of clips joined by transitions; a cut starts the next run."""
    runs: list[list[int]] = [[0]]
    for i in range(1, len(clips)):
        if clips[i - 1]["transition"]["type"] == "cut":
            runs.append([i])
        else:
            runs[-1].append(i)
    return runs


def _clip_sounds(clip: dict) -> bool:
    """Whether a picture clip's own sound goes into the mix (when clip audio is on and not muted)."""
    shot = clip["shot"]
    return (clip["source"] == "video" and bool(clip["take"].get("hasAudio")) and not shot.get("disabled")
            and not shot.get("audioDetached") and float(shot.get("volume", 1.0)) > 0)


def _file_input(inputs: list[list[str]], file: str) -> int:
    """The index of a whole-file input, added once: a sound placed many times (an effect on every badge) shares
    one input, which ffmpeg feeds to each filter that reads it. Separate copies made the command line too long
    for Windows (WinError 206)."""
    args = ["-i", file]
    if args in inputs:
        return inputs.index(args)
    inputs.append(args)
    return len(inputs) - 1


# 輸出聲道 (opfields.py AUDIO_FIELDS output): left / right put the clip's sound mixed to mono, (L+R)/2, on that side
# alone; mono puts that on both sides. The preview routes it the same way (audio-mix.js outputInto).
OUTPUT_PANS = {
    "left": "pan=stereo|c0=0.5*c0+0.5*c1|c1=0*c0",
    "right": "pan=stereo|c0=0*c0|c1=0.5*c0+0.5*c1",
    "mono": "pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1",
}


def output_pan(item: dict) -> str | None:
    """The pan filter of an audio clip's 輸出聲道, or None for stereo as it is."""
    return OUTPUT_PANS.get(item.get("output") or "")


def _plan_audio(project: dict, project_dir: Path, clips: list[dict], opts: dict, total: float,
                inputs: list[list[str]], graph: list[str], video_index: dict[int, int],
                pip_sounds: list[tuple[int, float, float, str, float]]) -> None:
    """Mix every sound of the sequence into [aout]; video_index maps a clip to its input."""
    tracks = project.get("tracks") or {}
    # Audio: clip sound from video takes plus the music/voice tracks, mixed without normalisation.
    # adelay/amix leave timestamps that later time-based filters (atrim, afade) misread, which made
    # the mix silent or endless; asetpts=N/SR/TB rebuilds them from the sample count.
    a_labels: list[str] = []
    fix_pts = "asetpts=N/SR/TB"
    aformat = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    if opts["clipAudio"] and not tracks.get("videoMuted"):
        for i, clip in enumerate(clips):
            if not _clip_sounds(clip):
                continue
            length = clip["length"]
            fade_in = clips[i - 1]["transition"]["duration"] if i > 0 else 0.0
            fade_in = max(0.03, min(fade_in, length / 2))
            fade_out = max(0.03, min(clip["transition"]["duration"], length / 2))
            if clip.get("ending"):  # the last shot's transition fades its sound out with its picture
                fade_out = max(0.03, min(clip["ending"]["duration"], length))
            ms = int(round(clip["start"] * 1000))
            gain = float(clip["shot"].get("volume", 1.0))
            gain_filter = f"volume={gain:.4f}," if gain != 1.0 else ""
            keys = source_keys(take_keys(clip["take"]), clip["in"], clip.get("speed") or 1.0, length)
            key_filter = f"volume='{kf_expr({'keyframes': keys}, 'volume', 't', 0.0, 1.0)}':eval=frame," if keys else ""
            # The shot's own 降噪 / 去回音 / one channel play its stems (voiceclean.py), as an audio clip's do.
            sound = shot_sound(clip)
            stems = stems_for(project, project_dir, sound)
            head = f"[{video_index[i]}:a]{aformat},"
            # With 壓縮器 on it plays its render instead, already at its speed (compressor.py).
            dyn = _dyn_file(project, project_dir, sound, clip.get("speed") or 1.0)
            if dyn:
                head = f"[{_file_input(inputs, dyn)}:a]{aformat},"
            elif stems:
                graph.extend(mix_lines(sound, f"{_file_input(inputs, stems['file'])}:a", f"vs{i}"))
                head = (f"[vs{i}]{aformat},atrim=start={clip['in'] - stems['from']:.3f}"
                        f":duration={length * (clip.get('speed') or 1.0):.3f},asetpts=PTS-STARTPTS,")
            # The fades set on the shot's sound, on top of the short ones every cut and transition gets.
            own_in = min(float(clip["shot"].get("fadeIn") or 0.0), length / 2)
            own_out = min(float(clip["shot"].get("fadeOut") or 0.0), length / 2)
            own_fades = ((f"afade=t=in:st=0:d={own_in:.3f}," if own_in > 0 else "")
                         + (f"afade=t=out:st={length - own_out:.3f}:d={own_out:.3f}," if own_out > 0 else ""))
            graph.append(
                f"{head}{gain_filter}{'' if dyn else _atempo(clip.get('speed') or 1.0)}atrim=duration={length:.3f},"
                f"asetpts=PTS-STARTPTS,{key_filter}{own_fades}"
                f"afade=t=in:st=0:d={fade_in:.3f},afade=t=out:st={length - fade_out:.3f}:d={fade_out:.3f},"
                f"adelay=delays={ms}:all=1,{fix_pts}[ca{i}]"
            )
            a_labels.append(f"ca{i}")
    for idx, start, length, volume, speed in pip_sounds:
        graph.append(
            f"[{idx}:a]{aformat},{_atempo(speed)}atrim=duration={length:.3f},asetpts=PTS-STARTPTS,volume='{volume}':eval=frame,"
            f"adelay=delays={int(round(start * 1000))}:all=1,{fix_pts}[pa{idx}]"
        )
        a_labels.append(f"pa{idx}")
    heard = opts["clipAudio"] and not tracks.get("videoMuted")
    spans = voice_spans(project, [(c["start"], c["start"] + c["length"]) for c in clips if heard and _clip_sounds(c)])
    bgm = set(tracks.get("bgmRows") or [])
    for k, track in enumerate(project.get("audio", [])):
        media = audio_media(project, track)
        # Voice lines are the audio clips made for a caption or dragged onto the voice rows; everything else is music.
        row_muted = tracks.get("voiceMuted" if audio_track(track) == VOICE_TRACK else "musicMuted")
        if track.get("muted") or row_muted or not media or not (project_dir / media["file"]).is_file():
            continue
        m_dur = float(media.get("duration") or 0.0)
        a_in = float(track.get("in") or 0.0)
        a_out = track.get("out")
        a_out = m_dur if a_out is None else min(float(a_out), m_dur or float(a_out))
        start = float(track.get("start") or 0.0)
        speed = float(track.get("speed") or 1.0)  # the detached sound of a sped shot
        length = min((a_out - a_in) / speed, total - start)
        if length <= 0.05:
            continue
        # A clip with 降噪 / 去回音 or one channel picked plays its stems (voiceclean.py), rendered before planning;
        # one with 壓縮器 on plays its render, made of those stems at its speed (compressor.py).
        dyn = _dyn_file(project, project_dir, track, speed)
        stems = None if dyn else stems_for(project, project_dir, track)
        idx = _file_input(inputs, dyn or (stems["file"] if stems else media["file"]))
        head = f"{idx}:a"
        if stems:
            graph.extend(mix_lines(track, head, f"vc{k}"))
            head = f"vc{k}"
        fi = min(float(track.get("fadeIn") or 0.0), length / 2)
        fo = min(float(track.get("fadeOut") or 0.0), length / 2)
        trim = (f"atrim=start=0:duration={length:.3f}" if dyn else
                f"atrim=start={a_in - (stems['from'] if stems else 0.0):.3f}:duration={length * speed:.3f}")
        chain = [aformat, trim, "asetpts=PTS-STARTPTS",
                 *([_atempo(speed).rstrip(",")] if _atempo(speed) and not dyn else []),
                 f"volume='{kf_expr(track, 'volume', 't', 0.0, 1.0)}':eval=frame"]
        duck = duck_expr(spans, start, length, duck_db(project["settings"])) if audio_track(track) in bgm else None
        if duck:
            chain.append(f"volume='{duck}':eval=frame")
        if fi > 0:
            chain.append(f"afade=t=in:st=0:d={fi:.3f}")
        if fo > 0:
            chain.append(f"afade=t=out:st={length - fo:.3f}:d={fo:.3f}")
        pan = output_pan(track)
        if pan:
            chain.append(pan)
        chain += [f"adelay=delays={int(round(start * 1000))}:all=1", fix_pts]
        graph.append(f"[{head}]{','.join(chain)}[ta{k}]")
        a_labels.append(f"ta{k}")

    # A bare apad never ends (the export then hangs); whole_dur pads to exactly the video length.
    a_post = [f"apad=whole_dur={total:.3f}", f"atrim=duration={total:.3f}"]
    if opts["fadeIn"] > 0:
        a_post.append(f"afade=t=in:st=0:d={opts['fadeIn']:.3f}")
    if opts["fadeOut"] > 0:
        a_post.append(f"afade=t=out:st={max(0.0, total - opts['fadeOut']):.3f}:d={opts['fadeOut']:.3f}")
    if not a_labels:
        inputs.append(["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=48000:cl=stereo"])
        graph.append(f"[{len(inputs) - 1}:a]{aformat},{','.join(a_post)}[aout]")
    elif len(a_labels) == 1:
        graph.append(f"[{a_labels[0]}]{','.join(a_post)}[aout]")
    else:
        mix = "".join(f"[{lb}]" for lb in a_labels)
        graph.append(
            f"{mix}amix=inputs={len(a_labels)}:normalize=0:duration=longest,{fix_pts},{','.join(a_post)}[aout]"
        )


def plan_audio_export(project: dict, project_dir: Path, clips: list[dict], opts: dict) -> dict:
    """plan_export without the picture: only the inputs whose sound is heard, mixed into [aout]."""
    total = total_duration(clips)
    inputs: list[list[str]] = []
    graph: list[str] = []
    video_index: dict[int, int] = {}
    for i, clip in enumerate(clips):
        if _clip_sounds(clip):
            speed = float(clip.get("speed") or 1.0)
            inputs.append(["-ss", f"{clip['in']:.3f}", "-t", f"{clip['length'] * speed:.3f}", "-i", clip["take"]["file"]])
            video_index[i] = len(inputs) - 1
    _, pip_sounds = _plan_overlays(project, project_dir, "", total, opts, inputs, graph, picture=False)
    _plan_audio(project, project_dir, clips, opts, total, inputs, graph, video_index, pip_sounds)
    return {
        "clips": clips,
        "inputs": inputs,
        "graph": ";\n".join(graph),
        "total": total,
        "width": 0,
        "height": 0,
        "fps": float(project["settings"]["fps"]),
        "missing": sum(1 for c in clips if c["source"] == "missing"),
        "empty": 0,
    }


def loudnorm_filter(target: float, measured: dict | None = None) -> str:
    """ffmpeg's loudnorm aiming at `target` LUFS under a -1 dBTP ceiling. Given the first pass's report it applies one
    fixed gain (linear), unless that gain would push the peaks over the ceiling; loudnorm then compresses instead."""
    f = f"loudnorm=I={target:g}:TP=-1:LRA=11"
    if measured:
        f += (f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
              f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
              f":offset={measured['target_offset']}:linear=true")
    return f


def measure_loudness(media: Media, plan: dict, project_dir: Path, script: Path, target: float,
                     on_progress: Callable[[float], None] | None = None,
                     cancelled: Callable[[], bool] | None = None) -> dict | None:
    """loudnorm's first pass (EX-01): the sound-only `plan` through loudnorm into nothing. Returns the report loudnorm
    logs (input_i, input_tp, input_lra, input_thresh, target_offset), or None for a mix too quiet to measure."""
    tail = [*media.filter_script_args(Path("media/cache") / script.name),
            "-map", "[aloud]", "-t", f"{plan['total']:.3f}", "-f", "null", "-"]
    graph = f"{plan['graph']};\n[aout]{loudnorm_filter(target)}:print_format=json[aloud]"
    args, graph = media.fit_inputs(plan["inputs"], graph, tail, project_dir, loglevel="info")
    script.write_text(graph, encoding="utf-8")
    text = media.run_progress(args + tail, plan["total"], on_progress, cancelled, cwd=project_dir, loglevel="info")
    try:
        report = json.loads(re.findall(r"\{[^{}]*\}", text)[-1])
        level = float(report["input_i"])  # "-inf" for silence
    except (IndexError, KeyError, ValueError):
        raise AppError("無法測量混音響度", 500, detail=text[-2000:]) from None
    return report if level > -70 else None


def export_filename(project: dict, ext: str = "mp4") -> str:
    # safe_filename keeps only the last path part, so slashes in a project name must go first.
    name = str(project.get("name") or "").replace("/", "_").replace("\\", "_")
    stem = safe_filename(name, "video", 60).replace(" ", "_")
    return f"{stem}_{time.strftime('%Y%m%d-%H%M%S')}.{ext}"


def video_codec_args(media: Media, project: dict, opts: dict, encoder: str) -> list[str]:
    """The picture's encoder options: the quality's rate, BT.709 tags, and the keyframe spacing review videos ask for."""
    args = [*media.encoder_args(encoder, opts["quality"], opts.get("maxrate") or 0), *TAGS_709]
    if opts.get("keyint"):  # seconds between keyframes (review videos)
        args += ["-g", str(max(1, round(float(project["settings"]["fps"]) * opts["keyint"])))]
    return args


def audio_bitrate(opts: dict) -> str:
    return "160k" if opts["quality"] == "compact" else "192k"


def render(
    media: Media,
    project: dict,
    project_dir: Path,
    opts: dict,
    encoder_pref: str = "auto",
    on_progress: Callable[[float], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    out_dir: Path | None = None,
) -> dict:
    """Render the project's sequence to <out_dir>/<name>_<time>.mp4 (default the project's exports/) and
    return file info. opts["format"] wav or mp3 renders only the sound."""
    media.require()
    project, opts = native_size(project, opts)
    fmt = opts.get("format", "mp4")
    sound_only = fmt in AUDIO_CODECS
    stamp = f"export-{int(time.time() * 1000)}"
    cache = project_dir / "media" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    ass_path = cache / f"{stamp}.ass"
    graph_path = cache / f"{stamp}.graph.txt"
    out_dir = out_dir or project_dir / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = unique_path(out_dir, export_filename(project, fmt))
    part = out_dir / f".{out_path.name}.part"
    work_path = cache / f"{stamp}.{fmt}"  # rendered here and moved to out_dir only once complete

    for item in project.get("audio") or []:  # the stems _plan_audio plays for 降噪 / 去回音 / one channel
        src = audio_media(project, item)
        if not item.get("muted") and src and (project_dir / src["file"]).is_file():
            ensure_stems(media, project, project_dir, item, cancelled)
    clips = prepare_clips(project, project_dir)
    if opts["clipAudio"] and not (project.get("tracks") or {}).get("videoMuted"):
        for clip in clips:  # the same for the shots' own sound
            if _clip_sounds(clip):
                ensure_stems(media, project, project_dir, shot_sound(clip), cancelled)
    # The 壓縮器 renders _plan_audio plays, made after the stems they are made of.
    for item in project.get("audio") or []:
        job = None if item.get("muted") else _dyn_job(project, project_dir, item, float(item.get("speed") or 1.0))
        if job:
            ensure_dyn(media, project_dir, job, cancelled)
    if opts["clipAudio"] and not (project.get("tracks") or {}).get("videoMuted"):
        for clip in clips:
            job = _dyn_job(project, project_dir, shot_sound(clip), clip.get("speed") or 1.0) if _clip_sounds(clip) else None
            if job:
                ensure_dyn(media, project_dir, job, cancelled)
    ass = None if sound_only else build_ass(project, clips, opts, int(project["settings"]["width"]),
                                            int(project["settings"]["height"]))
    if ass:
        ass_path.write_text(ass, encoding="utf-8")
    lut_paths: list[Path] = []
    luts: list[tuple[float, float, str]] = []
    for i, (start, end, grade) in enumerate([] if sound_only else active_adjustments(project, total_duration(clips))):
        lut_paths.append(cache / f"{stamp}-adj{i}.cube")
        lut_paths[-1].write_text(build_cube(grade), encoding="utf-8")
        luts.append((start, end, f"media/cache/{lut_paths[-1].name}"))
    shot_luts: dict[int, str] = {}
    for i, grade in [] if sound_only else shot_grades(clips):
        lut_paths.append(cache / f"{stamp}-shot{i}.cube")
        lut_paths[-1].write_text(build_cube(grade), encoding="utf-8")
        shot_luts[i] = f"media/cache/{lut_paths[-1].name}"
    overlay_luts: dict[str, str] = {}
    for k, (oid, grade) in enumerate([] if sound_only else overlay_grades(project)):
        lut_paths.append(cache / f"{stamp}-ov{k}.cube")
        lut_paths[-1].write_text(build_cube(grade), encoding="utf-8")
        overlay_luts[oid] = f"media/cache/{lut_paths[-1].name}"
    ass_rel = f"media/cache/{ass_path.name}" if ass else None
    plan = (plan_audio_export(project, project_dir, clips, opts) if sound_only
            else plan_export(project, project_dir, clips, opts, ass_rel, luts, shot_luts, overlay_luts))
    from .segments import JoinFailed, plan_segments, render_segments  # segments imports this module
    segs = None if sound_only else plan_segments(project, project_dir, clips, opts, ass_rel, luts, shot_luts,
                                                         overlay_luts)
    loud_path = cache / f"{stamp}.loudness.txt"
    report: dict | None = None  # loudnorm's first-pass report when the mix is normalised (EX-01)

    def tail_for(encoder: str) -> list[str]:
        """Everything after the inputs."""
        args = media.filter_script_args(Path("media/cache") / graph_path.name)
        a_out = "[aloud]" if report else "[aout]"
        if sound_only:
            return args + ["-map", a_out, "-t", f"{plan['total']:.3f}", *AUDIO_CODECS[fmt], "-ar", "48000",
                           str(work_path)]
        args += ["-map", "[vout]", "-map", a_out, "-t", f"{plan['total']:.3f}",
                 *video_codec_args(media, project, opts, encoder)]
        args += ["-c:a", "aac", "-b:a", audio_bitrate(opts), "-ar", "48000", "-movflags", "+faststart",
                 str(work_path)]
        return args

    def args_for(encoder: str) -> list[str]:
        return input_args + tail_for(encoder)

    encoder = AUDIO_CODECS[fmt][1] if sound_only else media.pick_encoder(encoder_pref)
    started = time.time()
    target = opts.get("loudness")
    progress = on_progress
    joined = False
    try:
        if segs:
            try:
                encoder, report = render_segments(media, project, project_dir, clips, opts, segs, encoder, work_path,
                                                  on_progress, cancelled, ass)
                joined = True
            except JoinFailed as exc:
                log.warning("Joining the segments failed (%s); exporting as one graph", exc)
        if not joined:
            graph = plan["graph"]
            if target is not None:
                # Measuring takes the first 30% of the progress bar, the render the rest.
                report = measure_loudness(media, plan if sound_only else plan_audio_export(project, project_dir, clips,
                                                                                          opts),
                                          project_dir, loud_path, target,
                                          on_progress and (lambda f: on_progress(f * 0.3)), cancelled)
                progress = on_progress and (lambda f: on_progress(0.3 + f * 0.7))
            if report:
                graph += f";\n[aout]{loudnorm_filter(target, report)},aresample=48000[aloud]"
            # libx264's options, which a failed hardware encoder retries with, are no longer than a hardware one's.
            input_args, graph = media.fit_inputs(plan["inputs"], graph, tail_for(encoder), project_dir)
            graph_path.write_text(graph, encoding="utf-8")
            try:
                media.run_progress(args_for(encoder), plan["total"], progress, cancelled, cwd=project_dir)
            except AppError as exc:
                if exc.status == 499 or encoder == "libx264" or sound_only:
                    raise
                log.warning("Export with %s failed (%s); retrying with libx264", encoder, exc.message)
                encoder = "libx264"
                media.run_progress(args_for(encoder), plan["total"], progress, cancelled, cwd=project_dir)
        shutil.move(work_path, part)  # out_dir may be on another drive, where a plain rename fails
        part.replace(out_path)
    finally:
        for tmp in (ass_path, graph_path, loud_path, work_path, part, *lut_paths):
            tmp.unlink(missing_ok=True)
    log.info("Exported %s in %.1fs with %s", out_path.name, time.time() - started, encoder)
    return {
        "file": file_ref(out_path, project_dir),
        "name": out_path.name,
        "duration": plan["total"],
        "size": out_path.stat().st_size,
        "encoder": encoder,
        "width": plan["width"],
        "height": plan["height"],
        "missing": plan["missing"],
        "empty": plan["empty"],
        "seconds": round(time.time() - started, 1),
        # measured None: the mix was too quiet to normalise; linear False: loudnorm had to compress to keep the peaks.
        "loudness": None if target is None else {
            "target": target,
            "measured": round(float(report["input_i"]), 1) if report else None,
            "linear": bool(report) and float(report["input_tp"]) + target - float(report["input_i"]) <= -1,
        },
    }


# ---------------------------------------------------------------- text exports
def _srt_time(t: float) -> str:
    ms = max(0, int(round(t * 1000)))
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def captions_srt(project: dict, track: str = "") -> str:
    """The captions as .srt; track "main" keeps the main 字幕 row only, a caption track id that row only."""
    rows = {t["id"] for t in project.get("captionTracks") or []}

    def on_track(c: dict) -> bool:
        row = c.get("track") if c.get("track") in rows else None
        return not track or row == (None if track == "main" else track)

    caps = sorted(
        (c for c in project.get("captions", []) if (c.get("text") or "").strip() and not c.get("disabled")
         and not c.get("title") and on_track(c)),
        key=lambda c: float(c.get("start", 0)),
    )
    blocks = []
    for n, cap in enumerate(caps, start=1):
        blocks.append(f"{n}\n{_srt_time(float(cap['start']))} --> {_srt_time(float(cap['end']))}\n{cap['text'].strip()}\n")
    return "\n".join(blocks)


def shots_csv(project: dict) -> str:
    clips = {c["shot"]["id"]: c for c in build_sequence(project)}
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["序號", "名稱", "放入序列", "開始秒數", "長度秒數", "畫面描述", "動態描述", "運鏡", "Seed",
                     "路由", "圖片 Take", "影片 Take", "轉場", "備註"])
    for n, shot in enumerate(project["shots"], start=1):
        clip = clips.get(shot["id"], {})
        writer.writerow([
            n,
            shot.get("name", ""),
            "是" if shot.get("inSequence", True) else "否",
            f"{clip.get('start', 0):.2f}" if shot.get("inSequence", True) else "",
            f"{clip.get('length', shot.get('duration', 0)):.2f}",
            shot.get("prompt", ""),
            shot.get("motion", ""),
            shot.get("camera", ""),
            shot.get("seed", ""),
            shot.get("route", ""),
            shot.get("activeImage") or "",
            shot.get("activeVideo") or "",
            (shot.get("transition") or {}).get("type", "cut"),
            shot.get("notes", ""),
        ])
    return "\ufeff" + buf.getvalue()
