"""Multicam (多機位): cameras that recorded the same moment, aligned on one clock, so the edit page can show every
angle at the playhead (web/js/components/multicam-panel.js) and switch the picture and the sound between them, each
on its own (POST /edit mcPicture, mcAudio).

- media["sync"] = {"cam", "t0", "rate", "loud"?}: second s of the file happened at clock time t0 + rate * s; loud is
  its speech level (dBFS). The 對齊機位 job (localjobs.py mcsync, the sound of every file) sets it; mcSyncFromOverlay takes it from one clip lined up by
  hand; mcNudge moves it a frame at a time. A stabilized copy (source.tool "stabilize") keeps its parent's timing
  from source.start on and needs none of its own; a shot's version is the library item with the same file.
- layer["cam"]: the camera an upper track shows. Switching the picture to camera X from t puts a clip of X there,
  in step with the shot, on the track whose cam is X; switching to the shot's own camera ("main") removes them.
  A clip that covers the shot end to end hides its picture (cover.py); the shot's sound plays on.
- Another camera's sound plays from audio clips on the 機位聲音 track (CAM_TRACK); under them the shot's own
  sound is silenced in its version's gainKeys, as mute.py does. Volume keys inside those ranges are replaced. A
  camera recorded quieter than the shot's own (loud) is brought up to its level by the clip's compressor (ratio 1:
  plain gain, limiter on), louder ones by the volume.

A switch acts from t (snapped to a switch point within a frame) to the next switch point in the same shot; a whole
switch (whole: true) acts on all of the selected camera clip (id: a clip on a camera track or on CAM_TRACK), else on
the stretch between the switch points before and after t, never past the shot; of another camera, on the part of it
that camera recorded.
"""
from __future__ import annotations

import re
from typing import Any

from .compressor import DEFAULT_COMP
from .edits import _clip_at, _clips, audio_length, key_patch, r3, shift_keys, split_keys
from .keyframes import value_at
from .mute import MUTE_RAMP, _silence
from .opfields import SYNC_T0, fit_frame, valid_id
from .sequence import overlay_speed
from .util import AppError, new_id

CAM_TRACK = "mc_camsound"  # audio track key of the other cameras' sound (shown as 機位聲音)
CAM_FADE = 0.03  # seconds a camera's sound fades in and out at a switch (no click)
COPY_LOOK = ("x", "y", "w", "opacity", "grade", "crop", "rotation", "full", "fullFit", "fullBg")
SYNC_TOLERANCE = 0.5  # seconds a clip may sit off its camera's clock and still count as in step (mcNudge)
COMPONENT_GAP = 10000.0  # clock seconds between footage that shares no sound with the rest
NUDGE_MAX = 10.0
BOOST_MIN = 3.0  # dB a camera must be quieter than the shot's own before its clip gets a compressor boost
BOOST_MAX = 60.0  # dB at most (in gain 30 + make up 30)
EPS = 1e-3
MIN_LEN = 0.1  # the shortest upper-track clip (opfields.OVERLAY_FIELDS length)
_EXT = re.compile(r"\.[A-Za-z0-9]{2,4}$")


# ---------------------------------------------------------------- cameras and clocks
def cam_label(name: str) -> str:
    """A camera's name from a file name: CAM_B_20261130_0149.MP4 -> B, C1312.MP4 -> C, DJI_0001_D.MP4 -> DJI_D."""
    stem = _EXT.sub("", str(name or "").split("（")[0].strip())
    hit = re.match(r"(?i)^cam[_\- ]?([a-z])(?![a-z])", stem)
    if hit:
        return hit.group(1).upper()
    label = re.sub(r"[_\-\s]+", "_", re.sub(r"\d+", "", stem)).strip("_")
    return (label or stem or "?")[:20]


def root_of(project: dict, media_id: Any) -> tuple[dict, float] | None:
    """The library item whose clock a file uses, and the second of it where the file starts (stabilized copies)."""
    media, offset, seen = project["media"].get(media_id), 0.0, set()
    while media and media["id"] not in seen:
        seen.add(media["id"])
        src = media.get("source") or {}
        if media.get("sync") or src.get("tool") != "stabilize" or src.get("from") not in project["media"]:
            return media, offset
        offset += float(src.get("start") or 0.0)
        media = project["media"][src["from"]]
    return None


