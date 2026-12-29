"""Project files: media serving, uploads, exported files, storyboard / caption / shot-list downloads, the client
review page and its comments."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .. import borrow, explorer, folderpick, soundvault
from ..export import captions_srt, export_filename, shots_csv
from ..exportdir import (ensure_root, file_ref, find_export, forget_export, project_exports, project_root,
                         record_export, unique_path)
from ..review import render_review, review_ops
from ..server import FileResponse, Request, Response, Router
from ..storyboard import picture_data, render_storyboard
from ..stt import srt_ops, srt_text
from ..util import AUDIO_EXTS, IMAGE_EXTS, VIDEO_EXTS, AppError, kind_of, new_id
from .system import open_folder

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("vc.api")

MAX_UPLOAD = 64 * 1024 ** 3  # 4K camera originals (FX6/FX3 long takes) pass 4 GB
MAX_SRT = 10 * 1024 ** 2
MAX_REVIEW_FILE = 2 * 1024 ** 2
EXT_RE = re.compile(r"^\.[a-z0-9]{1,5}$")
BOM = "\ufeff"  # Excel and many subtitle tools need it to read UTF-8 as UTF-8
TRUE = ("1", "true", "yes")
PICKS_KEPT = 8  # pick-files results import-picked still accepts


def _spec(exts: set[str]) -> str:
    return ";".join(f"*{e}" for e in sorted(exts))


FILE_TYPES = [("影片、圖片與聲音", _spec(IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS)), ("聲音", _spec(AUDIO_EXTS)),
              ("所有檔案", "*.*")]
AUDIO_TYPES = [("聲音", _spec(AUDIO_EXTS)), ("所有檔案", "*.*")]
VIDEO_TYPES = [("影片", _spec(VIDEO_EXTS)), ("所有檔案", "*.*")]
PICTURE_TYPES = [("圖片與影片", _spec(IMAGE_EXTS | VIDEO_EXTS)), ("所有檔案", "*.*")]


def clip_of(q: dict[str, str]) -> dict[str, Any]:
    """in, out, fadeIn, fadeOut (seconds) and keyframes (JSON [{t, volume}]) of a sound placed by an import."""
    clip: dict[str, Any] = {k: q[k] for k in ("in", "out", "fadeIn", "fadeOut") if q.get(k)}
    if q.get("keyframes"):
        try:
            clip["keyframes"] = json.loads(q["keyframes"])
        except ValueError:
            raise AppError("音量關鍵幀格式不正確（要 JSON，例如 [{\"t\": 0, \"volume\": 0.3}]）") from None
    return clip


def export_entries(project_dir: Path) -> list[dict[str, Any]]:
    """The project's finished videos, packages and subtitle files, newest first (in-progress *.part files are skipped)."""
    items = []
    for f in project_exports(project_dir):
        try:
            st = f.stat()
        except OSError:
            continue  # removed while listing
        ext = f.suffix.lower()
        kind = "package" if ext == ".zip" else "captions" if ext == ".srt" else (kind_of(f.name) or "file")
        items.append({"name": f.name, "path": file_ref(f, project_dir), "size": st.st_size,
                      "modified": st.st_mtime, "kind": kind})
    items.sort(key=lambda e: e["modified"], reverse=True)
    return items


def download_stem(project: dict) -> str:
    return export_filename(project).rsplit(".", 1)[0]


