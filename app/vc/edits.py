"""Timeline edits by name, for scripts and Claude (GET /timeline, POST /edit in api/projects.py).

Each command reads the project and returns the ops of one edit, so one call is one undo step. The edit page's
keys send these same commands (web/js/components/tl-edit.js, tl-commands.js and tl-roll.js pick the clip and
call POST /edit), so the keys and Claude share this one implementation (roll, slip and slide are in trimtool.py).
Times are timeline seconds unless a name says otherwise; "type" is shot, overlay, audio, caption or adjust.
"""
from __future__ import annotations

from typing import Any

from .grade import clean_grade
from .keyframes import source_keys, take_keys, value_at
from .media import clean_stab
from .sequence import VOICE_TRACK, audio_media, audio_track, build_sequence, overlay_speed, total_duration, video_take
from .util import AppError, new_id

LISTS = {"overlay": "overlays", "audio": "audio", "caption": "captions", "adjust": "adjustments"}
MIN_VIDEO, MIN_STILL, MIN_ITEM = 0.1, 0.2, 0.1
MAX_STILL = 600.0
VOLUME_MAX = 4.0
RAMP = 0.1  # seconds a range's volume takes to rise or fall to its level
FREEZE_LEN = 5.0
STAB_HANDLE = 1.0  # seconds of footage a stabilized copy keeps beyond each end of the clip, for small re-trims
EDGE = 0.1
SPLIT_LABEL = {"shot": "分割鏡頭", "overlay": "分割片段", "audio": "分割音軌", "adjust": "分割調整圖層", "caption": "分割字幕"}


def r3(v: float) -> float:
    return round(float(v), 3)


# ---------------------------------------------------------------- keyframes (mirror of lib/keyframes.js)
def with_key(item: dict, t: float, values: dict) -> list[dict]:
    """Keyframes with one more key at t, merged into a key already there."""
    at = r3(t)
    keys = item.get("keyframes") or []
    old = next((k for k in keys if abs(k["t"] - at) <= 1e-3), {})
    rest = [k for k in keys if abs(k["t"] - at) > 1e-3]
    return sorted([*rest, {**old, **values, "t": at}], key=lambda k: k["t"])


def split_keys(item: dict, d: float) -> tuple[list[dict], list[dict]]:
    """Keyframes of the two halves of a clip cut d seconds in; both get a key holding the value at the cut."""
    keys = item.get("keyframes") or []
    fields = list(dict.fromkeys(f for k in keys for f in k if f != "t"))
    edge = {f: value_at(item, f, d) for f in fields}
    head = [*(k for k in keys if k["t"] < d - 1e-3), {**edge, "t": r3(d)}]
    tail = [{**edge, "t": 0.0}, *({**k, "t": r3(k["t"] - d)} for k in keys if k["t"] > d + 1e-3)]
    return head, tail


def shift_keys(item: dict, d: float) -> list[dict]:
    """Keyframes once the clip's start moves d seconds later while its content stays put."""
    keys = item.get("keyframes") or []
    if not keys or not d:
        return keys
    if d < 0:
        return [{**k, "t": r3(k["t"] - d)} for k in keys]
    return split_keys(item, d)[1]


def key_patch(item: dict, keys: list[dict]) -> dict:
    return {"keyframes": keys} if item.get("keyframes") else {}


# ---------------------------------------------------------------- reading the timeline
def audio_length(project: dict, item: dict) -> float:
    media = audio_media(project, item) or {}
    full = float(media.get("duration") or 0.0)
    t_out = full if item.get("out") is None else float(item["out"])
    return max(0.1, (t_out - float(item.get("in") or 0.0)) / float(item.get("speed") or 1.0))


def track_busy(project: dict, key: str, start: float, length: float) -> bool:
    """Whether a clip on music track `key` plays somewhere in [start, start + length), so the track can't take
    another clip there (mirror of trackBusy in components/tl-tracks.js). The voice rows never are."""
    if key == VOICE_TRACK:
        return False
    return any(
        audio_track(a) == key
        and start < float(a.get("start") or 0.0) + audio_length(project, a) - 1e-3
        and float(a.get("start") or 0.0) < start + length - 1e-3
        for a in project.get("audio", [])
    )


def _span(project: dict, kind: str, item: dict) -> tuple[float, float]:
    start = float(item.get("start") or 0.0)
    if kind == "audio":
        return start, audio_length(project, item)
    if kind == "caption":
        return start, float(item.get("end") or 0.0) - start
    return start, float(item.get("length") or MIN_ITEM)


def _is_still(project: dict, item: dict) -> bool:
    return (project.get("media") or {}).get(item.get("mediaId"), {}).get("kind") == "image"


def _clips(project: dict) -> list[dict]:
    pos = {s["id"]: i for i, s in enumerate(project["shots"])}
    clips = build_sequence(project)
    for clip in clips:
        clip["index"] = pos[clip["shot"]["id"]]
    return clips


def _clip_at(clips: list[dict], t: float) -> dict | None:
    """The clip that owns time t (the later clip inside a transition overlap)."""
    hit = None
    for clip in clips:
        if clip["start"] <= t + 1e-6:
            hit = clip
        else:
            break
    return hit


def timeline(project: dict) -> dict:
    """Where everything sits: picture clips in order, the items on the other tracks, markers."""
    clips = _clips(project)
    out_clips = [{
        "shotId": c["shot"]["id"], "index": c["index"], "name": c["shot"].get("name") or "", "source": c["source"],
        "takeId": (c["take"] or {}).get("id"), "start": r3(c["start"]), "length": r3(c["length"]),
        "in": r3(c["in"]), "out": r3(c["out"]), "speed": c["speed"], "disabled": bool(c["shot"].get("disabled")),
        "audioDetached": bool(c["shot"].get("audioDetached")), "pictureHidden": bool(c["shot"].get("pictureHidden")),
    } for c in clips]
    items = []
    for kind, key in LISTS.items():
        for item in project.get(key) or []:
            start, length = _span(project, kind, item)
            items.append({"type": kind, "id": item["id"], "start": r3(start), "length": r3(length),
                          "name": item.get("name") or (item.get("text") or "")[:40],
                          "keyframes": len(item.get("keyframes") or [])})
    items.sort(key=lambda x: (x["start"], x["type"]))
    markers = sorted(project.get("markers") or [], key=lambda m: m["start"])
    return {"duration": total_duration(clips), "clips": out_clips, "items": items, "markers": markers}


