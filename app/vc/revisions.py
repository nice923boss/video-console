"""Client revision notes (客戶修改意見, part 2): the ZIP the review page packs (review_pack.py), or the folder it
was unpacked to, comes back as a round kept in the project (revisions/<id>/round.json, the attachments beside it
in 附件/). Each note is listed for us to accept (同意), accept with our own instruction (微調) or leave (不採用).
An accepted note becomes an edit: an inserted picture or clip goes in at its frame on a blank shot of its own,
and a soundtrack the client sent replaces the background music, both with no model involved; a written note
becomes a prompt for the in-app assistant (agent.py), which makes the change with its tools or answers that a
person has to do it."""
from __future__ import annotations

import contextlib
import json
import math
import re
import shutil
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from . import edits
from .captions import char_boxes
from .review_pack import load_pack, music_clips
from .sequence import audio_track
from .util import (
    AUDIO_EXTS,
    IMAGE_EXTS,
    VIDEO_EXTS,
    AppError,
    new_id,
    now,
    read_json,
    write_json_atomic,
)

ROUNDS = "revisions"
ROUND = "round.json"
DATA = "修改意見.json"
FILES = "附件"
ROUND_ID = re.compile(r"^rv_[a-z0-9]{10}$")
ITEM_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
MAX_ITEMS, MAX_MARKS, MAX_TEXT = 300, 40, 4000  # the page allows 300 notes and 40 marks each
MAX_DATA, MAX_FILE = 16 * 1024 ** 2, 1024 ** 3
DECISIONS = (None, "agree", "tweak", "skip")
MANUAL = "需人工處理"
MOVED = "審稿後這個鏡頭已被刪除或移出剪輯序列，找不到插入位置"
RULES = ("做法：先用工具查清楚相關的鏡頭、字幕或畫面軌，只改這條意見提到的地方，其他內容不要動。"
         "時間點只是用來找到意見指的鏡頭或字幕，不代表要在那裡切開。"
         "客戶已經說清楚要改成什麼的（例如字幕移到畫面上方、改成某個字），直接照做，不用先確認畫面。\n"
         "意見跟畫面好不好看有關時，先用 view_frame 看那個鏡頭（不含字幕、上層軌、遮罩與轉場）再判斷；"
         "客戶附的圖片或影片你看不到。看了畫面還是無法判斷、目前的模型不能看圖片、要重新生成畫面、或現有工具做不到的事，"
         f"不要硬改，回覆的第一行寫「{MANUAL}：原因」。\n完成後用一兩句話說明改了什麼。")


