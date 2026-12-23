"""What project edit operations accept: id and value checks, the editable fields of each object, and the
builders of new shots and overlays. The operations themselves are in ops.py."""
from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from typing import Any, Callable

from .grade import clean_grade
from .transform import CROP_MAX, SIDES, clean_transform
from .compressor import clean_comp
from .util import AppError
from .voiceclean import clean_channel, clean_denoise, clean_dereverb

_ID_RE = re.compile(r"^[a-z]{1,3}_[a-z0-9]{6,24}$")
TRANSITIONS = ("cut", "crossfade", "fade_black", "fade_white", "wipe_left", "slide_left")


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


def _str(limit: int) -> Callable[[Any], str]:
    def conv(v: Any) -> str:
        if v is None:
            return ""
        if not isinstance(v, (str, int, float)):
            raise AppError("文字欄位格式不正確")
        return str(v)[:limit]

    return conv


def _opt_str(limit: int) -> Callable[[Any], str | None]:
    def conv(v: Any) -> str | None:
        return None if v in (None, "") else _str(limit)(v)

    return conv


def _float(lo: float, hi: float) -> Callable[[Any], float]:
    def conv(v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise AppError("數值欄位格式不正確") from None
        if f != f:  # NaN
            raise AppError("數值欄位格式不正確")
        return round(max(lo, min(hi, f)), 4)

    return conv


def _opt_float(lo: float, hi: float) -> Callable[[Any], float | None]:
    def conv(v: Any) -> float | None:
        return None if v in (None, "") else _float(lo, hi)(v)

    return conv


def _int(lo: int, hi: int) -> Callable[[Any], int]:
    def conv(v: Any) -> int:
        try:
            i = int(v)
        except (TypeError, ValueError):
            raise AppError("整數欄位格式不正確") from None
        return max(lo, min(hi, i))

    return conv


def _fps(v: Any) -> int | float:
    """Frame rate 1~60: whole rates stay int, 29.97 keeps its decimals."""
    f = _float(1, 60)(v)
    return int(f) if f.is_integer() else f


def _bool(v: Any) -> bool:
    return bool(v)


MAX_TAGS = 20


def _tags(v: Any) -> list[str]:
    """Library tags: short words, trimmed, each once, in the order given."""
    if v is None:
        return []
    if not isinstance(v, list):
        raise AppError("標籤格式不正確")
    tags = list(dict.fromkeys(t for t in (_str(30)(x).strip() for x in v) if t))
    if len(tags) > MAX_TAGS:
        raise AppError(f"每個素材最多 {MAX_TAGS} 個標籤")
    return tags


def _opt_id(v: Any) -> str | None:
    if v in (None, ""):
        return None
    if not valid_id(v):
        raise AppError("項目代號格式不正確")
    return v


def _audio_track(v: Any) -> str | None:
    """"voice" puts a clip on the voice-over rows; an id groups clips on one music track."""
    return "voice" if v == "voice" else _opt_id(v)


SYNC_T0 = 1e7  # clock seconds a file may start at (components of unrelated footage sit 10000 s apart)


def clean_sync(v: Any) -> dict | None:
    """Where a file sits on the multicam clock (multicam.py): second s of it happened at t0 + rate * s, on camera cam;
    loud, when the 對齊機位 job measured it, is its speech level in dBFS (mcsync.level)."""
    if v is None:
        return None
    if not isinstance(v, dict) or not {"cam", "t0", "rate"} <= set(v) <= {"cam", "t0", "rate", "loud"}:
        raise AppError("機位對齊資料格式不正確")
    cam = _str(20)(v["cam"]).strip()
    if not cam:
        raise AppError("機位名稱不能空白")
    t0 = _float(-SYNC_T0, SYNC_T0)(v["t0"])
    _float(0.9, 1.1)(v["rate"])  # the format check; the rate keeps 7 decimals (1e-4 is 0.36 s an hour)
    out = {"cam": cam, "t0": t0, "rate": round(max(0.9, min(1.1, float(v["rate"]))), 7)}
    return {**out, "loud": round(_float(-120, 0)(v["loud"]), 1)} if "loud" in v else out


def _track_order(v: Any) -> list[str]:
    """The music tracks top to bottom, by key (see audio_track); tracks it leaves out go below in time order."""
    if v is None:  # undo of the first reorder
        return []
    if not isinstance(v, list):
        raise AppError("音軌順序格式不正確")
    return list(dict.fromkeys(_opt_id(x) for x in v if x))[:500]


def _row_keys(v: Any) -> list[str]:
    """Audio rows by key: a music track (see audio_track), "voice" for the 配音 rows, "source" for 原聲."""
    if v is None:
        return []
    if not isinstance(v, list):
        raise AppError("音軌設定格式不正確")
    return list(dict.fromkeys(x if x in ("voice", "source") else _opt_id(x) for x in v if x))[:500]


def _opt_row_keys(v: Any) -> list[str] | None:
    return None if v is None else _row_keys(v)


MAX_ROW_NAME = 40


def _audio_names(v: Any) -> dict[str, str]:
    """Names typed for audio rows, by row key (see _row_keys); a row left out shows its numbered default name."""
    if v is None:  # undo of the first rename
        return {}
    if not isinstance(v, dict):
        raise AppError("音軌名稱格式不正確")
    names: dict[str, str] = {}
    for key, name in list(v.items())[:500]:
        row = key if key in ("voice", "source") else _opt_id(key)
        text = " ".join(_str(MAX_ROW_NAME * 2)(name).split())[:MAX_ROW_NAME]
        if row and text:
            names[row] = text
    return names


MAX_REFS = 10  # reference pictures one job may read (FLUX3-Klein): the shot's ref plus nine extras


def _extra_refs(v: Any) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list):
        raise AppError("額外參考圖格式不正確")
    ids = list(dict.fromkeys(_opt_id(x) for x in v if x))
    if len(ids) > MAX_REFS - 1:
        raise AppError(f"參考圖最多 {MAX_REFS} 張")
    return ids