def take_root(project: dict, take: dict | None) -> tuple[dict, float] | None:
    """root_of for a shot's version: stabilized versions lead to their parent, a version to the item with its file."""
    offset, seen = 0.0, set()
    while take and take["id"] not in seen:
        seen.add(take["id"])
        src = take.get("source") or {}
        if src.get("tool") == "stabilize" and src.get("from") in project["takes"]:
            offset += float(src.get("start") or 0.0)
            take = project["takes"][src["from"]]
            continue
        media = next((m for m in project["media"].values() if m.get("file") == take.get("file")), None)
        hit = root_of(project, media["id"]) if media else None
        return (hit[0], hit[1] + offset) if hit else None
    return None


def to_clock(root: dict, s: float) -> float:
    sync = root["sync"]
    return sync["t0"] + sync["rate"] * s


def from_clock(root: dict, g: float) -> float:
    sync = root["sync"]
    return (g - sync["t0"]) / sync["rate"]


def main_clock(project: dict, clip: dict | None) -> dict | None:
    """{root, offset} of the camera a shot's footage came from, when it is aligned; None for stills and slates."""
    if not clip or clip["source"] != "video":
        return None
    hit = take_root(project, clip["take"])
    if not hit or not hit[0].get("sync"):
        return None
    return {"root": hit[0], "offset": hit[1]}


def clock_at(clip: dict, main: dict, t: float) -> float:
    """The clock time of timeline time t in a shot."""
    return to_clock(main["root"], main["offset"] + clip["in"] + (t - clip["start"]) * clip["speed"])


def angle_speed(clip: dict, main: dict, root: dict) -> float:
    """File seconds of camera root per timeline second while it stays in step with the shot."""
    return clip["speed"] * main["root"]["sync"]["rate"] / root["sync"]["rate"]


def angles(project: dict, clip: dict, t: float) -> list[dict]:
    """The aligned files of other cameras that recorded the moment at timeline time t."""
    main = main_clock(project, clip)
    if not main:
        return []
    g = clock_at(clip, main, t)
    out = []
    for media in project["media"].values():
        if not media.get("sync") or media["id"] == main["root"]["id"] or media.get("trashed"):
            continue
        if media.get("kind") != "video" or media["sync"]["cam"] == main["root"]["sync"]["cam"]:
            continue
        s = from_clock(media, g)
        if -EPS <= s <= float(media.get("duration") or 0.0) + EPS:
            out.append({"mediaId": media["id"], "cam": media["sync"]["cam"], "name": media.get("name") or "",
                        "s": r3(max(0.0, s)), "hasAudio": bool(media.get("hasAudio"))})
    return sorted(out, key=lambda a: (a["cam"], a["name"]))


# ---------------------------------------------------------------- switch points
def _fps(project: dict) -> float:
    return float(project["settings"].get("fps") or 30.0)


_CAM_NAME = re.compile(r"(?i)^(?:cam[_\s]?([a-z])|([a-z][a-z0-9_]{0,19})\s*機)$")


def layer_cam(layer: dict) -> str:
    """The camera a track shows: as marked, else from its name ("B 機", "CAM B"); "" for other tracks."""
    if layer.get("cam"):
        return layer["cam"]
    hit = _CAM_NAME.match((layer.get("name") or "").strip())
    return (hit.group(1) or hit.group(2)).upper() if hit else ""


def _cam_layers(project: dict) -> dict[str, str]:
    return {layer["id"]: cam for layer in project.get("layers") or [] if (cam := layer_cam(layer))}


def _ov_end(o: dict) -> float:
    return float(o["start"]) + float(o["length"])


def _au_end(project: dict, a: dict) -> float:
    return float(a["start"]) + audio_length(project, a)


def _shot(project: dict, t: float) -> tuple[dict, dict]:
    """The shot at t and its camera."""
    clip = _clip_at(_clips(project), t)
    if not clip:
        raise AppError("這個時間點沒有鏡頭")
    main = main_clock(project, clip)
    if not main:
        raise AppError("這個鏡頭的素材還沒對齊機位：先在多機位面板按「對齊機位」")
    return clip, main