# ---------------------------------------------------------------- reading what the client sent
def _zip_name(info: zipfile.ZipInfo) -> str:
    """The entry's name. The page writes UTF-8 names; a ZIP made again by hand may hold the system code page's."""
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode("cp437")
    for enc in ("utf-8", "cp950"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return info.filename


class _Zip:
    """The packed ZIP; 修改意見.json may sit at the top or in one folder."""

    def __init__(self, z: zipfile.ZipFile) -> None:
        entries = {_zip_name(i).replace("\\", "/"): i for i in z.infolist() if not i.is_dir()}
        found = sorted((n for n in entries if PurePosixPath(n).name == DATA), key=lambda n: n.count("/"))
        if not found:
            raise AppError(f"壓縮檔裡沒有「{DATA}」，這不是審稿頁打包的修改意見")
        base = found[0][:-len(DATA)]
        self._z = z
        self._files = {n[len(base):]: i for n, i in entries.items() if n.startswith(base)}

    def size(self, rel: str) -> int | None:
        info = self._files.get(rel)
        return info.file_size if info else None

    def read(self, rel: str) -> bytes:
        return self._z.read(self._files[rel])

    def copy(self, rel: str, dst: Path) -> None:
        with self._z.open(self._files[rel]) as src, open(dst, "wb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)


class _Dir:
    """The ZIP unpacked: 修改意見.json in the folder picked, or in one folder inside it."""

    def __init__(self, folder: Path) -> None:
        if not folder.is_dir():
            raise AppError("找不到這個資料夾", 404)
        subs = sorted(d for d in folder.iterdir() if d.is_dir())
        base = folder if (folder / DATA).is_file() else next((d for d in subs if (d / DATA).is_file()), None)
        if base is None:
            raise AppError(f"這個資料夾裡沒有「{DATA}」，請選客戶回傳的壓縮檔解開後的資料夾")
        self._base = base

    def size(self, rel: str) -> int | None:
        path = self._base / rel
        return path.stat().st_size if path.is_file() else None

    def read(self, rel: str) -> bytes:
        return (self._base / rel).read_bytes()

    def copy(self, rel: str, dst: Path) -> None:
        shutil.copyfile(self._base / rel, dst)


# ---------------------------------------------------------------- cleaning the notes
def _num(value: Any, low: float, high: float, default: float = 0.0) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return default
    return min(high, max(low, x)) if math.isfinite(x) else default


def _text(value: Any, limit: int) -> str:
    return str(value).strip()[:limit] if isinstance(value, (str, int, float)) else ""


def _mark(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    kind = raw.get("type")
    if kind == "rect":
        return {"type": "rect", **{k: round(_num(raw.get(k), 0, 1), 4) for k in ("x", "y", "w", "h")}}
    if kind == "arrow":
        return {"type": "arrow", **{k: round(_num(raw.get(k), 0, 1), 4) for k in ("x1", "y1", "x2", "y2")}}
    text = _text(raw.get("text"), 200) if kind == "text" else ""
    return {"type": "text", "x": round(_num(raw.get("x"), 0, 1), 4), "y": round(_num(raw.get("y"), 0, 1), 4),
            "text": text} if text else None


def attachment_path(rel: Any, kind: str | None = None) -> str | None:
    """附件/<name> with a picture, video or sound extension (of kind, when given); None for anything else."""
    rel = str(rel or "")
    name = rel[len(FILES) + 1:] if rel.startswith(FILES + "/") else ""
    if not name or "/" in name or "\\" in name or name in (".", "..") or ":" in name:
        return None
    ext = PurePosixPath(name).suffix.lower()
    exts = {"image": IMAGE_EXTS, "video": VIDEO_EXTS, "audio": AUDIO_EXTS}.get(
        kind or "", IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS)
    return rel if ext in exts else None


def _item(raw: dict, index: int, seen: set[str], duration: float, src: _Zip | _Dir) -> dict | None:
    kind = raw.get("kind")
    if kind not in ("note", "insert"):
        return None
    cid = str(raw.get("id") or "")
    if not ITEM_ID.match(cid) or cid in seen:
        cid = f"c{index + 1}"
    seen.add(cid)
    item = {"id": cid, "kind": kind, "text": _text(raw.get("text"), MAX_TEXT),
            "t": round(_num(raw.get("t"), 0, duration), 3), "frame": int(_num(raw.get("frame"), 0, 1e8)),
            "shot": _text(raw.get("shot"), 40), "no": int(_num(raw.get("no"), 0, 1e5)),
            "shotName": _text(raw.get("shotName"), 120), "offset": round(_num(raw.get("offset"), 0, 36000), 3),
            "marks": [], "decision": None, "extra": "", "status": "pending", "result": ""}
    marks = raw.get("marks") if isinstance(raw.get("marks"), list) else []
    item["marks"] = [m for m in map(_mark, marks[:MAX_MARKS]) if m]
    item["end"] = _end(raw.get("end"), duration, item["t"]) if kind == "note" else None
    if kind == "insert":
        ins = raw.get("insert") if isinstance(raw.get("insert"), dict) else {}
        typ = ins.get("type") if ins.get("type") in ("image", "video") else None
        rel = attachment_path(ins.get("file"), typ) if typ else None
        size = src.size(rel) if rel else None
        item["insert"] = {"type": typ, "name": _text(ins.get("name"), 200) or (PurePosixPath(rel).name if rel else ""),
                          "duration": round(_num(ins.get("duration"), 0, 36000), 3), "file": None, "size": size or 0}
        if not rel or size is None:
            item.update(status="manual", result="附件遺失或格式不正確，請客戶重新傳送這個檔案")
        elif size > MAX_FILE:
            item.update(status="manual", result="附件超過 1 GB，沒有載入，請另外向客戶索取")
        else:
            item["insert"]["file"] = rel
    return item


def _end(raw: Any, duration: float, start: float) -> dict | None:
    """Where a note on a stretch of the video ends (the review page's 設定結束點), in the same terms as its start;
    None for a note on one frame, or an end that is not after the start."""
    if not isinstance(raw, dict):
        return None
    t = round(_num(raw.get("t"), 0, duration, -1.0), 3)
    if t <= start:
        return None
    return {"t": t, "frame": int(_num(raw.get("frame"), 0, 1e8)), "shot": _text(raw.get("shot"), 40),
            "no": int(_num(raw.get("no"), 0, 1e5)), "shotName": _text(raw.get("shotName"), 120),
            "offset": round(_num(raw.get("offset"), 0, 36000), 3)}


def _music(raw: Any, src: _Zip | _Dir) -> dict | None:
    """The soundtrack the client sent to replace the background music, one more item to decide on."""
    if not isinstance(raw, dict):
        return None
    rel = attachment_path(raw.get("file"), "audio")
    size = src.size(rel) if rel else None
    item = {"id": "music", "kind": "music", "text": _text(raw.get("text"), MAX_TEXT), "t": None, "frame": 0,
            "shot": "", "no": 0, "shotName": "", "offset": 0.0, "marks": [], "decision": None, "extra": "",
            "status": "pending", "result": "",
            "music": {"name": _text(raw.get("name"), 200) or (PurePosixPath(rel).name if rel else ""), "file": None,
                      "size": size or 0,
                      # the volume the client set on the review page; None when they left it alone
                      "volume": None if raw.get("volume") is None else round(_num(raw.get("volume"), 0, 1, 1.0), 2)}}
    if not rel or size is None:
        item.update(status="manual", result="配樂檔遺失或格式不正確，請客戶重新傳送")
    elif size > MAX_FILE:
        item.update(status="manual", result="配樂檔超過 1 GB，沒有載入，請另外向客戶索取")
    else:
        item["music"]["file"] = rel
    return item


def read_data(src: _Zip | _Dir) -> dict:
    size = src.size(DATA)
    if size is None or size > MAX_DATA:
        raise AppError(f"「{DATA}」太大或讀不到")
    try:
        data = json.loads(src.read(DATA).decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise AppError(f"「{DATA}」內容損壞，無法讀取") from None
    if not isinstance(data, dict) or data.get("vc") != "review-comments":
        raise AppError(f"「{DATA}」不是審稿頁產生的修改意見")
    return data


def read_notes(data: dict, src: _Zip | _Dir, duration: float) -> list[dict]:
    """The notes of 修改意見.json cleaned up, in time order, after the overall note and the soundtrack (if any)."""
    raws = data.get("items") if isinstance(data.get("items"), list) else []
    seen: set[str] = {"all", "music"}
    items = [i for i in (_item(r, n, seen, duration, src) for n, r in enumerate(raws[:MAX_ITEMS])
                         if isinstance(r, dict)) if i]
    items.sort(key=lambda i: i["t"])
    music = _music(data.get("music"), src)
    if music:
        items.insert(0, music)
    note = _text(data.get("note"), MAX_TEXT)
    if note:  # the client's overall note, one more item to decide on
        items.insert(0, {"id": "all", "kind": "general", "text": note, "t": None, "frame": 0, "shot": "", "no": 0,
                         "shotName": "", "offset": 0.0, "marks": [], "decision": None, "extra": "",
                         "status": "pending", "result": ""})
    if not items:
        raise AppError("這份修改意見沒有任何意見")
    return items


def import_round(pdir: Path, project: dict, src: _Zip | _Dir, source: str) -> dict:
    """Check what the client sent belongs to this project and was not loaded before, and keep it as a round."""
    data = read_data(src)
    rid = str(data.get("review") or "")
    pack = load_pack(pdir, rid)
    if pack is None and data.get("project") != project["id"]:
        name = _text(data.get("name"), 120) or "另一個專案"
        raise AppError(f"這份修改意見是「{name}」的審稿包，不屬於這個專案，請到那個專案載入", 409)
    by, at = _text(data.get("by"), 60), _text(data.get("at"), 40)
    for old in list_rounds(pdir):
        if (old["review"], old["by"], old["at"]) == (rid, by, at):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(old["loaded"]))
            raise AppError(f"這份修改意見已經載入過（{when}），"
                           "要重新載入請先移除那一輪", 409)
    items = read_notes(data, src, float(pack["duration"]) if pack else 36000.0)
    note = _text(data.get("note"), MAX_TEXT)
    round_ = {"id": new_id("rv"), "review": rid, "pack": bool(pack), "project": _text(data.get("project"), 40),
              "name": _text(data.get("name"), 120), "video": _text(data.get("video"), 200), "by": by, "at": at,
              "note": note, "loaded": now(), "source": source[:200],
              "fps": (pack or project.get("settings") or {}).get("fps") or 30, "items": items}
    folder = pdir / ROUNDS / round_["id"]
    (folder / FILES).mkdir(parents=True)
    try:
        for item in items:
            rel = (item.get("insert") or item.get("music") or {}).get("file")
            if rel:
                src.copy(rel, folder / rel)
        write_json_atomic(folder / ROUND, round_)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return round_


@contextlib.contextmanager
def open_zip(path: Path) -> Iterator[_Zip]:
    """The packed ZIP, open for read_data, read_notes and copying its attachments."""
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise AppError("這不是有效的 ZIP 壓縮檔（可能沒下載完整）") from None
    with z:
        yield _Zip(z)


def import_zip(pdir: Path, project: dict, path: Path, source: str) -> dict:
    with open_zip(path) as src:
        return import_round(pdir, project, src, source)


def import_folder(pdir: Path, project: dict, folder: Path) -> dict:
    return import_round(pdir, project, _Dir(folder), folder.name)


# ---------------------------------------------------------------- rounds kept in the project
def load_round(pdir: Path, rid: str) -> dict | None:
    if not ROUND_ID.match(str(rid or "")):
        return None
    data = read_json(pdir / ROUNDS / rid / ROUND, None)
    return data if isinstance(data, dict) and data.get("id") == rid else None


def save_round(pdir: Path, round_: dict) -> None:
    write_json_atomic(pdir / ROUNDS / round_["id"] / ROUND, round_)


def list_rounds(pdir: Path) -> list[dict]:
    """The rounds loaded in this project (a copy keeps its original's), newest first, without their items."""
    folder = pdir / ROUNDS
    rounds = [load_round(pdir, d.name) for d in (folder.iterdir() if folder.is_dir() else ())]
    out = []
    for r in sorted((r for r in rounds if r), key=lambda r: r["loaded"], reverse=True):
        items = r["items"]
        out.append({**{k: v for k, v in r.items() if k != "items"}, "count": len(items),
                    "decided": sum(1 for i in items if i["decision"]),
                    "done": sum(1 for i in items if i["status"] == "done")})
    return out


def delete_round(pdir: Path, rid: str) -> None:
    if load_round(pdir, rid) is None:
        raise AppError("找不到這一輪修改意見", 404)
    shutil.rmtree(pdir / ROUNDS / rid)


def set_decision(item: dict, data: dict) -> dict:
    """{decision?, extra?} on a note not applied yet."""
    if item["status"] == "done":
        raise AppError("這條意見已經套用，要重做請先按「改回待套用」", 409)
    out = dict(item)
    if "decision" in data:
        if data["decision"] not in DECISIONS:
            raise AppError("decision 只能是 agree、tweak、skip 或 null")
        if data["decision"] in ("agree", "tweak") and item["kind"] in ("insert", "music") \
                and not item[item["kind"]]["file"]:
            raise AppError("這條意見的附件遺失，無法自動套用")
        out["decision"] = data["decision"]
    if "extra" in data:
        out["extra"] = _text(data["extra"], MAX_TEXT)
    return out


# ---------------------------------------------------------------- turning a note into an edit
def locate(project: dict, item: dict) -> dict | None:
    """Where the note sits in the cut now, found by the shot it was made on: {clip, t, local}."""
    clip = next((c for c in edits.timeline(project)["clips"] if c["shotId"] == item["shot"]), None) \
        if item.get("shot") else None
    if clip is None:
        return None
    local = min(item["offset"], clip["length"])
    return {"clip": clip, "t": round(clip["start"] + local, 3), "local": local}


def insert_plan(project: dict, item: dict) -> dict:
    """The ops that put a blank shot for the client's picture or clip at the note's frame: the shot there is cut
    in two (unless the frame is at its very start or end) and the blank shot goes between the halves."""
    spot = locate(project, item)
    if spot is None:
        raise AppError(MOVED)
    clip, local = spot["clip"], spot["local"]
    least = edits.MIN_VIDEO if clip["source"] == "video" else edits.MIN_STILL
    if local < least:
        ops, index = [], clip["index"]
    elif clip["length"] - local < least:
        ops, index = [], clip["index"] + 1
    else:
        ops, index = edits.split(project, spot["t"], "shot", clip["shotId"])["ops"], clip["index"] + 1
    ins = item["insert"]
    sid = new_id("s")
    duration = round(ins["duration"], 2) if ins["duration"] >= 0.5 else 3.0
    shot = {"id": sid, "name": f"客戶素材：{PurePosixPath(ins['name']).stem}"[:60],
            "duration": min(duration, 600.0), "notes": item["text"]}
    what = "圖片" if ins["type"] == "image" else "影片"
    return {"ops": [*ops, {"op": "shot.add", "shot": shot, "index": index}], "id": sid, "t": spot["t"],
            "label": f"修改意見：插入{what}「{ins['name']}」"[:80]}


MUSIC_FADE = 2.0


def music_plan(project: dict, item: dict, media: dict) -> dict:
    """The ops that swap the background music for the client's soundtrack (media, already staged): the music
    clips go and the new one starts at 0 on the first one's row at its volume, cut at the end of the video with
    a fade when it runs longer. Its volume is the one the client set on the review page, or the old music's."""
    old = music_clips(project)
    name = item["music"]["name"] or media["name"]
    volume = item["music"].get("volume")
    if volume is None:
        volume = float(old[0].get("volume", 1.0)) if old else 1.0
    clip = {"id": new_id("a"), "mediaId": media["id"], "name": name[:120], "start": 0.0, "volume": volume}
    if old:
        clip["track"] = audio_track(old[0])  # keeps the row's 背景音樂 mark and its place among the tracks
    length = float(edits.timeline(project)["duration"])
    cut = length > 0.5 and float(media.get("duration") or 0.0) > length + 0.05
    if cut:
        clip.update(out=round(length, 3), fadeOut=round(min(MUSIC_FADE, length / 2), 3))
    ops = [{"op": "media.add", "media": media}, *({"op": "audio.delete", "id": a["id"]} for a in old),
           {"op": "audio.add", "item": clip}]
    result = ((f"已移除原本的配樂 {len(old)} 段，" if old else "專案原本沒有配樂，") + f"從 0 秒放入「{name}」"
              + (f"，音量 {round(volume * 100)}%（客戶設定）" if item["music"].get("volume") is not None else ""))
    if cut:
        result += f"，超過片長的部分已截斷，片尾淡出 {clip['fadeOut']:g} 秒"
    return {"ops": ops, "label": f"修改意見：更換配樂「{name}」"[:80], "result": result}


def _pct(v: float) -> str:
    return f"{round(v * 100)}%"


def describe_marks(marks: list[dict]) -> list[str]:
    out = []
    for m in marks:
        if m["type"] == "rect":
            out.append(f"紅框：左上角 ({_pct(m['x'])}, {_pct(m['y'])})，寬 {_pct(m['w'])}、高 {_pct(m['h'])}")
        elif m["type"] == "arrow":
            out.append(f"箭頭：從 ({_pct(m['x1'])}, {_pct(m['y1'])}) 指向 ({_pct(m['x2'])}, {_pct(m['y2'])})")
        else:
            out.append(f"文字標註「{m['text']}」：位於 ({_pct(m['x'])}, {_pct(m['y'])})")
    return out


# ---------------------------------------------------------------- a box drawn on the caption
def _covers(rect: dict, box: dict) -> bool:
    """Whether the client's box takes in this character: most of its width (or most of the box's, for a box
    narrower than one character) and enough of its height. A box drawn loosely around one character still
    leaves the next one out."""
    ox = min(rect["x"] + rect["w"], box["x1"]) - max(rect["x"], box["x0"])
    oy = min(rect["y"] + rect["h"], box["y1"]) - max(rect["y"], box["y0"])
    if ox <= 0 or oy <= 0:
        return False
    wide = ox >= 0.5 * (box["x1"] - box["x0"]) or ox >= 0.5 * rect["w"]
    tall = oy >= 0.4 * (box["y1"] - box["y0"]) or oy >= 0.5 * rect["h"]
    return wide and tall


def marked_spans(project: dict, t: float, rect: dict) -> list[dict]:
    """The caption characters a box on the frame at t takes in, as laid out on the exported picture: one
    {caption, start, end, text} per run of characters next to each other in a caption's text (start and end
    index that text; spaces and line breaks between them belong to the run)."""
    spans = []
    for laid in char_boxes(project, t):
        cap = laid["caption"]
        raw = cap.get("text") or ""
        hit = sorted((c["i"] for c in laid["chars"] if not c["ch"].isspace() and _covers(rect, c)))
        runs: list[list[int]] = []
        for i in hit:
            if runs and not raw[runs[-1][-1] + 1:i].strip():
                runs[-1].append(i)
            else:
                runs.append([i])
        spans += [{"caption": cap, "start": r[0], "end": r[-1] + 1, "text": raw[r[0]:r[-1] + 1]} for r in runs]
    return spans


# 框起來的字改成「為」: the whole note, nothing else asked, with the new words in quotes.
_REPLACE = re.compile(
    r"(?:請)?(?:把|將)?(?:紅?框(?:起來|住|選)?|圈(?:起來|住|選)?|標(?:起來|示))?(?:的|裡的|內的|中的)?"
    r"(?:這個|這幾個|這些|這)?(?:字|文字|字幕|錯字|部分|地方)?\s*"
    r"(?:要|應該|請)?(?:改成|改為|換成|更正為|更正成|修正為|修正成|更改為|應為|應該是)\s*"
    r"[「『“\"]([^「」『』“”\"\n]{1,200})[」』”\"]\s*[。．.!！]?")
TEXT_LABEL = "修改意見：字幕改字"


def replacement(item: dict) -> str | None:
    """The words a note asks for in place of what its box takes in (框起來的字改成「X」), from our own
    instruction when we tweaked it; None for any other note."""
    source = item["extra"] if item["decision"] == "tweak" and item["extra"] else item["text"]
    m = _REPLACE.fullmatch(source.strip())
    return m.group(1).strip() if m and m.group(1).strip() else None


def text_plan(project: dict, item: dict) -> dict | None:
    """The caption edit for a note that boxes some caption characters and says what they should read, made
    without the model: one box, no written marks, the box over one run of characters of one caption at the
    note's place in the cut now. None when the note is anything else (the assistant takes it then).
    {ops, t, result, label, title} (no ops when the characters already read so)."""
    new = replacement(item)
    rects = [m for m in item["marks"] if m["type"] == "rect"]
    if new is None or item["kind"] != "note" or item.get("end") or len(rects) != 1 \
            or any(m["type"] == "text" for m in item["marks"]):
        return None
    spot = locate(project, item)
    spans = marked_spans(project, spot["t"], rects[0]) if spot else []
    if len(spans) != 1:
        return None
    span = spans[0]
    cap, old = span["caption"], span["caption"].get("text") or ""
    if span["text"] == new:
        return {"ops": [], "t": spot["t"], "label": TEXT_LABEL, "title": "",
                "result": f"框起來的字已經是「{new}」（字幕「{old.strip()}」），沒有再改"}
    text = old[:span["start"]] + new + old[span["end"]:]
    return {"ops": [{"op": "caption.update", "id": cap["id"], "patch": {"text": text}}], "t": spot["t"],
            "label": TEXT_LABEL, "title": f"字幕「{_short(span['text'], 12)}」改成「{_short(new, 12)}」",
            "result": f"已把字幕「{old.strip()}」中框起來的「{span['text']}」改成「{new}」：{text.strip()}"}


def _caption_hints(project: dict, item: dict, t: float) -> list[str]:
    """The captions on the frame at t and what each box takes in, so the model edits the right characters."""
    laid = char_boxes(project, t)
    if not laid:
        return ["這個時間點畫面上沒有時間軸字幕（畫面裡的字可能是素材本身或上層軌的圖片）。"]
    lines = ["這個時間點畫面上的時間軸字幕："]
    lines += [f"- 字幕 id {c['caption']['id']}（{float(c['caption']['start']):.2f} 到 {float(c['caption']['end']):.2f} 秒）："
              f"「{(c['caption'].get('text') or '').strip()}」" for c in laid]
    for n, rect in enumerate(m for m in item["marks"] if m["type"] == "rect"):
        spans = marked_spans(project, t, rect)
        where = "、".join(f"字幕 id {s['caption']['id']} 的「{s['text']}」（第 {s['start'] + 1} 個字起）" for s in spans)
        lines.append(f"第 {n + 1} 個紅框蓋到的字幕字：{where}" if spans else f"第 {n + 1} 個紅框沒有蓋到時間軸字幕。")
    return lines


def note_prompt(project: dict, item: dict) -> str:
    """What the assistant is asked to do for one written note."""
    end = item.get("end")  # rounds loaded before notes could cover a stretch have no end
    if item["kind"] == "general":
        lines = ["客戶對整支影片的修改意見（沒有指定時間點），請照意見修改目前的專案。"]
    elif end:
        lines = [(f"客戶在審稿影片 {item['t']:.2f} 到 {end['t']:.2f} 秒這一段（共 {end['t'] - item['t']:.2f} 秒，"
                  f"從鏡頭 #{item['no']}「{item['shotName']}」內第 {item['offset']:.2f} 秒，到鏡頭 #{end['no']}"
                  f"「{end['shotName']}」內第 {end['offset']:.2f} 秒）留下修改意見，意見針對整段，請照意見修改目前的專案。")]
        spot, last = locate(project, item), locate(project, end)
        if spot and last and last["t"] > spot["t"]:
            lines.append(f"這一段在目前時間軸上是 {spot['t']:.2f} 到 {last['t']:.2f} 秒，從鏡頭 id {item['shot']}"
                         f"（第 {spot['clip']['index'] + 1} 個鏡頭）到鏡頭 id {end['shot']}"
                         f"（第 {last['clip']['index'] + 1} 個鏡頭）。")
        elif spot:
            lines.append(f"這一段的起點在目前時間軸上是 {spot['t']:.2f} 秒，鏡頭 id {item['shot']}"
                         f"（第 {spot['clip']['index'] + 1} 個鏡頭）；結束點的鏡頭審稿後已被刪除、移動或改短，"
                         f"請用 timeline 工具確認範圍（審稿時長 {end['t'] - item['t']:.2f} 秒）。")
        else:
            lines.append("審稿後這一段起點的鏡頭已被刪除或移出剪輯序列，請用 timeline 工具找對應的位置；找不到就回覆需人工處理。")
    else:
        lines = [(f"客戶在審稿影片 {item['t']:.2f} 秒處（鏡頭 #{item['no']}「{item['shotName']}」內第 "
                  f"{item['offset']:.2f} 秒）留下修改意見，請照意見修改目前的專案。")]
        spot = locate(project, item)
        if spot:
            lines.append(f"這個位置在目前時間軸上是 {spot['t']:.2f} 秒，鏡頭 id {item['shot']}"
                         f"（第 {spot['clip']['index'] + 1} 個鏡頭）。")
        else:
            lines.append("審稿後這個鏡頭已被刪除或移出剪輯序列，請用 timeline 工具找對應的位置；找不到就回覆需人工處理。")
    if item["marks"]:
        lines.append(f"客戶在{'這一段第一格' if end else ''}畫面上的標註（座標是畫面寬高的百分比，原點在左上角）：")
        lines += [f"- {m}" for m in describe_marks(item["marks"])]
    spot = locate(project, item) if item["kind"] != "general" else None
    if spot:
        lines += _caption_hints(project, item, spot["t"])
    lines.append(f"客戶原話：「{item['text'] or '（沒有文字，只有標註）'}」")
    if item["decision"] == "tweak" and item["extra"]:
        lines.append(f"我方補充指示（照這段調整做法）：「{item['extra']}」")
    lines.append(RULES)
    return "\n".join(lines)


def agent_outcome(reply: dict, changed: bool) -> tuple[str, str]:
    """(status, result) for an assistant turn: manual when it says so or changed nothing."""
    text = str(reply.get("reply") or "").strip()
    if text.startswith(MANUAL):
        return "manual", text
    if reply.get("stopped"):
        return "failed", text
    if not changed:
        return "manual", f"AI 沒有做任何修改：{text}"
    return "done", text


# ---------------------------------------------------------------- what an edit really changed
_SAME = {"id", "rev", "created", "updated", "schema"}
_LISTS = {"shots": "鏡頭", "captions": "字幕", "overlays": "疊加片段", "audio": "音訊片段", "layers": "畫面軌片段",
          "adjustments": "調整片段", "markers": "標記"}
_KEYS = {"settings": "專案設定", "style": "整體風格", "captionStyles": "字幕樣式", "cast": "人物", "tracks": "軌道",
         "captionTracks": "字幕軌", "media": "素材庫", "takes": "鏡頭素材", "notes": "專案備註", "name": "專案名稱"}


def _short(text: Any, limit: int = 24) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def _by_id(items: Any) -> dict[str, dict]:
    return {x["id"]: x for x in items or [] if isinstance(x, dict) and x.get("id")}


def _caption_changes(before: list, after: list) -> list[str]:
    old, new = _by_id(before), _by_id(after)
    out = [f"新增字幕「{_short(c.get('text'))}」" for k, c in new.items() if k not in old]
    out += [f"刪除字幕「{_short(c.get('text'))}」" for k, c in old.items() if k not in new]
    for k, c in new.items():
        was = old.get(k)
        if was is None or was == c:
            continue
        if was.get("text") != c.get("text"):
            out.append(f"字幕「{_short(was.get('text'))}」改成「{_short(c.get('text'))}」")
        if (was.get("start"), was.get("end")) != (c.get("start"), c.get("end")):
            out.append(f"字幕「{_short(c.get('text'))}」時間 {float(was.get('start', 0)):.2f} 到 {float(was.get('end', 0)):.2f}"
                       f" 秒改成 {float(c.get('start', 0)):.2f} 到 {float(c.get('end', 0)):.2f} 秒")
        rest = sorted(f for f in set(was) | set(c) if f not in ("text", "start", "end") and was.get(f) != c.get(f))
        if rest:
            out.append(f"字幕「{_short(c.get('text'))}」的其他設定（{'、'.join(rest)}）")
    return out


def _shot_changes(before: list, after: list) -> list[str]:
    old, new = _by_id(before), _by_id(after)
    out = [f"新增鏡頭「{_short(s.get('name'))}」" for k, s in new.items() if k not in old]
    out += [f"刪除鏡頭「{_short(s.get('name'))}」" for k, s in old.items() if k not in new]
    for k, s in new.items():
        was = old.get(k)
        if was is not None and was != s:
            fields = sorted(f for f in set(was) | set(s) if was.get(f) != s.get(f))
            out.append(f"鏡頭「{_short(s.get('name'))}」（{'、'.join(fields)}）")
    kept = [k for k in old if k in new]
    if kept != [k for k in new if k in old]:
        out.append("鏡頭順序")
    return out


def project_changes(before: dict, after: dict) -> list[str]:
    """What differs between two states of a project, in a line each a person can read."""
    out = _shot_changes(before.get("shots") or [], after.get("shots") or [])
    out += _caption_changes(before.get("captions") or [], after.get("captions") or [])
    for key, name in _LISTS.items():
        if key in ("shots", "captions"):
            continue
        old, new = _by_id(before.get(key)), _by_id(after.get(key))
        added, gone = len(new.keys() - old.keys()), len(old.keys() - new.keys())
        changed = sum(1 for k in new.keys() & old.keys() if new[k] != old[k])
        parts = [f"新增 {added}" if added else "", f"刪除 {gone}" if gone else "", f"修改 {changed}" if changed else ""]
        if any(parts):
            out.append(f"{name}：{'、'.join(p for p in parts if p)}")
    for key in sorted((set(before) | set(after)) - _SAME - set(_LISTS)):
        if before.get(key) != after.get(key):
            out.append(_KEYS.get(key, key))
    return out


def caption_words_only(before: dict, after: dict, words: str) -> bool:
    """Whether the change between two states is caption wording and nothing else, with the words asked for in
    a caption that changed: what a 框起來的字改成「X」 note done by the assistant has to come to."""
    rest = (set(before) | set(after)) - _SAME - {"captions"}
    if any(before.get(k) != after.get(k) for k in rest):
        return False
    old, new = _by_id(before.get("captions")), _by_id(after.get("captions"))
    if old.keys() != new.keys() or any({**old[k], "text": None} != {**new[k], "text": None} for k in old):
        return False
    return any(words in (new[k].get("text") or "") for k in old if old[k].get("text") != new[k].get("text"))


def reset_item(item: dict) -> dict:
    """A note marked applied, back to waiting: the project was undone, or the edit was not what it asked for."""
    if item["status"] != "done":
        raise AppError("只有「已套用」的意見需要改回待套用，其他狀態可以直接再套用", 409)
    return {**{k: v for k, v in item.items() if k not in ("applied", "steps", "job", "shotId")},
            "status": "pending", "result": ""}


def changes_line(changes: list[str], limit: int = 8) -> str:
    more = f"等 {len(changes)} 項" if len(changes) > limit else ""
    return "；".join(changes[:limit]) + more


# ---------------------------------------------------------------- the marker an applied note leaves
REVISION_COLOR = "green"


def marker_op(project: dict, round_: dict, item: dict, t: float, result: str, title: str = "") -> dict:
    """A green marker at the note's place saying what was changed there, for a person to check later; the one
    an earlier apply of the same note left is updated in place. Not a YouTube chapter (see chapters.js)."""
    key = f"{round_['id']}/{item['id']}"
    who = round_.get("by") or "客戶"
    lines = [f"{who}的修改意見：「{item['text'] or '（只有標註）'}」"]
    if item["decision"] == "tweak" and item["extra"]:
        lines.append(f"我方補充：「{item['extra']}」")
    lines.append(f"修改內容：{result}")
    lines.append(f"套用時間：{time.strftime('%Y-%m-%d %H:%M')}")
    name = f"已修改：{title or _short(item['text'] or item['extra'] or '畫面標註', 30)}"
    fields = {"start": round(max(0.0, t), 3), "color": REVISION_COLOR, "name": name[:80],
              "note": "\n".join(lines)[:2000], "revision": key}
    old = next((m for m in project.get("markers") or [] if m.get("revision") == key), None)
    if old:
        return {"op": "marker.update", "id": old["id"], "patch": fields}
    return {"op": "marker.add", "item": {"id": new_id("mk"), **fields}}
