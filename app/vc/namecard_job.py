"""kind "namecard": draw an animated name card (web/namecard.html, web/js/lib/namecard.js) into a transparent WebM
with p5render.py's headless-browser renderer, then put it in the library and on the timeline.

payload {card, start} adds a new card at `start` on the top picture track (a new track when that one is busy
there); payload {card, media} draws an existing card again with new words or colours and swaps its file (one
undo step, like a p5 re-render)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from .jobs import JobControl
from .media import Media
from .namecard import card_label, clean_card
from .p5render import LANE, find_browser, render
from .paths import WEB_DIR
from .placing import layer_spans, new_overlay
from .store import ProjectStore
from .takes import IMPORT_DIR, new_media, relink_ops, stage_file
from .util import AppError, new_id

KIND = "namecard"
PAGE = WEB_DIR / "namecard.html"
NO_BROWSER = "找不到 Microsoft Edge 或 Google Chrome：人名字卡要用瀏覽器畫圖"
EPS = 1e-3


def top_layer_ops(project: dict, start: float, length: float) -> tuple[str, list[dict]]:
    """The top picture track if it is free from start to start + length, else a new track above it."""
    layers = project.get("layers") or []
    if layers:
        lid = layers[-1]["id"]
        if all(sp["e"] <= start + EPS or sp["s"] >= start + length - EPS
               for sp in layer_spans(project.get("overlays"), lid)):
            return lid, []
    lid = new_id("l")
    return lid, [{"op": "layer.add", "layer": {"id": lid}}]


class NameCardJobs:
    def __init__(self, store: ProjectStore, media: Callable[[], Media]) -> None:
        self._store = store
        self._media = media

    def prepare(self, project: dict, payload: dict) -> dict:
        card = clean_card(payload.get("card"))
        if not find_browser():
            raise AppError(NO_BROWSER, 503)
        mid = payload.get("media")
        if mid:
            item = project["media"].get(str(mid))
            if item is None or not isinstance(item.get("namecard"), dict):
                raise AppError("找不到要重畫的人名字卡", 404)
            return {"title": f"人名字卡：{card_label(card)}", "lane": LANE, "shotId": None,
                    "payload": {"card": card, "media": item["id"]}}
        start = payload.get("start", 0)
        if isinstance(start, bool) or not isinstance(start, (int, float)) or start < 0:
            raise AppError("人名字卡的開始時間不正確")
        return {"title": f"人名字卡：{card_label(card)}", "lane": LANE, "shotId": None,
                "payload": {"card": card, "start": round(float(start), 3)}}

    def execute(self, ctl: JobControl) -> dict:
        work = self._store.project_dir(ctl.pid) / "media" / "cache" / f"job-{ctl.id}"
        work.mkdir(parents=True, exist_ok=True)
        try:
            return self._run(ctl, work)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _run(self, ctl: JobControl, work: Path) -> dict:
        p = ctl.payload
        card = p["card"]
        media = self._media()
        exe = media.require()
        if not media.has_encoder("libvpx-vp9"):
            raise AppError("這個 ffmpeg 沒有 libvpx-vp9 編碼器，做不出透明 WebM：請到「設定 › 依賴元件」安裝完整版 ffmpeg", 503)
        settings = self._store.get(ctl.pid)["settings"]
        width, height = int(settings["width"]), int(settings["height"])
        fps = float(settings.get("fps") or 30)
        out = work / "namecard.webm"
        query = f"card={quote(json.dumps(card, ensure_ascii=False))}&w={width}&h={height}"
        info = render(PAGE, KIND, {}, out, work, ffmpeg=exe, fps=fps, fallback_seconds=card["len"],
                      progress=ctl.progress, cancelled=ctl.cancelled, query=query)
        ctl.progress(0.92, "放進素材庫")
        pdir = self._store.project_dir(ctl.pid)
        mid = new_id("m")
        staged = stage_file(media, pdir, out, IMPORT_DIR, mid, cancelled=ctl.cancelled)
        if not staged.get("alphaCodec"):
            (pdir / staged["file"]).unlink(missing_ok=True)
            raise AppError("算出來的人名字卡沒有透明通道，沒有放上時間軸", 500)
        name = f"人名字卡 {card_label(card)}"
        with self._store.locked(ctl.pid):
            project = self._store.get(ctl.pid)
            if p.get("media"):
                item = project["media"].get(p["media"])
                if item is None:
                    raise AppError("人名字卡素材已被刪除，沒有換上重畫的影片", 410)
                ops = [*relink_ops(project, item, staged),
                       {"op": "media.update", "id": item["id"], "patch": {"namecard": card, "name": name}}]
                old = float(item.get("duration") or 0)
                for o in project.get("overlays") or []:
                    if o.get("mediaId") != item["id"]:
                        continue
                    patch = {}
                    # Clips that showed the whole old card show the whole new one, under the card's new name.
                    if not float(o.get("in") or 0) and abs(float(o.get("length") or 0) - old) < 0.05:
                        patch["length"] = staged["duration"]
                    if o.get("name") == item.get("name"):
                        patch["name"] = name[:120]
                    if patch:
                        ops.append({"op": "overlay.update", "id": o["id"], "patch": patch})
                self._store.apply(ctl.pid, ops, origin="job", label="修改人名字卡")
                return {"mediaIds": [item["id"]], "message": f"人名字卡已重畫（{info['frames']} 格）"}
            item = {**new_media(staged, name, mid), "namecard": card}
            length = float(staged.get("duration") or card["len"])
            lid, ops = top_layer_ops(project, p["start"], length)
            overlay = new_overlay(new_id("o"), item, lid, p["start"], width, height)
            ops = [{"op": "media.add", "media": item}, *ops, {"op": "overlay.add", "item": overlay}]
            self._store.apply(ctl.pid, ops, origin="job", label="加入人名字卡")
        return {"mediaIds": [mid], "overlayIds": [overlay["id"]], "message": f"人名字卡已放上時間軸（{info['frames']} 格）"}
