"""Compare this build with the latest release on GitHub (IN-04).

GitHub allows 60 API calls an hour per address without a token, so one answer, good or bad, is kept for six
hours; the settings page can ask again at once. A newer release comes with a prompt the user pastes into Claude, which
replaces the program files and leaves the data folder alone.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import VERSION, net
from .deps import version_key
from .util import AppError

log = logging.getLogger("vc.release")

RELEASE_URL = "https://api.github.com/repos/nice923boss/video-console/releases/latest"
RELEASES_PAGE = "https://github.com/nice923boss/video-console/releases"
KEEP_SEC = 6 * 3600

_lock = threading.Lock()
_last: tuple[float, dict[str, Any]] | None = None


def latest(force: bool = False) -> dict[str, Any]:
    """{current, latest, newer, url, published, remark}; `remark` says why `latest` is empty."""
    global _last
    with _lock:
        if not force and _last and time.monotonic() - _last[0] < KEEP_SEC:
            return _last[1]
    info = _fetch()
    with _lock:
        _last = (time.monotonic(), info)
    return info


def _fetch() -> dict[str, Any]:
    out = {"current": VERSION, "latest": "", "newer": False, "url": RELEASES_PAGE, "published": "", "remark": ""}
    try:
        data = net.request("GET", RELEASE_URL, headers={"Accept": "application/vnd.github+json"}, timeout=15).json()
    except AppError as exc:
        log.warning("Release check failed: %s", exc.message)
        return {**out, "remark": f"取不到 GitHub 上的版本資訊（{exc.message}）"}
    tag = str(data.get("tag_name") or "") if isinstance(data, dict) else ""
    version = tag.strip().removeprefix("v")
    if not version:
        return {**out, "remark": "GitHub 上的版本資訊格式不對"}
    url = str(data.get("html_url") or "")
    return {**out, "latest": version, "newer": version_key(version) > version_key(VERSION),
            "url": url if url.startswith(RELEASES_PAGE + "/") else RELEASES_PAGE,
            "published": str(data.get("published_at") or "")[:10]}


def install_kind(root: Path) -> str:
    """How this copy was installed: the packed exe, a git clone, or a downloaded copy of the source."""
    if getattr(sys, "frozen", False):
        return "exe"
    return "git" if (root / ".git").exists() else "source"


KIND_LABELS = {"exe": "下載的執行檔（Video Console.exe）", "git": "git clone 的原始碼", "source": "下載的原始碼（沒有 git）"}
DEPS_STEP = "照新版「安裝相依套件.bat」裡 pip install 那一行補裝套件（這個 bat 結尾會停住等按鍵，不要直接執行它）。"


def update_prompt(info: dict[str, Any], root: Path, data: Path, kind: str) -> str:
    """Steps for Claude to bring this copy up to info["latest"] with the data folder untouched; "" when not newer."""
    if not info.get("newer"):
        return ""
    new = info["latest"]
    check = f"到「設定 › 資料與系統」確認版本是 {new}、專案都還在。"
    if kind == "exe":
        stop = f'在程式資料夾執行 "Video Console.exe" --stop --data "{data}"，再用 tasklist 確認沒有 Video Console.exe 在執行。'
        steps = [
            f"讀 {RELEASE_URL}，下載 assets 裡的 VideoConsole-{new}-win64.zip，用 digest 欄位核對 SHA-256。",
            "解壓縮到程式資料夾以外的暫存資料夾，zip 裡的頂層資料夾是「Video Console」。",
            "刪掉程式資料夾裡舊的 _internal，再把新版的 Video Console.exe、_internal、docs、tools、claude、README.md、LICENSE"
            " 複製過去取代舊的；資料資料夾不要動。",
            f"啟動新的 Video Console.exe，{check}",
        ]
    else:
        stop = (f'在程式資料夾執行 py -3 app\\main.py --stop --data "{data}"（沒有 py 指令就用 python），'
                "看到「Video Console 已結束」或「沒有在執行」再繼續。")
        steps = ([
            "在程式資料夾執行 git status；有本機修改先告訴我、不要丟掉，沒有就執行 git pull --ff-only"
            "（data 在 .gitignore 裡，不受影響）。",
        ] if kind == "git" else [
            f"讀 {RELEASE_URL}，下載 zipball_url 的原始碼 zip，解壓縮到程式資料夾以外的暫存資料夾"
            "（zip 裡只有一個頂層資料夾，用的是它裡面的內容）。",
            "刪掉程式資料夾裡舊的 app 資料夾，再把新版的檔案與資料夾全部複製過去，同名的覆蓋；資料資料夾不要動。",
        ]) + [DEPS_STEP, f"用「啟動 Video Console.bat」開啟，{check}"]
    steps = [
        "先讀上面的更新內容，用幾句話告訴我這次改了什麼。",
        "把資料資料夾整個複製一份備份到它旁邊，資料夾名稱後面加上今天日期。",
        f"關閉 Video Console：{stop}",
        *steps,
        "如果我之前把程式資料夾 claude\\skills 裡的 SKILL 複製到 %USERPROFILE%\\.claude\\skills，用新版的同名資料夾覆蓋更新。",
        "全部完成後告訴我結果；任何一步失敗就停下來告訴我，不要刪掉備份。",
    ]
    return "\n".join([
        f"請幫我把 Video Console 從 {info['current']} 更新到 {new}，專案與設定要完整保留。",
        f"- 程式資料夾：{root}",
        f"- 資料資料夾：{data}（專案、設定、金鑰都在這裡，全程不能刪除、覆蓋或移動）",
        f"- 安裝方式：{KIND_LABELS[kind]}",
        f"- 這版的更新內容：{info['url']}",
        "",
        *(f"{n}. {step}" for n, step in enumerate(steps, 1)),
    ])
