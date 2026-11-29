"""修改分鏡表: the ZIP a client packs on the review page (修改意見.json and the files they attached, see revisions.py)
made into a page a person reads at a glance, laid out like the storyboard: one card per note on the review video's
frame at that moment with the client's marks drawn over it, and each picture or clip they attached shown and
openable. It is written to a folder beside the ZIP (the page, its frames in 畫面/ and the attachments unpacked in
附件/), so it opens from disk and can be passed on as it is. Unpacking here also gets round Windows refusing to
open files from a ZIP downloaded off the review page (its Mark of the Web)."""
from __future__ import annotations

import html
import logging
import math
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Callable

from .exportdir import unique_path
from .media import AS_709
from .review_pack import list_packs, load_pack
from .revisions import FILES, describe_marks, open_zip, read_data, read_notes
from .storyboard import shot_picture
from .util import AppError, fmt_seconds

if TYPE_CHECKING:
    from .media import Media
    from .store import ProjectStore as Store

log = logging.getLogger("vc.revision_report")

PAGE = "修改分鏡表.html"
FRAMES = "畫面"
FRAME_WIDTH = 960   # a note's frame, about 100 KB as a JPEG
SMALL_WIDTH = 480   # the end of a stretch, the point a picture goes in
THUMB_WIDTH = 640   # an attached picture or the first second of an attached clip
WORKERS = 4         # ffmpeg runs at once
SAME = 0.02         # seconds two exports of one cut may differ by
RED = "#ff3b30"
_URL = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")


# ---------------------------------------------------------------- which video the frames come from
def _cut(pack: dict) -> list[tuple]:
    return [(s["id"], round(float(s["start"]) / SAME), round(float(s["length"]) / SAME)) for s in pack["shots"]]


def find_video(store: Store, data: dict, zip_path: Path) -> dict:
    """The review video the notes were made on: the package's own when it is still on disk, else the video of a
    later review package of the same cut (same shots, same timings), else one beside the ZIP by its name.
    {path, pack, project, note}; path None when none is found (the frames then come from the project's shots)."""
    pid, rid = str(data.get("project") or ""), str(data.get("review") or "")
    project = store.get(pid) if pid and store.exists(pid) else None
    pack = load_pack(store.project_dir(pid), rid) if project else None
    found = {"path": None, "pack": pack, "project": project, "note": ""}
    if pack and Path(pack["video"]).is_file():
        return {**found, "path": Path(pack["video"])}
    if pack:
        twin = next((p for p in list_packs(store.project_dir(pid)) if p["id"] != rid and Path(p["video"]).is_file()
                     and abs(float(p["duration"]) - float(pack["duration"])) <= SAME and _cut(p) == _cut(pack)), None)
        if twin:
            when = twin["exported"].replace("T", " ")[:16]
            return {**found, "path": Path(twin["video"]),
                    "note": f"原本的審稿影片已不在原處，改用 {when} 輸出的審稿影片（剪輯完全相同）擷取畫面"}
    name = PurePosixPath(str(data.get("video") or "")).name
    if name:
        near = [zip_path.parent / name, *sorted(zip_path.parent.glob(f"*/{name}"))]
        hit = next((p for p in near if p.is_file()), None)
        if hit:
            return {**found, "path": hit, "note": f"審稿影片取自壓縮檔旁的「{hit.name}」"}
    return found


def inspect(store: Store, zip_path: Path) -> dict:
    """What the dialog shows before making the page: whose notes, how many, and which video the frames come from."""
    with open_zip(zip_path) as src:
        data = read_data(src)
        video = find_video(store, data, zip_path)
        pack = video["pack"]
        items = read_notes(data, src, float(pack["duration"]) if pack else 36000.0)
    return {"zip": str(zip_path), "name": str(data.get("name") or ""), "by": str(data.get("by") or ""),
            "at": _when(data.get("at")), "video": str(data.get("video") or ""),
            "notes": sum(1 for i in items if i["kind"] in ("note", "insert")),
            "attachments": sum(1 for i in items if (i.get("insert") or i.get("music") or {}).get("file")),
            "found": str(video["path"]) if video["path"] else None, "foundNote": video["note"],
            "project": {"id": video["project"]["id"], "name": video["project"]["name"]} if video["project"] else None}