def _changed(old: dict, new: dict) -> set:
    return {k for k in old.keys() | new.keys() if old.get(k) != new.get(k)}


def change_at(before: dict, after: dict) -> float | None:
    """Where on the timeline the difference between two states of a project starts, for 跳到修改位置 after an
    undo or redo: the earliest start among the shots (their versions included), track items and markers that were
    added, removed or changed, at the place each holds in `after` (in `before` when it was removed). None when
    nothing with a place on the timeline changed (settings, cast, styles...)."""
    def by_id(p: dict, key: str) -> dict:
        return {x["id"]: x for x in p.get(key) or [] if isinstance(x, dict) and x.get("id")}

    times = []
    for key in (*LISTS.values(), "markers"):
        old, new = by_id(before, key), by_id(after, key)
        times += [float((new.get(k) or old[k]).get("start") or 0.0) for k in _changed(old, new)]
    old_takes, new_takes = before.get("takes") or {}, after.get("takes") or {}
    shots = _changed(by_id(before, "shots"), by_id(after, "shots"))
    shots |= {(new_takes.get(k) or old_takes[k]).get("shot") for k in _changed(old_takes, new_takes)}
    old_order, new_order = [s["id"] for s in before["shots"]], [s["id"] for s in after["shots"]]
    shots |= {a for a, b in zip(new_order, old_order) if a != b}  # a move shifts the shots between its two places
    if shots:
        starts = {c["shot"]["id"]: c["start"] for c in build_sequence(before)}
        starts.update({c["shot"]["id"]: c["start"] for c in build_sequence(after)})
        times += [starts[k] for k in shots if k in starts]
    return r3(max(0.0, min(times))) if times else None


# ---------------------------------------------------------------- targets
def _target(project: dict, clips: list[dict], kind: str, item_id: str | None, t: float) -> dict:
    """The clip an edit at t acts on: {type, item, start, length, min, clip?, still?}."""
    if kind == "shot":
        clip = next((c for c in clips if c["shot"]["id"] == item_id), None) if item_id else _clip_at(clips, t)
        if not clip:
            raise AppError("找不到這個鏡頭，或它不在剪輯序列裡" if item_id else "這個時間點沒有鏡頭")
        return {"type": "shot", "item": clip["shot"], "clip": clip, "start": clip["start"], "length": clip["length"],
                "min": MIN_VIDEO if clip["source"] == "video" else MIN_STILL}
    if kind not in LISTS:
        raise AppError("type 只能是 shot、overlay、audio、caption 或 adjust")
    items = project.get(LISTS[kind]) or []
    if item_id:
        item = next((x for x in items if x["id"] == item_id), None)
        if not item:
            raise AppError("找不到這個片段")
    else:
        item = next((x for x in items if _covers(project, kind, x, t)), None)
        if not item:
            raise AppError("這個時間點在這一軌沒有片段")
    start, length = _span(project, kind, item)
    still = kind == "overlay" and _is_still(project, item)
    return {"type": kind, "item": item, "clip": None, "start": start, "length": length, "still": still,
            "min": MIN_STILL if still else MIN_ITEM}


def _covers(project: dict, kind: str, item: dict, t: float) -> bool:
    start, length = _span(project, kind, item)
    return start < t < start + length


def _local(g: dict, t: float) -> float:
    local = t - g["start"]
    if local < g["min"] or g["length"] - local < g["min"]:
        raise AppError("時間點太靠近片段邊緣（或不在片段上），無法在這裡剪")
    return local


# ---------------------------------------------------------------- split and trim
def _tail_versions(project: dict, shot: dict, tail_id: str) -> tuple[list[dict], dict]:
    """Copies of the shot's versions for the tail of a cut (same files, ids of its own), so each half switches
    and regenerates on its own; a copy keeps its pairing (a reversed copy's parent) and the active picks follow."""
    takes = project.get("takes") or {}
    own = {k: x for k, x in takes.items() if x.get("shot") == shot["id"]}
    for key in ("activeVideo", "activeImage"):
        if shot.get(key) in takes:
            own.setdefault(shot[key], takes[shot[key]])  # a half cut before versions were copied
    ids = {k: new_id("t") for k in own}
    ops = [{"op": "take.add", "take": {**x, "id": ids[k], "shot": tail_id,
                                        **({"parent": ids[x["parent"]]} if x.get("parent") in ids else {})}}
           for k, x in own.items()]
    return ops, {key: ids[shot[key]] for key in ("activeVideo", "activeImage") if shot.get(key) in ids}


def split_ops(g: dict, t: float, local: float, project: dict) -> list[dict]:
    """The ops that cut a target in two, local seconds into it (t on the timeline)."""
    item, kind = g["item"], g["type"]
    if kind == "shot":
        clip = g["clip"]
        trans = item.get("transition") or {"type": "cut", "duration": 0.5}
        at = r3(clip["in"] + local * clip["speed"])
        video = clip["source"] == "video"
        head = {"trimOut": at} if video else {"duration": round(local, 2)}
        tail = {"trimIn": at, "trimOut": item.get("trimOut")} if video else {"duration": round(clip["length"] - local, 2)}
        sid = new_id("s")
        copies, active = _tail_versions(project, item, sid)
        if item.get("fadeOut"):  # the fades of its own sound stay at the two outer ends, as on an audio clip
            head["fadeOut"] = 0
        if item.get("fadeIn"):
            tail["fadeIn"] = 0
        if item.get("keyframes"):  # its picture's opacity keys: each half keeps what showed there
            head["keyframes"], tail["keyframes"] = split_keys(item, local)
        return [{"op": "shot.update", "id": item["id"], "patch": {**head, "transition": {**trans, "type": "cut"}}},
                *copies, {"op": "shot.add", "shot": {**item, **tail, **active, "id": sid}, "index": clip["index"] + 1}]
    head_keys, tail_keys = split_keys(item, local)
    t = r3(t)
    if kind == "overlay":
        moved = {} if g["still"] else {"in": r3(float(item.get("in") or 0) + local * overlay_speed(project, item))}
        rest = {**item, "id": new_id("o"), "start": t, **moved, "length": r3(g["length"] - local),
                **key_patch(item, tail_keys)}
        return [{"op": "overlay.update", "id": item["id"], "patch": {"length": r3(local), **key_patch(item, head_keys)}},
                {"op": "overlay.add", "item": rest}]
    if kind == "audio":
        cut = r3(float(item.get("in") or 0) + local * float(item.get("speed") or 1))
        return [{"op": "audio.update", "id": item["id"], "patch": {"out": cut, "fadeOut": 0, **key_patch(item, head_keys)}},
                {"op": "audio.add", "item": {**item, "id": new_id("a"), "track": audio_track(item), "start": t, "in": cut,
                                             "fadeIn": 0, **key_patch(item, tail_keys)}}]
    if kind == "adjust":
        return [{"op": "adjust.update", "id": item["id"], "patch": {"length": r3(local), **key_patch(item, head_keys)}},
                {"op": "adjust.add", "item": {**item, "id": new_id("adj"), "start": t, "length": r3(g["length"] - local),
                                              **key_patch(item, tail_keys)}}]
    tail = {**item, "id": new_id("c"), "start": t, "shot": None}
    if isinstance(item.get("kt"), list):  # the KTV wipe stays where it was on the timeline (vc/ktv.py)
        tail["kt"] = [r3(max(0.0, float(k) - local)) for k in item["kt"]]
    return [{"op": "caption.update", "id": item["id"], "patch": {"end": t}},
            {"op": "caption.add", "item": tail}]


