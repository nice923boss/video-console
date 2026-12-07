"""Cut an I/O range out (Backspace or Delete on the edit page after an R range, web/js/components/tl-commands.js
cutRange; POST /edit "cutRange"), as one undo step.

mode "clips" (Backspace): the selected clips are cut at both ends of the range and the part inside goes, leaving
a gap. A shot's own sound (the 原聲 lane) cannot leave a gap without one in the picture, so its part inside is cut
the same way and silenced (volume 0).
mode "picture" (Delete): every track is cut at both ends, as splitAll (Shift+Alt+B) at each, and the shots inside
are deleted; with the link toggle on the other tracks follow as a shot delete does (linked.py). A caption the
cuts split whose pieces meet again afterwards (the one line spoken across the range) is joined back into one."""
from __future__ import annotations

import copy

from .edits import LISTS, _clips, _span, _target, r3, split_all, split_ops
from .ops import apply_ops
from .util import AppError


def _inside(start: float, length: float, t_in: float, t_out: float) -> bool:
    """A piece lies in the range when most of it does (a clip too near an end to cut there still counts by its bulk)."""
    return length > 0 and min(t_out, start + length) - max(t_in, start) >= length / 2


EPS = 1e-3


def _split_from(ops: list[dict]) -> dict[str, str]:
    """caption piece id -> the caption it was cut off (split_ops: the update of the head, then the add of the tail)."""
    origin: dict[str, str] = {}
    for step in ops:
        inner = step.get("ops") or [step]
        for head, tail in zip(inner, inner[1:]):
            if head["op"] == "caption.update" and tail["op"] == "caption.add":
                origin[tail["item"]["id"]] = head["id"]
    return origin


def _join_captions(before: dict, work: dict, ops: list[dict]) -> list[dict]:
    """Ops that join back the pieces of a caption the cuts split that now meet on their row (the part over the
    range went with the shots and the tail closed up to the head; with the link toggle off all of them stayed)."""
    origin = _split_from(ops)

    def root(cid: str) -> str:
        while cid in origin:
            cid = origin[cid]
        return cid

    orig = {c["id"]: c for c in before.get("captions") or []}
    pieces: dict[str, list[dict]] = {}
    for c in work.get("captions") or []:
        pieces.setdefault(root(c["id"]), []).append(c)
    out = []
    for cid, group in pieces.items():
        group.sort(key=lambda c: float(c.get("start") or 0.0))
        if len(group) < 2 or group[0]["id"] != cid or cid not in orig:
            continue
        head, end, gone = group[0], float(group[0]["end"]), []
        for c in group[1:]:
            if abs(float(c["start"]) - end) > EPS or c.get("track") != head.get("track") or c.get("text") != head.get("text"):
                break
            end, gone = float(c["end"]), [*gone, c["id"]]
        if not gone:
            continue
        patch: dict = {"end": r3(end)}
        src = orig[cid]
        if isinstance(src.get("kt"), list):  # marks over the cut-out part go to where it was cut
            s0 = float(src["start"])
            cut = (float(src["end"]) - s0) - (end - float(head["start"]))
            at = float(head["end"]) - float(head["start"])
            patch["kt"] = [r3(k if k <= at else at if k <= at + cut else k - cut) for k in map(float, src["kt"])]
        out += [*({"op": "caption.delete", "id": g} for g in gone), {"op": "caption.update", "id": cid, "patch": patch}]
    return out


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
    apply_ops(work, [ops[-1]], {})
    ops += _join_captions(project, work, ops)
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