def _span(project: dict, t: float, edges: list[tuple[float, float]]) -> tuple[dict, dict, float, float]:
    """The shot at t, its camera, and the range a switch at t covers: t (or a switch point within a frame of it)
    to the next switch point. edges are the ranges of the switched clips."""
    clip, main = _shot(project, t)
    lo, hi = clip["start"], clip["start"] + clip["length"]
    points = sorted({lo, hi, *(x for s, e in edges for x in (s, e) if lo < x < hi)})
    frame = 1.0 / _fps(project)
    t = min(max(t, lo), hi)
    near = min(points, key=lambda x: abs(x - t))
    a = near if abs(near - t) <= frame + EPS else t
    b = next((x for x in points if x > a + EPS), None)
    if b is None:
        raise AppError("播放頭在鏡頭結尾，請往前移再切換")
    return clip, main, a, b


def _cut_items(project: dict, items: list[dict], a: float, b: float, kind: str) -> list[dict]:
    """Ops that clear a..b of these clips (overlay or audio): inside ones go, the others are trimmed or split."""
    ops = []
    for it in items:
        s = float(it["start"])
        e = _ov_end(it) if kind == "overlay" else _au_end(project, it)
        if e <= a + EPS or s >= b - EPS:
            continue
        spd = overlay_speed(project, it) if kind == "overlay" else float(it.get("speed") or 1.0)
        if s >= a - EPS and e <= b + EPS:
            ops.append({"op": f"{kind}.delete", "id": it["id"]})
            continue
        if s < a - EPS:  # the head stays
            head = split_keys(it, a - s)[0] if it.get("keyframes") else []
            end_patch = {"length": r3(a - s)} if kind == "overlay" else {"out": r3(float(it["in"]) + (a - s) * spd)}
            ops.append({"op": f"{kind}.update", "id": it["id"], "patch": {**end_patch, **key_patch(it, head)}})
        if e > b + EPS:  # the tail stays, from b on
            d = b - s
            tail = {"start": r3(b), "in": r3(float(it.get("in") or 0.0) + d * spd), **key_patch(it, shift_keys(it, d))}
            if kind == "overlay":
                tail["length"] = r3(e - b)
            if s < a - EPS:
                ops.append({"op": f"{kind}.add", "item": {**it, "id": new_id(it["id"].split("_")[0]), **tail}})
            else:
                ops.append({"op": f"{kind}.update", "id": it["id"], "patch": tail})
    return ops


def _swallow_slivers(project: dict, a: float, b: float) -> tuple[float, float]:
    """a..b widened over the piece of an upper-track clip it would leave shorter than MIN_LEN (an upper-track clip is
    at least MIN_LEN long, so that piece would grow: a selected clip that runs a few ms past its shot left a 0.1 s
    stub after it)."""
    for o in _cam_overlays(project, a, b):
        s, e = float(o["start"]), _ov_end(o)
        if a - MIN_LEN + EPS < s < a - EPS:
            a = s
        if b + EPS < e < b + MIN_LEN - EPS:
            b = e
    return a, b


def _cam_overlays(project: dict, lo: float, hi: float) -> list[dict]:
    cams = _cam_layers(project)
    return [o for o in project.get("overlays") or [] if o.get("layer") in cams and not o.get("disabled")
            and float(o["start"]) < hi - EPS and _ov_end(o) > lo + EPS]


def _cam_audio(project: dict, lo: float, hi: float) -> list[dict]:
    return [a for a in project.get("audio") or [] if a.get("track") == CAM_TRACK and not a.get("muted")
            and float(a["start"]) < hi - EPS and _au_end(project, a) > lo + EPS]


def _camera(project: dict, main: dict, media_id: Any) -> dict:
    """The aligned camera file to switch to (not the shot's own)."""
    root = project["media"].get(media_id)
    if not root or not root.get("sync"):
        raise AppError("這個素材還沒對齊機位")
    if root["id"] == main["root"]["id"]:
        raise AppError("這是鏡頭本身的素材，請選「主機位」")
    return root


def _selected(project: dict, sel: Any) -> tuple[float, float]:
    """The range of the selected camera clip: a clip on a camera track, or a camera's sound on CAM_TRACK."""
    cams = _cam_layers(project)
    for o in project.get("overlays") or []:
        if o["id"] == sel and o.get("layer") in cams:
            return float(o["start"]), _ov_end(o)
    for x in project.get("audio") or []:
        if x["id"] == sel and x.get("track") == CAM_TRACK:
            return float(x["start"]), _au_end(project, x)
    raise AppError("選取的不是機位片段：請選機位軌上的畫面片段或機位聲音片段，或取消選取改用播放頭所在的那一段")