def split(project: dict, t: float, kind: str = "shot", item_id: str | None = None) -> dict:
    g = _target(project, _clips(project), kind, item_id, t)
    ops = split_ops(g, t, _local(g, t), project)
    tail = ops[-1].get("shot") or ops[-1]["item"]
    return {"ops": ops, "label": SPLIT_LABEL[kind], "id": tail["id"]}


def split_all(project: dict, t: float) -> dict:
    """Cut every clip on every track that t crosses; clips too close to an edge stay whole."""
    clips = _clips(project)
    targets = []
    clip = _clip_at(clips, t)
    if clip:
        targets.append(_target(project, clips, "shot", clip["shot"]["id"], t))
    for kind, key in LISTS.items():
        targets += [_target(project, clips, kind, x["id"], t) for x in project.get(key) or []]
    ops: list[dict] = []
    for g in targets:
        local = t - g["start"]
        if local >= g["min"] and g["length"] - local >= g["min"]:
            ops += split_ops(g, t, local, project)
    if not ops:
        raise AppError("這個時間點沒有可以分割的片段")
    return {"ops": ops, "label": "分割所有軌道"}


def trim(project: dict, t: float, side: str, kind: str = "shot", item_id: str | None = None) -> dict:
    """side "start" removes the part before t, "end" the part after it. Later shots close up on the picture lane."""
    if side not in ("start", "end"):
        raise AppError("side 只能是 start 或 end")
    g = _target(project, _clips(project), kind, item_id, t)
    local = _local(g, t)
    item, left, t = g["item"], side == "start", r3(t)
    label = "向左裁剪" if left else "向右裁剪"
    if kind == "shot":
        clip = g["clip"]
        at = r3(clip["in"] + local * clip["speed"])
        if clip["source"] == "video":
            patch = {"trimIn": at} if left else {"trimOut": at}
        else:
            patch = {"duration": round(clip["length"] - local if left else local, 2)}
        if left:  # its picture's opacity keys stay on the same frames
            patch.update(key_patch(item, shift_keys(item, local)))
    elif kind == "overlay":
        t_in = item.get("in") if g["still"] else r3(float(item.get("in") or 0) + local * overlay_speed(project, item))
        patch = ({"start": t, "in": t_in, "length": r3(g["length"] - local), **key_patch(item, shift_keys(item, local))}
                 if left else {"length": r3(local)})
    elif kind == "audio":
        cut = r3(float(item.get("in") or 0) + local * float(item.get("speed") or 1))
        patch = {"start": t, "in": cut, **key_patch(item, shift_keys(item, local))} if left else {"out": cut}
    elif kind == "adjust":
        patch = ({"start": t, "length": r3(g["length"] - local), **key_patch(item, shift_keys(item, local))}
                 if left else {"length": r3(local)})
    else:
        patch = {"start": t} if left else {"end": t}
    return {"ops": [{"op": f"{kind}.update", "id": item["id"], "patch": patch}], "label": label}


# ---------------------------------------------------------------- picture and sound
def freeze(project: dict, t: float, length: float = FREEZE_LEN) -> dict:
    """Cut the video clip at t and put a still of that frame, `length` seconds, in between (before or after at an edge)."""
    clip = _clip_at(_clips(project), t)
    if not clip or clip["source"] != "video":
        raise AppError("這個時間點要是影片鏡頭才能定格")
    local = t - clip["start"]
    at = r3(min(clip["out"] - 0.04, clip["in"] + local * clip["speed"]))
    sid = new_id("s")
    still = {"op": "shot.add", "shot": {"id": sid, "name": "定格", "duration": r3(length)}, "index": clip["index"] + 1}
    if local < EDGE:
        ops, place = [{**still, "index": clip["index"]}], clip["start"]
    elif clip["length"] - local < EDGE:
        ops, place = [still], clip["start"] + clip["length"]
    else:
        g = {"type": "shot", "item": clip["shot"], "clip": clip}
        ops, place = [*split_ops(g, t, local, project), still], t
    ops += _detached_sound_ops(project, clip, place, length)
    job = {"kind": "lastframe", "shotId": clip["shot"]["id"],
           "payload": {"source": clip["take"]["id"], "target": "shot", "targetShot": sid, "at": at}}
    return {"ops": ops, "label": "定格", "job": job, "id": sid}


