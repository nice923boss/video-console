"""Silence a range of a clip's sound in one edit (S on the edit page after an R range, web/js/components/
tl-commands.js muteRange; POST /edit "mute"): four volume keys, the old level just outside each end and 0 at
both ends. A shot's own sound keys its version's gainKeys in file seconds, as edits._shot_key does."""
from __future__ import annotations

from typing import Any

from .edits import _clips, _target, with_key
from .keyframes import value_at
from .util import AppError

MUTE_RAMP = 0.03  # seconds a muted range's sound takes to fade out before it and back in after it (no click)


def _silence(keys: list[dict], level: Any, a: float, b: float, lo: float, hi: float, ramp: float) -> list[dict]:
    """Volume keys silent from a to b: a key keeping the old level `ramp` before a and after b (kept within
    lo..hi), and 0 at a and b; volume keys in between go, other fields on them stay. level(t) is the old volume."""
    left, right = max(lo, a - ramp), min(hi, b + ramp)
    edge = {left: round(float(level(left)), 4), right: round(float(level(right)), 4)}
    kept = []
    for k in keys:
        if "volume" in k and left + 1e-3 < k["t"] < right - 1e-3:
            rest = {f: v for f, v in k.items() if f != "volume"}
            if len(rest) > 1:
                kept.append(rest)
        else:
            kept.append(k)
    work = {"keyframes": kept}
    if a - left > 1e-3:
        work["keyframes"] = with_key(work, left, {"volume": edge[left]})
    work["keyframes"] = with_key(work, a, {"volume": 0.0})
    work["keyframes"] = with_key(work, b, {"volume": 0.0})
    if right - b > 1e-3:
        work["keyframes"] = with_key(work, right, {"volume": edge[right]})
    return work["keyframes"]


def _mute_shot(project: dict, shot_id: str, t_in: float, t_out: float, gains: dict) -> None:
    """Silence t_in..t_out of a shot's own sound in its version's gainKeys (file seconds); gains holds each
    version's keys so far, as two shots can share one."""
    clip = next((c for c in _clips(project) if c["shot"]["id"] == shot_id), None)
    if not clip:
        raise AppError("找不到這個鏡頭，或它不在剪輯序列裡")
    if clip["shot"].get("audioDetached"):
        raise AppError("這個鏡頭的原聲已經分離，請在分離出的音訊片段上靜音")
    if clip["source"] != "video" or not clip["take"].get("hasAudio"):
        raise AppError("這個鏡頭沒有聲音")
    a = min(max(t_in - clip["start"], 0.0), clip["length"])
    b = min(max(t_out - clip["start"], 0.0), clip["length"])
    if b - a < 0.01:
        raise AppError("區域沒有蓋到這個片段")
    take_id, speed = clip["take"]["id"], clip["speed"]
    keys = gains.get(take_id, clip["take"].get("gainKeys") or [])
    # Outside the clip the keys stay too (only not before the file's start), so a later trim outward plays as before.
    gains[take_id] = _silence(keys, lambda at: value_at({"keyframes": keys}, "volume", at, 1.0),
                              clip["in"] + a * speed, clip["in"] + b * speed, 0.0, float("inf"), MUTE_RAMP * speed)


def _mute_item(project: dict, kind: str, item_id: str, t_in: float, t_out: float) -> dict:
    if kind not in ("audio", "overlay"):
        raise AppError("只有鏡頭原聲、audio 與 overlay 片段有聲音")
    g = _target(project, [], kind, item_id, 0.0)
    item, length = g["item"], g["length"]
    if g["still"]:
        raise AppError("圖片沒有聲音")
    a = min(max(t_in - g["start"], 0.0), length)
    b = min(max(t_out - g["start"], 0.0), length)
    if b - a < 0.01:
        raise AppError("區域沒有蓋到這個片段")
    keys = _silence(item.get("keyframes") or [], lambda t: value_at(item, "volume", t, 1.0), a, b, 0.0, length,
                    MUTE_RAMP)
    return {"op": f"{kind}.update", "id": item["id"], "patch": {"keyframes": keys}}


def mute(project: dict, kind: str, ids: list[str], t_in: float, t_out: float) -> dict:
    """Silence t_in..t_out of each clip (a shot's own sound, or an audio or upper-track clip) with four volume
    keys: the old level MUTE_RAMP outside each end, 0 at both ends. With several ids, clips the range misses or
    that have no sound are skipped (an error only when none is left); "count" is how many were silenced."""
    if t_out - t_in < 0.01:
        raise AppError("區域太短，out 要在 in 後面")
    gains: dict[str, list[dict]] = {}
    out: list[dict] = []
    errors: list[str] = []
    count = 0
    for item_id in ids:
        try:
            if kind == "shot":
                _mute_shot(project, item_id, t_in, t_out, gains)
            else:
                out.append(_mute_item(project, kind, item_id, t_in, t_out))
            count += 1
        except AppError as exc:
            if len(ids) == 1:
                raise
            errors.append(str(exc))
    if not count:
        raise AppError(errors[0])
    out += [{"op": "take.update", "id": take_id, "patch": {"gainKeys": keys}} for take_id, keys in gains.items()]
    return {"ops": out, "label": "區域靜音", "count": count}
