"""W on the edit page (closeSlideGap): shortens the speaker's pause at a slide change in a course video.

It does what these keys do by hand: split every track at the playhead, pick the slide track (2) and go to its next
edit (↓), split every track there, delete the picture in between with the other tracks following it, then delete
the scrap of the line before that the second cut left and pull the next line back to the cut. One undo step, and
the other tracks always follow (the edit page's link toggle does not apply: closing the gap is the point).
"""
from __future__ import annotations

import copy

from .edits import MIN_ITEM, _is_still, _span, r3, split_all
from .ops import apply_ops
from .sequence import build_sequence
from .util import AppError

MAX_GAP = 10.0  # seconds: a slide change further from the playhead than this is not the pause being cut
TALKING = 1.0  # seconds a line may run on past the change and still be a caption lingering over the pause
JOIN = 1.0  # seconds of silence after the change the next line is pulled back over
EPS = 1e-3


def _at(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _slide_track(layer: dict) -> bool:
    return "投影片" in (layer.get("name") or "")


def _layer_at(project: dict, t: float, layer: str | None) -> str:
    """The given track, else the slide track under t: one named 投影片 (the course SKILL's track, its clips may
    be a screen recording), else the top one with a picture under t. W in web/js/components/tl-edit.js picks
    the same one."""
    layers = project.get("layers") or []
    if layer:
        if not any(x["id"] == layer for x in layers):
            raise AppError("找不到這條上層軌")
        return layer
    under = []  # (track, clip under t), top track first
    for x in reversed(layers):
        for o in project.get("overlays") or []:
            start, length = _span(project, "overlay", o)
            if o.get("layer") == x["id"] and start - EPS <= t < start + length - EPS:
                under.append((x, o))
    for x, o in [*(u for u in under if _slide_track(u[0])), *(u for u in under if _is_still(project, u[1]))]:
        return x["id"]
    raise AppError("播放頭位置沒有投影片（要有名稱含「投影片」的上層軌，或上層軌的圖片片段）")


def _next_edit(project: dict, layer: str, t: float) -> float:
    edges = []
    for o in project.get("overlays") or []:
        if o.get("layer") == layer:
            start, length = _span(project, "overlay", o)
            edges += [start, start + length]
    later = [e for e in edges if e > t + EPS]
    if not later:
        raise AppError("播放頭之後這條軌沒有下一張投影片")
    return r3(min(later))


def _check_captions(project: dict, t0: float, t1: float) -> None:
    """Refuses a cut that would take speech: a line starting inside it, or a line running on well past the change."""
    for c in project.get("captions") or []:
        start, end = float(c.get("start") or 0.0), float(c.get("end") or 0.0)
        # A line starting less than MIN_ITEM before t0 is not split there and would go with the cut.
        if t0 - MIN_ITEM < start < t1 - EPS:
            raise AppError(f"播放頭到下一張投影片之間有字幕開頭（{_at(start)}），剪掉會剪到講話")
        if start < t1 and end - t1 > TALKING + EPS:
            raise AppError(f"上一句字幕在下一張投影片開頭後還有 {end - t1:.1f} 秒，講者可能還在講話，這裡請手動剪")


def _cut(work: dict, t: float) -> list[dict]:
    """splitAll at t, applied to work; [] when every track already has an edit at t (split_all's only refusal)."""
    try:
        ops = split_all(work, t)["ops"]
    except AppError:
        return []
    apply_ops(work, [{"op": "linked", "ops": ops}], {})
    return ops


def close_slide_gap(project: dict, t: float, layer: str | None = None) -> dict:
    t0 = r3(t)
    t1 = _next_edit(project, _layer_at(project, t0, layer), t0)
    gap = r3(t1 - t0)
    if gap > MAX_GAP + EPS:
        raise AppError(f"下一張投影片在 {gap:g} 秒後，超過 {MAX_GAP:g} 秒，不像換頁停頓；請把播放頭移到停頓裡再按")
    if gap < MIN_ITEM - EPS:
        raise AppError("播放頭離下一張投影片開頭太近（不到 0.1 秒），沒有停頓可以剪")
    _check_captions(project, t0, t1)

    # Each stage is planned on a copy that already has the stages before it, as the keys would see it.
    work = copy.deepcopy(project)
    first = _cut(work, t0)
    second = _cut(work, t1)
    middle = [c for c in build_sequence(work) if c["start"] >= t0 - EPS and c["start"] + c["length"] <= t1 + EPS]
    if not middle or abs(middle[0]["start"] - t0) > EPS or abs(middle[-1]["start"] + middle[-1]["length"] - t1) > EPS:
        raise AppError("播放頭或下一張投影片開頭離鏡頭剪接點太近（不到 0.1 秒），稍微移動播放頭再按")
    delete = [{"op": "shot.delete", "id": c["shot"]["id"]} for c in middle]
    apply_ops(work, [{"op": "linked", "ops": delete}], {})

    # The second cut split the line running over the change; its scrap past the change now starts at the cut.
    scraps = {o["item"]["id"] for o in second if o["op"] == "caption.add"}
    left = {c["id"]: c for c in work.get("captions") or []}
    fixes = [{"op": "caption.delete", "id": cid} for cid in sorted(scraps & left.keys())]
    rows: dict[str | None, dict] = {}  # caption row -> its first line at or after the change
    for c in sorted(project.get("captions") or [], key=lambda c: float(c.get("start") or 0.0)):
        if float(c.get("start") or 0.0) >= t1 - EPS:
            rows.setdefault(c.get("track"), c)
    for c in rows.values():
        now = left.get(c["id"])
        if now and EPS < float(now["start"]) - t0 <= JOIN + EPS:
            fixes.append({"op": "caption.update", "id": c["id"], "patch": {"start": t0}})

    ops = [*({"op": "linked", "ops": s} for s in (first, second) if s), {"op": "linked", "ops": delete}, *fixes]
    return {"ops": ops, "label": "縮短換頁停頓", "by": gap}
