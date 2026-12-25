"""Small client for the Video Console (VC) local HTTP API. Standard library only.

VC listens on 127.0.0.1 only; its address is in <vc>/data/run/server.json. State-changing requests
need the `X-VC: 1` header. VC exits on its own after 120 s with no window and no job, so this client
holds an SSE connection to /api/events while it is in use (that counts as an open window).
A copy still running code from before an update is restarted, or kept with a warning while jobs run.
Full API reference: docs/API.md.

    from vc_client import VC
    vc = VC()                                   # starts VC with --no-window when it is not running
    p = vc.create_project("受訪 A", 1920, 1080, 30, materials="F:/Downloads/VC/vc-interview-a")
    shot = p["shots"][0]["id"]
    vc.wait(vc.upload(p["id"], "a.mp4", shot=shot)["id"])
    vc.wait(vc.job("transcribe", p["id"], shot)["id"])
    print(vc.srt(p["id"]))

Command line check (starts VC if needed, prints what is ready):

    python tools/vc_client.py status [--no-stt]

VC folder: $VC_ROOT, else the folder this file sits in when it is <vc>/tools, else the owner's default.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

EXE_NAME = "Video Console.exe"
FINISHED = ("done", "failed", "canceled", "interrupted")


def _is_vc(folder: Path) -> bool:
    return (folder / "app" / "main.py").is_file() or (folder / EXE_NAME).is_file()


def _default_root() -> Path:
    if os.environ.get("VC_ROOT"):
        return Path(os.environ["VC_ROOT"])
    here = Path(__file__).resolve().parent.parent
    return here if _is_vc(here) else Path(r"F:\AI Project\Video Console")


DEFAULT_ROOT = _default_root()


def _installed_build(root: Path) -> str | None:
    """The build VC in root runs: BUILD in app/vc/__init__.py, or the stamp packaging/build_exe.py puts in the
    exe's folder. None for an exe packaged before the stamp existed."""
    init = root / "app" / "vc" / "__init__.py"
    if not init.is_file():
        stamp = root / "_internal" / "vc" / "BUILD"
        return stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else None
    spec = importlib.util.spec_from_file_location("_vc_source", init)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.BUILD


class VCError(RuntimeError):
    pass


