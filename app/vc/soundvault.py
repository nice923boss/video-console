"""Client for SoundVault, the music and sound-effect library (Envato Elements downloads).

The address is the setting soundvault.url: this computer's SoundVault at 127.0.0.1:8766, or another computer's
remote gateway over Tailscale (https://<host>.ts.net:8767). The page cannot call it directly (its CSP allows only
its own origin), so the server relays searches, plays the library's files and copies a picked file into the project.
A local library's files are read from file_path; a remote one's are downloaded once from file_url into a cache."""
from __future__ import annotations

import http.client
import json
import logging
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .util import AUDIO_EXTS, AppError, new_id

log = logging.getLogger("vc.soundvault")

TIMEOUT = 5.0
REMOTE_TIMEOUT = 20.0  # a search with waveforms over a Tailscale relay
FETCH_TIMEOUT = 60.0  # per read while a remote file downloads
MAX_FETCH = 1 << 30  # one remote file
CACHE_MAX = 512 << 20  # remote files kept for replays and re-adds, least recently used go first
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
DOWN = "SoundVault 沒有開啟，請先執行 SoundVault 資料夾裡的 start.bat（下載與安裝見 README「搭配工具：SoundVault 音樂音效庫」）"
DOWN_REMOTE = ("連不上遠端 SoundVault（{base}）：請確認那台電腦的 SoundVault 開著並勾選「開放遠端存取」，"
               "這台電腦也登入同一個 Tailscale 網路")
SFX_GAIN = 0.2  # sound effects sit under the music and voices
SEARCH_KEYS = ("q", "kind", "sort", "tag", "project", "limit", "offset")


def is_local(base: str) -> bool:
    return (urllib.parse.urlsplit(base).hostname or "") in LOCAL_HOSTS


def _down(base: str) -> str:
    return DOWN if is_local(base) else DOWN_REMOTE.format(base=base)


def _http_error(err: urllib.error.HTTPError) -> AppError:
    try:
        detail = json.loads(err.read().decode("utf-8")).get("detail")
    except (ValueError, AttributeError, OSError):
        detail = None
    return AppError(f"SoundVault：{detail or err.reason}", 404 if err.code == 404 else 502)


def _call(base: str, method: str, path: str, body: dict | None = None) -> Any:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json; charset=utf-8"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT if is_local(base) else REMOTE_TIMEOUT) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raise _http_error(err) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
        log.info("SoundVault at %s unreachable: %s", base, err)
        raise AppError(_down(base), 503) from None


def health(base: str) -> dict:
    return {**_call(base, "GET", "/api/health"), "url": base, "remote": not is_local(base)}


def search(base: str, query: dict[str, str]) -> dict:
    """GET /api/assets with the page's filters; peaks come along for the list's waveforms."""
    params = {k: query[k] for k in SEARCH_KEYS if query.get(k)}
    params["include_peaks"] = "true"
    return _call(base, "GET", "/api/assets?" + urllib.parse.urlencode(params))


def asset(base: str, asset_id: str) -> dict:
    if not asset_id.isdigit():
        raise AppError("SoundVault 素材編號不正確")
    return _call(base, "GET", f"/api/assets/{asset_id}")


