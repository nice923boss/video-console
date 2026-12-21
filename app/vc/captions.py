"""Caption styles for burnt-in captions: resolve each caption's look, write it as ASS, list the fonts.

Every style becomes three ASS styles drawn on their own layers so libass stacks simultaneous captions
the same way on each: the box (layer 1), the shadow (layer 2) and the text with its outline (layer 3).
Sizes are pixels on a 1080-high frame (PlayResY 1080 with ScaledBorderAndShadow), like the preview.
"""
from __future__ import annotations

import re
from typing import Callable

from . import karaoke, ktv
from .fontmetrics import measurer, registry_fonts
from .opfields import DEFAULT_CAPTION_STYLE

PLAY_Y = 1080
# Row (caption "position") and horizontal alignment to the ASS numpad alignment.
_AN = {
    "bottom": {"left": 1, "center": 2, "right": 3},
    "middle": {"left": 4, "center": 5, "right": 6},
    "top": {"left": 7, "center": 8, "right": 9},
}


def resolve_style(project: dict, caption: dict, legacy_size: int = 52) -> dict:
    """The caption's style, else the project default, else the built-in look (size from the old export setting)."""
    styles = {s.get("id"): s for s in project.get("captionStyles") or []}
    style = styles.get(caption.get("style")) or styles.get((project.get("settings") or {}).get("captionStyle"))
    if style is None:
        return {**DEFAULT_CAPTION_STYLE, "id": None, "size": legacy_size}
    merged = {**DEFAULT_CAPTION_STYLE, **style}
    merged["font"] = merged["font"] or DEFAULT_CAPTION_STYLE["font"]
    return merged


def shown_captions(project: dict) -> list[dict]:
    """The captions on rows that are not hidden, in drawing order: captions shown together in the bottom row
    stack with the lowest timeline row nearest the frame edge, those in the top and middle rows with the highest
    row first (libass keeps the first event in place and moves later ones away from the edge, as the preview's
    rows do). The main 字幕 row is the highest; a caption on a missing row counts as on it."""
    tracks = project.get("captionTracks") or []
    rows = {t["id"]: i + 1 for i, t in enumerate(tracks)}
    hidden = {t["id"] for t in tracks if t.get("hidden")}
    main_hidden = bool((project.get("tracks") or {}).get("captionsHidden"))

    def row(cap: dict) -> int:
        return rows.get(cap.get("track"), 0)

    shown = [c for c in project.get("captions") or []
             if not (c.get("track") in hidden if row(c) else main_hidden)]
    return sorted(shown, key=lambda c: -row(c) if (c.get("position") or "bottom") == "bottom" else row(c))


def anchor(style: dict, caption: dict) -> tuple[float, float] | None:
    """Where a dragged caption sits (fractions of the frame); None when it follows its row."""
    for item in (caption, style):
        if item.get("x") is not None and item.get("y") is not None:
            return float(item["x"]), float(item["y"])
    return None


def _colour(hex_rgb: str, opacity: float = 1.0) -> str:
    rgb = hex_rgb.lstrip("#")
    alpha = round((1.0 - max(0.0, min(1.0, opacity))) * 255)
    return f"&H{alpha:02X}{(rgb[4:6] + rgb[2:4] + rgb[0:2]).upper()}"


def ass_time(t: float) -> str:
    cs = max(0, int(round(t * 100)))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_text(text: str) -> str:
    text = text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
    return text.replace("\r\n", "\n").replace("\n", "\\N")


def _num(v: float) -> str:
    return f"{float(v):.2f}".rstrip("0").rstrip(".")