def _whole(project: dict, t: float, target: Any, sel: Any,
           edges: list[tuple[float, float]]) -> tuple[dict, dict, float, float, bool]:
    """The shot, its camera, the range a whole switch covers, and whether the camera recorded only part of it: the
    selected camera clip (sel), else the stretch between the switch points around t (edges: the switched clips'
    ranges), inside one shot; of another camera, the part of that it recorded."""
    if sel is not None:
        s, e = _selected(project, sel)
        clip, main = _shot(project, min(max(t, s), e - EPS))
        a, b = max(s, clip["start"]), min(e, clip["start"] + clip["length"])
    else:
        clip, main = _shot(project, t)
        lo, hi = clip["start"], clip["start"] + clip["length"]
        points = sorted({lo, hi, *(x for s, e in edges for x in (s, e) if lo < x < hi)})
        at = min(max(t, lo), hi) + 1.0 / _fps(project)
        a = max(x for x in points[:-1] if x <= at)
        b = next(x for x in points if x > a + EPS)
    if target == "main":
        return clip, main, a, b, False
    root = _camera(project, main, target)
    lo = clip["start"]
    s = from_clock(root, clock_at(clip, main, lo))
    spd = angle_speed(clip, main, root)
    ca = max(a, lo - s / spd)
    cb = min(b, lo + (float(root.get("duration") or 0.0) - s) / spd)
    if cb - ca < 0.1:
        raise AppError(f"{root['sync']['cam']} 機在這段沒有錄到")
    return clip, main, ca, cb, ca > a + EPS or cb < b - EPS


def _covering(items: list[dict], a: float, b: float, end: Any) -> list[dict]:
    """items when it is one clip that covers a..b, else none (a whole switch to what is there already)."""
    return items if len(items) == 1 and float(items[0]["start"]) <= a + EPS and end(items[0]) >= b - EPS else []


def _target(project: dict, clip: dict, main: dict, media_id: Any, a: float, b: float) -> tuple[dict, float, float, float]:
    """The camera file to switch to, the second of it at a, its speed, and where its footage ends (<= b)."""
    root = _camera(project, main, media_id)
    s = from_clock(root, clock_at(clip, main, a))
    spd = angle_speed(clip, main, root)
    dur = float(root.get("duration") or 0.0)
    frame = 1.0 / _fps(project)
    if s < -frame or s > dur - 0.1:
        raise AppError(f"{root['sync']['cam']} 機在這個時間沒有畫面")
    s = max(0.0, s)
    if not 0.25 <= spd <= 4:
        raise AppError("這個機位的速度超出範圍")
    return root, s, spd, min(b, a + (dur - s) / spd)


# ---------------------------------------------------------------- picture
def _cam_layer_ops(project: dict, cam: str) -> tuple[str, list[dict]]:
    """The track that shows camera cam: the one marked so, else one named "<cam> 機" or "CAM <cam>" (marked now), else
    a new one."""
    for layer in project.get("layers") or []:
        if layer.get("cam") == cam:
            return layer["id"], []
    for layer in project.get("layers") or []:
        if layer_cam(layer) == cam:
            return layer["id"], [{"op": "layer.update", "id": layer["id"], "patch": {"cam": cam}}]
    lid = new_id("l")
    return lid, [{"op": "layer.add", "layer": {"id": lid, "name": f"{cam} 機", "cam": cam}, "index": 0}]


def _stable_copy(project: dict, root: dict, s0: float, s1: float) -> tuple[dict, float]:
    """A stabilized copy of root that covers s0..s1 (the newest), else root itself; with the offset of its start."""
    best = None
    for media in project["media"].values():
        if media is root or (media.get("source") or {}).get("tool") != "stabilize" or media.get("trashed"):
            continue
        hit = root_of(project, media["id"])
        if hit and hit[0] is root and hit[1] <= s0 + EPS and hit[1] + float(media.get("duration") or 0) >= s1 - EPS:
            if best is None or float(media.get("created") or 0) > float(best[0].get("created") or 0):
                best = (media, hit[1])
    return best or (root, 0.0)