def freeze_overlay(project: dict, t: float, item_id: str | None = None, still_id: str | None = None) -> dict:
    """freeze for an upper-track video clip: without still_id it queues the grab, whose job calls it again with the
    picture's id. Later clips on the track stay put, so it needs FREEZE_LEN free after the clip."""
    g = _target(project, [], "overlay", item_id, t)
    item, start, length, t_in = g["item"], g["start"], g["length"], float(g["item"].get("in") or 0.0)
    media, local, end = project["media"].get(item.get("mediaId")) or {}, t - start, start + length
    if media.get("kind") != "video":
        raise AppError("定格要用在影片片段（圖片本來就是靜止畫面）")
    if local < -1e-3 or local > length + 1e-3:
        raise AppError("播放頭不在這個片段上")
    local = min(max(local, 0.0), length)
    track = [o for o in project.get("overlays") or [] if o.get("layer") == item.get("layer") and o is not item]
    if any(s < end + FREEZE_LEN - 1e-3 and s + n > end + 1e-3 for s, n in (_span(project, "overlay", o) for o in track)):
        raise AppError(f"同一軌在這個片段後面 {FREEZE_LEN:g} 秒內還有片段，沒有空位放定格，請先移開")
    if not still_id:
        speed = overlay_speed(project, item)
        at = r3(max(0.0, min(min(float(media.get("duration") or 1e9), t_in + length * speed) - 0.04, t_in + local * speed)))
        return {"ops": [], "label": "定格", "job": {"kind": "lastframe", "shotId": None, "payload": {
            "overlay": item["id"], "t": r3(t), "source": media["id"], "at": at}}}
    if local < EDGE:
        ops, place = [{"op": "overlay.update", "id": item["id"], "patch": {"start": r3(start + FREEZE_LEN)}}], start
    elif length - local < EDGE:
        ops, place = [], end
    else:
        head, tail = split_ops(g, t, local, project)
        ops, place = [head, {**tail, "item": {**tail["item"], "start": r3(t + FREEZE_LEN)}}], t
    # The still holds the clip's place and look at that moment (its crop is static and copied as is); keyframes
    # don't move a frozen frame.
    keyed = {f: r3(value_at(item, f, local)) for f in ("x", "y", "w", "opacity", "rotation") if any(f in k for k in item.get("keyframes") or [])}
    frozen = {**{k: v for k, v in item.items() if k not in ("keyframes", "speed")}, **keyed, "id": new_id("o"), "mediaId": still_id,
              "name": f"{item.get('name') or '影片'}（定格）"[:120], "start": r3(place), "in": 0.0, "length": FREEZE_LEN}
    return {"ops": [*ops, {"op": "overlay.add", "item": frozen}], "label": "定格", "id": frozen["id"]}


def _detached_sound_ops(project: dict, clip: dict, place: float, length: float) -> list[dict]:
    """Keep the shot's detached sound under its picture when a still goes in at `place`, whatever the link
    toggle: a clip across `place` is cut there and its tail moves past the still, later ones move by its length."""
    ops: list[dict] = []
    for item in _footage_sound(project, clip["shot"]["id"], _file_of(project, clip["take"]["id"])):
        start = float(item.get("start") or 0.0)
        local = place - start
        if local >= MIN_ITEM and audio_length(project, item) - local >= MIN_ITEM:
            head, tail = split_ops({"type": "audio", "item": item}, place, local, project)
            ops += [head, {**tail, "item": {**tail["item"], "start": r3(place + length)}}]
        elif local < MIN_ITEM:
            ops.append({"op": "audio.update", "id": item["id"], "patch": {"start": r3(start + length)}})
    return ops


def _file_of(project: dict, take_id: str | None) -> str | None:
    """The footage a version shows; a reversed or stabilized copy counts as the footage it was made from."""
    takes = project.get("takes") or {}
    take = takes.get(take_id) or {}
    while (_is_reverse(take) or _is_stab(take)) and take.get("parent") in takes:
        take = takes[take["parent"]]
    return take.get("file")


def _footage_sound(project: dict, shot_id: str, file: str | None) -> list[dict]:
    """The detached sound of a shot and of the shots cut from the same footage."""
    return [a for a in project.get("audio") or []
            if a.get("shotId") and (a["shotId"] == shot_id or (file and _file_of(project, a.get("takeId")) == file))]


def detach(project: dict, shot_id: str | None = None, t: float | None = None) -> dict:
    """The shot's sound becomes an audio clip under it (takeId + shotId) and the shot plays silent."""
    clips = _clips(project)
    clip = (next((c for c in clips if c["shot"]["id"] == shot_id), None) if shot_id
            else _clip_at(clips, t) if t is not None else None)
    if not clip:
        raise AppError("找不到這個鏡頭，或它不在剪輯序列裡")
    shot = clip["shot"]
    if shot.get("audioDetached"):
        raise AppError("這個鏡頭的原聲已經分離了")
    if clip["source"] != "video" or not clip["take"].get("hasAudio"):
        raise AppError("這個鏡頭沒有聲音")
    aid = new_id("a")
    # The version's volume keys (爆音 lowered and hand-set) carry over as the clip's own keyframes, times the shot volume.
    level = float(shot.get("volume", 1))
    keys = source_keys(take_keys(clip["take"]), clip["in"], clip["speed"], clip["length"])
    # A sped shot's sound keeps its speed (the shot's speed is locked while its sound is detached).
    item = {"id": aid, "takeId": clip["take"]["id"], "shotId": shot["id"], "start": r3(clip["start"]),
            "in": r3(clip["in"]), "out": r3(clip["out"]), "name": f"{shot.get('name') or '鏡頭'} 原聲",
            **({"speed": clip["speed"]} if clip["speed"] != 1 else {}),
            **({"volume": shot["volume"]} if level != 1 else {}),
            **({"keyframes": [{**k, "volume": round(min(VOLUME_MAX, k["volume"] * level), 4)} for k in keys]} if keys else {}),
            # The fades, channel, 降噪, 去回音 and 壓縮器 set on the shot's sound go with it (the shot keeps its own for 還原).
            **{k: shot[k] for k in ("fadeIn", "fadeOut", "channel", "denoise", "dereverb", "comp") if shot.get(k)}}
    return {"ops": [{"op": "audio.add", "item": item}, {"op": "shot.update", "id": shot["id"], "patch": {"audioDetached": True}}],
            "label": "分離原聲", "id": aid}


