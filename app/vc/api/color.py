"""Picture analysis endpoints: measure a picture, white balance / expose shots (vc/autocolor.py), track a
shot's mask box along what it covers (vc/masktrack.py), and draw a picture or text mask (vc/maskstickers.py)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from .. import autocolor, camcolor, maskstickers, masktrack
from ..opfields import _masks
from ..server import FileResponse, Request, Router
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
        """Automatic white balance and/or exposure on shots (body.ids, default every shot in the sequence) and
        upper-track clips (body.overlays), written to each one's grade.wb as one undo step; dryRun true only
        reports."""
        pid = req.params["pid"]
        body = req.json_object()
        ops, report = autocolor.auto_color(app.media(), store.project_dir(pid), store.get(pid), body)
        if body.get("dryRun"):
            return {"changed": False, "shots": report}
        label = str(body.get("label") or "自動調色")[:80]
        res = store.apply(pid, ops, origin="user", label=label)
        return {**res, "shots": report}

    @router.route("GET", "/api/projects/{pid}/cam-color/{job}")
    def cam_color_report(req: Request) -> dict:
        """The report of a camcolor job (對齊主機位色調): per file and clip the status, reason, values and
        residuals; a clip whose grade changed after the measurement carries "stale". Changes nothing."""
        pid = req.params["pid"]
        return camcolor.public(camcolor.load_report(store.project_dir(pid), req.params["job"]), store.get(pid))

    @router.route("GET", "/api/projects/{pid}/cam-color/{job}/image")
    def cam_color_image(req: Request) -> FileResponse:
        """?clip= -> that clip's picture: one row per sample, columns now | proposed | main camera."""
        pid, job = req.params["pid"], req.params["job"]
        report = camcolor.load_report(store.project_dir(pid), job)
        name = next((c["image"] for f in report["files"] for c in f["clips"]
                     if c["id"] == req.query.get("clip") and c.get("image")), None)
        path = camcolor.report_dir(store.project_dir(pid), job) / name if name else None
        if path is None or not path.is_file():
            raise AppError("找不到這段的比對圖", 404)
        return FileResponse(path, cache="private, max-age=86400")

    @router.route("POST", "/api/projects/{pid}/cam-color/{job}/apply")
    def cam_color_apply(req: Request) -> dict:
        """Write the proposals of the ticked clips (body.ids) as one undo step; a clip whose grade changed after
        the measurement is skipped and listed."""
        pid, job = req.params["pid"], req.params["job"]
        body = req.json_object()
        report = camcolor.load_report(store.project_dir(pid), job)
        ops, skipped = camcolor.apply_ops(store.get(pid), report, body.get("ids"))
        if not ops:
            raise AppError("沒有可以套用的片段：" + ("；".join(f"{s['id']} {s['reason']}" for s in skipped[:5])
                                                   or "沒有勾選任何片段"))
        label = str(body.get("label") or "對齊主機位色調")[:80]
        res = store.apply(pid, ops, origin="user", label=label)
        return {**res, "applied": [op["id"] for op in ops], "skipped": skipped}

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

    @router.route("GET", "/api/projects/{pid}/mask-sticker")
    def mask_sticker(req: Request) -> FileResponse:
        """The PNG a picture (mode=image&media=) or text (mode=text&text=&font=&color=) mask shows, drawn w x h
        pixels as the export lays it over the frame; 404 when there is nothing to show."""
        pid, q = req.params["pid"], req.query
        try:
            w, h = int(q.get("w") or 0), int(q.get("h") or 0)
        except ValueError as e:
            raise AppError("w、h 要是整數") from e
        fields = {k: q[k] for k in ("mode", "media", "text", "font", "color") if q.get(k)}
        mask = _masks([{"x": 0, "y": 0, "w": 1, "h": 1, **fields}])[0]
        project_dir = store.project_dir(pid)
        rel = maskstickers.sticker(project_dir, mask, store.get(pid).get("media") or {}, w, h)
        if rel is None:
            raise AppError("這個遮罩沒有圖片或文字", 404)
        return FileResponse(project_dir / rel, cache="private, max-age=86400")