def _style_lines(key: str, s: dict) -> list[str]:
    """Text, shadow and box ASS styles for one caption style."""
    bold = -1 if s["bold"] else 0
    italic = -1 if s["italic"] else 0
    outline = float(s["outlineWidth"]) if s["outline"] else 0.0
    margins = f"{round(s['marginH'])},{round(s['marginH'])},{round(s['marginV'])},1"

    def line(name: str, primary: str, outline_c: str, back: str, border_style: int, bord: float, shad: float) -> str:
        return (f"Style: {name},{s['font']},{s['size']},{primary},&H00FFFFFF,{outline_c},{back},{bold},{italic},"
                f"0,0,100,100,{_num(s['spacing'])},0,{border_style},{_num(bord)},{_num(shad)},2,{margins}")

    text = _colour(s["color"], s["opacity"])
    lines = [line(f"{key}T", text, _colour(s["outlineColor"]), "&HFF000000", 1, outline, 0)]
    if s["shadow"]:
        shadow = _colour(s["shadowColor"], s["shadowOpacity"])
        # The shadow is cast by text plus outline; without an outline libass needs some border to cast one.
        lines.append(line(f"{key}S", text, shadow, shadow, 1, max(outline, 1.0), s["shadowDistance"]))
    if s["box"]:
        box = _colour(s["boxColor"], s["boxOpacity"])
        lines.append(line(f"{key}B", "&HFF000000", box, box, 3, s["boxPadding"], 0))
    if s.get("highlight"):  # the sung part of a KTV caption (ktv.py), drawn over the text on layer 4
        sung = _colour(s["highlightColor"], s["opacity"])
        lines.append(line(f"{key}K", sung, _colour(s.get("highlightOutline") or s["outlineColor"]), "&HFF000000",
                          1, outline, 0))
    return lines


def _shadow_tags(s: dict) -> str:
    blur = f"\\blur{_num(s['shadowBlur'])}" if s["shadowBlur"] > 0 else ""
    if s["shadowDistance"] > 0:
        # Hide the copy's fill and outline; only its offset shadow shows.
        return f"\\1a&HFF&\\3a&HFF&{blur}"
    # Distance 0: a glow, drawn as the outline in the shadow colour (the text layer covers its inside).
    return f"\\1a&HFF&{blur}"



# ---------------------------------------------------------------- motion (CP-21)
# How a caption comes in and goes out: "none", "fade" (fades in and out), "rise" (fades in while rising half a font
# size into place, fades out) or "type" (each character fades in one after another, the line fades out).
# web/js/lib/caption-motion.js draws the same in the preview.
MOTIONS = ("none", "fade", "rise", "type")
TYPE_STEP = 0.3  # seconds one character takes to fade in with "type"


def motion_kind(s: dict) -> str:
    kind = s.get("motion") or "none"
    if kind not in MOTIONS:
        return "none"
    # Per-character fades would fight the highlight's per-character colours, so a highlighted caption fades.
    return "fade" if kind == "type" and s.get("highlight") else kind


def motion_spans(s: dict, duration: float) -> tuple[float, float]:
    """Seconds the caption takes to come in and to go out, scaled down together to fit a short caption."""
    if motion_kind(s) == "none":
        return 0.0, 0.0
    a, b = max(0.0, float(s.get("motionIn") or 0)), max(0.0, float(s.get("motionOut") or 0))
    if a + b > duration > 0:
        k = duration / (a + b)
        a, b = a * k, b * k
    return a, b


def type_starts(n: int, span: float) -> tuple[list[float], float]:
    """When each of n characters starts fading in with "type" (seconds after the caption starts), and for how long."""
    d = min(TYPE_STEP, span)
    return [(span - d) * i / (n - 1) if n > 1 else 0.0 for i in range(n)], d


def rise_distance(s: dict) -> int:
    return round(float(s["size"]) * 0.5)


def _ms(t: float) -> int:
    return max(0, round(t * 1000))


def _row_point(s: dict, row: str, play_x: int) -> tuple[int, int]:
    r"""The point libass anchors a caption in its row (\an1-9 between the margins), in script pixels."""
    margin = float(s["marginH"])
    x = {"left": margin, "right": play_x - margin}.get(s["align"], play_x / 2)
    y = {"top": float(s["marginV"]), "middle": PLAY_Y / 2}.get(row, PLAY_Y - float(s["marginV"]))
    return round(x), round(y)