def _look_from(project: dict, root: dict, layer_id: str, a: float) -> dict:
    """Position and colour of the nearest clip of the same camera (same file first), else the whole frame."""
    def same_root(o: dict) -> bool:
        hit = root_of(project, o.get("mediaId"))
        return bool(hit) and hit[0] is root

    pool = [o for o in project.get("overlays") or [] if same_root(o)] or \
           [o for o in project.get("overlays") or [] if o.get("layer") == layer_id]
    if not pool:
        st = project["settings"]
        return {**fit_frame(root, int(st["width"]), int(st["height"])), "opacity": 1.0}
    near = min(pool, key=lambda o: min(abs(float(o["start"]) - a), abs(_ov_end(o) - a)))
    return {k: near[k] for k in COPY_LOOK if k in near}


def _same_run(project: dict, o: dict, media_id: str, layer_id: str, at: float, file_s: float, spd: float) -> bool:
    """Whether clip o plays media_id on layer_id so that it reaches file second file_s at timeline time at."""
    if o.get("mediaId") != media_id or o.get("layer") != layer_id or o.get("disabled") or o.get("keyframes"):
        return False
    if abs(overlay_speed(project, o) - spd) > 1e-4:
        return False
    return abs(float(o["in"]) + (at - float(o["start"])) * spd - file_s) <= 1.0 / _fps(project)


def picture(project: dict, t: float, target: Any, whole: bool = False, sel: Any = None) -> dict:
    """mcPicture: from t to the next switch point (whole: all of the selected camera clip sel, else of the stretch
    at t) the picture shows camera target (a media id), or the shot's own."""
    lo_hi = [(float(o["start"]), _ov_end(o)) for o in _cam_overlays(project, 0, float("inf"))]
    partial = False
    if whole:
        clip, main, a, b, partial = _whole(project, t, target, sel, lo_hi)
    else:
        clip, main, a, b = _span(project, t, lo_hi)
    a, b = _swallow_slivers(project, a, b)
    items = _cam_overlays(project, a, b)
    mid = (a + b) / 2
    now = _covering(items, a, b, _ov_end) if whole else [o for o in items if float(o["start"]) <= mid <= _ov_end(o)]
    span = "整段" if whole else ""
    if target == "main":
        if not items:
            raise AppError("這段畫面已經是主機位")
        return {"ops": _cut_items(project, items, a, b, "overlay"), "label": f"多機位：{span}切回主機位畫面"}
    root, s, spd, b = _target(project, clip, main, target, a, b)
    if b - a < 0.1:
        raise AppError("這個機位在這裡剩不到 0.1 秒畫面")
    cam = root["sync"]["cam"]
    layer_id, layer_ops = _cam_layer_ops(project, cam)
    media, off = _stable_copy(project, root, s, s + (b - a) * spd)
    file_s = s - off
    if len(now) == 1 and _same_run(project, now[0], media["id"], layer_id, a, file_s, spd):
        raise AppError(f"這段畫面已經是 {cam} 機")
    ops = [*layer_ops, *_cut_items(project, items, a, b, "overlay")]
    left = next((o for o in project.get("overlays") or [] if abs(_ov_end(o) - a) <= EPS
                 and _same_run(project, o, media["id"], layer_id, a, file_s, spd)), None)
    right = next((o for o in project.get("overlays") or [] if abs(float(o["start"]) - b) <= EPS
                  and _same_run(project, o, media["id"], layer_id, b, file_s + (b - a) * spd, spd)), None)
    if left:
        end = _ov_end(right) if right else b
        ops.append({"op": "overlay.update", "id": left["id"], "patch": {"length": r3(end - float(left["start"]))}})
        if right:
            ops.append({"op": "overlay.delete", "id": right["id"]})
    elif right:
        ops.append({"op": "overlay.update", "id": right["id"],
                    "patch": {"start": r3(a), "in": r3(file_s), "length": r3(_ov_end(right) - a)}})
    else:
        stem = _EXT.sub("", (root.get("name") or "").split("（")[0])
        ops.append({"op": "overlay.add", "item": {
            "id": new_id("o"), "mediaId": media["id"], "layer": layer_id, "name": f"{stem} @{s:.1f}"[:120],
            "start": r3(a), "in": r3(file_s), "length": r3(b - a), "speed": round(spd, 4),
            **_look_from(project, root, layer_id, a), "volume": 0.0}})
    return _switched(ops, f"多機位：{span}切到 {cam} 機畫面", partial, cam, b - a)