def _hex(v: Any) -> str:
    if not isinstance(v, str) or not re.match(r"^#[0-9a-fA-F]{6}$", v):
        raise AppError("顏色格式不正確，例如 #ffffff")
    return v.lower()


def _opt_hex(v: Any) -> str | None:
    return None if v in (None, "") else _hex(v)


MAX_KT = 501  # one wipe mark per character of a 500-character caption, plus the end of the last one


def _kt(v: Any) -> list[float] | None:
    """KTV wipe marks: seconds after the caption's start at which each character of its trimmed text starts
    turning the highlight colour, then the moment the last one is done (so one more than the characters).
    Never earlier than the mark before; None: no wipe."""
    if v is None:
        return None
    if not isinstance(v, list) or not 2 <= len(v) <= MAX_KT:
        raise AppError("字幕關鍵幀格式不正確")
    out: list[float] = []
    for t in v:
        f = round(_float(0, 36000)(t), 3)
        out.append(max(f, out[-1]) if out else f)
    return out


CHROMA_DEFAULT = {"on": False, "color": "#00ff00", "similarity": 0.15, "blend": 0.1}


def _overlay_crop(v: Any) -> dict | None:
    """What an upper-track clip trims off its own picture: a fraction of it per side (l, r, t, b), the cut part
    transparent. x, y and w still describe the uncropped box, so the part left shows where it was. None when
    nothing is cut."""
    if v is None:
        return None
    if not isinstance(v, dict) or set(v) - set(SIDES):
        raise AppError("裁剪設定格式不正確")
    left, top = _float(0, CROP_MAX)(v.get("l", 0)), _float(0, CROP_MAX)(v.get("t", 0))
    out = {"l": left, "r": _float(0, CROP_MAX - left)(v.get("r", 0)),
           "t": top, "b": _float(0, CROP_MAX - top)(v.get("b", 0))}
    return out if any(out.values()) else None


def _chroma(v: Any) -> dict:
    """Colour key of a picture-in-picture clip (GR-09), ffmpeg chromakey's settings. Missing keys take their
    defaults; switching it off keeps the colour and tolerances for the next time."""
    if not isinstance(v, dict):
        raise AppError("去背設定格式不正確")
    c = {**CHROMA_DEFAULT, **v}
    return {"on": _bool(c["on"]), "color": _hex(c["color"]), "similarity": _float(0.01, 1)(c["similarity"]),
            "blend": _float(0, 1)(c["blend"])}


MAX_MASKS = 8
MASK_MODES = ("blur", "mosaic", "image", "text", "erase")
MAX_MASK_TEXT = 200
MASK_DEFAULT = {"x": 0.4, "y": 0.35, "w": 0.2, "h": 0.3, "mode": "blur", "strength": 0.5}