# ---------------------------------------------------------------- making the page
def build(store: Store, media: Media, zip_path: Path, video_path: Path | None = None) -> dict:
    """Write <ZIP name>_修改分鏡表/ beside the ZIP. video_path: a video the user picked, used over the one found."""
    media.require()
    with open_zip(zip_path) as src:
        data = read_data(src)
        found = find_video(store, data, zip_path)
        pack, project = found["pack"], found["project"]
        warnings = [found["note"]] if found["note"] and not video_path else []
        video = video_path or found["path"]
        info = media.probe(video) if video else None
        if info and not info.get("hasVideo"):
            raise AppError("選的檔案沒有影像，請選審稿影片（MP4）")
        duration = float(pack["duration"]) if pack else float(info["duration"]) if info else 36000.0
        if video_path and pack and abs(float(info["duration"]) - duration) > 0.5:
            warnings.append(f"選的影片長 {fmt_seconds(info['duration'])}，審稿影片長 {fmt_seconds(duration)}，"
                            "長度不同，畫面可能對不上意見的時間點")
        items = read_notes(data, src, duration)
        folder = unique_path(zip_path.parent, f"{zip_path.stem}_修改分鏡表")
        try:
            (folder / FRAMES).mkdir(parents=True)
        except OSError as exc:
            raise AppError(f"無法在壓縮檔所在的資料夾建立「{folder.name}」：{exc.strerror or exc}") from None
        try:
            (folder / FILES).mkdir()
            for item in items:
                rel = (item.get("insert") or item.get("music") or {}).get("file")
                if rel:
                    src.copy(rel, folder / rel)
            shots = _shot_pictures(store, project) if not video else {}
            if not video:
                warnings.append("找不到審稿影片，畫面改用專案目前的鏡頭縮圖，不是客戶看到的那一格；"
                                "可在 VC 重新選擇審稿影片再產生一次" if shots else
                                "找不到審稿影片，也找不到原專案，卡片上沒有畫面；可在 VC 選擇審稿影片再產生一次")
            pictures = _grab(media, folder, items, video, info, shots)
            page = folder / PAGE
            page.write_text(render(data, items, pictures, info or pack or {}, video, warnings), encoding="utf-8")
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
    return {"folder": str(folder), "page": str(page), "notes": sum(1 for i in items if i["kind"] in ("note", "insert")),
            "frames": sum(1 for v in pictures.values() if v), "warnings": warnings}


def _shot_pictures(store: Store, project: dict | None) -> dict[str, Path]:
    """Each shot's picture in the project now, by shot id: the fallback when the review video is gone."""
    if not project:
        return {}
    out = {}
    for shot in project.get("shots") or []:
        rel = shot_picture(project, shot)
        try:
            path = store.resolve_file(project["id"], rel) if rel else None
        except AppError:
            path = None
        if path and path.is_file():
            out[shot["id"]] = path
    return out