def _switched(ops: list[dict], label: str, partial: bool, cam: str, length: float) -> dict:
    """The plan of a switch; partial (a whole switch to a camera that recorded only part of it) says so."""
    if not partial:
        return {"ops": ops, "label": label}
    return {"ops": ops, "label": f"{label}（{cam} 機只錄到其中 {length:.1f} 秒）", "partial": True}


# ---------------------------------------------------------------- sound
def _spans(project: dict, items: list[dict], lo: float, hi: float) -> list[tuple[float, float]]:
    """The union of these audio clips' ranges inside lo..hi."""
    out: list[list[float]] = []
    for s, e in sorted((max(lo, float(a["start"])), min(hi, _au_end(project, a))) for a in items):
        if e - s < EPS:
            continue
        if out and s <= out[-1][1] + EPS:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def _apply_audio_ops(project: dict, items: list[dict], ops: list[dict]) -> list[dict]:
    """The camera-sound clips of items once ops run (to find what the shot's own sound must be silenced under)."""
    work = {a["id"]: dict(a) for a in items}
    for op in ops:
        if op["op"] == "audio.delete":
            work.pop(op["id"], None)
        elif op["op"] == "audio.update":
            work[op["id"]] = {**work[op["id"]], **op["patch"]}
        elif op["op"] == "audio.add":
            work[op["item"]["id"]] = op["item"]
    return list(work.values())


def _silence_ops(project: dict, clip: dict, before: list[tuple[float, float]],
                 after: list[tuple[float, float]]) -> list[dict]:
    """take.update ops that silence the shot's own sound under after instead of under before."""
    take = clip["take"]
    if not take.get("hasAudio") or before == after:
        return []
    speed, t_in, start = clip["speed"], clip["in"], clip["start"]

    def file_t(t: float) -> float:
        return t_in + (t - start) * speed

    ramp = MUTE_RAMP * speed
    keys = list(take.get("gainKeys") or [])
    for s, e in before:  # lift the silence this module put there
        lo, hi = file_t(s) - ramp - EPS, file_t(e) + ramp + EPS
        kept = []
        for k in keys:
            if "volume" in k and lo <= k["t"] <= hi:
                rest = {f: v for f, v in k.items() if f != "volume"}
                if len(rest) > 1:
                    kept.append(rest)
            else:
                kept.append(k)
        keys = kept
    for s, e in after:
        level = (lambda ks: lambda at: value_at({"keyframes": ks}, "volume", at, 1.0))(keys)
        keys = _silence(keys, level, file_t(s), file_t(e), 0.0, float("inf"), ramp)
    if keys == (take.get("gainKeys") or []):
        return []
    return [{"op": "take.update", "id": take["id"], "patch": {"gainKeys": keys}}]


def sound(project: dict, t: float, target: Any, whole: bool = False, sel: Any = None) -> dict:
    """mcAudio: from t to the next switch point (whole: all of the selected camera clip sel, else of the stretch at
    t) the sound is camera target's (a media id), or the shot's own."""
    lo_hi = [(float(x["start"]), _au_end(project, x)) for x in _cam_audio(project, 0, float("inf"))]
    partial = False
    if whole:
        clip, main, a, b, partial = _whole(project, t, target, sel, lo_hi)
    else:
        clip, main, a, b = _span(project, t, lo_hi)
    if clip["shot"].get("audioDetached"):
        raise AppError("這個鏡頭的原聲已經分離，請先還原原聲再切換機位聲音")
    lo, hi = clip["start"], clip["start"] + clip["length"]
    in_shot = _cam_audio(project, lo, hi)
    items = _cam_audio(project, a, b)
    span, cam = ("整段" if whole else ""), ""
    if target == "main":
        if not items:
            raise AppError("這段聲音已經是主機位")
        ops = _cut_items(project, items, a, b, "audio")
        label = f"多機位：{span}切回主機位聲音"
    else:
        root, s, spd, b = _target(project, clip, main, target, a, b)
        if not root.get("hasAudio"):
            raise AppError(f"{root['sync']['cam']} 機這個檔沒有聲音")
        if b - a < 0.1:
            raise AppError("這個機位在這裡剩不到 0.1 秒聲音")
        cam = root["sync"]["cam"]
        mid = (a + b) / 2
        now = _covering(items, a, b, lambda x: _au_end(project, x)) if whole else \
            [x for x in items if float(x["start"]) <= mid <= _au_end(project, x)]
        if len(now) == 1 and now[0].get("mediaId") == root["id"] and \
                abs(float(now[0]["in"]) + (a - float(now[0]["start"])) * float(now[0].get("speed") or 1) - s) <= 1 / _fps(project):
            raise AppError(f"這段聲音已經是 {cam} 機")
        ops = _cut_items(project, items, a, b, "audio")
        ops.append({"op": "audio.add", "item": {
            "id": new_id("a"), "name": f"{cam} 機聲音", "mediaId": root["id"], "track": CAM_TRACK,
            "start": r3(a), "in": r3(s), "out": r3(s + (b - a) * spd), **match_level(root, main["root"], clip["shot"]),
            "fadeIn": CAM_FADE, "fadeOut": CAM_FADE, "speech": True, "channel": {"stream": 0, "mono": True},
            **({"speed": round(spd, 4)} if abs(spd - 1) > 1e-4 else {})}})
        label = f"多機位：{span}切到 {cam} 機聲音"
    before = _spans(project, in_shot, lo, hi)
    after = _spans(project, _apply_audio_ops(project, in_shot, ops), lo, hi)
    return _switched([*ops, *_silence_ops(project, clip, before, after)], label, partial, cam, b - a)