class VC:
    def __init__(self, root: Path | str = DEFAULT_ROOT, start: bool = True, keepalive: bool = True):
        self.root = Path(root)
        if not _is_vc(self.root):
            raise VCError(f"{self.root} 不是 Video Console 資料夾，請設定環境變數 VC_ROOT")
        found = self._find_server()
        if found is None:
            if not start:
                raise VCError("Video Console 沒有在執行")
            self.port = self._start()
        else:
            self.port = found[0]
            self._check_build(found[1], restart=start)
        if keepalive:
            threading.Thread(target=self._hold_events, name="vc-keepalive", daemon=True).start()

    # ------------------------------------------------------------ server lifecycle
    def _find_server(self) -> tuple[int, dict] | None:
        """The port and ping answer of the running VC."""
        info = self.root / "data" / "run" / "server.json"
        try:
            port = int(json.loads(info.read_text(encoding="utf-8"))["port"])
        except (OSError, ValueError, KeyError):
            return None
        try:
            return port, self._request("GET", "/api/ping", port=port, timeout=5)
        except (OSError, VCError):
            return None

    def _check_build(self, pong: dict, restart: bool) -> None:
        """A copy left running from before a code update answers with the old code. Launching VC again makes
        the launcher restart it, unless that would interrupt running jobs; a copy kept running is reported."""
        build = _installed_build(self.root)
        if build is None or pong.get("build") == build:
            return
        if restart:
            tray = pong.get("tray")
            self.port = self._start(build)
            pong = self.get("/api/ping")
            if pong.get("build") == build:
                if tray:  # the replaced copy showed a tray icon; one started with --no-window does not
                    self.post("/api/tray")
                return
        running = pong.get("running") or 0
        why = ("沒有重新啟動（start=False）" if not restart
               else f"還有 {running} 個工作在執行，重新啟動會中斷它們" if running
               else f"重新啟動沒有成功，請看 {self.root / 'data' / 'logs' / 'app.log'}")
        print(f"注意：執行中的 Video Console 是更新前的程式（{pong.get('version') or '舊版'}），{why}。"
              "這次先沿用它，之後再建立 VC() 會再試著換成新版。", file=sys.stderr)

    def _start(self, build: str | None = None) -> int:
        """Launch VC without a window and wait until it answers. With build, wait for a copy running it, or for
        the launcher to exit having kept the copy already running (it keeps one that is running jobs)."""
        if (self.root / "app" / "main.py").is_file():
            exe = Path(sys.executable)
            pyw = exe.with_name("pythonw.exe")
            cmd = [str(pyw if pyw.is_file() else exe), "app/main.py", "--no-window"]
        else:
            cmd = [str(self.root / EXE_NAME), "--no-window"]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        launcher = subprocess.Popen(cmd, cwd=self.root, creationflags=flags, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            time.sleep(1)
            found = self._find_server()
            if found and (build is None or found[1].get("build") == build or launcher.poll() is not None):
                return found[0]
        raise VCError(f"Video Console 60 秒內沒有啟動，請看 {self.root / 'data' / 'logs' / 'app.log'}")

    def _hold_events(self) -> None:
        while True:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
                conn.request("GET", "/api/events")
                resp = conn.getresponse()
                while resp.readline():
                    pass
            except OSError:
                pass
            time.sleep(2)

    # ------------------------------------------------------------ HTTP
    def _request(self, method: str, path: str, body=None, *, port: int | None = None, timeout: float = 120,
                 raw: bool = False, length: int | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=timeout)
        headers = {"X-VC": "1", "X-VC-Actor": "ai"}  # its edits keep their own undo history: the user edits on alongside
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if length is not None:
            headers["Content-Length"] = str(length)
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        if resp.status >= 400:
            try:
                message = json.loads(data).get("error") or data.decode("utf-8", "replace")
            except ValueError:
                message = data.decode("utf-8", "replace")
            raise VCError(f"{method} {path} -> {resp.status}: {message}")
        if raw:
            return data
        return json.loads(data) if data else None

    def get(self, path: str):
        return self._request("GET", path)

    def post(self, path: str, body=None, timeout: float = 120):
        return self._request("POST", path, body if body is not None else {}, timeout=timeout)

    def delete(self, path: str):
        return self._request("DELETE", path)

    # ------------------------------------------------------------ projects and edits
    def projects(self) -> list[dict]:
        return self.get("/api/projects")

    def create_project(self, name: str, width: int = 1920, height: int = 1080, fps: int = 30,
                       materials: str | Path | None = None) -> dict:
        """materials: the folder this video's scripts, tools and renders are kept in (made when missing). Always
        give it: 打包專案 can then put the folder into the ZIP, and importing the ZIP brings it back."""
        settings = {"width": width, "height": height, "fps": fps, "aspect": f"{width}:{height}"}
        if materials:  # a folder that cannot be made fails here, before there is a project without one
            os.makedirs(materials, exist_ok=True)
        project = self.post("/api/projects", {"name": name, "settings": settings})["project"]
        if materials:
            self.set_materials(project["id"], materials)
            project = self.project(project["id"])
        return project

    def materials(self, pid: str) -> dict:
        """The project's material folder: {folder, exists, files, bytes, skipped, skippedCount, inProject}.
        folder is "" when none is set; read it before looking for a video's scripts and tools."""
        return self.get(f"/api/projects/{pid}/materials")

    def set_materials(self, pid: str, folder: str | Path, create: bool = True) -> dict:
        """Set the material folder (made when missing unless create is False); "" clears the setting, not the files."""
        path = os.path.abspath(folder) if str(folder) else ""
        return self.post(f"/api/projects/{pid}/materials", {"folder": path, "create": create})

    def project(self, pid: str) -> dict:
        return self.get(f"/api/projects/{pid}")["project"]

    def ops(self, pid: str, ops: list[dict], label: str = "", undoable: bool = True) -> dict:
        """Apply one undoable batch. Wrap shot ops as {"op": "linked", "ops": [...]} to carry captions along."""
        return self.post(f"/api/projects/{pid}/ops", {"ops": ops, "label": label, "undoable": undoable})

    def timeline(self, pid: str) -> dict:
        """Where everything sits: {duration, clips (picture lane), items (other tracks), markers}."""
        return self.get(f"/api/projects/{pid}/timeline")

    def edit(self, pid: str, cmd: str, **params) -> dict:
        """One named timeline edit as one undo step, e.g. edit(pid, "split", t=12.5) or
        edit(pid, "volume", type="audio", id=aid, db=-3). Commands: split, splitAll, trim, freeze, detach,
        restore, reverse, stabilize, stabilizeShots, volume, keyframe, roll, slip, slide (docs/API.md 3.7);
        multicam: mcPicture, mcAudio (t, mediaId or "main"; whole=True with id: all of that camera clip, without:
        the stretch between the switch points around t), mcNudge (mediaId,
        delta), mcSyncFromOverlay (id) (3.7.3; run job("mcsync", pid) first to align the cameras).
        Returns {rev, changed, label, id?, job?, jobs?, by?}."""
        return self.post(f"/api/projects/{pid}/edit", {"cmd": cmd, **params})

    def stabilize(self, pid: str, clip_id: str, *, type: str = "shot", on: bool | None = True,
                  settings: dict | None = None, wait: bool = True) -> dict:
        """Stabilize one shot or overlay clip (on False switches back, None toggles). settings: the
        STAB_DEFAULTS keys of vc/media.py (docs/API.md 3.7.1), e.g. {"smoothing": 30, "tripod": True}.
        With wait the render job (when one was needed) runs to its end before this returns."""
        body = {"id": clip_id, "type": type, **({"on": on} if on is not None else {}),
                **({"settings": settings} if settings else {})}
        out = self.edit(pid, "stabilize", **body)
        if wait and out.get("job"):
            self.wait(out["job"]["id"], quiet=True)
        return out

    def analyze(self, pid: str, **where) -> dict:
        """Measure one picture without changing it (docs/API.md 3.8): shot=, t= (clip seconds) or at= (timeline
        seconds); x/y/size measure a patch. Returns {stats, region?, suggest}."""
        return self.post(f"/api/projects/{pid}/analyze", where)

    def auto_stabilize(self, pid: str, ids: list[str] | None = None, *, threshold: float = 0.3,
                       settings: dict | None = None, engine: str | None = None, gyro_folder: str | None = None,
                       dry_run: bool = False, wait: bool = False) -> dict:
        """Measure each video shot's shake and stabilize those at or past threshold (jitter, % of the picture
        width), one undo step (docs/API.md 3.7.2). settings: STAB_DEFAULTS keys on top of the automatic smoothing.
        engine: "vidstab" (picture analysis, default), "gyro" (Gyroflow from the camera originals in gyro_folder,
        else the project's settings.gyroFolder) or "auto" (gyro where an original is found, else vidstab).
        Returns {changed, shots (decision/reason/jitter per shot), jobs}; with wait the render jobs run to their end."""
        body = {"threshold": threshold, "dryRun": dry_run, **({"ids": ids} if ids else {}),
                **({"settings": settings} if settings else {}), **({"engine": engine} if engine else {}),
                **({"gyroFolder": gyro_folder} if gyro_folder is not None else {})}
        out = self.post(f"/api/projects/{pid}/auto-stabilize", body, timeout=3600)
        if wait:
            for job in out.get("jobs") or []:
                self.wait(job["id"], quiet=True)
        return out

    def auto_color(self, pid: str, ids: list[str] | None = None, *, target: float | str = "auto",
                   strength: float = 0.6, wb: bool | str = "auto", exposure: bool = True, samples: int = 3,
                   subject: str = "auto", dry_run: bool = False, overlays: list[str] | None = None) -> dict:
        """Automatic white balance and exposure into each shot's grade.wb, one undo step (docs/API.md 3.8).
        target: brightness median 0.2-0.7, or "auto" (medium shots and close-ups bring the faces to 0.47, wide
        shots keep their own median inside 0.42-0.60); subject: "scene" meters every shot on the whole picture;
        wb: True balances, "auto" leaves near-grey and coloured stage light alone; strength: share of the colour
        correction; overlays: upper-track clip ids graded the same way (then shots only with ids).
        Returns {changed, shots (with decision per shot; an upper clip's has overlay true)}."""
        body = {"target": target, "strength": strength, "wb": wb, "exposure": exposure, "samples": samples,
                "subject": subject, "dryRun": dry_run, **({"ids": ids} if ids else {}),
                **({"overlays": overlays} if overlays else {})}
        return self.post(f"/api/projects/{pid}/auto-color", body, timeout=1800)

    # ------------------------------------------------------------ files and jobs
    def upload(self, pid: str, path: str | Path, *, shot: str | None = None, target: str | None = None) -> dict:
        """Upload a file; returns the ingest job. With shot= the video becomes that shot's active take."""
        path = Path(path)
        query = {"name": path.name, "target": target or ("shot" if shot else "library")}
        if shot:
            query["shot"] = shot
        size = path.stat().st_size
        with open(path, "rb") as f:
            return self._request("POST", f"/api/projects/{pid}/upload?{urllib.parse.urlencode(query)}", f,
                                 timeout=3600, length=size)["job"]

    def link_p5(self, pid: str, media_id: str, page: str | Path, segment: str = "") -> dict:
        """Link a rendered p5 / Three.js clip to its source page (absolute .html path) so the inspector can edit
        its texts. segment defaults to the clip's name (M04.webm -> M04). The other unlinked clips named after a
        segment that this page or a page next to it draws are linked too (one undo step, "alsoLinked")."""
        if not segment:
            segment = Path(self.project(pid)["media"][media_id]["name"]).stem
        return self.post(f"/api/projects/{pid}/media/{media_id}/p5/link",
                         {"page": str(Path(page).resolve()), "segment": segment})

    def job(self, kind: str, pid: str, shot_id: str | None = None, payload: dict | None = None) -> dict:
        return self.post("/api/jobs", {"kind": kind, "pid": pid, "shotId": shot_id, "payload": payload or {}})["job"]

    def wait(self, jid: str, timeout: float = 7200, every: float = 2.0, quiet: bool = False) -> dict:
        """Poll until the job finishes; raise VCError unless it is done."""
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            job = self.get(f"/api/jobs/{jid}")
            note = (job["status"], round((job.get("progress") or 0) * 100))
            if not quiet and note != last:
                print(f"  [{job['kind']}] {job['status']} {note[1]}% {job.get('message') or ''}", flush=True)
                last = note
            if job["status"] in FINISHED:
                if job["status"] != "done":
                    raise VCError(f"工作 {jid}（{job['kind']}）{job['status']}：{job.get('error') or job.get('message')}")
                return job
            time.sleep(every)
        raise VCError(f"工作 {jid} 超過 {timeout} 秒沒有完成")

    def srt(self, pid: str, track: str = "") -> str:
        """The captions as .srt; track="main" or a caption track id keeps that row only."""
        query = f"?{urllib.parse.urlencode({'track': track})}" if track else ""
        return self._request("GET", f"/api/projects/{pid}/captions.srt{query}", raw=True).decode("utf-8-sig")

    def docx_text(self, path: str | Path) -> str:
        """A Word file's paragraphs as text, e.g. a 中英對照 file for bilingual()."""
        return self.post("/api/script/docx", Path(path).read_bytes())["text"]

    def bilingual(self, pid: str, text: str, english: str = "double", start: float = 0.0, replace: bool = False,
                  dry_run: bool = False, align: bool = False) -> dict:
        """中英對照 text onto the 中文 and English caption tracks (docs/API.md 6.1). Returns {pairs, count, notes,
        tracks, segments, rev?, job? | alignError?}; with align=True wait on out["job"]["id"]."""
        return self.post(f"/api/projects/{pid}/captions/bilingual",
                         {"text": text, "english": english, "start": start, "replace": replace,
                          "dryRun": dry_run, "align": align})

    def align(self, pid: str, track: str = "main") -> dict:
        """Queue speech alignment of one caption row to the timeline's sound (docs/API.md 6.2); returns the job."""
        return self.post(f"/api/projects/{pid}/captions/align", {"track": track})["job"]

    def export(self, pid: str, **options) -> Path:
        """Render the sequence (options: burnCaptions, clipAudio, quality, encoder); returns the file path."""
        job = self.wait(self.job("export", pid, payload={"options": options})["id"], quiet=True)
        return self.project_dir(pid) / job["result"]["file"]

    def project_dir(self, pid: str) -> Path:
        return Path(self.data_location()["current"]) / "projects" / pid

    # ------------------------------------------------------------ where the projects are
    def data_location(self) -> dict:
        """{home, current, external, missing, recent}: the data folder in use. missing is set when the chosen one
        (e.g. on an external drive) is not there and this computer's own is used instead."""
        try:
            return self.get("/api/system/data-location")
        except VCError:  # a copy from before the folder could be switched, kept running for its jobs
            home = str(self.root / "data")
            return {"home": home, "current": home, "external": False, "missing": None, "recent": []}

    def switch_data(self, path: str | Path = "", force: bool = False, timeout: float = 60) -> dict:
        """Read the projects from another data folder (made when new); "" goes back to this computer's own. VC
        restarts. Refused while jobs run, unless force, which interrupts them. Returns data_location()."""
        before = self.get("/api/ping")["instance"]
        result = self.post("/api/system/data-location", {"path": str(path), "force": force})
        if not result["restarting"]:
            return self.data_location()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.5)
            found = self._find_server()
            if found and found[1]["instance"] != before:
                self.port = found[0]
                where = self.data_location()
                if where["current"] != result["path"]:
                    raise VCError(f"無法使用資料位置 {result['path']}，目前使用 {where['current']}")
                return where
        raise VCError(f"Video Console 切換資料位置後 {timeout:.0f} 秒內沒有啟動，請看 {self.root / 'data' / 'logs' / 'app.log'}")