def register(router: Router, app: App) -> None:
    store = app.store

    def resolve(pid: str, rel: str) -> Path:
        """A project file, or one of the project's exports in the shared export folder (a full path)."""
        if not Path(rel).is_absolute():
            return store.resolve_file(pid, rel)
        path = find_export(store.project_dir(pid), rel)
        if path is None:
            raise AppError("找不到檔案（可能已被刪除）", 404)
        return path

    @router.route("GET", "/api/projects/{pid}/file")
    def project_file(req: Request) -> FileResponse:
        path = resolve(req.params["pid"], req.query.get("path", ""))
        name = None
        if req.query.get("download") in TRUE:
            name = (req.query.get("name") or "").strip()[:200] or path.name
        return FileResponse(path, download_name=name)

    def ingest(pid: str, name: str, q: dict[str, str], fill: Callable[[Path], object]) -> dict:
        """Stage a file under media/cache (fill writes it) and queue its ingest job; cleans up if either fails."""
        ext = os.path.splitext(name)[1].lower()
        if kind_of(name) is None or not EXT_RE.match(ext):
            raise AppError("不支援的檔案類型", 415)
        rel = f"media/cache/upload-{new_id('u')}{ext}"
        dst = store.project_dir(pid) / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        payload = {"upload": rel, "name": name, "target": q.get("target") or "library",
                   "track": q.get("track") in TRUE, "start": q.get("start"),
                   "soundOnly": q.get("soundOnly") in TRUE,
                   "audioTrack": q.get("audioTrack") or None, "layer": q.get("layer") or None, "gain": q.get("gain"),
                   "link": q.get("link") != "0", "media": q.get("media") or None, "fit": q.get("fit") or None,
                   "log": q.get("log") or None, "overlay": q.get("overlay") or None, "clip": clip_of(q)}
        try:
            fill(dst)
            job = app.jobs.submit("ingest", pid, q.get("shot") or None, payload)
        except BaseException:
            dst.unlink(missing_ok=True)
            raise
        return {"job": job}

    @router.route("POST", "/api/projects/{pid}/upload")
    def upload(req: Request) -> dict:
        name = (req.query.get("name") or "").strip()[:200]
        return ingest(req.params["pid"], name, req.query, lambda dst: req.save_body(dst, MAX_UPLOAD))

    # AU-09: files picked in the system's open-file dialog. Unlike an upload, the folder they came from is known,
    # so the page can remember an import volume per folder. Only paths the user picked can be imported.
    picks: dict[str, list[Path]] = {}

    @router.route("POST", "/api/projects/{pid}/pick-files")
    def pick_files(req: Request) -> dict:
        """Open the dialog and wait for the user; no token and no files when canceled."""
        if sys.platform != "win32":
            raise AppError("只有 Windows 支援系統選檔視窗", 501)
        store.project_dir(req.params["pid"])
        body = req.json_object()
        audio, video = bool(body.get("audio")), bool(body.get("video"))  # video: replacing a shot's footage (ED-31)
        picture = bool(body.get("picture"))  # a new file for an upper-track clip (ED-33)
        if video:
            chosen = folderpick.pick_files(None, "取代片段", VIDEO_TYPES)
        elif picture:
            chosen = folderpick.pick_files(None, "更換畫面", PICTURE_TYPES)
        else:
            chosen = folderpick.pick_files(None, "加入音訊" if audio else "匯入檔案", AUDIO_TYPES if audio else FILE_TYPES)
        kinds = ("video",) if video else ("image", "video") if picture else ("audio",) if audio else ("image", "video", "audio")
        files = [f for f in map(Path, chosen) if kind_of(f.name) in kinds]
        if not files:
            return {"files": [], "skipped": len(chosen)}
        token = new_id("k")
        picks[token] = files
        while len(picks) > PICKS_KEPT:
            picks.pop(next(iter(picks)))
        return {"token": token, "folder": str(files[0].parent), "files": [{"name": f.name} for f in files],
                "skipped": len(chosen) - len(files)}

    @router.route("POST", "/api/projects/{pid}/import-picked")
    def import_picked(req: Request) -> dict:
        """File number index of a pick-files result becomes an ingest job, with the same options as an upload."""
        files = picks.get(req.query.get("token") or "") or []
        index = req.query.get("index") or ""
        if not index.isdigit() or int(index) >= len(files):
            raise AppError("選檔結果已過期，請重新選擇檔案", 410)
        src = files[int(index)]
        if not src.is_file():
            raise AppError(f"找不到檔案：{src.name}（可能已被移動或刪除）", 404)
        # A copy, never a link: the project keeps its own file even if the original is edited or deleted.
        return ingest(req.params["pid"], src.name, req.query, lambda dst: shutil.copyfile(src, dst))

    @router.route("POST", "/api/projects/{pid}/soundvault")
    def soundvault_import(req: Request) -> dict:
        """A SoundVault sound onto the timeline at start (seconds), copied like a picked file; the use is logged back
        in SoundVault. Sound effects default to 20% volume so they sit under the music and voices."""
        pid = req.params["pid"]
        project = store.get(pid)
        asset_id = req.query.get("id") or ""
        base = app.settings.section("soundvault")["url"]
        item = soundvault.asset(base, asset_id)
        # A remote library's file is downloaded here first (vc/soundvault.py keeps a copy for the next use)
        src = soundvault.audio_path(base, item, req.query.get("variant"), app.paths.tmp / "soundvault")
        title = re.sub(r'[\\/:*?"<>|]+', " ", item.get("name_zh") or item.get("name_en") or src.stem).strip()[:120]
        q = {**req.query, "track": "1", "target": "library"}
        if not q.get("gain") and item.get("kind") == "sfx":
            q["gain"] = str(soundvault.SFX_GAIN)
        result = ingest(pid, (title or src.stem) + src.suffix.lower(), q, lambda dst: shutil.copyfile(src, dst))
        start = float(q.get("start") or 0) if re.fullmatch(r"\d+(\.\d+)?", q.get("start") or "") else 0.0
        soundvault.record_usage(base, asset_id, project.get("name") or pid, soundvault.timecode(start),
                                "VC 音效" if item.get("kind") == "sfx" else "VC 配樂")
        return result

    @router.route("POST", "/api/projects/{pid}/borrow")
    def borrow_items(req: Request) -> dict:
        """Library items and takes of another project ({from, media, takes}) for a paste here (vc/borrow.py).
        With check: only what the copy would take ({from, items, bytes}); without: the files are copied and the
        records come back ({media, takes}) for the paste's media.add / take.add. The project is not changed."""
        pid = req.params["pid"]
        body = req.json_object()
        src = body.get("from")
        if src == pid:
            raise AppError("素材本來就在這個專案")
        if not isinstance(src, str) or not store.exists(src):
            raise AppError("複製來源的專案已不存在（可能已移到垃圾桶），沒辦法複製素材", 404)
        source, target = store.get(src), store.get(pid)
        items = borrow.pick(source, target, borrow.ids_of(body.get("media")), borrow.ids_of(body.get("takes")))
        src_dir, dst_dir = store.project_dir(src), store.project_dir(pid)
        if body.get("check"):
            return {"from": source.get("name") or "", **borrow.check(src_dir, items)}
        return borrow.copy_items(src_dir, dst_dir, items)

    # ------------------------------------------------------------------ exported files
    @router.route("GET", "/api/projects/{pid}/exports")
    def export_list(req: Request) -> list[dict]:
        return export_entries(store.project_dir(req.params["pid"]))

    @router.route("DELETE", "/api/projects/{pid}/exports/{name}")
    def export_delete(req: Request) -> None:
        pdir = store.project_dir(req.params["pid"])
        name = req.params["name"]
        if name in (".", "..") or Path(name).name != name or "\\" in name:
            raise AppError("檔案名稱不合法", 403)
        path = find_export(pdir, name)
        if path is None:
            raise AppError("找不到檔案（可能已被刪除）", 404)
        try:
            path.unlink()
        except OSError:
            raise AppError("檔案正在使用中，請先停止播放", 409) from None
        forget_export(pdir, path)
        log.info("Deleted export %s", path)

    # ------------------------------------------------------------------ storyboard, captions, shot list
    @router.route("GET", "/api/projects/{pid}/storyboard")
    def storyboard(req: Request) -> Response:
        pid = req.params["pid"]
        project = store.get(pid)

        def picture_url(shot: dict) -> str | None:
            return picture_data(project, shot, lambda rel: store.resolve_file(pid, rel))

        return Response(render_storyboard(project, picture_url), content_type="text/html; charset=utf-8")

    def srt_of(project: dict, track: str) -> str:
        if track and track != "main" and not any(t["id"] == track for t in project.get("captionTracks") or []):
            raise AppError("字幕軌道不存在", 404)
        text = captions_srt(project, track)
        if not text:
            raise AppError("這個專案還沒有字幕可以匯出", 409)
        return BOM + text

    @router.route("GET", "/api/projects/{pid}/captions.srt")
    def captions(req: Request) -> Response:
        project = store.get(req.params["pid"])
        return Response(srt_of(project, req.query.get("track") or ""),
                        content_type="application/x-subrip; charset=utf-8",
                        download_name=download_stem(project) + ".srt")

    @router.route("POST", "/api/projects/{pid}/save-srt")
    def captions_save(req: Request) -> dict:
        """The captions as an .srt in the project's export folder, listed with the project's exports (never overwrites)."""
        pid = req.params["pid"]
        project = store.get(pid)
        text = srt_of(project, str(req.json_object().get("track") or ""))
        folder = str(app.settings.section("export").get("folder") or "")
        path = unique_path(ensure_root(project_root(project, folder, app.paths.data)), download_stem(project) + ".srt")
        try:
            path.write_bytes(text.encode("utf-8"))
        except OSError as exc:
            raise AppError(f"無法寫入字幕檔 {path}（{exc.strerror or exc}）", 500) from exc
        pdir = store.project_dir(pid)
        record_export(pdir, path)
        log.info("Saved captions %s", path)
        return {"name": path.name, "path": file_ref(path, pdir), "folder": str(path.parent)}

    @router.route("POST", "/api/projects/{pid}/captions.srt")
    def captions_import(req: Request) -> dict:
        """An .srt file's subtitles, as one undo step: at their own times plus offset= seconds; replace=1 removes
        the old ones first, and voices=delete|keep|regen says what happens to their voice-overs (srt_ops)."""
        pid = req.params["pid"]
        try:
            offset = max(0.0, float(req.query.get("offset") or 0))
        except ValueError:
            raise AppError("偏移秒數格式不正確") from None
        voices = req.query.get("voices") or "delete"
        if voices not in ("delete", "keep", "regen"):
            raise AppError("配音處理方式不正確")
        ops = srt_ops(store.get(pid), srt_text(req.body(MAX_SRT)), req.query.get("replace") in TRUE, offset, voices)
        added = [op["item"] for op in ops if op["op"] == "caption.add"]
        if not added:
            raise AppError("檔案裡沒有可匯入的字幕，請確認是 SRT 格式")
        result = store.apply(pid, ops, label="匯入 SRT")
        return {"rev": result["rev"], "added": len(added), "voiced": [c["id"] for c in added if c.get("speaker")]}

    @router.route("GET", "/api/projects/{pid}/review.html")
    def review_page(req: Request) -> Response:
        pid = req.params["pid"]
        project = store.get(pid)
        stem = download_stem(project)

        def picture_url(shot: dict) -> str | None:
            return picture_data(project, shot, lambda rel: store.resolve_file(pid, rel))

        return Response(render_review(project, picture_url, stem), content_type="text/html; charset=utf-8",
                        download_name=f"{stem}_審稿.html")

    @router.route("POST", "/api/projects/{pid}/review")
    def review_import(req: Request) -> dict:
        """A comments file from the review page, as one undo step (review_ops)."""
        pid = req.params["pid"]
        project = store.get(pid)
        try:
            data = json.loads(req.body(MAX_REVIEW_FILE).decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise AppError("檔案不是有效的 JSON，請選擇客戶傳回的審稿意見檔") from None
        ops, counts = review_ops(project, data)
        if not ops:
            if counts["duplicate"]:
                raise AppError("這份審稿意見已經匯入過了")
            raise AppError("檔案裡沒有任何意見")
        by = str(data.get("by") or "").strip()[:60] or "客戶"
        result = store.apply(pid, ops, label=f"匯入審稿意見：{by}")
        return {"rev": result["rev"], "by": by, **counts}

    @router.route("GET", "/api/projects/{pid}/shots.csv")
    def shot_list(req: Request) -> Response:
        project = store.get(req.params["pid"])
        return Response(shots_csv(project), content_type="text/csv; charset=utf-8",
                        download_name=download_stem(project) + ".csv")

    # ------------------------------------------------------------------ explorer
    @router.route("POST", "/api/projects/{pid}/reveal")
    def reveal(req: Request) -> None:
        pid = req.params["pid"]
        rel = str(req.json_object().get("path") or "")
        if not rel:
            open_folder(store.project_dir(pid))
            return
        if sys.platform != "win32":
            raise AppError("只有 Windows 支援開啟資料夾", 501)
        path = resolve(pid, rel)
        if not path.exists():
            raise AppError("找不到檔案（可能已被刪除）", 404)
        explorer.show(path, select=True)