def _masks(v: Any) -> list[dict]:
    """Blur, mosaic, picture or text boxes over a shot's picture (GR-12): x, y, w, h are fractions of the output
    frame, the box kept inside it; strength 0.1..1 scales the blur radius or the mosaic block, or is the opacity
    of a picture (media) or text (text, font, color) box (export.py _mask_chains). An erase box draws nothing:
    the "erase" edit command renders a copy of the footage with it taken out (erase.py)."""
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > MAX_MASKS:
        raise AppError(f"遮罩格式不正確（每個鏡頭最多 {MAX_MASKS} 個）")
    out = []
    for m in v:
        if not isinstance(m, dict):
            raise AppError("遮罩格式不正確")
        m = {**MASK_DEFAULT, **m}
        w, h = _float(0.02, 1)(m["w"]), _float(0.02, 1)(m["h"])
        box = {"x": _float(0, 1 - w)(m["x"]), "y": _float(0, 1 - h)(m["y"]), "w": w, "h": h,
               "mode": _choice(*MASK_MODES)(m["mode"]), "strength": _float(0.1, 1)(m["strength"])}
        # A picture mask shows a library picture in the box, a text mask a line of text (maskstickers.py);
        # strength is then their opacity.
        if box["mode"] == "image":
            box["media"] = _opt_id(m.get("media"))
        elif box["mode"] == "text":
            box.update(text=_str(MAX_MASK_TEXT)(m.get("text") or ""), font=_font(m.get("font") or ""),
                       color=_hex(m.get("color") or "#ffffff"))
        track = _mask_track(m.get("track"))
        out.append({**box, "track": track} if track else box)
    return out


MAX_TRACK_POINTS = 4000  # masktrack.py MAX_POINTS


def _mask_track(v: Any) -> list[list[float]]:
    """A mask's tracked path (masktrack.py): [take seconds, dx, dy] points in time order, dx and dy offsets from
    the box's x, y as shares of the frame. None or [] means the box stays put."""
    if v is None or v == []:
        return []
    if not isinstance(v, list) or len(v) > MAX_TRACK_POINTS:
        raise AppError(f"遮罩追蹤路徑格式不正確（最多 {MAX_TRACK_POINTS} 點）")
    out: list[list[float]] = []
    for p in v:
        if not isinstance(p, (list, tuple)) or len(p) != 3:
            raise AppError("遮罩追蹤路徑格式不正確")
        t, dx, dy = _float(0, 86400)(p[0]), _float(-1, 1)(p[1]), _float(-1, 1)(p[2])
        if out and t <= out[-1][0]:
            raise AppError("遮罩追蹤路徑的時間要由小到大")
        out.append([t, dx, dy])
    return out


def _choice(*values: str) -> Callable[[Any], str]:
    def conv(v: Any) -> str:
        if v not in values:
            raise AppError("選項不正確")
        return v

    return conv


def _material_folder(v: Any) -> str:
    """Where a project's scripts, sources and renders are kept (materials.py), a full path; "": none. Only the
    form is checked: it may be on a drive that is unplugged now."""
    path = _str(1000)(v).strip().strip('"').strip()
    if not path:
        return ""
    if len(path) > 500 or re.search(r"[\x00-\x1f]", path) or not Path(path).is_absolute():
        raise AppError("素材夾要填完整路徑，例如 F:\\Downloads\\VC\\vc-my-video")
    full = Path(os.path.normpath(path))
    if full.parent == full:
        raise AppError("素材夾不能是整顆磁碟，請選這支影片自己的資料夾")
    return str(full)


def _export_folder(v: Any) -> str:
    """A project's own export folder, a full path; "" sends its files to the shared one (settings export.folder).
    Only the form is checked, like the shared folder: a drive that is unplugged now is not an error here."""
    path = _str(1000)(v).strip().strip('"').strip()
    if path and (len(path) > 500 or re.search(r"[\x00-\x1f]", path) or not Path(path).is_absolute()):
        raise AppError("輸出資料夾要填完整路徑，例如 D:\\影片輸出")
    return path


# 輸出聲道 of an audio clip (export.py output_pan): where its sound goes in the stereo mix. None (立體聲) leaves it as
# it is; left / right mix it to mono on that side alone; mono mixes it to mono on both. A KTV video carries the sung
# version on one side and the backing track on the other.
AUDIO_OUTPUTS = ("left", "right", "mono")


def _audio_output(v: Any) -> str | None:
    if v is None or v == "stereo":
        return None
    if v not in AUDIO_OUTPUTS:
        raise AppError("輸出聲道只能是立體聲、左聲道、右聲道或單聲道")
    return v


def _font(v: Any) -> str:
    # ASS style lines are comma separated; braces would open an override block
    return re.sub(r"[,{}\\\r\n]", "", _str(80)(v)).strip()


def _params(v: Any) -> dict:
    if v is None:
        return {}
    if not isinstance(v, dict) or len(v) > 40:
        raise AppError("參數格式不正確")
    out = {}
    for k, val in v.items():
        if not isinstance(k, str) or len(k) > 40:
            raise AppError("參數名稱格式不正確")
        if isinstance(val, (str, int, float, bool)) or val is None:
            out[k] = val if not isinstance(val, str) else val[:4000]
        else:
            raise AppError("參數值只能是文字、數字或布林")
    return out