def match_level(root: dict, main_root: dict, shot: dict) -> dict:
    """volume (and comp) of a clip of camera root's sound so it plays as loud as the shot's own (loud, mcsync.level).
    Unmeasured: the shot's volume."""
    vol = float(shot.get("volume", 1.0))
    want, have = (main_root.get("sync") or {}).get("loud"), (root.get("sync") or {}).get("loud")
    if want is None or have is None:
        return {"volume": vol}
    gain = want - have
    if gain < BOOST_MIN:
        return {"volume": r3(min(4.0, vol * 10 ** (gain / 20)))}
    gain = min(gain, BOOST_MAX)
    return {"volume": vol, "comp": {**DEFAULT_COMP, "ratio": 1.0, "inGain": round(min(30.0, gain), 1),
                                    "makeup": round(max(0.0, gain - 30.0), 1), "limiter": True, "limiterThreshold": -1.0}}


# ---------------------------------------------------------------- alignment by hand
def _in_step(project: dict, clips: list[dict], item: dict, root: dict, off: float, kind: str) -> bool:
    """Whether a clip of root plays in step with the shot under it (within SYNC_TOLERANCE)."""
    t = float(item["start"])
    clip = _clip_at(clips, t + EPS)
    main = main_clock(project, clip)
    if not main or main["root"] is root:
        return False
    want = from_clock(root, clock_at(clip, main, t))
    return abs(off + float(item.get("in") or 0.0) - want) <= SYNC_TOLERANCE


def nudge(project: dict, media_id: Any, delta: float) -> dict:
    """mcNudge: camera file media_id happened delta seconds later on the clock (negative: earlier); its clips that
    played in step move with it."""
    root = project["media"].get(media_id)
    if not root or not root.get("sync"):
        raise AppError("這個素材還沒對齊機位")
    if not -NUDGE_MAX <= delta <= NUDGE_MAX or abs(delta) < 1e-6:
        raise AppError(f"delta 要在 ±{NUDGE_MAX:g} 秒之間且不為 0")
    clips = _clips(project)
    shift = delta / root["sync"]["rate"]  # file seconds the in step clips now start earlier
    ops: list[dict] = []
    for kind, key in (("overlay", "overlays"), ("audio", "audio")):
        for item in project.get(key) or []:
            hit = root_of(project, item.get("mediaId"))
            if not hit or hit[0] is not root or not _in_step(project, clips, item, root, hit[1], kind):
                continue
            new_in = float(item.get("in") or 0.0) - shift
            if new_in < 0:
                continue  # the file starts too late to move this one; it stays as it was
            patch = {"in": r3(new_in)}
            if kind == "audio" and item.get("out") is not None:
                patch["out"] = r3(float(item["out"]) - shift)
            ops.append({"op": f"{kind}.update", "id": item["id"], "patch": patch})
    sync = {**root["sync"], "t0": round(root["sync"]["t0"] + delta, 4)}
    ops.insert(0, {"op": "media.update", "id": root["id"], "patch": {"sync": sync}})
    frames = delta * _fps(project)
    return {"ops": ops, "label": f"多機位：{root['sync']['cam']} 機{'延後' if delta > 0 else '提早'} {abs(frames):.0f} 格"}