def _grab(media: Media, folder: Path, items: list[dict], video: Path | None, info: dict | None,
          shots: dict[str, Path]) -> dict[str, str | None]:
    """The pictures of the page, by key (<id>, <id>_end, <id>_file), as paths relative to the page; None for one
    that could not be made (its card then says so)."""
    last = max(0.0, float(info["duration"]) - 1.0 / float(info.get("fps") or 30)) if info else 0.0
    jobs: list[tuple[str, Callable[[Path], None]]] = []

    def at(t: float, width: int) -> Callable[[Path], None]:
        return lambda dst: media.run(["-ss", f"{min(max(0.0, t), last):.3f}", "-i", str(video), "-frames:v", "1",
                                      "-an", "-sn", "-vf", f"{AS_709},scale={width}:-2:flags=lanczos", "-q:v", "3",
                                      str(dst)], timeout=120)

    def still(path: Path, width: int) -> Callable[[Path], None]:
        return lambda dst: media.thumbnail(path, dst, width=width)

    for item in items:
        if item["t"] is None:
            continue
        cid, small = item["id"], item["kind"] == "insert"
        if video:
            jobs.append((cid, at(item["t"], SMALL_WIDTH if small else FRAME_WIDTH)))
            if item.get("end"):
                jobs.append((f"{cid}_end", at(item["end"]["t"], SMALL_WIDTH)))
        elif item["shot"] in shots:
            jobs.append((cid, still(shots[item["shot"]], SMALL_WIDTH if small else FRAME_WIDTH)))
        ins = item.get("insert") or {}
        if ins.get("file"):
            path = folder / ins["file"]
            if ins["type"] == "image":
                jobs.append((f"{cid}_file", still(path, THUMB_WIDTH)))
            else:
                jobs.append((f"{cid}_file", lambda dst, p=path, d=ins["duration"]: media.thumbnail(
                    p, dst, width=THUMB_WIDTH, at=min(1.0, float(d or 0) / 2))))

    def run(job: tuple[str, Callable[[Path], None]]) -> tuple[str, str | None]:
        key, make = job
        dst = folder / FRAMES / f"{key}.jpg"
        try:
            make(dst)
        except AppError as exc:
            log.warning("Revision report picture %s left out: %s", key, exc)
        return key, f"{FRAMES}/{dst.name}" if dst.is_file() and dst.stat().st_size else None

    with ThreadPoolExecutor(WORKERS) as pool:
        return dict(pool.map(run, jobs))


# ---------------------------------------------------------------- the page
_CSS = """
:root { --ink:#16181b; --muted:#5d636b; --line:#d9dce1; --paper:#ffffff; --frame:#101214; --note:#d93025;
  --image:#0b8a6b; --video:#1a66d1; --warn:#9a5b00; }
* { box-sizing: border-box; }
body { margin: 0; background: #eceef1; color: var(--ink);
  font: 13px/1.55 "Microsoft JhengHei", "Noto Sans TC", "PingFang TC", sans-serif; }
a { color: var(--video); }
.sheet { max-width: 1240px; margin: 24px auto; background: var(--paper); padding: 28px 32px 36px;
  border-radius: 10px; box-shadow: 0 2px 18px rgba(0,0,0,.08); }
header { display: flex; justify-content: space-between; align-items: flex-end; gap: 24px;
  border-bottom: 2px solid var(--ink); padding-bottom: 12px; margin-bottom: 14px; }
h1 { font-size: 24px; margin: 0; letter-spacing: .02em; }
h1 small { display: block; font-size: 13px; color: var(--muted); font-weight: 400; letter-spacing: 0; }
.meta { color: var(--muted); font-size: 12px; text-align: right; }
.meta b { color: var(--ink); font-weight: 600; }
.block { margin: 0 0 14px; padding: 10px 12px; background: #f5f6f8; border-radius: 6px; }
.block h2 { font-size: 12px; margin: 0 0 4px; color: var(--muted); font-weight: 600; }
.block p { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 14px; }
.block.warn { background: #fff6e5; color: var(--warn); }
.block.warn p { font-size: 13px; }
.block audio { display: block; margin-top: 8px; width: min(420px, 100%); }
.legend { display: flex; flex-wrap: wrap; gap: 14px; margin: 0 0 12px; color: var(--muted); font-size: 12px; }
.legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 5px; vertical-align: -1px; }
.grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
.card { border: 1px solid var(--line); border-radius: 8px; overflow: hidden; break-inside: avoid;
  page-break-inside: avoid; display: flex; flex-direction: column; }
.bar { height: 4px; background: var(--note); }
.k-image .bar { background: var(--image); }
.k-video .bar { background: var(--video); }
.frame { position: relative; background: var(--frame); display: flex; align-items: center; justify-content: center;
  overflow: hidden; }
.frame img { width: 100%; height: 100%; object-fit: contain; display: block; }
.frame svg { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
.frame .empty { color: #8b929b; font-size: 12px; padding: 0 16px; text-align: center; }
a.frame { text-decoration: none; }
.play { position: absolute; left: 50%; top: 50%; width: 46px; height: 46px; margin: -23px 0 0 -23px;
  border-radius: 50%; background: rgba(0,0,0,.6); }
.play::after { content: ""; position: absolute; left: 18px; top: 13px; border: 10px solid transparent;
  border-left: 15px solid #fff; border-right: 0; }
.badge { position: absolute; left: 8px; top: 8px; background: rgba(0,0,0,.72); color: #fff; font-weight: 700;
  font-size: 12px; padding: 1px 8px; border-radius: 99px; }
.kind { position: absolute; right: 8px; top: 8px; color: #fff; font-size: 11px; padding: 1px 7px; border-radius: 99px;
  background: var(--note); }
.k-image .kind { background: var(--image); }
.k-video .kind { background: var(--video); }
.body { padding: 9px 11px 11px; display: flex; flex-direction: column; gap: 6px; flex: 1; }
.title { display: flex; justify-content: space-between; gap: 8px; font-weight: 700; font-size: 13px; }
.title span:first-child { overflow-wrap: anywhere; }
.time { color: var(--muted); font-weight: 400; font-size: 12px; white-space: nowrap; font-variant-numeric: tabular-nums; }
.text { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 14px; line-height: 1.6; }
.text.none { color: var(--muted); font-size: 12px; }
.row { display: grid; grid-template-columns: 4.2em 1fr; gap: 6px; font-size: 12px; }
.row span { color: var(--muted); }
.row p { margin: 0; overflow-wrap: anywhere; }
.at { display: flex; gap: 8px; align-items: center; font-size: 12px; color: var(--muted); }
.at img { width: 96px; border-radius: 4px; background: var(--frame); flex: none; }
.flag { color: var(--warn); font-size: 12px; }
.links { margin-top: auto; font-size: 12px; display: flex; gap: 12px; flex-wrap: wrap; }
@page { size: A4 landscape; margin: 10mm; }
@media print {
  body { background: #fff; }
  .sheet { margin: 0; max-width: none; padding: 0; box-shadow: none; border-radius: 0; }
  .grid { gap: 10px; }
  .links { display: none; }
}
@media (max-width: 900px) { .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 560px) { .grid { grid-template-columns: 1fr; } header { flex-direction: column; align-items: flex-start; }
  .meta { text-align: left; } .sheet { padding: 18px 16px 24px; margin: 0; border-radius: 0; } }
"""