def _transition(v: Any) -> dict:
    if not isinstance(v, dict):
        raise AppError("轉場格式不正確")
    kind = v.get("type", "cut")
    if kind not in TRANSITIONS:
        raise AppError("不支援的轉場類型")
    return {"type": kind, "duration": _float(0.1, 5.0)(v.get("duration", 0.5))}


MAX_SEED = 2**53 - 1
MAX_KEYFRAMES = 200
MAX_OPS = 2000  # ops per batch level; longer lists are nested (apply_ops)
MAX_PARKED = 500


PIP_KEYS = ("x", "y", "w", "full", "fullFit", "fullBg", "opacity", "volume", "chroma", "crop", "rotation", "keyframes")


def _pip(v: Any) -> dict | None:
    """Where an upper-track clip sat before it became this shot (ED-16, lift.js dropOps): lifting the shot back
    restores it. Stored only; the picture lane still plays the shot full frame."""
    if v is None:
        return None
    if not isinstance(v, dict):
        raise AppError("上層位置格式不正確")
    return _clean_patch({k: x for k, x in v.items() if k in PIP_KEYS}, {k: OVERLAY_FIELDS[k] for k in PIP_KEYS})


def _parked(v: Any) -> dict:
    """Items a shot took along when it left the sequence (linked.py), timed from the shot's start."""
    lists = {"captions": CAPTION_FIELDS, "audio": AUDIO_FIELDS, "overlays": OVERLAY_FIELDS, "adjustments": ADJUST_FIELDS,
             "markers": MARKER_FIELDS}
    if not isinstance(v, dict) or any(k not in lists for k in v):
        raise AppError("收起的項目格式不正確")
    out: dict[str, list] = {}
    for key, fields in lists.items():
        items = v.get(key) or []
        if not isinstance(items, list) or len(items) > MAX_PARKED:
            raise AppError("收起的項目格式不正確")
        for item in items:
            if not isinstance(item, dict) or not valid_id(item.get("id")):
                raise AppError("收起的項目格式不正確")
            clean = {"id": item["id"], **_clean_patch({k: x for k, x in item.items() if k in fields}, fields)}
            out.setdefault(key, []).append({**clean, **{k: item[k] for k in ("mediaId", "file") if k in item}})
    return out


def _keyframes(fields: dict[str, Callable[[Any], Any]]) -> Callable[[Any], list]:
    """[{t, <field>: value, ...}]: t is seconds into the clip; later values win on a repeated t."""

    def conv(v: Any) -> list:
        if v is None:
            return []
        if not isinstance(v, list) or len(v) > MAX_KEYFRAMES:
            raise AppError("關鍵幀格式不正確")
        out: dict[float, dict] = {}
        for k in v:
            if not isinstance(k, dict):
                raise AppError("關鍵幀格式不正確")
            t = round(_float(0, 36000)(k.get("t")), 3)
            out[t] = {"t": t, **_clean_patch({f: v for f, v in k.items() if f != "t"}, fields)}
        return [out[t] for t in sorted(out)]

    return conv


MAX_REVIEW = 200


def _review(v: Any) -> list[dict]:
    """Client review comments (SB-13, review.py): [{by, at, text}], oldest first; one with no text is dropped."""
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > MAX_REVIEW:
        raise AppError(f"審稿意見格式不正確（最多 {MAX_REVIEW} 則）")
    out = []
    for c in v:
        if not isinstance(c, dict):
            raise AppError("審稿意見格式不正確")
        text = _str(2000)(c.get("text")).strip()
        if text:
            out.append({"by": _str(60)(c.get("by")).strip(), "at": _str(40)(c.get("at")), "text": text})
    return out


