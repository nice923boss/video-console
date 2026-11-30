"""Picture and text masks (GR-12): a shot's mask box can show a library picture (an icon, a logo) or a line of text
instead of blurring what is under it. Each is drawn once into a transparent PNG the box's pixel size, kept in
media/cache by what it shows, so the export (export.py _mask_chains) lays the same pixels over the frame as the
preview shows (GET /api/projects/{pid}/mask-sticker)."""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from .fontmetrics import _font_files
from .util import AppError

log = logging.getLogger("vc.maskstickers")

MAX_SIDE = 4096
TEXT_FALLBACK_FONT = "Microsoft JhengHei"
TEXT_PAD = 0.06  # share of the box kept clear around the text


def _font_path(family: str) -> Path | None:
    files = _font_files()
    for name in (family, TEXT_FALLBACK_FONT):
        if not name:
            continue
        path = files.get(f"{name} bold".lower()) or files.get(name.lower())
        if path and path.is_file():
            return path
    return None


def _render_image(src: Path, w: int, h: int):
    from PIL import Image

    with Image.open(src) as im:
        pic = im.convert("RGBA")
    k = min(w / pic.width, h / pic.height)
    size = (max(1, round(pic.width * k)), max(1, round(pic.height * k)))
    pic = pic.resize(size, Image.LANCZOS)
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    canvas.alpha_composite(pic, ((w - size[0]) // 2, (h - size[1]) // 2))
    return canvas


def _render_text(text: str, family: str, color: str, w: int, h: int):
    from PIL import Image, ImageDraw, ImageFont

    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    text = text.strip("\n")
    if not text.strip():
        return canvas
    path = _font_path(family)
    draw = ImageDraw.Draw(canvas)

    def font(size: int):
        return ImageFont.truetype(str(path), size) if path else ImageFont.load_default(size)

    # The largest size whose block fits the box less its padding, found by halving the range.
    room_w, room_h = w * (1 - 2 * TEXT_PAD), h * (1 - 2 * TEXT_PAD)
    lo, hi = 4, max(4, h)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        x0, y0, x1, y1 = draw.multiline_textbbox((0, 0), text, font=font(mid), align="center", spacing=mid // 6)
        if x1 - x0 <= room_w and y1 - y0 <= room_h:
            lo = mid
        else:
            hi = mid - 1
    f = font(lo)
    x0, y0, x1, y1 = draw.multiline_textbbox((0, 0), text, font=f, align="center", spacing=lo // 6)
    rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
    draw.multiline_text(((w - (x1 - x0)) / 2 - x0, (h - (y1 - y0)) / 2 - y0), text, font=f, fill=(*rgb, 255),
                        align="center", spacing=lo // 6)
    return canvas


def sticker(project_dir: Path, mask: dict, all_media: dict, w: int, h: int) -> str | None:
    """The PNG (path relative to project_dir) of a picture or text mask drawn w x h pixels, made on first use;
    None for a blur or mosaic box, a picture mask whose picture is gone, or an empty text mask."""
    if not (0 < w <= MAX_SIDE and 0 < h <= MAX_SIDE):
        raise AppError("遮罩大小不正確")
    mode = mask.get("mode")
    if mode == "image":
        media = all_media.get(mask.get("media") or "")
        src = project_dir / media["file"] if media and media.get("kind") == "image" else None
        if not (src and src.is_file()):
            return None
        key = {"m": "image", "f": media["file"], "t": src.stat().st_mtime_ns}
    elif mode == "text":
        if not str(mask.get("text") or "").strip():
            return None
        key = {"m": "text", "s": mask["text"], "f": mask.get("font") or "", "c": mask.get("color") or "#ffffff"}
    else:
        return None
    digest = hashlib.sha1(json.dumps({**key, "w": w, "h": h}, ensure_ascii=False).encode()).hexdigest()[:16]
    rel = f"media/cache/sticker-{digest}.png"
    out = project_dir / rel
    if not out.is_file():
        out.parent.mkdir(parents=True, exist_ok=True)
        pic = (_render_image(src, w, h) if mode == "image"
               else _render_text(key["s"], key["f"], key["c"], w, h))
        tmp = out.with_suffix(".tmp.png")
        pic.save(tmp)
        tmp.replace(out)
        log.info("Mask sticker %s (%s, %dx%d)", rel, mode, w, h)
    return rel