def _typed_text(lines: list[str], starts: list[float], d: float, before: str, after: str) -> str:
    r"""The wrapped lines with every visible character hidden by `before` until its \t turns it into `after`."""
    out = []
    i = 0
    for ch in "\n".join(lines):
        if ch == "\n":
            out.append("\\N")
        elif ch.isspace():
            out.append(ch)
        else:
            t0 = _ms(starts[i])
            out.append(f"{{{before}\\t({t0},{t0 + _ms(d)},{after})}}{ass_text(ch)}")
            i += 1
    return "".join(out)

# Chrome keeps these off the start of a line (closing punctuation) and the end of one (opening brackets).
_NO_START = set("，。、．,.!?！？;；:：」』）)》〉】]}…%％〜～・")
_NO_END = set("「『（(《〈【[{")
# A run of spaces, a word of non-CJK letters (with its punctuation), or one CJK / full-width character.
_TOKEN = re.compile(r"\s+|[^\s⺀-鿿가-힯豈-﫿＀-￯]+|.")


def wrap_text(text: str, limit: float, width: Callable[[str], float]) -> list[str]:
    """The caption's lines as the preview wraps them: its own line breaks, then greedy breaks at limit pixels.

    Chinese breaks between any two characters, other text only at spaces (a word longer than the line stays
    whole), and closing punctuation pulls the character before it down rather than starting a line.
    """
    lines = []
    for para in text.split("\n"):
        line: list[str] = []
        used = 0.0
        for tok in _TOKEN.findall(para):
            if line and not tok.isspace() and used + width(tok) > limit:
                carry = []
                if tok[0] in _NO_START and len(line) > 1 and not line[-1].isspace():
                    carry.append(line.pop())
                while len(line) > 1 and line[-1][-1] in _NO_END:
                    carry.insert(0, line.pop())
                lines.append("".join(line).rstrip())
                line = carry
                used = sum(width(t) for t in line)
            if line or not tok.isspace():
                line.append(tok)
                used += width(tok)
        lines.append("".join(line).rstrip())
    return lines


def wrap_width(style: dict, point: tuple[float, float] | None, play_x: int) -> float:
    """How wide a line may run: the frame less the side margins, or for a dragged caption the room between its
    anchor and the frame edge it grows toward (at least three font sizes), so it never leaves the frame."""
    margin = float(style["marginH"])
    full = play_x - 2 * margin
    if point is None:
        return full
    x = point[0] * play_x
    room = {"left": play_x - x - margin, "right": x - margin}.get(style["align"], 2 * (min(x, play_x - x) - margin))
    return max(min(full, room), 3 * float(style["size"]))


def stack_dragged(boxes: list[dict]) -> dict:
    """How far each dragged caption moves down (frame pixels; negative is up) so two shown at once do not cover
    each other (CP-08). libass leaves \\pos captions where they are, so this does what it does for rows: in order of
    start (list order for a tie), a caption that would cover one placed before it moves away from the nearer frame
    edge, up in the lower half and down in the upper half, until it is clear. The preview runs the same steps.

    boxes: {key, start, end, left, right, top, bottom} in frame pixels.
    """
    placed: list[dict] = []
    shifts: dict = {}
    for b in sorted(boxes, key=lambda b: b["start"]):
        up = b["top"] + b["bottom"] >= PLAY_Y
        dy = 0.0
        while True:
            hit = next((p for p in placed if p["start"] < b["end"] and b["start"] < p["end"]
                        and p["left"] < b["right"] and b["left"] < p["right"]
                        and p["top"] < b["bottom"] + dy and b["top"] + dy < p["bottom"]), None)
            if hit is None:
                break
            # Each step clears the caption it hit for good, so this ends after at most len(placed) steps.
            dy = hit["top"] - b["bottom"] if up else hit["bottom"] - b["top"]
        placed.append({**b, "top": b["top"] + dy, "bottom": b["bottom"] + dy})
        shifts[b["key"]] = dy
    return shifts