SHOT_FIELDS: dict[str, Callable[[Any], Any]] = {
    "name": _str(120),
    "prompt": _str(8000),
    "imagePrompt": _str(8000),  # sent as-is for pictures; empty: description plus the project style
    "negative": _str(4000),
    "motion": _str(4000),
    "camera": _str(200),
    "duration": _float(0.2, 600),
    "videoDuration": _opt_float(0.5, 60),  # seconds asked of the video model; None: the length nearest "duration"
    "videoUseImage": _bool,  # video jobs start from the shot picture; False: generate from the text
    "seed": _int(0, MAX_SEED),
    "seedLocked": _bool,
    "route": _str(12),
    "inSequence": _bool,
    "activeImage": _opt_id,
    "activeVideo": _opt_id,
    "ref": _opt_id,
    "refStrength": _float(0.05, 1.0),
    "extraRefs": _extra_refs,  # more reference pictures after "ref", for templates that read several
    "trimIn": _float(0, 36000),
    "trimOut": _opt_float(0, 36000),
    "transition": _transition,
    "disabled": _bool,  # kept on the timeline but shown as black and silent
    "pictureHidden": _bool,  # picture shown as black (an upper-track clip covers it) while its sound plays
    "pictureAuto": _bool,  # who set pictureHidden: True, cover.sync_hidden (covered); False, the user; absent, nobody
    "speed": _float(0.25, 4),  # playback speed of a video shot; its length on the timeline is (out - in) / speed
    "smoothSlow": _bool,  # ED-32: below speed 1 the export makes in-between frames by motion interpolation
    "audioDetached": _bool,  # the shot's own sound plays from an audio clip instead (see AUDIO_FIELDS takeId)
    "volume": _float(0, 4),  # gain of the shot's own sound while not detached; 1 = as recorded
    # The shot's own sound while not detached, as on an audio clip (AUDIO_FIELDS): fades in seconds of the timeline,
    # the one channel it plays, 降噪 and 去回音. Detaching carries them to the audio clip.
    "fadeIn": _float(0, 30),
    "fadeOut": _float(0, 30),
    "channel": clean_channel,
    "denoise": clean_denoise,
    "dereverb": clean_dereverb,
    "comp": clean_comp,  # 壓縮器 on its own sound (compressor.py)
    "grade": clean_grade,  # colour grade of this shot's picture alone, under any adjustment layer (GR-01)
    "masks": _masks,  # blur or mosaic boxes over the shot's picture, to hide a face or a logo (GR-12)
    "transform": clean_transform,  # opacity, move, scale, rotate, trim and distort of its picture (ED-30)
    # opacity of its picture over time (淡入、淡出): t seconds into the clip; while keyed it replaces transform.opacity
    "keyframes": _keyframes({"opacity": _float(0, 1)}),
    "chroma": _chroma,  # green-screen key of its picture, as on upper-track clips; open parts show "backdrop"
    "backdrop": _opt_id,  # media id of the picture behind a keyed shot, or where a transform uncovers an unkeyed one; None: black
    "notes": _str(4000),
    "review": _review,  # comments a client wrote on the review page (review.py)
    "color": _opt_str(20),
    "imageWorkflow": _str(80),
    "videoWorkflow": _str(80),
    "imageParams": _params,
    "videoParams": _params,
    "parked": _parked,  # set while the shot is out of the sequence: its captions, sounds and clips (linked.py)
    "pip": _pip,  # place, size, opacity, keying and volume it had as an upper-track clip (ED-16)
}
TAKE_FIELDS = {
    "favorite": _bool,
    "rating": _int(0, 5),
    "note": _str(1000),
    "label": _str(120),
    # gain on the file's own sound, on top of the shot volume; t is seconds into the file, so trims keep them
    "volumeKeys": _keyframes({"volume": _float(0, 4)}),
    # hand-set keys on that sound (K on the 原聲 lane), the same way; kept apart so 壓低爆音 can redo its own
    "gainKeys": _keyframes({"volume": _float(0, 4)}),
}
AUDIO_FIELDS = {
    "name": _str(120),
    "start": _float(0, 36000),
    "in": _float(0, 36000),
    "out": _opt_float(0, 36000),
    "volume": _float(0, 4),
    "fadeIn": _float(0, 30),
    "fadeOut": _float(0, 30),
    "muted": _bool,
    "captionId": _opt_id,  # set on voice-over clips: the caption they speak
    "shotId": _opt_id,  # detached sound of this shot ...
    "takeId": _opt_id,  # ... read from this take's file instead of a library item
    "track": _audio_track,  # None: a music track of its own; an id: the music track it shares; "voice": voice rows
    "keyframes": _keyframes({"volume": _float(0, 4)}),
    "fixed": _bool,  # stays at its time when linked shot edits move everything else
    "speed": _float(0.25, 4),  # set on the detached sound of a sped-up shot: source seconds per timeline second
    "speech": _bool,  # counts as voice: music on the 背景音樂 rows dips under it (duck.py)
    "denoise": clean_denoise,  # noise reduction learned from a sample of the clip (voiceclean.py)
    "dereverb": clean_dereverb,  # the classic echo remover
    "comp": clean_comp,  # 壓縮器 after the Logic Compressor (compressor.py)
    "channel": clean_channel,  # the one channel of its file the clip plays, or them all mixed to mono; None: all of them
    "output": _audio_output,  # 輸出聲道: the side of the mix it plays on (left / right / mono); None: stereo as it is
    "color": _opt_hex,  # 標籤顏色 of the clip on the timeline (settings ui.labelColors); None: the usual blue
}
MAX_CAPTION_TEXT = 2000  # an end-credits or AI-disclosure title card runs well past a spoken line


def _caption_text(v: Any) -> str:
    """Caption text; past MAX_CAPTION_TEXT it is refused, never cut off where nobody sees it."""
    text = _str(MAX_CAPTION_TEXT + 1)(v)
    if len(text) > MAX_CAPTION_TEXT:
        raise AppError(f"字幕文字最多 {MAX_CAPTION_TEXT} 字，這句超過了")
    return text


