"""Bootstrap snapshot, settings, secrets, system info, the debug bundle and shutdown."""
from __future__ import annotations

import logging
import os
import platform
import re
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import BUILD, VERSION, datadir, default_updates, explorer, folderpick, materials, release
from ..captions import list_fonts
from ..diagnostics import clear_logs, debug_bundle, log_bytes
from ..exportdir import ensure_root, export_root, project_root
from ..paths import ROOT_DIR
from ..presets import all_presets
from ..server import Request, Response, Router
from ..util import AppError
from .engine import provider_list, provider_secret_names

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("vc.api")

FIXED_SECRETS = frozenset({"comfyorg.api_key", "llm.api_key", "ntfy.token", "voai.api_key"})
COMFY_TOKEN_RE = re.compile(r"^comfy\.[a-z0-9_-]{1,32}\.token$")
MAX_SECRET_LEN = 4096
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
HELP_FILE = ROOT_DIR / "docs" / "使用說明.md"  # the 說明 page; packaging copies docs/ beside the exe


def system_info(app: App) -> dict[str, Any]:
    media = app.media()
    return {
        "version": VERSION,
        "python": platform.python_version(),
        "platform": platform.platform(terse=True),
        "dataDir": str(app.paths.data),
        "dataLocation": datadir.state(app.paths, app.missing),
        "ffmpeg": {"available": media.available, "path": media.exe or "", "version": media.version()},
        "instance": app.instance,
        "started": app.started,
        "pid": os.getpid(),
        "logBytes": log_bytes(app.paths.logs),
    }


def check_secret_name(name: str) -> None:
    if name in FIXED_SECRETS or COMFY_TOKEN_RE.match(name) or name in provider_secret_names():
        return
    raise AppError("不支援的金鑰名稱")


def open_folder(path: Path) -> None:
    if sys.platform != "win32":
        raise AppError("只有 Windows 支援開啟資料夾", 501)
    path.mkdir(parents=True, exist_ok=True)
    explorer.show(path)