def _drag_box(key: int, cap: dict, s: dict, point: tuple[float, float], lines: list[str],
              width: Callable[[str], float], play_x: int) -> dict:
    """A dragged caption's box in frame pixels: its widest line by its lines one size apart around the anchor
    (\\an4/5/6 centre it vertically), grown by the box padding when it has a box."""
    w = max(width(line) for line in lines)
    h = len(lines) * float(s["size"])
    x, y = point[0] * play_x, point[1] * PLAY_Y
    left = {"left": x, "right": x - w}.get(s["align"], x - w / 2)
    pad = float(s["boxPadding"]) if s["box"] else 0.0
    return {"key": key, "start": float(cap["start"]), "end": float(cap["end"]),
            "left": left - pad, "right": left + w + pad, "top": y - h / 2 - pad, "bottom": y + h / 2 + pad}


def caption_ass(project: dict, captions: list[dict], play_x: int, legacy_size: int) -> tuple[list[str], list[str]]:
    """ASS style lines and dialogue lines for the captions to burn in.

    captions: the caption items to draw, already filtered (text present, end after start).
    """
    keys: dict[str | None, str] = {}
    styles: list[str] = []
    events: list[str] = []
    laid = []
    for cap in captions:
        s = resolve_style(project, cap, legacy_size)
        point = anchor(s, cap)
        width = measurer(s["font"], s["bold"], float(s["size"]), float(s["spacing"]))
        lines = wrap_text((cap.get("text") or "").strip().replace("\r\n", "\n"), wrap_width(s, point, play_x), width)
        laid.append((cap, s, point, lines, width))
    shifts = stack_dragged([_drag_box(i, cap, s, point, lines, width, play_x)
                            for i, (cap, s, point, lines, width) in enumerate(laid) if point is not None])
    for i, (cap, s, point, lines, _) in enumerate(laid):
        if s["id"] not in keys:
            keys[s["id"]] = f"C{len(keys) + 1}"
            styles += _style_lines(keys[s["id"]], s)
        key = keys[s["id"]]
        row = cap.get("position") or "bottom"
        if point is None:
            an = _AN.get(row, _AN["bottom"])[s["align"]]
            place = f"\\an{an}"
            xy = None
        else:
            an = _AN["middle"][s["align"]]
            xy = (round(point[0] * play_x), round(point[1] * PLAY_Y + shifts[i]))
            place = f"\\an{an}\\pos({xy[0]},{xy[1]})"
        kind = motion_kind(s)
        come, go = motion_spans(s, float(cap["end"]) - float(cap["start"]))
        if kind == "rise" and come > 0:
            # \move needs a point, so a caption in its row is pinned where libass would put it (CP-21).
            x, y = xy or _row_point(s, row if row in _AN else "bottom", play_x)
            place = f"\\an{an}\\move({x},{y + rise_distance(s)},{x},{y},0,{_ms(come)})"
        fade = f"\\fad({_ms(come)},{_ms(go)})" if kind != "none" and (come or go) else ""
        # "type" fades the box in as a whole; the shadow and the text appear character by character.
        line_fade = f"\\fad(0,{_ms(go)})" if kind == "type" and go else ("" if kind == "type" else fade)
        times = f"{ass_time(float(cap['start']))},{ass_time(float(cap['end']))}"
        text = ass_text("\n".join(lines))
        typed = kind == "type" and come > 0
        if typed:
            starts, step = type_starts(sum(1 for ch in "".join(lines) if not ch.isspace()), come)
        if s["box"]:
            events.append(f"Dialogue: 1,{times},{key}B,,0,0,0,,{{{place}{fade}}}{text}")
        if s["shadow"]:
            shadow_text = text
            if typed:
                sa = _colour(s["shadowColor"], s["shadowOpacity"])[2:4]
                n = 4 if s["shadowDistance"] > 0 else 3  # the cast shadow, or the glow drawn as the outline
                shadow_text = _typed_text(lines, starts, step, f"\\{n}a&HFF&", f"\\{n}a&H{sa}&")
            events.append(f"Dialogue: 2,{times},{key}S,,0,0,0,,{{{place}{line_fade}{_shadow_tags(s)}}}{shadow_text}")
        kt = ktv.marks(cap) if s.get("highlight") else None
        if s.get("highlight") and kt is None:  # CP-13: lit as the voice-over says each character
            lit = _fill_tags(1, s["highlightColor"], s["opacity"]) + _fill_tags(2, s["color"], s["opacity"])
            text = karaoke.karaoke_text(project, cap, lines, lit) or text
        if typed:
            fa = _colour(s["color"], s["opacity"])[2:4]
            text = _typed_text(lines, starts, step, "\\1a&HFF&\\3a&HFF&", f"\\1a&H{fa}&\\3a&H00&")
        events.append(f"Dialogue: 3,{times},{key}T,,0,0,0,,{{{place}{line_fade}}}{text}")
        if kt is not None:
            width = laid[i][4]
            lefts = [_line_left(s, point, width(line), play_x) for line in lines]
            pad = (float(s["outlineWidth"]) if s["outline"] else 0.0) + 2
            alpha = _colour(s["color"], s["opacity"])[2:4]  # the see-through lines end, the line shows
            events += ktv.overlay_events(cap, kt, lines, lefts, width, pad, place + fade, times, f"{key}K",
                                         f"\\1a&H{alpha}&\\3a&H00&")
    return styles, events