def _esc(text: object) -> str:
    return html.escape(str(text or ""), quote=True)


def _clock(t: float) -> str:
    """mm:ss.t, the way the review page and VC show a time."""
    tenths = int(max(0.0, float(t)) * 10 + 1e-6)
    minutes, rest = divmod(tenths, 600)
    return f"{minutes:02d}:{rest // 10:02d}.{rest % 10}"


def _when(value: object) -> str:
    """The review page's ISO time (UTC) in local time, YYYY-MM-DD HH:MM; as written when it does not parse."""
    text = str(value or "")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return text[:40]


def _linked(text: str) -> str:
    """Escaped text with its web addresses (a Google Drive link to the footage, say) made into links."""
    return _URL.sub(lambda m: f'<a href="{m.group(0)}" target="_blank" rel="noopener">{m.group(0)}</a>', _esc(text))


def _shot(at: dict) -> str:
    return f"#{at['no']:02d} {at['shotName']}".strip() if at.get("no") else (at.get("shotName") or "")


def _marks(marks: list[dict], w: int, h: int) -> str:
    """The client's marks as the review page drew them (review_kit/page.js), over a w x h frame."""
    if not marks:
        return ""
    sw, size, out = max(2.0, h * 0.006), h * 0.045, []
    for m in marks:
        if m["type"] == "rect":
            out.append(f'<rect x="{m["x"] * w:.1f}" y="{m["y"] * h:.1f}" width="{m["w"] * w:.1f}" '
                       f'height="{m["h"] * h:.1f}" rx="{sw:.1f}" fill="none" stroke="{RED}" stroke-width="{sw:.1f}"/>')
        elif m["type"] == "arrow":
            x1, y1, x2, y2 = m["x1"] * w, m["y1"] * h, m["x2"] * w, m["y2"] * h
            a, size_head = math.atan2(y2 - y1, x2 - x1), max(sw * 4, h * 0.03)
            head = " ".join(f"{x:.1f},{y:.1f}" for x, y in (
                (x2, y2), (x2 - size_head * math.cos(a - 0.45), y2 - size_head * math.sin(a - 0.45)),
                (x2 - size_head * math.cos(a + 0.45), y2 - size_head * math.sin(a + 0.45))))
            out.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2 - size_head * 0.6 * math.cos(a):.1f}" '
                       f'y2="{y2 - size_head * 0.6 * math.sin(a):.1f}" stroke="{RED}" stroke-width="{sw:.1f}" '
                       f'stroke-linecap="round"/><polygon points="{head}" fill="{RED}"/>')
        else:
            out.append(f'<text x="{m["x"] * w:.1f}" y="{m["y"] * h:.1f}" font-size="{size:.1f}" fill="{RED}" '
                       f'stroke="#fff" stroke-width="{size * 0.18:.1f}" stroke-linejoin="round" paint-order="stroke" '
                       f'font-weight="700" font-family="Microsoft JhengHei, sans-serif">{_esc(m["text"])}</text>')
    label = _esc("；".join(describe_marks(marks)))
    return f'<svg viewBox="0 0 {w} {h}" preserveAspectRatio="none" role="img" aria-label="{label}">{"".join(out)}</svg>'