def _free_base(project: dict) -> float:
    """A clock time past every aligned file, for footage that shares no sound with them."""
    ends = [m["sync"]["t0"] + m["sync"]["rate"] * float(m.get("duration") or 0)
            for m in project["media"].values() if m.get("sync")]
    base = round(max(ends) + COMPONENT_GAP, 3) if ends else 0.0
    if base > SYNC_T0:
        raise AppError("對齊時間超出範圍")
    return base


def sync_from_overlay(project: dict, overlay_id: Any) -> dict:
    """mcSyncFromOverlay: the file of upper-track clip overlay_id is aligned so that the clip as placed is in step
    with the shot under it; the shot's camera gets a clock first when it has none."""
    item = next((o for o in project.get("overlays") or [] if o["id"] == overlay_id), None)
    if not item:
        raise AppError("找不到這個上層片段")
    hit = root_of(project, item.get("mediaId"))
    if not hit or hit[0].get("kind") != "video":
        raise AppError("只有影片片段能拿來對齊機位")
    root, off = hit
    t = float(item["start"])
    clip = _clip_at(_clips(project), t + EPS)
    if not clip or clip["source"] != "video":
        raise AppError("這個片段下方沒有影片鏡頭")
    main_hit = take_root(project, clip["take"])
    if not main_hit:
        raise AppError("找不到這個鏡頭的素材")
    main_root, main_off = main_hit
    if main_root is root:
        raise AppError("上層片段跟下方鏡頭是同一個檔")
    ops = []
    main_sync = main_root.get("sync")
    if not main_sync:
        main_sync = {"cam": cam_label(main_root.get("name") or ""), "t0": _free_base(project), "rate": 1.0}
        ops.append({"op": "media.update", "id": main_root["id"], "patch": {"sync": main_sync}})
    rate = main_sync["rate"] * clip["speed"] / overlay_speed(project, item)
    if not 0.98 <= rate / main_sync["rate"] <= 1.02:
        raise AppError("慢動作或快轉的片段不能拿來對齊機位")
    rate = main_sync["rate"]
    g = main_sync["t0"] + main_sync["rate"] * (main_off + clip["in"] + (t - clip["start"]) * clip["speed"])
    t0 = g - rate * (off + float(item.get("in") or 0.0))
    cam = (root.get("sync") or {}).get("cam") or cam_label(root.get("name") or "")
    if cam == main_sync["cam"]:
        cam = f"{cam}2"[:20]
    sync = {**(root.get("sync") or {}), "cam": cam, "t0": round(t0, 4), "rate": rate}
    ops.append({"op": "media.update", "id": root["id"], "patch": {"sync": sync}})
    return {"ops": ops, "label": f"多機位：用這個片段對齊 {cam} 機"}


# ---------------------------------------------------------------- POST /edit
def command(project: dict, cmd: str, data: dict) -> dict:
    def num(key: str) -> float:
        v = data.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise AppError(f"{cmd} 要給數字 {key}")
        return float(v)

    def media_arg() -> str:
        v = data.get("mediaId")
        if v != "main" and not valid_id(v):
            raise AppError(f"{cmd} 要給 mediaId（素材 id，或 \"main\" 表示鏡頭本身的機位）")
        return v

    def whole() -> tuple[bool, Any]:
        v, sel = data.get("whole", False), data.get("id")
        if not isinstance(v, bool):
            raise AppError(f"{cmd} 的 whole 要是 true 或 false")
        if sel is not None and not (v and valid_id(sel)):
            raise AppError(f"{cmd} 的 id 是選取的機位片段 id，要跟 whole: true 一起給")
        return v, sel

    if cmd == "mcPicture":
        return picture(project, num("t"), media_arg(), *whole())
    if cmd == "mcAudio":
        return sound(project, num("t"), media_arg(), *whole())
    if cmd == "mcNudge":
        return nudge(project, media_arg(), num("delta"))
    if cmd == "mcSyncFromOverlay":
        return sync_from_overlay(project, data.get("id"))
    raise AppError(f"不支援的多機位指令：{cmd}")


CMDS = ("mcPicture", "mcAudio", "mcNudge", "mcSyncFromOverlay")