def _line_left(s: dict, point: tuple[float, float] | None, w: float, play_x: int) -> float:
    r"""Where libass puts the left edge of a line w pixels wide: in its row between the side margins, or at a
    dragged caption's anchor (\an4/5/6 align each line on it)."""
    if point is None:
        margin = float(s["marginH"])
        return {"left": margin, "right": play_x - margin - w}.get(s["align"], (play_x - w) / 2)
    x = point[0] * play_x
    return {"left": x, "right": x - w}.get(s["align"], x - w / 2)


def _raw_index(raw: str, text: str) -> list[int]:
    """For each character of text (raw stripped, \\r\\n made \\n), its index in raw."""
    out, j = [], len(raw) - len(raw.lstrip())
    for ch in text:
        if ch == "\n" and raw.startswith("\r\n", j):
            j += 1
        out.append(j)
        j += 1
    return out


def char_boxes(project: dict, t: float, legacy_size: int = 52) -> list[dict]:
    """The captions burnt in at time t, laid out as caption_ass lays them out, each with its characters' boxes as
    fractions of the frame: [{caption, chars: [{i, ch, x0, x1, y0, y1}]}], i the character's index in the
    caption's text. A line is one font size high; captions sharing a row stack as libass stacks them (the first
    nearest the frame edge), dragged ones as stack_dragged moves them."""
    settings = project.get("settings") or {}
    play_x = max(1, round(PLAY_Y * float(settings.get("width") or 1920) / float(settings.get("height") or 1080)))
    caps = [c for c in shown_captions(project)
            if (c.get("text") or "").strip() and not c.get("disabled")
            and float(c.get("start", 0)) <= t < float(c.get("end", 0))]
    laid = []
    for cap in caps:
        s = resolve_style(project, cap, legacy_size)
        point = anchor(s, cap)
        width = measurer(s["font"], s["bold"], float(s["size"]), float(s["spacing"]))
        text = (cap.get("text") or "").strip().replace("\r\n", "\n")
        laid.append((cap, s, point, text, wrap_text(text, wrap_width(s, point, play_x), width), width))
    shifts = stack_dragged([_drag_box(i, cap, s, point, lines, width, play_x)
                            for i, (cap, s, point, _, lines, width) in enumerate(laid) if point is not None])
    used = {"bottom": 0.0, "top": 0.0, "middle": 0.0}  # how much of each row the captions before took
    out = []
    for i, (cap, s, point, text, lines, width) in enumerate(laid):
        size = float(s["size"])
        h = len(lines) * size
        if point is not None:
            top = point[1] * PLAY_Y + shifts[i] - h / 2
        else:
            row = cap.get("position") if cap.get("position") in used else "bottom"
            top = {"bottom": PLAY_Y - float(s["marginV"]) - used[row] - h, "top": float(s["marginV"]) + used[row],
                   "middle": (PLAY_Y - h) / 2 + used[row]}[row]
            used[row] += h
        index = _raw_index(cap.get("text") or "", text)
        chars, pos = [], 0
        for n, line in enumerate(lines):
            at = text.find(line, pos) if line else -1
            if at < 0:
                continue
            pos = at + len(line)
            x = _line_left(s, point, width(line), play_x)
            y0 = top + n * size
            for k, ch in enumerate(line):
                w = width(ch)
                chars.append({"i": index[at + k], "ch": ch, "x0": x / play_x, "x1": (x + w) / play_x,
                              "y0": y0 / PLAY_Y, "y1": (y0 + size) / PLAY_Y})
                x += w
        out.append({"caption": cap, "chars": chars})
    return out