def restore(project: dict, item_id: str) -> dict:
    """Undo a detach from the shot or its audio clip; shots cut from the same footage restore together (each half
    has its own copy of the version, so they are matched by file)."""
    audio = project.get("audio") or []
    hit = next((a for a in audio if a["id"] == item_id and a.get("shotId")), None)
    shot = next((s for s in project["shots"] if s["id"] == item_id and s.get("audioDetached")), None)
    shot_id = hit["shotId"] if hit else shot["id"] if shot else None
    if not shot_id:
        raise AppError("這不是已分離原聲的鏡頭或它的原聲片段")
    files = {_file_of(project, a.get("takeId")) for a in audio if a.get("shotId") == shot_id} - {None}
    items = [a for a in audio if a.get("shotId") and (a["shotId"] == shot_id or _file_of(project, a.get("takeId")) in files)]
    shots = [s for s in project["shots"]
             if s.get("audioDetached") and (s["id"] == shot_id or _file_of(project, s.get("activeVideo")) in files)]
    return {"ops": [*({"op": "audio.delete", "id": a["id"]} for a in items),
                    *({"op": "shot.update", "id": s["id"], "patch": {"audioDetached": False}} for s in shots)],
            "label": "還原原聲"}


def _is_reverse(take: dict | None) -> bool:
    return bool(take and (take.get("source") or {}).get("tool") == "reverse")


def reverse(project: dict, shot_id: str | None = None, t: float | None = None) -> dict:
    """Switch to the reversed copy (or back); the first time, a "reverse" job renders it."""
    shot = (next((s for s in project["shots"] if s["id"] == shot_id), None) if shot_id
            else (_clip_at(_clips(project), t) or {}).get("shot") if t is not None else None)
    take = shot and video_take(project, shot)
    if not take:
        raise AppError("倒放只能用在影片鏡頭")
    takes = project.get("takes") or {}
    other = (takes.get(take.get("parent")) if _is_reverse(take) else
             next((x for x in takes.values() if x.get("parent") == take["id"] and _is_reverse(x)
                   and x.get("kind") == "video" and x.get("duration")), None))
    if other:
        dur = float(take["duration"])
        trims = {"trimIn": r3(max(0.0, dur - shot["trimOut"])) if shot.get("trimOut") is not None else 0,
                 "trimOut": r3(dur - shot["trimIn"]) if (shot.get("trimIn") or 0) > 0 else None}
        return {"ops": [{"op": "shot.update", "id": shot["id"], "patch": {"activeVideo": other["id"], **trims}}],
                "label": "取消倒放" if _is_reverse(take) else "倒放"}
    if _is_reverse(take):
        raise AppError("找不到倒放前的原始影片")
    return {"ops": [], "label": "倒放", "job": {"kind": "reverse", "shotId": shot["id"], "payload": {"source": take["id"]}}}


def _is_stab(take: dict | None) -> bool:
    return bool(take and (take.get("source") or {}).get("tool") == "stabilize")


def stab_range(t_in: float, end: float, dur: float) -> tuple[float, float]:
    """The footage range a new stabilized copy of [t_in, end] renders: STAB_HANDLE seconds more each side."""
    return r3(max(0.0, t_in - STAB_HANDLE)), r3(min(dur, end + STAB_HANDLE))


def _same_range(copy: dict, span: tuple[float, float]) -> bool:
    src = copy.get("source") or {}
    return abs(float(src.get("start") or 0.0) - span[0]) <= 1e-3 and abs(float(src.get("end") or 0.0) - span[1]) <= 1e-3


def _stab_copy(pool: dict, parent_id: str, t_in: float, end: float, want: dict | None,
               span: tuple[float, float] | None = None) -> dict | None:
    """The newest stabilized copy of parent_id covering [t_in, end] (want: rendered with exactly those settings;
    None: any; span: rendered over exactly that range, as a new copy would be)."""
    fits = [x for x in pool.values() if x.get("parent") == parent_id and _is_stab(x) and x.get("kind") == "video"
            and x.get("duration") and float(x["source"].get("start") or 0.0) <= t_in + 1e-3
            and float(x["source"].get("end") or 0.0) >= end - 1e-3
            and (want is None or clean_stab(x["source"].get("settings")) == want)
            and (span is None or _same_range(x, span))]
    return fits[-1] if fits else None


def _stab_payload(source: str, t_in: float, end: float, dur: float, want: dict | None) -> dict:
    lo, hi = stab_range(t_in, end, dur)
    payload = {"source": source, "from": lo, "to": hi}
    return {**payload, "settings": want} if want is not None else payload


def stabilize(project: dict, shot_id: str | None = None, t: float | None = None, on: bool | None = None,
              settings: dict | None = None, renew: bool = False) -> dict:
    """Switch to a stabilized copy of the part the clip uses (or back). on None toggles, True makes sure it is
    stabilized, False that it is not. settings (media.STAB_DEFAULTS keys) picks how: a clip already stabilized
    another way goes back to its footage and on to a copy made with these settings. The copy starts at
    source["start"] of the footage it was made from, so trims shift by that much; when no copy fits, a "stabilize"
    job renders the clip's range plus STAB_HANDLE seconds each side (the clip plays the footage meanwhile). renew
    (with settings) takes only a copy over exactly that range (stab_range), as auto-stabilize predicts its zoom:
    one made before the clip was trimmed is rendered again."""
    shot = (next((s for s in project["shots"] if s["id"] == shot_id), None) if shot_id
            else (_clip_at(_clips(project), t) or {}).get("shot") if t is not None else None)
    take = shot and video_take(project, shot)
    if not take:
        raise AppError("防抖只能用在影片鏡頭")
    want = None if settings is None else clean_stab(settings)
    takes = project.get("takes") or {}
    t_in, t_out = float(shot.get("trimIn") or 0.0), shot.get("trimOut")
    lead: list[dict] = []
    if _is_stab(take):
        parent = takes.get(take.get("parent"))
        if not parent:
            raise AppError("找不到防抖前的原始影片")
        start = float(take["source"].get("start") or 0.0)
        out = start + float(t_out if t_out is not None else take["duration"])
        reaches_end = t_out is None and out >= float(parent.get("duration") or 0.0) - 1e-3
        back = {"op": "shot.update", "id": shot["id"],
                "patch": {"activeVideo": parent["id"], "trimIn": r3(start + t_in),
                          "trimOut": None if reaches_end else r3(out)}}
        if on is False or (on is None and want is None):
            return {"ops": [back], "label": "取消防抖"}
        span = stab_range(start + t_in, out, float(parent.get("duration") or 0.0))
        if want is None or (clean_stab(take["source"].get("settings")) == want and (not renew or _same_range(take, span))):
            return {"ops": [], "label": "防抖"}
        take, t_in, t_out, lead = parent, start + t_in, back["patch"]["trimOut"], [back]
    elif on is False:
        raise AppError("這個鏡頭沒有防抖")
    dur = float(take["duration"])
    end = float(t_out) if t_out is not None else dur
    have = _stab_copy(takes, take["id"], t_in, end, want, stab_range(t_in, end, dur) if renew and want else None)
    if have:
        start = float(have["source"].get("start") or 0.0)
        trims = {"trimIn": r3(max(0.0, t_in - start)),
                 "trimOut": r3(min(end - start, float(have["duration"]))) if t_out is not None else None}
        return {"ops": [{"op": "shot.update", "id": shot["id"], "patch": {"activeVideo": have["id"], **trims}}],
                "label": "防抖"}
    return {"ops": lead, "label": "防抖",
            "job": {"kind": "stabilize", "shotId": shot["id"], "payload": _stab_payload(take["id"], t_in, end, dur, want)}}


