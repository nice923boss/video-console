"""修改分鏡表 (vc/revision_report.py): pick the ZIP a client sent back, see whose notes they are and which video the
frames will come from, then write the page beside the ZIP and open it. Not tied to an open project: the ZIP says
which project and review package it belongs to."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .. import explorer, folderpick, revision_report
from ..server import Request, Router
from ..util import VIDEO_EXTS, AppError

if TYPE_CHECKING:
    from ..app import App


def _windows_only() -> None:
    if sys.platform != "win32":
        raise AppError("只有 Windows 支援選擇檔案視窗", 501)


def _zip(value: object) -> Path:
    path = Path(str(value or ""))
    if path.suffix.lower() != ".zip":
        raise AppError("請選客戶回傳的 ZIP 壓縮檔", 415)
    if not path.is_file():
        raise AppError("找不到這個壓縮檔（可能已被移動或刪除）", 404)
    return path


def _video(value: object) -> Path | None:
    if not value:
        return None
    path = Path(str(value))
    if path.suffix.lower() not in VIDEO_EXTS:
        raise AppError("請選審稿影片（MP4 等影片檔）", 415)
    if not path.is_file():
        raise AppError("找不到這個影片檔（可能已被移動或刪除）", 404)
    return path


def _page(value: object) -> Path:
    """Only a page this feature wrote is opened, never any file a request names."""
    path = Path(str(value or ""))
    if path.name != revision_report.PAGE or not path.is_file():
        raise AppError("找不到修改分鏡表（可能已被移動或刪除）", 404)
    return path


def register(router: Router, app: App) -> None:
    store = app.store

    @router.route("POST", "/api/revision-report/pick")
    def pick_zip(req: Request) -> dict:
        """The ZIP picked in the system dialog, as /inspect describes it; {report: null} when canceled."""
        _windows_only()
        picked = folderpick.pick_files(None, "選擇客戶回傳的修改意見壓縮檔", [("ZIP 壓縮檔", "*.zip")])
        return {"report": revision_report.inspect(store, _zip(picked[0])) if picked else None}

    @router.route("POST", "/api/revision-report/inspect")
    def inspect(req: Request) -> dict:
        """{zip}: whose notes, how many, and the review video found for them (found null when none)."""
        return {"report": revision_report.inspect(store, _zip(req.json_object().get("zip")))}

    @router.route("POST", "/api/revision-report/pick-video")
    def pick_video(req: Request) -> dict:
        """A review video picked in the system dialog, for a ZIP whose video was not found; {video: null} when
        canceled."""
        _windows_only()
        start = req.json_object().get("zip")
        picked = folderpick.pick_files(Path(str(start)).parent if start else None, "選擇審稿影片",
                                       [("影片檔", ";".join(f"*{e}" for e in sorted(VIDEO_EXTS)))])
        if not picked:
            return {"video": None}
        path = _video(picked[0])
        return {"video": {"path": str(path), "duration": app.media().probe(path)["duration"]}}

    @router.route("POST", "/api/revision-report")
    def build(req: Request) -> dict:
        """{zip, video?}: write <ZIP name>_修改分鏡表/ beside the ZIP; {folder, page, notes, frames, warnings}."""
        body = req.json_object()
        return revision_report.build(store, app.media(), _zip(body.get("zip")), _video(body.get("video")))

    @router.route("POST", "/api/revision-report/open")
    def open_page(req: Request) -> dict:
        """{page, reveal?}: open the page in the default browser, or show it in File Explorer."""
        body = req.json_object()
        page = _page(body.get("page"))
        if sys.platform != "win32":
            raise AppError("只有 Windows 支援直接開啟", 501)
        if body.get("reveal"):
            explorer.show(page, select=True)
        else:
            os.startfile(page)  # noqa: S606 - a 修改分鏡表.html this feature wrote
        return {"ok": True}
