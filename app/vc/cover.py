"""Where upper-track pictures hide the whole frame: no slate is burnt in under them, and the editor offers to
hide the picture of a shot they cover from end to end (its sound stays).

A clip hides the frame when it is an opaque picture (not a see-through title card, keyed, faded or keyframed)
that reaches every edge of the frame, on a shown track. The export (hidden_frames) holds a stricter count, pixel for
pixel, so it can skip the filters of the picture below.
"""
from __future__ import annotations

from pathlib import Path

from .framegrid import frame_at
from .overlayshape import backdrop, framed, full_fit
from .sequence import build_sequence

EDGE = 0.002  # fraction of the frame an edge may fall short and still count as reaching it
OPAQUE_STILLS = (".jpg", ".jpeg")  # stills that cannot be see-through
# Containers whose video the export decodes without alpha (a WebM keeps it only with alphaCodec, through libvpx);
# a MOV or MKV may carry ProRes 4444, PNG or QuickTime Animation with a see-through picture.
SOLID_VIDEOS = (".mp4", ".m4v", ".mxf", ".mts", ".m2ts", ".webm")


def _solid(item: dict, media: dict) -> bool:
    """An opaque picture as laid (already framed): not see-through, keyed or faded, and no keyframe moves, sizes,
    fades or turns it; not cropped or turned, which leaves corners open."""
    if media.get("kind") == "video":
        if media.get("alphaCodec"):
            return False
    elif media.get("kind") != "image" or not str(media.get("file") or "").lower().endswith(OPAQUE_STILLS):
        return False
    if (item.get("chroma") or {}).get("on") or float(item.get("opacity", 1.0)) < 1:
        return False
    if any(k in kf for kf in item.get("keyframes") or [] for k in ("x", "y", "w", "opacity", "rotation")):
        return False
    return not (item.get("crop") or float(item.get("rotation") or 0.0))


def _hides_frame(item: dict, media: dict | None, frame_aspect: float) -> bool:
    if not media or item.get("disabled"):
        return False
    item = framed(item, media, frame_aspect, 1.0)
    if not _solid(item, media):
        return False
    if item.get("full") and item.get("fullBg") and full_fit(item) < 1:  # shrunk, its colour fills the rest
        return True
    mw, mh = float(media.get("width") or 0), float(media.get("height") or 0)
    if mw <= 0 or mh <= 0:
        return False
    x, y, w = float(item.get("x") or 0.0), float(item.get("y") or 0.0), float(item.get("w") or 0.35)
    h = w * frame_aspect * mh / mw  # as a fraction of the frame height
    return x <= EDGE and y <= EDGE and x + w >= 1 - EDGE and y + h >= 1 - EDGE


def covered_spans(project: dict) -> list[tuple[float, float]]:
    """Merged (start, end) timeline spans where upper-track clips hide the whole frame."""
    s = project["settings"]
    aspect = float(s["width"]) / float(s["height"])
    shown = {ly.get("id") for ly in project.get("layers") or [] if not ly.get("hidden")}
    media = project.get("media") or {}
    spans = sorted(
        (float(o.get("start") or 0.0), float(o.get("start") or 0.0) + float(o.get("length") or 0.0))
        for o in project.get("overlays") or []
        if o.get("layer") in shown and _hides_frame(o, media.get(o.get("mediaId") or ""), aspect)
    )
    merged: list[tuple[float, float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 0.001:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _paints_frame(item: dict, media: dict, w: int, h: int) -> bool:
    """Whether the export's overlay of this (framed) clip replaces every pixel of a w x h frame: an opaque picture
    whose scaled size, laid where ffmpeg lays it, reaches every edge, with no EDGE allowance."""
    if not _solid(item, media):
        return False
    if media["kind"] == "video":
        if not str(media.get("file") or "").lower().endswith(SOLID_VIDEOS):
            return False
        if float(item.get("in") or 0.0) > float(media.get("duration") or 0.0) - 0.25:
            return False  # perhaps no frame to lay, and the overlay passes the picture below through
    if backdrop(item, w, h):  # shrunk, padded to the whole frame in its colour and laid at 0, 0
        return True
    mw, mh = int(media.get("width") or 0), int(media.get("height") or 0)
    if mw <= 0 or mh <= 0:
        return False
    ow = max(2, round(w * float(item.get("w") or 0.35) / 2) * 2)  # as _plan_overlays sizes it: scale=ow:-2
    oh = (ow * mh + mw) // (2 * mw) * 2  # ffmpeg rounds -2 to the nearest even height, a half up
    # overlay rounds a yuv420 position down to even pixels: -1 lays the picture at -2
    x, y = round(w * float(item.get("x") or 0.0)) & ~1, round(h * float(item.get("y") or 0.0)) & ~1
    return x <= 0 and y <= 0 and x + ow >= w and y + oh >= h


def hidden_frames(project: dict, project_dir: Path, total: float) -> list[tuple[int, int]]:
    """Merged [first, end) output frames over which an upper-track clip replaces every pixel of the picture track,
    so the export can skip that track's filters there (plan_export). Mirrors _plan_overlays: the clips it lays (shown
    track, not disabled, file present, longer than 0.05 s, cut at the end of the timeline) on the frames it lays them,
    frame_at(start) to frame_at(end). Stricter than covered_spans, which leaves the editor's slates some slack: a
    picture a few pixels short of an edge, or a video in a container that may carry alpha, does not count."""
    s = project["settings"]
    w, h, fps = int(s["width"]), int(s["height"]), float(s["fps"])
    all_media = project.get("media") or {}
    spans = []
    for layer in project.get("layers") or []:
        if layer.get("hidden"):
            continue
        for item in project.get("overlays") or []:
            media = all_media.get(item.get("mediaId") or "")
            if (item.get("layer") != layer.get("id") or not media or item.get("disabled") or not media.get("file")
                    or not (project_dir / media["file"]).is_file()):
                continue
            item = framed(item, media, w, h)
            start = float(item.get("start") or 0.0)
            length = min(float(item.get("length") or 0.0), total - start)
            if length > 0.05 and _paints_frame(item, media, w, h):
                spans.append((frame_at(start, fps), frame_at(start + length, fps)))
    merged: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def uncovered(start: float, end: float, spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The parts of [start, end) that the spans leave open."""
    out = []
    for a, b in spans:
        if b <= start or a >= end:
            continue
        if a > start:
            out.append((start, a))
        start = max(start, b)
    if end > start:
        out.append((start, end))
    return out


def covered_shots(project: dict) -> set[str]:
    """Ids of the sequence's shown shots that upper-track clips hide from end to end, give or take half a frame."""
    spans = covered_spans(project)
    if not spans:
        return set()
    half = 0.5 / float(project["settings"]["fps"])
    return {
        clip["shot"]["id"] for clip in build_sequence(project)
        if not clip["shot"].get("disabled") and not clip["shot"].get("pictureHidden")
        and all(b - a <= half for a, b in uncovered(clip["start"], clip["start"] + clip["length"], spans))
    }


def newly_covered(before: dict, after: dict) -> list[str]:
    """Shots with a picture an edit has just left hidden end to end, in shot-list order (the editor asks about
    these). A shot with no picture yet is black under the clip anyway, as a lifted shot's empty place is."""
    pictured = {c["shot"]["id"] for c in build_sequence(after) if c["source"] in ("video", "image")}
    new = (covered_shots(after) & pictured) - covered_shots(before)
    return [s["id"] for s in after.get("shots") or [] if s["id"] in new]