def stabilize_shots(project: dict, ids: list[str], on: bool, settings: dict | None = None) -> dict:
    """stabilize for several shots in one undo step: on stabilizes the video shots not yet stabilized (with
    settings: also those stabilized another way), off switches the stabilized ones back; the rest are left alone.
    Copies not rendered yet come back as "jobs"."""
    videos = [s for s in project["shots"] if s["id"] in ids and video_take(project, s)]
    if not videos:
        raise AppError("防抖只能用在影片鏡頭")
    want = None if settings is None or not on else clean_stab(settings)

    def needs(shot: dict) -> bool:
        take = video_take(project, shot)
        if not on:
            return _is_stab(take)
        return not _is_stab(take) or (want is not None and clean_stab(take["source"].get("settings")) != want)

    picked = [s for s in videos if needs(s)]
    if not picked:
        raise AppError(("選取的影片鏡頭都已經用這組設定防抖" if want else "選取的影片鏡頭都已經防抖") if on
                       else "選取的鏡頭都沒有防抖")
    plans = [stabilize(project, s["id"], on=on, settings=want) for s in picked]
    return {"ops": [o for p in plans for o in p["ops"]], "label": f"{len(picked)} 個鏡頭{'防抖' if on else '取消防抖'}",
            "jobs": [p["job"] for p in plans if p.get("job")]}


def stabilize_overlay(project: dict, item_id: str | None = None, t: float | None = None, on: bool | None = None,
                      settings: dict | None = None, renew: bool = False) -> dict:
    """stabilize for an upper-track clip: the copy is a media item (parent, source like a shot's copy) and "in"
    shifts by its start. The length stays, so a clip that ran past the footage's end runs past the copy's. renew as
    for stabilize."""
    item = _target(project, [], "overlay", item_id, 0.0 if t is None else t)["item"]
    media = project["media"].get(item.get("mediaId")) or {}
    if media.get("kind") != "video" or not media.get("duration"):
        raise AppError("防抖只能用在影片片段")
    want = None if settings is None else clean_stab(settings)
    t_in = float(item.get("in") or 0.0)
    lead: list[dict] = []
    if _is_stab(media):
        if media.get("parent") not in project["media"]:
            raise AppError("找不到防抖前的原始影片")
        back = {"op": "overlay.update", "id": item["id"], "patch": {
            "mediaId": media["parent"], "in": r3(float(media["source"].get("start") or 0.0) + t_in)}}
        if on is False or (on is None and want is None):
            return {"ops": [back], "label": "取消防抖"}
        parent = project["media"][media["parent"]]
        at = back["patch"]["in"]
        span = stab_range(at, min(float(parent.get("duration") or 0.0),
                                  at + float(item.get("length") or 0.0) * overlay_speed(project, item)),
                          float(parent.get("duration") or 0.0))
        if want is None or (clean_stab(media["source"].get("settings")) == want and (not renew or _same_range(media, span))):
            return {"ops": [], "label": "防抖"}
        media, t_in, lead = parent, at, [back]
    elif on is False:
        raise AppError("這個片段沒有防抖")
    dur = float(media["duration"])
    end = min(dur, t_in + float(item.get("length") or 0.0) * overlay_speed(project, item))
    have = _stab_copy(project["media"], media["id"], t_in, end, want, stab_range(t_in, end, dur) if renew and want else None)
    if have:
        start = float(have["source"].get("start") or 0.0)
        return {"ops": [{"op": "overlay.update", "id": item["id"],
                         "patch": {"mediaId": have["id"], "in": r3(max(0.0, t_in - start))}}], "label": "防抖"}
    return {"ops": lead, "label": "防抖",
            "job": {"kind": "stabilize", "shotId": None,
                    "payload": {"overlay": item["id"], **_stab_payload(media["id"], t_in, end, dur, want)}}}


def _shot_volume(project: dict, shot_id: str, db: float, t_in: float | None, t_out: float | None) -> dict:
    """A shot's own sound has one volume for the whole clip; a range inside it needs the sound detached."""
    clip = next((c for c in _clips(project) if c["shot"]["id"] == shot_id), None)
    if not clip:
        raise AppError("找不到這個鏡頭，或它不在剪輯序列裡")
    shot = clip["shot"]
    if shot.get("audioDetached"):
        raise AppError("這個鏡頭的原聲已經分離，請調整分離出的音訊片段")
    if clip["source"] != "video" or not clip["take"].get("hasAudio"):
        raise AppError("這個鏡頭沒有聲音")
    if (t_in is not None and t_in > clip["start"] + 1e-3) or (t_out is not None and t_out < clip["start"] + clip["length"] - 1e-3):
        raise AppError("鏡頭原聲只能整段調音量；只調一段要先分離成音訊片段（cmd: detach）")
    level = round(min(VOLUME_MAX, max(float(shot.get("volume", 1.0)), 0.001) * 10 ** (db / 20)), 4)
    return {"ops": [{"op": "shot.update", "id": shot_id, "patch": {"volume": level}}],
            "label": "調高原聲音量" if db > 0 else "調低原聲音量", "level": level, "partial": False}