CAPTION_FIELDS = {"start": _float(0, 36000), "end": _float(0, 36000), "text": _caption_text, "position": _str(10),
                  "speaker": _opt_id,
                  "style": _opt_id,  # a project caption style; None: the project default
                  "x": _opt_float(0, 1),  # dragged to this point (fractions of the frame); None: the style decides
                  "y": _opt_float(0, 1),
                  "shot": _opt_id,  # the storyboard shot showing this text; timing stays the caption's own
                  "sttShot": _opt_id,  # added by speech-to-subtitle from this shot; a rerun replaces it
                  "title": _bool,  # a title card (GR-10): burnt in like the rest, left out of the .srt
                  "track": _opt_id,  # one of project.captionTracks; None: the main 字幕 row
                  "pair": _opt_id,  # the caption this one translates (bilingual import); speech alignment times both
                  "kt": _kt,  # KTV wipe marks (lyrics alignment, dragged on the timeline); see _kt
                  "say": _opt_str(500),  # 念法: what a voice job says instead of the text (punctuation, readings)
                  "disabled": _bool}
# Sizes and distances are pixels on a 1080-high frame, as in the burnt-in ASS script.
CAPTION_STYLE_FIELDS = {
    "name": _str(40),
    "font": _font,
    "size": _int(16, 200),
    "color": _hex,
    "opacity": _float(0, 1),
    "bold": _bool,
    "italic": _bool,
    "spacing": _float(-10, 40),
    "outline": _bool,
    "outlineColor": _hex,
    "outlineWidth": _float(0, 20),
    "shadow": _bool,
    "shadowColor": _hex,
    "shadowOpacity": _float(0, 1),
    "shadowDistance": _float(0, 30),
    "shadowBlur": _float(0, 20),
    "box": _bool,
    "boxColor": _hex,
    "boxOpacity": _float(0, 1),
    "boxPadding": _float(0, 60),
    "align": _choice("left", "center", "right"),
    "marginV": _float(0, 500),
    "marginH": _float(0, 600),
    "x": _opt_float(0, 1),  # dragged anchor for every caption of the style; None: the caption's top/middle/bottom row
    "y": _opt_float(0, 1),
    "highlight": _bool,  # CP-13: each character turns highlightColor as the caption's voice-over says it
    "highlightColor": _hex,
    "highlightOutline": _opt_hex,  # outline of the sung part of a KTV caption; None: the outline colour
    # CP-21: how the caption comes in and goes out (vc/captions.py MOTIONS), and how long each takes in seconds
    "motion": _choice("none", "fade", "rise", "type"),
    "motionIn": _float(0, 3),
    "motionOut": _float(0, 3),
}
# The look captions had before styles existed.
DEFAULT_CAPTION_STYLE = {
    "name": "預設", "font": "Microsoft JhengHei", "size": 52, "color": "#ffffff", "opacity": 1.0, "bold": True,
    "italic": False, "spacing": 0.0, "outline": True, "outlineColor": "#000000", "outlineWidth": 4.0,
    "shadow": True, "shadowColor": "#000000", "shadowOpacity": 0.4, "shadowDistance": 1.0, "shadowBlur": 0.0,
    "box": False, "boxColor": "#000000", "boxOpacity": 0.6, "boxPadding": 12.0, "align": "center",
    "marginV": 65.0, "marginH": 80.0, "x": None, "y": None, "highlight": False, "highlightColor": "#ffd400",
    "highlightOutline": None, "motion": "none", "motionIn": 0.4, "motionOut": 0.3,
}
MAX_CAPTION_STYLES = 50
# The style a new project starts with as its default; mirrors the first PRESET_STYLES entry in
# web/js/lib/caption-presets.js (tests/test_captions.py checks they match).
STARTER_CAPTION_STYLE = {**DEFAULT_CAPTION_STYLE, "name": "常用：白字細黑框", "size": 84, "outlineWidth": 2.5,
                         "shadow": False, "marginV": 42.0}
CAST_FIELDS = {"name": _str(40), "voice": _str(200), "voiceName": _str(80), "speed": _float(0.5, 2.0),
               "volume": _float(0, 4), "engine": _str(20), "style": _str(40), "model": _str(20),
               "look": _str(1000), "lookRef": _opt_id,  # look: appearance text for picture prompts (SB-11)
               # Audio8Voice reading (voice.py READING); None: Audio8Voice's own default
               "temperature": _opt_float(0.1, 1.5), "pause": _opt_float(0, 3), "comma": _opt_float(0, 1.5),
               "pitch": _opt_float(-6, 6), "treble": _opt_float(-12, 12), "loudness": _opt_float(-40, -5)}