def audio_path(base: str, item: dict, variant: str | None, cache: Path) -> Path:
    """The asset's main file, or one of its variants (index), as a sound file on this computer: the library's own
    file when SoundVault runs here, else a copy downloaded from the remote library (kept under its own name)."""
    entry, index = item, None
    if variant not in (None, ""):
        variants = item.get("variants") or []
        if not variant.isdigit() or int(variant) >= len(variants):
            raise AppError("SoundVault 沒有這個版本")
        index = int(variant)
        entry = variants[index]
    raw = (item.get("file_path") if index is None else entry.get("path")) or ""
    if is_local(base):
        path = Path(raw)
        if not raw or path.suffix.lower() not in AUDIO_EXTS:
            raise AppError("SoundVault 素材沒有可用的音檔")
        if not path.is_file():
            raise AppError(f"找不到 SoundVault 音檔：{path.name}（可能已被移動或刪除）", 404)
        return path
    # file_path is a path on the other computer; only its name is of use here
    name = re.sub(r'[\x00-\x1f\\/:*?"<>|]+', " ", entry.get("file_name") or re.split(r"[\\/]", raw)[-1]).strip()[:150]
    if not name or Path(name).suffix.lower() not in AUDIO_EXTS:
        raise AppError("SoundVault 素材沒有可用的音檔")
    url = (item.get("file_url") if index is None else entry.get("url")) or ""
    path = _path_of(url) or f"/api/assets/{item.get('id')}/file" + ("" if index is None else f"?variant={index}")
    # The main file's hash names its folder, so a new main (SoundVault's set_main) is fetched anew.
    key = "-".join(str(k) for k in ((item.get("sha256") or "")[:16], item.get("id"), index) if k not in ("", None))
    return _fetch(base + path, cache / re.sub(r"[^\w-]", "_", key), name, item.get("size") if index is None else None)


def _path_of(url: str) -> str:
    """file_url's path and query, asked of the configured address: VC only talks to the SoundVault it is set to."""
    parts = urllib.parse.urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "") if parts.path.startswith("/api/assets/") else ""


def _fetch(url: str, folder: Path, name: str, size: int | None) -> Path:
    """url's file as folder/name; one already there (of the asset's size, when known) is reused."""
    dst = folder / name
    if dst.is_file() and (not size or dst.stat().st_size == size):
        try:
            os.utime(folder)  # most recently used, for _prune
        except OSError:
            pass
        return dst
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f".{new_id('d')}.part"  # two requests for one file each write their own, the last replace wins
    try:
        with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT) as res, part.open("wb") as out:
            expected = int(res.headers.get("Content-Length") or 0)
            total = 0
            while chunk := res.read(1 << 16):
                total += len(chunk)
                if total > MAX_FETCH:
                    raise AppError(f"SoundVault 音檔超過 {MAX_FETCH >> 20} MB，沒有下載：{name}", 413)
                out.write(chunk)
        if expected and total != expected:
            raise AppError(f"遠端 SoundVault 音檔沒有下載完整（{total} / {expected} bytes）：{name}，請再試一次", 502)
        os.replace(part, dst)
    except urllib.error.HTTPError as err:
        raise _http_error(err) from None
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError) as err:
        log.info("SoundVault download %s failed: %s", url, err)
        base = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
        raise AppError(f"從遠端 SoundVault 下載音檔失敗：{name}。{_down(base)}", 503) from None
    finally:
        part.unlink(missing_ok=True)
    log.info("SoundVault %s -> %s (%d bytes)", url, dst, total)
    try:
        _prune(folder.parent, keep=folder)
    except OSError as err:  # a file in use stays; the next download tries again
        log.warning("SoundVault cache not pruned: %s", err)
    return dst


def _prune(cache: Path, keep: Path) -> None:
    """Least recently used downloads go until the cache is under CACHE_MAX."""
    folders = []
    for f in cache.iterdir():
        if f.is_dir() and f != keep:
            try:
                folders.append((f.stat().st_mtime, sum(x.stat().st_size for x in f.iterdir()), f))
            except OSError:
                continue
    used = sum(size for _, size, _ in folders) + sum(x.stat().st_size for x in keep.iterdir())
    for _, size, f in sorted(folders):
        if used <= CACHE_MAX:
            break
        shutil.rmtree(f, ignore_errors=True)
        used -= size


def record_usage(base: str, asset_id: str, project: str, timecode: str, purpose: str) -> None:
    """Logs where the sound went; a failure only warns, the sound is already in the project."""
    try:
        _call(base, "POST", f"/api/assets/{asset_id}/usage",
              {"project": project, "timecode": timecode, "purpose": purpose})
    except AppError as err:
        log.warning("SoundVault 使用紀錄沒寫入（素材 %s，專案 %s）：%s", asset_id, project, err)


def timecode(seconds: float) -> str:
    whole = int(max(0.0, seconds))
    return f"{whole // 3600:02d}:{whole // 60 % 60:02d}:{whole % 60:02d}"