def volume(project: dict, kind: str, item_id: str, db: float, t_in: float | None = None,
           t_out: float | None = None, t: float | None = None) -> dict:
    """Change an audio or upper-track clip's volume by db (a shot's own sound: the whole clip only); with
    t_in..t_out, only inside that range. "level" is the new volume: at the range's start, else at t (default
    the clip's start) when the volume is keyed."""
    if kind == "shot":
        return _shot_volume(project, item_id, db, t_in, t_out)
    if kind not in ("audio", "overlay"):
        raise AppError("只有 audio 與 overlay 片段有音量")
    g = _target(project, [], kind, item_id, 0.0)
    item, length = g["item"], g["length"]
    if g["still"]:
        raise AppError("圖片沒有聲音")
    f = 10 ** (db / 20)

    def scale(v: float) -> float:
        return round(min(VOLUME_MAX, max(float(v), 0.001) * f), 4)

    def base(t: float) -> float:
        return float(value_at(item, "volume", t, 1.0))

    ranged = t_in is not None and t_out is not None
    if not ranged and (t_in is not None or t_out is not None):
        raise AppError("in 與 out 要一起給，或都不給（整段）")
    a = min(max(t_in - g["start"], 0.0), length) if ranged else 0.0
    b = min(max(t_out - g["start"], 0.0), length) if ranged else length
    if b - a < 0.01:
        raise AppError("區域沒有蓋到這個片段")
    keys = item.get("keyframes") or []
    partial = a > 1e-3 or b < length - 1e-3
    if partial:
        work = {"keyframes": [{**k, "volume": scale(k["volume"])} if "volume" in k and a - 1e-3 <= k["t"] <= b + 1e-3 else k
                              for k in keys]}
        if a > 1e-3:
            work["keyframes"] = with_key(work, max(0.0, a - RAMP), {"volume": base(max(0.0, a - RAMP))})
        if b < length - 1e-3:
            work["keyframes"] = with_key(work, min(length, b + RAMP), {"volume": base(min(length, b + RAMP))})
        level = scale(base(a))
        work["keyframes"] = with_key(work, a, {"volume": level})
        patch = {"keyframes": with_key(work, b, {"volume": scale(base(b))})}
    elif any("volume" in k for k in keys):
        patch = {"keyframes": [{**k, "volume": scale(k["volume"])} if "volume" in k else k for k in keys]}
        level = scale(base(min(max((g["start"] if t is None else t) - g["start"], 0.0), length)))
    else:
        level = scale(item.get("volume", 1.0))
        patch = {"volume": level}
    return {"ops": [{"op": f"{kind}.update", "id": item["id"], "patch": patch}],
            "label": "調高音量" if db > 0 else "調低音量", "level": level, "partial": partial}


KEY_FIELDS = {"audio": {"volume": 1.0},
              "overlay": {"x": 0.0, "y": 0.0, "w": 0.35, "opacity": 1.0, "rotation": 0.0, "volume": 1.0},
              "adjust": {"grade": None, "opacity": 1.0}}


def _shot_key(project: dict, shot_id: str, t: float, values: dict | None) -> dict:
    """A key on a shot's own sound: the version's gainKeys, t in file seconds (so trims keep it), a volume that
    multiplies the shot volume."""
    g = _target(project, _clips(project), "shot", shot_id, t)
    clip = g["clip"]
    if clip["shot"].get("audioDetached"):
        raise AppError("這個鏡頭的原聲已經分離，請在分離出的音訊片段上加關鍵幀")
    if clip["source"] != "video" or not clip["take"].get("hasAudio"):
        raise AppError("這個鏡頭沒有聲音；鏡頭只能在原聲上加音量關鍵幀")
    if not g["start"] - 1e-3 <= t <= g["start"] + g["length"] + 1e-3:
        raise AppError("時間點不在這個片段上")
    if set(values or {}) - {"volume"}:
        raise AppError("鏡頭原聲的關鍵幀只能記：volume")
    at = clip["in"] + min(max(t - g["start"], 0.0), g["length"]) * clip["speed"]
    keys = {"keyframes": clip["take"].get("gainKeys") or []}
    level = {"volume": round(float(value_at(keys, "volume", at, 1.0)), 4), **(values or {})}
    return {"ops": [{"op": "take.update", "id": clip["take"]["id"], "patch": {"gainKeys": with_key(keys, at, level)}}],
            "label": "加入關鍵幀"}


def _shot_picture_key(project: dict, shot_id: str, t: float, values: dict) -> dict:
    """A key on a shot's picture opacity (淡入、淡出): shot.keyframes, t seconds into the clip. The first key starts
    from the transform's opacity."""
    if set(values) - {"opacity"}:
        raise AppError("鏡頭畫面的關鍵幀只能記：opacity（音量關鍵幀請另外加）")
    g = _target(project, _clips(project), "shot", shot_id, t)
    shot = g["clip"]["shot"]
    if not g["start"] - 1e-3 <= t <= g["start"] + g["length"] + 1e-3:
        raise AppError("時間點不在這個片段上")
    local = min(max(t - g["start"], 0.0), g["length"])
    opacity = max(0.0, min(1.0, float(values["opacity"])))
    return {"ops": [{"op": "shot.update", "id": shot["id"],
                     "patch": {"keyframes": with_key(shot, local, {"opacity": round(opacity, 4)})}}],
            "label": "加入關鍵幀"}