def _links(links: list[str]) -> str:
    return f'<div class="links">{"".join(links)}</div>' if links else ""


def _card(item: dict, no: int, pictures: dict, w: int, h: int, video: Path | None) -> str:
    cid, ins = item["id"], item.get("insert")
    kind = ("k-video" if ins["type"] == "video" else "k-image") if ins else "k-note"
    label = ("插入影片" if ins["type"] == "video" else "插入圖片") if ins else "文字意見"
    aspect = f"{w} / {h}"
    badge = f'<span class="badge">意見 {no}</span><span class="kind">{label}</span>'
    body = []
    if ins:
        thumb, rel = pictures.get(f"{cid}_file"), ins.get("file")
        inner = (f'<img src="{_esc(thumb)}" alt="{_esc(ins["name"])}" loading="lazy">' if thumb
                 else '<span class="empty">附件縮圖做不出來，請直接開啟原檔</span>' if rel
                 else '<span class="empty">附件遺失</span>')
        play = '<span class="play"></span>' if ins["type"] == "video" and thumb else ""
        frame = (f'<a class="frame" href="{_esc(rel)}" target="_blank" style="aspect-ratio:{aspect}" '
                 f'title="開啟原檔">{inner}{play}{badge}</a>' if rel else
                 f'<div class="frame" style="aspect-ratio:{aspect}">{inner}{badge}</div>')
        title = f"插入在 {_esc(_shot(item))} 的 {item['offset']:.1f} 秒處"
        seconds = f"{'播放' if ins['type'] == 'video' else '顯示'} {ins['duration']:g} 秒"
        body.append(f'<div class="row"><span>附件</span><p>{_esc(ins["name"])}（{seconds}）</p></div>')
        spot = pictures.get(cid)
        if spot:
            body.append(f'<div class="at"><img src="{_esc(spot)}" alt="" loading="lazy">'
                        f'<span>插入點的畫面（插入後接回原片）</span></div>')
    else:
        pic = pictures.get(cid)
        inner = (f'<img src="{_esc(pic)}" alt="" loading="lazy">' if pic
                 else '<span class="empty">沒有畫面</span>')
        frame = (f'<div class="frame" style="aspect-ratio:{aspect}">{inner}'
                 f'{_marks(item["marks"], w, h) if pic else ""}{badge}</div>')
        title = _esc(_shot(item)) or "（不在任何鏡頭上）"
        if item["marks"] and not pic:
            body.append(f'<div class="row"><span>標註</span><p>{_esc("；".join(describe_marks(item["marks"])))}</p></div>')
    end = item.get("end")
    time_text = f"{_clock(item['t'])} 到 {_clock(end['t'])}" if end else _clock(item["t"])
    text = (f'<p class="text">{_linked(item["text"])}</p>' if item["text"]
            else '<p class="text none">（客戶沒有寫說明）</p>')
    if end:
        where = f"{_clock(end['t'])}，共 {end['t'] - item['t']:.1f} 秒"
        if end.get("shot") and end["shot"] != item["shot"]:
            where += f"，到 {_shot(end)}"
        body.insert(0, f'<div class="row"><span>結束點</span><p>{_esc(where)}</p></div>')
        if pictures.get(f"{cid}_end"):
            body.insert(1, f'<div class="at"><img src="{_esc(pictures[cid + "_end"])}" alt="" loading="lazy">'
                           f'<span>結束點的畫面</span></div>')
    if item["status"] == "manual" and item["result"]:
        body.append(f'<div class="flag">需人工處理：{_esc(item["result"])}</div>')
    links = []
    if ins and ins.get("file"):
        links.append(f'<a href="{_esc(ins["file"])}" target="_blank">開啟附件原檔</a>')
    if video:
        links.append(f'<a href="{_esc(video.as_uri())}#t={item["t"]:.3f}" target="_blank">從這裡播放審稿影片</a>')
    return (f'<article class="card {kind}" id="{_esc(cid)}"><div class="bar"></div>{frame}<div class="body">'
            f'<div class="title"><span>{title}</span><span class="time">{time_text}</span></div>{text}'
            f'{"".join(body)}{_links(links)}</div></article>')


