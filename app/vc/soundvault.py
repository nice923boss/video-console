"""Client for SoundVault, the local music and sound-effect library (Envato Elements downloads), at 127.0.0.1:8766.

The page cannot call it directly (its CSP allows only its own origin), so the server relays searches, plays the
library's files and copies a picked file into the project."""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .util import AUDIO_EXTS, AppError

log = logging.getLogger("vc.soundvault")

BASE = "http://127.0.0.1:8766"
TIMEOUT = 5.0
DOWN = "SoundVault 沒有開啟，請先執行 SoundVault 資料夾裡的 start.bat（下載與安裝見 README「搭配工具：SoundVault 音樂音效庫」）"
SFX_GAIN = 0.2  # sound effects sit under the music and voices
SEARCH_KEYS = ("q", "kind", "sort", "tag", "project", "limit", "offset")


def _call(method: str, path: str, body: dict | None = None) -> Any:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json; charset=utf-8"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            detail = json.loads(err.read().decode("utf-8")).get("detail")
        except (ValueError, AttributeError):
            detail = None
        raise AppError(f"SoundVault：{detail or err.reason}", 404 if err.code == 404 else 502) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        raise AppError(DOWN, 503) from None


def health() -> dict:
    return _call("GET", "/api/health")


def search(query: dict[str, str]) -> dict:
    """GET /api/assets with the page's filters; peaks come along for the list's waveforms."""
    params = {k: query[k] for k in SEARCH_KEYS if query.get(k)}
    params["include_peaks"] = "true"
    return _call("GET", "/api/assets?" + urllib.parse.urlencode(params))


def asset(asset_id: str) -> dict:
    if not asset_id.isdigit():
        raise AppError("SoundVault 素材編號不正確")
    return _call("GET", f"/api/assets/{asset_id}")


def audio_path(item: dict, variant: str | None = None) -> Path:
    """The asset's main file, or one of its variants (index), checked to be a sound file that exists."""
    raw = item.get("file_path") or ""
    if variant not in (None, ""):
        variants = item.get("variants") or []
        if not variant.isdigit() or int(variant) >= len(variants):
            raise AppError("SoundVault 沒有這個版本")
        raw = variants[int(variant)].get("path") or ""
    path = Path(raw)
    if not raw or path.suffix.lower() not in AUDIO_EXTS:
        raise AppError("SoundVault 素材沒有可用的音檔")
    if not path.is_file():
        raise AppError(f"找不到 SoundVault 音檔：{path.name}（可能已被移動或刪除）", 404)
    return path


def record_usage(asset_id: str, project: str, timecode: str, purpose: str) -> None:
    """Logs where the sound went; a failure only warns, the sound is already in the project."""
    try:
        _call("POST", f"/api/assets/{asset_id}/usage", {"project": project, "timecode": timecode, "purpose": purpose})
    except AppError as err:
        log.warning("SoundVault 使用紀錄沒寫入（素材 %s，專案 %s）：%s", asset_id, project, err)


def timecode(seconds: float) -> str:
    whole = int(max(0.0, seconds))
    return f"{whole // 3600:02d}:{whole // 60 % 60:02d}:{whole % 60:02d}"