def register(router: Router, app: App) -> None:
    @router.route("GET", "/api/ping")
    def ping(req: Request) -> dict:
        running = app.jobs.state()["counts"].get("running") or 0
        tray = bool(app.tray and app.tray.running)  # a client that restarts this copy shows the icon again
        return {"ok": True, "instance": app.instance, "version": VERSION, "build": BUILD, "running": running,
                "tray": tray}

    @router.route("GET", "/api/bootstrap")
    def bootstrap(req: Request) -> dict:
        return {
            "instance": app.instance,
            "version": VERSION,
            "settings": app.settings.get(),
            "secrets": app.secrets.status(),
            "projects": app.store.list_projects(),
            "jobs": app.jobs.list(),
            "queue": app.jobs.state(),
            "comfy": app.comfy.status(),
            "workflows": app.workflows.list(),
            "providers": provider_list(app),
            "costs": app.costs.summary(),
            "presets": all_presets(),
            "system": system_info(app),
            "defaultUpdates": default_updates.pending(app.settings.get()),
        }

    @router.route("GET", "/api/system")
    def system(req: Request) -> dict:
        return system_info(app)

    def with_prompt(info: dict) -> dict:
        kind = release.install_kind(ROOT_DIR)
        return {**info, "prompt": release.update_prompt(info, ROOT_DIR, app.paths.home, kind)}

    @router.route("GET", "/api/system/release")
    def get_release(req: Request) -> dict:
        return with_prompt(release.latest())

    @router.route("GET", "/api/system/help")
    def get_help(req: Request) -> dict:
        try:
            return {"markdown": HELP_FILE.read_text(encoding="utf-8")}
        except FileNotFoundError:
            raise AppError(f"找不到使用說明檔：{HELP_FILE}", 404) from None

    @router.route("POST", "/api/system/release/check")
    def check_release(req: Request) -> dict:
        return with_prompt(release.latest(force=True))

    @router.route("GET", "/api/system/fonts")
    def fonts(req: Request) -> dict:
        return {"fonts": list_fonts()}

    @router.route("POST", "/api/system/ffmpeg")
    def redetect_ffmpeg(req: Request) -> dict:
        app.reset_media()
        return system_info(app)

    @router.route("POST", "/api/system/reveal")
    def reveal_folder(req: Request) -> None:
        body = req.json_object()
        what = str(body.get("what") or "data")
        if what == "exports":  # with project: that project's export folder (its own, else the shared one)
            folder = str(app.settings.section("export").get("folder") or "")
            pid = str(body.get("project") or "")
            root = export_root(folder, app.paths.data)
            open_folder(ensure_root(project_root(app.store.get(pid), folder, app.paths.data) if pid else root))
            return
        if what == "materials":  # with project: its material folder (settings.materialFolder)
            folder = materials.folder_of(app.store.get(str(body.get("project") or "")))
            if not folder:
                raise AppError("這個專案還沒有設定素材夾")
            if not Path(folder).is_dir():
                raise AppError(f"找不到素材夾 {folder}（硬碟沒接上，或已搬走、改名）", 404)
            open_folder(Path(folder))
            return
        folders = {"data": app.paths.data, "logs": app.paths.logs, "workflows": app.paths.workflows,
                   "projects": app.paths.projects}
        if what not in folders:
            raise AppError("不支援的資料夾")
        open_folder(folders[what])

    @router.route("GET", "/api/system/debug-bundle")
    def bundle(req: Request) -> Response:
        """Logs, app facts, settings and jobs zipped for a bug report, with one project's state if asked (QA-09)."""
        pid = req.query.get("project") or ""
        project = app.store.get(pid) if pid else None
        body = debug_bundle(app.paths.logs, system_info(app), app.settings.get(), app.secrets.status(),
                            app.jobs.list(), project)
        name = f"Video Console 除錯資料 {time.strftime('%Y%m%d-%H%M%S')}.zip"
        return Response(body, "application/zip", download_name=name)

    @router.route("POST", "/api/system/clear-logs")
    def clear_log_files(req: Request) -> dict:
        return {"freed": clear_logs(app.paths.logs), "system": system_info(app)}

    @router.route("POST", "/api/system/client-error")
    def client_error(req: Request) -> None:
        """An uncaught error in the page, logged so the debug bundle has it (QA-09)."""
        body = req.json_object()
        log.error("Page error on %s: %s\n%s", str(body.get("view") or "")[:40], str(body.get("message") or "")[:500],
                  str(body.get("stack") or "")[:4000])

    @router.route("POST", "/api/system/pick-folder")
    def pick_folder(req: Request) -> dict:
        """Open the system's select-folder dialog and wait for the user; path is None when canceled."""
        if sys.platform != "win32":
            raise AppError("只有 Windows 支援選擇資料夾", 501)
        body = req.json_object()
        start = str(body.get("start") or "").strip()
        title = str(body.get("title") or "選擇資料夾")[:100]
        return {"path": folderpick.pick(Path(start) if start else None, title)}

    @router.route("GET", "/api/system/data-location")
    def data_location(req: Request) -> dict:
        return datadir.state(app.paths, app.missing)

    def chosen_folder(raw: str) -> dict:
        """What the folder is (datadir.inspect). One used before is looked for on every drive, and never made
        anew when it is not there: that would show an empty list instead of the user's projects."""
        text = raw.strip().strip('"').strip()
        place = datadir.known(app.paths.home, text) if text else None
        if place:
            found = datadir.locate(place)
            if found is None:
                raise AppError(f"找不到 {place['path']}，請確認硬碟已接上。如果資料夾已經刪除或搬走，"
                               "先把它從「用過的位置」移除，再選新的資料夾", 404)
            text = str(found)
        return datadir.inspect(text, app.paths.home)

    @router.route("POST", "/api/system/data-location/check")
    def check_data_location(req: Request) -> dict:
        return chosen_folder(str(req.json_object().get("path") or ""))

    @router.route("POST", "/api/system/data-location/forget")
    def forget_data_location(req: Request) -> dict:
        path = str(req.json_object().get("path") or "")
        if app.paths.external and Path(path) == app.paths.data:
            raise AppError("這是目前使用的資料位置，切回本機後才能移除", 409)
        datadir.forget(app.paths.home, path)
        return datadir.state(app.paths, app.missing)

    @router.route("POST", "/api/system/data-location")
    def switch_data_location(req: Request) -> dict:
        """Use another data folder: {path, force}, path "" for this computer's own. Restarts the server."""
        body = req.json_object()
        raw = str(body.get("path") or "")
        home = app.paths.home
        facts = chosen_folder(raw) if raw.strip() else {"path": str(home), "kind": "home"}
        path = Path(facts["path"])
        if path.resolve() == app.paths.data.resolve():
            if facts["kind"] == "home" and app.missing:  # stop waiting for the drive that is not there
                datadir.choose(home, None)
                app.missing = None
                app.bus.publish("system", system_info(app))
            return {"restarting": False, "path": str(path)}
        state = app.jobs.state()
        busy = (state["counts"].get("running") or 0) + (0 if state["paused"] else state["counts"].get("queued") or 0)
        if busy and body.get("force") is not True:
            raise AppError(f"還有 {busy} 個工作在執行或排隊，切換會中斷它們。請等工作完成，或確認後強制切換", 409)
        if facts["kind"] == "home":
            datadir.choose(home, None)
        else:
            lid = datadir.prepare(path, home)
            lock = datadir.lock_library(path)
            if lock is None:
                raise AppError(f"{path} 正由另一個 Video Console 使用，請先把它結束或切到別的位置", 409)
            lock.close()
            datadir.choose(home, path, lid)
        log.info("Switching the data folder from %s to %s", app.paths.data, path)

        def later() -> None:
            time.sleep(0.3)  # let this response reach the client first
            app.restart()

        threading.Thread(target=later, name="restart", daemon=True).start()
        return {"restarting": True, "path": str(path)}

    @router.route("POST", "/api/shutdown")
    def shutdown(req: Request) -> dict:
        def later() -> None:
            time.sleep(0.3)  # let this response reach the client first
            app.stop()

        threading.Thread(target=later, name="shutdown", daemon=True).start()
        return {"ok": True}

    @router.route("POST", "/api/tray")
    def show_tray(req: Request) -> dict:
        """A copy started without a window shows its tray icon once the user opens a window onto it."""
        if app.tray is not None:
            app.tray.start()
        return {"tray": bool(app.tray and app.tray.running)}

    @router.route("GET", "/api/settings")
    def get_settings(req: Request) -> dict:
        return app.settings.get()

    @router.route("PUT", "/api/settings")
    def put_settings(req: Request) -> dict:
        patch = req.json_object()
        before = {s["id"] for s in app.settings.section("comfy")["servers"]}
        saved = app.settings.update(patch)
        if "comfy" in patch:
            for sid in before - {s["id"] for s in saved["comfy"]["servers"]}:
                app.secrets.set(f"comfy.{sid}.token", None)  # a removed server's token is no longer needed
            app.comfy.poke()
        if "ffmpeg" in patch:
            app.reset_media()
        return saved

    @router.route("POST", "/api/settings/default-updates")
    def apply_default_updates(req: Request) -> dict:
        """Answer the new-defaults question: switch the listed items, keep the rest."""
        keys = req.json_object().get("apply") or []
        if not isinstance(keys, list):
            raise AppError("要套用的項目格式不正確")
        saved = default_updates.apply(app.settings, [str(k) for k in keys])
        return {"settings": saved, "providers": provider_list(app)}

    @router.route("GET", "/api/secrets")
    def get_secrets(req: Request) -> dict:
        return app.secrets.status()

    @router.route("PUT", "/api/secrets")
    def put_secret(req: Request) -> dict:
        data = req.json_object()
        name = str(data.get("name") or "")
        value = data.get("value")
        if value is not None and not isinstance(value, str):
            raise AppError("金鑰內容格式不正確")
        check_secret_name(name)
        value = (value or "").strip()
        if len(value) > MAX_SECRET_LEN or _CONTROL_RE.search(value):
            raise AppError("金鑰內容太長，或含有不允許的字元（例如換行）")
        app.secrets.set(name, value or None)
        log.info("Secret %s %s", name, "saved" if value else "cleared")
        if name.startswith("comfy"):
            app.comfy.poke()
        return app.secrets.status()