def render(data: dict, items: list[dict], pictures: dict[str, str | None], dims: dict, video: Path | None,
           warnings: list[str]) -> str:
    w, h = int(dims.get("width") or 1920), int(dims.get("height") or 1080)
    notes = [i for i in items if i["kind"] in ("note", "insert")]
    blocks = "".join(f'<section class="block warn"><p>{_esc(text)}</p></section>' for text in warnings)
    for item in items:
        if item["kind"] == "general":
            blocks += f'<section class="block"><h2>整體意見</h2><p>{_linked(item["text"])}</p></section>'
        elif item["kind"] == "music":
            music = item["music"]
            player = (f'<audio controls preload="none" src="{_esc(music["file"])}"></audio>'
                      f'<p><a href="{_esc(music["file"])}" target="_blank">開啟配樂檔</a></p>' if music["file"]
                      else f'<p class="flag">{_esc(item["result"])}</p>')
            volume = f"，客戶設的音量 {round(music['volume'] * 100)}%" if music.get("volume") is not None else ""
            blocks += (f'<section class="block"><h2>更換配樂</h2><p>改用「{_esc(music["name"])}」{volume}'
                       f'{chr(10) + item["text"] if item["text"] else ""}</p>{player}</section>')
    counts = {k: sum(1 for i in notes if (i.get("insert") or {}).get("type", "note") == k)
              for k in ("note", "image", "video")}
    files = sum(1 for i in items if (i.get("insert") or i.get("music") or {}).get("file"))
    legend = "".join(f'<span><i style="background:var(--{k})"></i>{label} {counts[k]} 則</span>'
                     for k, label in (("note", "文字意見"), ("image", "插入圖片"), ("video", "插入影片")) if counts[k])
    name = str(data.get("name") or "未命名影片")
    by = str(data.get("by") or "客戶")
    meta = (f"<div>審稿人 <b>{_esc(by)}</b>，{_esc(_when(data.get('at')))} 回傳</div>"
            f"<div>意見 <b>{len(notes)}</b> 則，附件 <b>{files}</b> 個</div>"
            f"<div>審稿影片：{_esc(data.get('video') or '')}</div>"
            f"<div>{time.strftime('%Y-%m-%d %H:%M')} 由 VC 產生</div>")
    cards = "".join(_card(item, n + 1, pictures, w, h, video) for n, item in enumerate(notes))
    return (
        '<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_esc(name)}｜修改分鏡表（{_esc(by)}）</title><style>{_CSS}</style></head><body><main class=\"sheet\">"
        f"<header><h1>{_esc(name)}<small>修改分鏡表：依影片時間排列，點附件可開啟原檔</small></h1>"
        f"<div class=\"meta\">{meta}</div></header>"
        f"{blocks}<div class=\"legend\">{legend}</div>"
        f"<div class=\"grid\">{cards or '<p>這份修改意見只有整體意見。</p>'}</div>"
        "</main></body></html>"
    )
