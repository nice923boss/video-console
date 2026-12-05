"""Cut an I/O range out (Backspace or Delete on the edit page after an R range, web/js/components/tl-commands.js
cutRange; POST /edit "cutRange"), as one undo step.

mode "clips" (Backspace): the selected clips are cut at both ends of the range and the part inside goes, leaving
a gap. A shot's own sound (the 原聲 lane) cannot leave a gap without one in the picture, so its part inside is cut
the same way and silenced (volume 0).
mode "picture" (Delete): every track is cut at both ends, as splitAll (Shift+Alt+B) at each, and the shots inside
are deleted; with the link toggle on the other tracks follow as a shot delete does (linked.py)."""
from __future__ import annotations

import copy

from .edits import LISTS, _clips, _span, _target, split_all, split_ops
from .ops import apply_ops
from .util import AppError


def _inside(start: float, length: float, t_in: float, t_out: float) -> bool:
    """A piece lies in the range when most of it does (a clip too near an end to cut there still counts by its bulk)."""
    return length > 0 and min(t_out, start + length) - max(t_in, start) >= length / 2


def _wrap(ops: list[dict], link: bool, parked: bool) -> dict:
    """As POST /edit wraps shot edits: linked with the link toggle on; otherwise only parked shots get their items back."""
    if link:
        return {"op": "linked", "ops": ops}
    return {"op": "linked", "ops": ops, "shift": False} if parked else {"op": "batch", "ops": ops}


def _cut_clips(project: dict, kind: str, ids: list[str], t_in: float, t_out: float) -> dict:
    work = copy.deepcopy(project)
    picked, ops = set(ids), []
    for t in (t_out, t_in):  # the out end first, so the piece cut off at the in end is the one inside
        for item_id in sorted(picked):
            try:
                g = _target(work, _clips(work), kind, item_id, t)
            except AppError:
                continue
            local = t - g["start"]
            if local < g["min"] or g["length"] - local < g["min"]:
                continue
            step = split_ops(g, t, local, work)
            apply_ops(work, step, {})
            ops += step
            picked.add((step[-1].get("shot") or step[-1]["item"])["id"])
    if kind == "shot":
        gone = [{"op": "shot.update", "id": c["shot"]["id"], "patch": {"volume": 0.0}} for c in _clips(work)
                if c["shot"]["id"] in picked and _inside(c["start"], c["length"], t_in, t_out)]
        label = "區域原聲靜音"
    else:
        gone = [{"op": f"{kind}.delete", "id": x["id"]} for x in work.get(LISTS[kind]) or []
                if x["id"] in picked and _inside(*_span(work, kind, x), t_in, t_out)]
        label = "區域刪除片段"
    if not gone:
        raise AppError("區域沒有蓋到選取的片段")
    return {"ops": ops + gone, "label": label, "count": len(gone)}


def _cut_picture(project: dict, t_in: float, t_out: float, link: bool) -> dict:
    work = copy.deepcopy(project)
    parked = any(s.get("parked") for s in project["shots"])
    ops = []
    for t in (t_out, t_in):
        try:
            step = _wrap(split_all(work, t)["ops"], link, parked)
        except AppError:  # nothing crosses this end (a cut is already there)
            continue
        apply_ops(work, [step], {})
        ops.append(step)
    gone = [c["shot"]["id"] for c in _clips(work) if _inside(c["start"], c["length"], t_in, t_out)]
    if not gone:
        raise AppError("區域裡沒有鏡頭")
    ops.append(_wrap([{"op": "shot.delete", "id": i} for i in gone], link, parked))
    return {"ops": ops, "label": "區域剪掉畫面", "count": len(gone)}


def cut_range(project: dict, mode: str, t_in: float, t_out: float, kind: str = "shot",
              ids: list[str] | None = None, link: bool = True) -> dict:
    if t_out - t_in < 0.01:
        raise AppError("區域的出點要在入點後面")
    if mode == "picture":
        return _cut_picture(project, t_in, t_out, link)
    if mode != "clips":
        raise AppError("mode 只能是 clips 或 picture")
    if kind != "shot" and kind not in LISTS:
        raise AppError("type 只能是 shot、overlay、audio、caption 或 adjust")
    if not ids:
        raise AppError("cutRange clips 要給 ids（片段 id 陣列）")
    return _cut_clips(project, kind, ids, t_in, t_out)