def keyframe(project: dict, kind: str, item_id: str, t: float, values: dict | None = None) -> dict:
    """A key at t holding what the clip shows and plays there; values (field: value) replace those."""
    if kind == "shot":
        if values and "opacity" in values:
            return _shot_picture_key(project, item_id, t, values)
        return _shot_key(project, item_id, t, values)
    if kind not in KEY_FIELDS:
        raise AppError("只有鏡頭原聲、overlay、audio 與 adjust 片段能加關鍵幀；字幕不能加")
    g = _target(project, [], kind, item_id, t)
    item = g["item"]
    if not g["start"] - 1e-3 <= t <= g["start"] + g["length"] + 1e-3:
        raise AppError("時間點不在這個片段上")
    local = min(max(t - g["start"], 0.0), g["length"])
    fields = dict(KEY_FIELDS[kind])
    if g["still"]:
        del fields["volume"]
    extra = set(values or {}) - set(fields)
    if extra:
        raise AppError(f"這種片段的關鍵幀只能記：{'、'.join(fields)}")
    if kind == "adjust":
        # Only the fields asked for, or (K, 在播放頭加入) the grade plus the fade once it has keys: an opacity key
        # where only the grade was meant would start a fade nobody asked for.
        faded = any("opacity" in k for k in item.get("keyframes") or [])
        asked = set(values or {}) or {"grade", *(["opacity"] if faded else [])}
        current = {**({"grade": clean_grade(value_at(item, "grade", local))} if "grade" in asked else {}),
                   **({"opacity": round(float(value_at(item, "opacity", local, 1.0)), 4)} if "opacity" in asked else {})}
    else:
        current = {f: round(float(value_at(item, f, local, d)), 4) for f, d in fields.items()}
    return {"ops": [{"op": f"{kind}.update", "id": item["id"],
                     "patch": {"keyframes": with_key(item, local, {**current, **(values or {})})}}],
            "label": "加入關鍵幀"}


# ---------------------------------------------------------------- dispatch
def _num(data: dict, key: str, required: bool = True) -> float | None:
    v = data.get(key)
    if v is None and not required:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise AppError(f"{key} 要是數字")
    return float(v)


def _id(data: dict, key: str = "id") -> str | None:
    v = data.get(key)
    return str(v) if v else None


def plan(project: dict, data: dict) -> dict:
    """{ops, label, job?, id?, level?} for one command: data is {"cmd": ..., parameters}."""
    cmd = data.get("cmd")
    kind = str(data.get("type") or "shot")
    if cmd == "split":
        return split(project, _num(data, "t"), kind, _id(data))
    if cmd == "splitAll":
        return split_all(project, _num(data, "t"))
    if cmd == "closeSlideGap":
        from .slidegap import close_slide_gap  # it builds on this module
        return close_slide_gap(project, _num(data, "t"), _id(data, "layer"))
    if cmd == "trim":
        return trim(project, _num(data, "t"), str(data.get("side") or ""), kind, _id(data))
    if cmd == "freeze":
        length = _num(data, "length", False)
        if kind == "overlay":
            if length is not None:
                raise AppError("定格長度只能用在鏡頭，上方影片片段的定格固定 5 秒")
            return freeze_overlay(project, _num(data, "t"), _id(data))
        if length is not None and not MIN_STILL <= length <= MAX_STILL:
            raise AppError(f"定格長度要在 {MIN_STILL:g} 到 {MAX_STILL:g} 秒之間")
        return freeze(project, _num(data, "t"), FREEZE_LEN if length is None else length)
    if cmd == "detach":
        return detach(project, _id(data), _num(data, "t", False))
    if cmd == "restore":
        if not _id(data):
            raise AppError("restore 要給 id（鏡頭或它的原聲片段）")
        return restore(project, _id(data))
    if cmd == "reverse":
        return reverse(project, _id(data), _num(data, "t", False))
    if cmd == "stabilize":
        on = data.get("on")
        if on is not None and not isinstance(on, bool):
            raise AppError("stabilize 的 on 要是 true、false 或不給（切換）")
        if kind == "overlay":
            return stabilize_overlay(project, _id(data), _num(data, "t", False), on, data.get("settings"))
        return stabilize(project, _id(data), _num(data, "t", False), on, data.get("settings"))
    if cmd == "stabilizeShots":
        ids = data.get("ids")
        if not isinstance(ids, list) or not ids:
            raise AppError("stabilizeShots 要給 ids（鏡頭 id 陣列）")
        return stabilize_shots(project, [str(x) for x in ids], data.get("on", True) is not False,
                               data.get("settings"))
    if cmd == "erase":
        on = data.get("on")
        if on is not None and not isinstance(on, bool):
            raise AppError("erase 的 on 要是 true、false 或不給（切換）")
        if kind != "shot":
            raise AppError("擦除只能用在鏡頭")
        from .erase import command as erase  # it builds on this module
        return erase(project, _id(data), _num(data, "t", False), on)
    if cmd == "volume":
        if not _id(data):
            raise AppError("volume 要給片段 id")
        return volume(project, kind, _id(data), _num(data, "db"), _num(data, "in", False), _num(data, "out", False),
                      _num(data, "t", False))
    if cmd == "mute":
        ids = data.get("ids")
        if ids is not None and (not isinstance(ids, list) or not ids):
            raise AppError("ids 要是片段 id 陣列")
        targets = [str(x) for x in ids] if ids else [_id(data)] if _id(data) else []
        if not targets:
            raise AppError("mute 要給片段 id（id 或 ids）")
        from .mute import mute  # it builds on this module
        return mute(project, kind, targets, _num(data, "in"), _num(data, "out"))
    if cmd == "cutRange":
        ids = data.get("ids")
        if ids is not None and not isinstance(ids, list):
            raise AppError("ids 要是片段 id 陣列")
        from .rangecut import cut_range  # it builds on this module
        return cut_range(project, str(data.get("mode") or ""), _num(data, "in"), _num(data, "out"), kind,
                         [str(x) for x in ids or []], data.get("link", True) is not False)
    if cmd == "keyframe":
        values = data.get("values")
        if values is not None and not isinstance(values, dict):
            raise AppError("values 要是 {欄位: 值}")
        if not _id(data):
            raise AppError("keyframe 要給片段 id")
        return keyframe(project, kind, _id(data), _num(data, "t"), values)
    if cmd in ("roll", "slip", "slide"):
        if not _id(data):
            raise AppError(f"{cmd} 要給鏡頭 id")
        from . import trimtool  # it builds on this module
        return getattr(trimtool, cmd)(project, _id(data), _num(data, "by"), data.get("keepSound") is True)
    from . import multicam, twins  # both build on this module
    if cmd in multicam.CMDS:
        return multicam.command(project, cmd, data)
    if cmd in twins.CMDS:
        return twins.CMDS[cmd](project, data)
    raise AppError("不支援的剪輯指令，可用：split、splitAll、closeSlideGap、trim、freeze、detach、restore、reverse、stabilize、"
                   "stabilizeShots、erase、volume、mute、cutRange、keyframe、roll、slip、slide"
                   + "".join(f"、{c}" for c in (*multicam.CMDS, *twins.CMDS)))