def status(check_stt: bool = True) -> bool:
    """Print what this computer can do with VC; True when the required parts are ready."""
    vc = VC()
    ping = vc.get("/api/ping")
    print(f"Video Console {ping['version']}：執行中，127.0.0.1:{vc.port}（{vc.root}）")
    ok = True
    for item in vc.get("/api/system/deps")["items"]:
        state = "就緒" if item["ready"] else ("缺少（必要）" if item["required"] else "未安裝（選用）")
        print(f"  {item['id']}：{state} {item.get('version') or ''}")
        ok = ok and (item["ready"] or not item["required"])
    if check_stt:
        try:
            report = vc.post("/api/stt/check", timeout=200)
        except VCError as e:
            print(f"  語音轉字幕：無法使用（{e}）")
        else:
            parts = ", ".join(f"{k} {'OK' if report[k].get('ok') else 'NG'}"
                              for k in ("cuda", "model", "ffmpeg", "mfa", "opencc") if isinstance(report.get(k), dict))
            print(f"  語音轉字幕：{'就緒' if report.get('ok') else '未就緒'}（{parts}）")
            print(f"    資料夾 {report['folder']}，Python {report['python']}")
    print(f"  專案數：{len(vc.projects())}")
    return ok


if __name__ == "__main__":
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if not args or args[0] != "status":
        print("用法：python tools/vc_client.py status [--no-stt]")
        sys.exit(2)
    try:
        sys.exit(0 if status(check_stt="--no-stt" not in args) else 1)
    except VCError as e:
        print(f"錯誤：{e}")
        sys.exit(1)