def _fill_tags(n: int, hex_rgb: str, opacity: float) -> str:
    r"""\1c\1a (primary) or \2c\2a (secondary) override tags for a fill colour."""
    c = _colour(hex_rgb, opacity)
    return f"\\{n}c&H{c[4:]}&\\{n}a&H{c[2:4]}&"


# ---------------------------------------------------------------- installed fonts
# Chinese names for common CJK fonts; the value is the family name libass and the browser resolve.
FONT_LABELS = {
    "Microsoft JhengHei": "微軟正黑體",
    "PMingLiU": "新細明體",
    "MingLiU": "細明體",
    "DFKai-SB": "標楷體",
    "Microsoft YaHei": "微軟雅黑",
    "KaiTi": "楷體",
    "SimSun": "宋體",
    "NSimSun": "新宋體",
    "SimHei": "黑體",
    "FangSong": "仿宋",
    "DengXian": "等線",
    "Noto Sans TC": "思源黑體 TC",
    "Noto Serif TC": "思源宋體 TC",
    "Noto Sans CJK TC": "思源黑體 CJK TC",
    "Source Han Sans TC": "思源黑體",
    "Source Han Serif TC": "思源宋體",
    "Yu Gothic": "游ゴシック",
    "Malgun Gothic": "맑은 고딕",
}
_FONT_SUFFIX = re.compile(r"\s*\((TrueType|OpenType|All res|VGA res|8514/a res)\)\s*$", re.I)
_WEIGHT = re.compile(
    r"\s+(Regular|Bold|Italic|Oblique|Light|Medium|Black|Thin|Heavy|Semibold|SemiBold|Semilight|SemiLight|"
    r"ExtraLight|ExtraBold|UltraLight|UltraBold|Demibold|DemiLight|Book|Condensed|Narrow)(\s.*)?$", re.I)
_SKIP_FILES = (".fon", ".fnt")


def _family_names(value_name: str, file_name: str) -> list[str]:
    if str(file_name).lower().endswith(_SKIP_FILES):
        return []
    names = []
    for part in _FONT_SUFFIX.sub("", value_name).split(" & "):
        part = _WEIGHT.sub("", part.strip()).strip()
        if part and not part.startswith("@") and "," not in part:
            names.append(part)
    return names


def list_fonts() -> list[dict]:
    """Installed font families, CJK ones with a Chinese name first; [] off Windows."""
    families: set[str] = set()
    for value_name, file_name in registry_fonts():
        families.update(_family_names(value_name, file_name))
    labelled = sorted((f for f in families if f in FONT_LABELS), key=list(FONT_LABELS).index)
    rest = sorted((f for f in families if f not in FONT_LABELS), key=str.lower)
    return [{"name": f, "label": FONT_LABELS.get(f, f)} for f in labelled + rest]