SETTINGS_FIELDS = {
    "width": _int(64, 4096),
    "height": _int(64, 4096),
    "fps": _fps,
    "aspect": _str(10),
    "fadeIn": _float(0, 10),
    "fadeOut": _float(0, 10),
    "captionStyle": _opt_id,  # default caption style; None: DEFAULT_CAPTION_STYLE
    "fit": _choice("contain", "cover"),  # framing of clips whose aspect differs; preview and export share it
    "gradeCaptions": _bool,  # captions are burnt in before the adjustment layers, so they get graded too
    "duckDb": _opt_float(0, 24),  # how far the 背景音樂 rows dip under voice; None: duck.DEFAULT_DB
    "gyroFolder": _str(500),  # where the camera originals are, for gyro stabilization (gyro.locate)
    "exportFolder": _export_folder,  # where this project's videos and ZIPs go; "": the shared export folder
    "materialFolder": _material_folder,  # its scripts, sources and renders (materials.py); "": not set
}
STYLE_FIELDS = {"prompt": _str(4000), "negative": _str(4000), "preset": _str(40)}
# Switches on the fixed timeline rows; picture-in-picture tracks carry their own in project["layers"].
TRACK_FIELDS = {"videoHidden": _bool, "videoMuted": _bool, "captionsHidden": _bool, "voiceMuted": _bool,
                "musicMuted": _bool, "adjustHidden": _bool, "musicOrder": _track_order,
                "speechRows": _opt_row_keys,  # rows whose every clip is voice; None: the 配音 rows (duck.py)
                "bgmRows": _row_keys,  # music tracks that dip under voice
                "personAbove": _opt_id,  # upper track keyed presenters show above (personlayer.py); None: under all
                "audioNames": _audio_names}  # names typed for audio rows by row key; a row left out keeps 音訊 n / 配音
LAYER_FIELDS = {"name": _str(40), "hidden": _bool, "muted": _bool,
                "cam": _str(20)}  # the camera whose angle this track shows when the picture switches (multicam.py)
CAPTION_TRACK_FIELDS = {"name": _str(40), "hidden": _bool}
OVERLAY_FIELDS = {
    "name": _str(120),
    "mediaId": _opt_id,  # a picture or video in project["media"] (checked by overlay.add/update)
    "layer": _opt_id,
    "start": _float(0, 36000),
    "in": _float(0, 36000),  # seconds into a video file; pictures ignore it
    "length": _float(0.1, 36000),  # timeline seconds; a video uses in .. in + length * speed of its file
    "speed": _float(0.25, 4),  # video playback speed; pictures ignore it
    "x": _float(-4, 4),  # left edge as a fraction of the frame width
    "y": _float(-4, 4),  # top edge as a fraction of the frame height
    "w": _float(0.05, 4),  # width as a fraction of the frame width; height follows the file's aspect; past the frame is cropped
    "opacity": _float(0, 1),
    "volume": _float(0, 4),
    "disabled": _bool,
    "full": _bool,  # one-click full frame: fits the whole picture to the frame, keeping x, y, w, crop, rotation for later
    "fullFit": _float(0.5, 1),  # full frame shrunk to this share, top-centered, leaving room for captions below
    "fullBg": _opt_hex,  # colour filling the frame around a shrunk full-frame clip; None: the picture below shows
    "chroma": _chroma,
    "grade": clean_grade,  # colour grade of this clip's own picture, before it is sized, cropped and keyed
    "crop": _overlay_crop,  # trimmed off its own picture; the cut part is transparent
    "rotation": _float(-3600, 3600),  # degrees, counterclockwise, about the center of the part left after crop
    "keyframes": _keyframes({"x": _float(-4, 4), "y": _float(-4, 4), "w": _float(0.05, 4), "opacity": _float(0, 1),
                             "volume": _float(0, 4), "rotation": _float(-3600, 3600)}),
}
# Adjustment layers: a span of the timeline whose grade applies to every picture underneath it.
ADJUST_FIELDS = {
    "name": _str(40),
    "start": _float(0, 36000),
    "length": _float(0.1, 36000),
    "hidden": _bool,
    "grade": clean_grade,
    # How much of the picture underneath shows (0 black): its keys make 開頭淡入／結尾淡出 of every track below
    "opacity": _float(0, 1),
    "keyframes": _keyframes({"grade": clean_grade, "opacity": _float(0, 1)}),
}
MARKER_COLORS = ("blue", "red", "orange", "yellow", "green", "purple")
MARKER_FIELDS = {"start": _float(0, 36000), "color": _choice(*MARKER_COLORS), "name": _str(80),
                 "note": _str(2000),  # what the marker is about, shown on hover and edited from its menu
                 # "<round id>/<note id>": left by an applied client note (revisions.py); not a YouTube chapter
                 "revision": _opt_str(60)}


