"""Flash frames: a picture that shows for only a few frames where the visible picture switches, before export.

A cut that leaves a few frames of something else shows as a flicker: two upper-track clips a few frames apart let the
picture track show through, an upper-track clip ends a few frames before the cut below it, a sliver of a shot or of an
upper-track clip is left over from trimming. The check works out, frame by frame on the export's frame grid, what
the viewer sees: the topmost upper-track clip that hides the whole frame (cover.py rules), else the picture track's
shot (black when its picture is hidden or it is disabled). Pieces that play on from the same file without a jump
count as one run, so splitting a clip in place is no cut. Every run shorter than MAX_SECONDS, other than the whole
timeline, is listed.

A jump-cut effect may want such a run: the user skips it, and its key (what shows, between what) goes into
project["flashIgnored"], so the run stays skipped as clips around it move.
"""
from __future__ import annotations

from typing import Any

from .cover import _hides_frame
from .framegrid import frame_at, frames_per_second
from .overlayshape import framed
from .sequence import build_sequence, overlay_speed, total_duration

MAX_SECONDS = 0.25  # runs this short or shorter are listed: 7 frames at 30 fps, 6 at 24, 15 at 60
MIN_OVERLAY = 0.05  # the export does not lay upper-track clips this short (export._plan_overlays)


def max_frames(fps: float) -> int:
    return max(1, round(MAX_SECONDS * frames_per_second(fps)))


def _pieces(project: dict) -> tuple[list[dict], int, float]:
    """Elementary (first, end) frame spans of the timeline with what is seen over each, and the total frames."""
    s = project["settings"]
    fps = float(s["fps"])
    aspect = float(s["width"]) / float(s["height"])
    clips = build_sequence(project)
    total = total_duration(clips)
    end_frame = frame_at(total, fps)
    media = project.get("media") or {}
    shot_no = {sh["id"]: i for i, sh in enumerate(project.get("shots") or [], start=1)}
    tracks = project.get("tracks") or {}

    mains = []
    for c in clips:
        a, b = frame_at(c["start"], fps), frame_at(c["start"] + c["length"], fps)
        if b > a:
            mains.append((a, b, c))
    tops = []
    for depth, layer in enumerate(project.get("layers") or []):
        if layer.get("hidden"):
            continue
        for order, o in enumerate(project.get("overlays") or []):
            m = media.get(o.get("mediaId") or "")
            if o.get("layer") != layer.get("id") or not m or not _hides_frame(o, m, aspect):
                continue
            start = float(o.get("start") or 0.0)
            length = min(float(o.get("length") or 0.0), total - start)
            if length <= MIN_OVERLAY:
                continue
            a, b = frame_at(start, fps), frame_at(start + length, fps)
            if b > a:
                tops.append((a, b, (depth, order), o, m, layer))

    cuts = sorted({0, end_frame, *(x for a, b, *_ in mains for x in (a, b)), *(x for a, b, *_ in tops for x in (a, b))})
    rate = frames_per_second(fps)
    pieces = []
    for a, b in zip(cuts, cuts[1:]):
        if b <= a or a >= end_frame:
            continue
        over = [x for x in tops if x[0] <= a < x[1]]
        if over:
            _, _, _, o, m, layer = max(over, key=lambda x: x[2])
            item = framed(o, m, aspect, 1.0)
            speed = overlay_speed(project, o) if m.get("kind") == "video" else 0.0
            src = float(item.get("in") or 0.0) + (a / rate - float(o.get("start") or 0.0)) * speed
            pieces.append({"a": a, "b": b, "kind": "overlay", "id": o["id"], "source": m.get("id") or o["mediaId"],
                           "src": src, "speed": speed, "layer": layer.get("name") or "",
                           "label": o.get("name") or m.get("name") or ""})
            continue
        under = [x for x in mains if x[0] <= a < x[1]]
        clip = max(under, key=lambda x: x[0])[2] if under else None
        shot = clip["shot"] if clip else None
        if not shot or shot.get("disabled") or shot.get("pictureHidden") or tracks.get("videoHidden"):
            pieces.append({"a": a, "b": b, "kind": "black", "id": shot["id"] if shot else "", "source": "black",
                           "src": 0.0, "speed": 0.0, "shot": shot_no.get(shot["id"], 0) if shot else 0,
                           "label": (shot.get("name") or "") if shot else ""})
            continue
        take = clip.get("take") or {}
        speed = float(clip["speed"]) if clip["source"] == "video" else 0.0
        src = float(clip["in"]) + (a / rate - float(clip["start"])) * speed
        pieces.append({"a": a, "b": b, "kind": "shot", "id": shot["id"],
                       "source": take.get("file") or take.get("id") or shot["id"], "src": src, "speed": speed,
                       "shot": shot_no.get(shot["id"], 0), "label": shot.get("name") or ""})
    return pieces, end_frame, rate


def _continues(prev: dict, nxt: dict, rate: float) -> bool:
    """nxt plays on from prev: the same file (or black), with no jump in it of a frame or more."""
    if prev["source"] != nxt["source"]:
        return False
    if prev["kind"] == "black":
        return True
    at_end = prev["src"] + (nxt["a"] - prev["a"]) / rate * prev["speed"]
    return abs(at_end - nxt["src"]) < 1.0 / rate


def _runs(pieces: list[dict], rate: float) -> list[dict]:
    runs: list[dict] = []
    for p in pieces:
        if runs and runs[-1]["b"] == p["a"] and _continues(runs[-1]["last"], p, rate):
            runs[-1] = {**runs[-1], "b": p["b"], "last": p}
        else:
            runs.append({**p, "last": p})
    return runs


def _key(run: dict | None) -> str:
    if run is None:
        return "-"
    return "black" if run["kind"] == "black" else f"{run['kind'][0]}:{run['id']}"


def _side(run: dict | None) -> dict | None:
    if run is None:
        return None
    out = {"kind": run["kind"], "label": run["label"]}
    if run["kind"] == "overlay":
        out["layer"] = run["layer"]
    else:
        out["shot"] = run.get("shot", 0)
    return out


def flash_frames(project: dict) -> list[dict]:
    """Runs of a picture shorter than MAX_SECONDS between two others, in timeline order:
    {key, start, end, frames, kind, label, layer | shot, before, after, ignored}. start and end are the times of the
    run's first frame and of the frame after its last, so the playhead at start shows the run."""
    s = project.get("settings") or {}
    if not project.get("shots") or not s.get("fps"):
        return []
    pieces, _, rate = _pieces(project)
    runs = _runs(pieces, rate)
    if len(runs) < 2:
        return []
    limit = max_frames(float(s["fps"]))
    ignored = set(project.get("flashIgnored") or [])
    out = []
    for i, run in enumerate(runs):
        n = run["b"] - run["a"]
        if n > limit:
            continue
        before = runs[i - 1] if i > 0 else None
        after = runs[i + 1] if i + 1 < len(runs) else None
        key = f"{_key(before)}>{_key(run)}>{_key(after)}"
        item: dict[str, Any] = {
            "key": key, "start": round(run["a"] / rate, 4), "end": round(run["b"] / rate, 4), "frames": n,
            **_side(run), "before": _side(before), "after": _side(after), "ignored": key in ignored,
        }
        out.append(item)
    return out
