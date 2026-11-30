"""Picture analysis endpoints: measure a picture, white balance / expose shots (vc/autocolor.py), and track a
shot's blur or mosaic box along what it covers (vc/masktrack.py)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from .. import autocolor, masktrack
from ..server import Request, Router
from ..util import AppError

if TYPE_CHECKING:
    from ..app import App


def register(router: Router, app: App) -> None:
    store = app.store

    @router.route("POST", "/api/projects/{pid}/analyze")
    def analyze(req: Request) -> dict:
        """Stats of one picture (shot + t, overlay + t, media + t, or the timeline time at), the x/y/size patch,
        and a suggested white balance block. Changes nothing."""
        pid = req.params["pid"]
        return autocolor.analyze(app.media(), store.project_dir(pid), store.get(pid), req.json_object())

    @router.route("POST", "/api/projects/{pid}/auto-color")
    def auto_color(req: Request) -> dict:
        """Automatic white balance and/or exposure on shots (body.ids, default every shot in the sequence),
        written to each shot's grade.wb as one undo step; dryRun true only reports."""
        pid = req.params["pid"]
        body = req.json_object()
        ops, report = autocolor.auto_color(app.media(), store.project_dir(pid), store.get(pid), body)
        if body.get("dryRun"):
            return {"changed": False, "shots": report}
        label = str(body.get("label") or "自動調色")[:80]
        res = store.apply(pid, ops, origin="user", label=label)
        return {**res, "shots": report}

    @router.route("POST", "/api/projects/{pid}/shots/{sid}/masks/{index}/track")
    def track_mask(req: Request) -> dict:
        """Track mask `index` of a video shot from clip time body.t (seconds into the clip, default 0) and store
        its path as one undo step; body.clear true removes the path instead. Returns the apply result and stats."""
        pid, sid = req.params["pid"], req.params["sid"]
        try:
            index = int(req.params["index"])
        except ValueError as e:
            raise AppError("遮罩編號要是整數") from e
        body = req.json_object()
        project = store.get(pid)
        shot = next((s for s in project.get("shots") or [] if s.get("id") == sid), None)
        if not shot:
            raise AppError("找不到這個鏡頭", 404)
        masks = shot.get("masks") or []
        if not 0 <= index < len(masks):
            raise AppError("找不到這個遮罩", 404)
        if body.get("clear"):
            stats: dict = {"points": 0}
            track: list = []
            label = "清除遮罩追蹤"
        else:
            try:
                t = float(body.get("t") or 0)
            except (TypeError, ValueError) as e:
                raise AppError("t 要是秒數") from e
            stats = masktrack.track_mask(app.media(), store.project_dir(pid), project, sid, index, t)
            track = stats.pop("track")
            label = "遮罩追蹤"
        new = [{**m, "track": track} if i == index else m for i, m in enumerate(masks)]
        res = store.apply(pid, [{"op": "shot.update", "id": sid, "patch": {"masks": new}}], origin="user", label=label)
        return {**res, **stats}