def _clean_patch(patch: Any, fields: dict[str, Callable[[Any], Any]]) -> dict:
    if not isinstance(patch, dict):
        raise AppError("修改內容格式不正確")
    out = {}
    for key, value in patch.items():
        conv = fields.get(key)
        if conv is None:
            raise AppError(f"不允許修改的欄位：{key}")
        out[key] = conv(value)
    return out


def _update_item(item: dict, op: dict, patch: dict, fields: dict) -> dict:
    """Apply patch and drop op["unset"]; returns the patch/unset pair that undoes it.

    Fields the item did not have go into the undo's unset list: writing None back would fail
    validators such as _float."""
    unset = op.get("unset") or []
    if not isinstance(unset, list) or any(k not in fields for k in unset):
        raise AppError("修改內容格式不正確")
    keys = [*patch, *unset]
    old = {k: copy.deepcopy(item[k]) for k in keys if k in item}
    gone = [k for k in dict.fromkeys(keys) if k not in item]
    item.update(patch)
    for k in unset:
        item.pop(k, None)
    return {"patch": old, "unset": gone} if gone else {"patch": old}


def snap16(v: int) -> int:
    return max(64, int(round(v / 16.0)) * 16)


def snap8(v: int) -> int:
    """A project frame side: multiples of 8 keep 1920x1080 exact (snap16 would make it 1088)."""
    return max(64, int(round(v / 8.0)) * 8)


def _find(items: list[dict], item_id: str) -> int:
    for i, it in enumerate(items):
        if it.get("id") == item_id:
            return i
    return -1


def clean_caption_style(item: Any) -> dict:
    """A full caption style (project styles and the app-wide library); missing fields take the defaults."""
    if not isinstance(item, dict) or not valid_id(item.get("id")):
        raise AppError("字幕樣式資料格式不正確")
    patch = _clean_patch({k: v for k, v in item.items() if k in CAPTION_STYLE_FIELDS}, CAPTION_STYLE_FIELDS)
    style = {"id": item["id"], **DEFAULT_CAPTION_STYLE, **patch}
    style["font"] = style["font"] or DEFAULT_CAPTION_STYLE["font"]
    style["name"] = style["name"].strip() or "未命名樣式"
    return style


def clean_shot(shot: Any, defaults: dict | None = None) -> dict:
    """Validate a full shot object (used by shot.add and script import)."""
    if not isinstance(shot, dict) or not valid_id(shot.get("id")):
        raise AppError("鏡頭資料格式不正確")
    base = blank_shot(shot["id"], defaults or {})
    base.update(_clean_patch({k: v for k, v in shot.items() if k in SHOT_FIELDS}, SHOT_FIELDS))
    return base


def blank_shot(shot_id: str, defaults: dict) -> dict:
    return {
        "id": shot_id,
        "name": "",
        "prompt": "",
        "imagePrompt": "",
        "negative": "",
        "motion": "",
        "camera": "",
        "duration": float(defaults.get("shotDuration", 5.0)),
        "videoDuration": None,
        "videoUseImage": True,
        "seed": 0,
        "seedLocked": False,
        "route": defaults.get("route", "A"),
        "inSequence": True,
        "activeImage": None,
        "activeVideo": None,
        "ref": None,
        "refStrength": 0.6,
        "extraRefs": [],
        "trimIn": 0.0,
        "trimOut": None,
        "transition": {"type": "cut", "duration": 0.5},
        "notes": "",
        "color": None,
        "imageWorkflow": "",
        "videoWorkflow": "",
        "imageParams": {},
        "videoParams": {},
    }


def fit_frame(media: dict, frame_w: int, frame_h: int) -> dict:
    """The largest size that shows the whole picture, centered (x, y, w as fractions of the frame)."""
    aspect = (media.get("width") or 16) / (media.get("height") or 9)
    full = frame_w / frame_h / aspect
    w = 1 / full if full > 1 else 1.0
    h = min(1.0, full)
    return {"x": round((1 - w) / 2, 4), "y": round((1 - h) / 2, 4), "w": round(w, 4)}


def new_overlay(overlay_id: str, media: dict, layer_id: str, start: float, frame_w: int, frame_h: int) -> dict:
    """A clip on an upper track that fills the frame."""
    video = media.get("kind") == "video" and media.get("duration")
    return {"id": overlay_id, "mediaId": media["id"], "layer": layer_id, "name": str(media.get("name") or "")[:120],
            "start": round(max(0.0, float(start)), 3), "in": 0.0,
            "length": round(max(0.1, float(media["duration"])), 3) if video else 5.0,
            **fit_frame(media, frame_w, frame_h), "opacity": 1.0, "volume": 1.0}
