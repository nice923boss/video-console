"""修正語音: a line the lecturer misspoke is spoken again, with the corrected caption text, in their own voice.

The job takes a stretch of the lecturer's footage where they speak plainly (captions in a row on the same
file, never the line being fixed), has Audio8Voice import it as a voice (once per file: later repairs reuse
it), speaks the caption's new text (its 念法 when set) with it at the speed and reading of the lecturer's cast
member (REPAIR_READING until that has one) and puts the line on the voice track under the caption.

The footage under the caption is cut out as a clip of its own, muted, and slowed so the picture lasts as long
as the new line (never sped up: a shorter line leaves it as long as it was). Everything after it moves on by
the added time; what lies over the stretch (other captions and their voice-overs, slides, upper-track video,
adjustment layers, the footage's detached sound) stretches with it, so later picture and speech stay in step.
Repairing the same caption again re-fits that clip to the new line, from its original length.
"""
from __future__ import annotations

import logging
import math
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .edits import MIN_ITEM, MIN_VIDEO, _clip_at, _clips, _file_of, _is_still, _tail_versions, audio_length, r3
from .jobs import JobControl
from .linked import ID_PREFIX, _end, _piece, _spoken_line
from .media import Media
from .sequence import audio_track, overlay_speed
from .store import ProjectStore
from .takes import IMPORT_DIR, new_media, stage_file
from .util import AppError, new_id

log = logging.getLogger("vc.voicefix")

EPS = 1e-3
MIN_SPEED = 0.25  # the slowest a shot plays (opfields SHOT_FIELDS speed)
REF_GAP = 0.6  # captions further apart than this end a reference run (a pause, a cut)
REF_MAX = 12.0  # Audio8Voice clones best from about 5 to 15 seconds of speech
REF_WANT = 6.0
REF_MIN = 3.0
REF_PAD = 0.1  # seconds of the footage kept around the run's captions
# The reading a lecturer's voice gets until its cast member is given one (cast.add, or a member from before
# repairs read with one): 文澤's narration settings (Audio8Voice preset 文澤（旁白）) without their speed, as
# a repair at 1.0 is already about as fast as the lecturers speak. Loudness -16 LUFS lands near their footage
# (about -17 to -19); a field the user clears stays cleared (None is kept, see repair_reading).
REPAIR_READING = {"pause": 0.58, "comma": 0.31, "treble": 2.5, "loudness": -16.0}


@dataclass(frozen=True)
class Region:
    """The footage under the caption: where it plays on the timeline and which source seconds it shows."""
    clip: dict
    start: float
    length: float  # timeline seconds now
    base: float  # timeline seconds before any repair (a re-fit starts from this)
    src_in: float
    src_out: float
    refit: bool


@dataclass(frozen=True)
class Stretch:
    """Timeline a..b becoming k times as long; what lies after b moves on by the difference."""
    a: float
    b: float
    k: float

    def at(self, t: float) -> float:
        if t <= self.a:
            return t
        if t >= self.b:
            return t + (self.b - self.a) * (self.k - 1)
        return self.a + (t - self.a) * self.k


@dataclass(frozen=True)
class Plan:
    ops: list
    shot: str  # the clip that plays under the new line
    start: float
    length: float
    added: float  # seconds the timeline grew (negative when a re-fit shortens it)


def _repair_source(project: dict, caption_id: str) -> dict | None:
    """The source of the caption's repaired voice-over, while the clip it slowed is still a shot."""
    shots = {s["id"] for s in project.get("shots") or []}
    for item in project.get("audio") or []:
        if item.get("captionId") != caption_id:
            continue
        source = ((project.get("media") or {}).get(item.get("mediaId")) or {}).get("source") or {}
        if (source.get("repair") or {}).get("shot") in shots:
            return source
    return None


def _repair(project: dict, caption_id: str) -> dict | None:
    """The repair record ({shot, speed, level}) of the caption's voice-over."""
    return (_repair_source(project, caption_id) or {}).get("repair")


def is_repair(project: dict, caption_id: str) -> bool:
    """Whether voicing the caption again re-fits a repair: it was repaired and still has the lecturer's voice
    as its speaker (another speaker picked since gets an ordinary voice-over)."""
    source = _repair_source(project, caption_id)
    cap = next((c for c in project.get("captions") or [] if c.get("id") == caption_id), None)
    return bool(source and cap and cap.get("speaker") == source.get("castId"))


def _repaired_shots(project: dict) -> set[str]:
    out = set()
    for media in (project.get("media") or {}).values():
        shot = ((media.get("source") or {}).get("repair") or {}).get("shot")
        if shot:
            out.add(shot)
    return out


def caption_of(project: dict, caption_id: str) -> tuple[dict, str]:
    """The caption and what its voice says: its 念法 when set, else its text (voice.py said)."""
    cap = next((c for c in project.get("captions") or [] if c.get("id") == caption_id), None)
    if cap is None:
        raise AppError("找不到這句字幕", 404)
    text = (cap.get("say") or "").strip() or (cap.get("text") or "").strip()
    if not text:
        raise AppError("這句字幕沒有文字可以配音")
    return cap, text


def lecturer_of(project: dict, voice_id: str) -> dict | None:
    """The cast member speaking with the lecturer's Audio8Voice voice, if there is one yet."""
    return next((m for m in project.get("cast") or [] if m.get("voice") == voice_id and m.get("engine") != "voai"),
                None)


def _reading_keys() -> tuple[str, ...]:
    from .voice import READING  # noqa: PLC0415 (voice.py imports this module)

    return READING


def _never_read(member: dict) -> bool:
    """Whether the member has none of the reading fields, not even cleared ones."""
    return not any(k in member for k in _reading_keys())


def repair_reading(member: dict | None) -> dict:
    """The reading (voice.py READING) a repair speaks with: the member's fields that are set, or REPAIR_READING
    for a member that never had any (made before repairs read with one). A field present as None was cleared in
    the cast dialog: Audio8Voice's own default, left alone."""
    if member is None or _never_read(member):
        return dict(REPAIR_READING)
    return {k: member[k] for k in _reading_keys() if member.get(k) is not None}


def locate(project: dict, cap: dict) -> Region:
    clips = _clips(project)
    repair = _repair(project, cap["id"])
    if repair:
        clip = next((c for c in clips if c["shot"]["id"] == repair["shot"]), None)
        if clip and clip["source"] == "video":
            span = clip["out"] - clip["in"]
            base = span / float(repair.get("speed") or 1.0)
            return Region(clip, clip["start"], clip["length"], base, clip["in"], clip["out"], True)
    a, b = float(cap["start"]), float(cap["end"])
    clip = _clip_at(clips, a + EPS)
    if clip is None or clip["source"] != "video" or not clip["take"].get("hasAudio"):
        raise AppError("這句字幕底下沒有講師的影片鏡頭（有聲音的影片），無法用講師原聲修正")
    end = clip["start"] + clip["length"]
    if b > end + 0.05:
        raise AppError("這句字幕跨到下一個鏡頭，請先把字幕時間調在同一個鏡頭內再修正")
    b = min(b, end)
    if a - clip["start"] < MIN_VIDEO:
        a = clip["start"]
    if end - b < MIN_VIDEO:
        b = end
    if b - a < MIN_VIDEO:
        raise AppError("這句字幕太短，無法修正語音")
    speed = clip["speed"]
    src_a = r3(clip["in"] + (a - clip["start"]) * speed)
    src_b = r3(clip["in"] + (b - clip["start"]) * speed)
    length = (src_b - src_a) / speed
    return Region(clip, r3(a), length, length, src_a, src_b, False)


# ---------------------------------------------------------------- the picture
def _shot_ops(project: dict, reg: Region, speed: float) -> tuple[list[dict], str]:
    """Ops cutting the region out as a muted clip of its own playing at `speed`, and that clip's id."""
    clip, shot = reg.clip, reg.clip["shot"]
    quiet = {"speed": speed, "volume": 0}
    if reg.refit:
        return [{"op": "shot.update", "id": shot["id"], "patch": {"speed": speed}}], shot["id"]
    head = reg.src_in - clip["in"] > EPS
    tail = clip["out"] - reg.src_out > EPS
    if not head and not tail:
        return [{"op": "shot.update", "id": shot["id"], "patch": quiet}], shot["id"]
    trans = shot.get("transition") or {"type": "cut", "duration": 0.5}
    cut = {**trans, "type": "cut"}
    base = {k: v for k, v in shot.items() if k != "parked"}
    mid_id = new_id("s")
    copies, active = _tail_versions(project, shot, mid_id)
    mid = {**base, **active, "id": mid_id, "trimIn": reg.src_in, "trimOut": reg.src_out, **quiet,
           "fadeIn": 0, "fadeOut": 0, "transition": cut}
    index = clip["index"]
    if not head:  # the region opens the clip: it goes in front, the rest keeps the shot
        ops = [*copies, {"op": "shot.add", "shot": {**mid, "trimIn": shot.get("trimIn") or 0.0}, "index": index},
               {"op": "shot.update", "id": shot["id"],
                "patch": {"trimIn": reg.src_out, **({"fadeIn": 0} if shot.get("fadeIn") else {})}}]
        return ops, mid_id
    ops = [{"op": "shot.update", "id": shot["id"],
            "patch": {"trimOut": reg.src_in, "transition": cut, **({"fadeOut": 0} if shot.get("fadeOut") else {})}}]
    if not tail:  # the region closes the clip: it takes the clip's end and its transition
        ops += [*copies, {"op": "shot.add", "shot": {**mid, "trimOut": shot.get("trimOut"), "transition": trans},
                          "index": index + 1}]
        return ops, mid_id
    tail_id = new_id("s")
    tail_copies, tail_active = _tail_versions(project, shot, tail_id)
    rest = {**base, **tail_active, "id": tail_id, "trimIn": reg.src_out, "trimOut": shot.get("trimOut"),
            **({"fadeIn": 0} if shot.get("fadeIn") else {})}
    ops += [*copies, {"op": "shot.add", "shot": mid, "index": index + 1},
            *tail_copies, {"op": "shot.add", "shot": rest, "index": index + 2}]
    return ops, mid_id


# ---------------------------------------------------------------- what lies over the stretch
def _over(s: float, e: float, st: Stretch) -> bool:
    return s < st.b - EPS and e > st.a + EPS


def _stretched(item: dict, s: float, e: float, st: Stretch) -> dict:
    """Patch moving and stretching an item lying on s..e (start, length, keyframes)."""
    ns = st.at(s)
    patch = {"start": r3(ns), "length": r3(st.at(e) - ns)}
    if item.get("keyframes"):
        patch["keyframes"] = [{**k, "t": r3(st.at(s + float(k["t"])) - ns)} for k in item["keyframes"]]
    return patch


def _split(project: dict, key: str, name: str, item: dict, st: Stretch, mute: bool) -> list[dict]:
    """Ops cutting a clip that plays footage at the stretch's edges: the middle plays slower to fill it
    (muted, for the lecturer's own sound), the part after it moves on."""
    s = float(item.get("start") or 0.0)
    e = _end(project, key, item)
    lo, hi = max(s, st.a), min(e, st.b)
    lo = s if lo - s < MIN_ITEM else lo
    hi = e if e - hi < MIN_ITEM else hi
    parts = [*([(s, lo, False)] if lo > s else []), (lo, hi, True), *([(hi, e, False)] if hi < e else [])]
    ops: list[dict] = []
    for i, (p, q, middle) in enumerate(parts):
        piece = _piece(project, key, item, p - s, q - p, e - s)
        piece["start"] = r3(st.at(p))
        if middle:
            span = st.at(q) - st.at(p)
            rate = (q - p) / span if span > EPS else 1.0
            speed = float(item.get("speed") or 1.0) if key == "audio" else overlay_speed(project, item)
            piece["speed"] = round(max(MIN_SPEED, speed * rate), 6)
            if key != "audio":
                piece["length"] = r3(span)
            if piece.get("keyframes"):
                piece["keyframes"] = [{**k, "t": r3(float(k["t"]) / rate)} for k in piece["keyframes"]]
            if mute:
                piece["volume"] = 0
                if item.get("keyframes"):
                    piece["keyframes"] = []
        if i == 0:
            patch = {k: v for k, v in piece.items() if k in ("start", "keyframes") or item.get(k) != v}
            ops.append({"op": f"{name}.update", "id": item["id"], "patch": patch})
        else:
            added = {k: v for k, v in piece.items() if k != "captionId"}
            track = {"track": audio_track(item)} if key == "audio" else {}
            ops.append({"op": f"{name}.add", "item": {**added, "id": new_id(ID_PREFIX[key]), **track}})
    return ops


def _fixups(project: dict, caption_id: str, st: Stretch, file: str | None) -> list[dict]:
    """Absolute patches, applied after the linked shot edit, for what lies over the stretch (follow_ops only
    moves items by where their start lands, so these would be left short or out of step)."""
    ops: list[dict] = []
    moved: dict[str, float] = {}  # caption id -> how far its start moved
    for cap in project.get("captions") or []:
        s, e = float(cap.get("start") or 0.0), float(cap.get("end") or 0.0)
        if cap["id"] == caption_id or not _over(s, e, st):
            continue
        moved[cap["id"]] = st.at(s) - s
        ops.append({"op": "caption.update", "id": cap["id"], "patch": {"start": r3(st.at(s)), "end": r3(st.at(e))}})
    for item in project.get("audio") or []:
        if item.get("fixed") or item.get("captionId") == caption_id:
            continue
        s = float(item.get("start") or 0.0)
        e = s + audio_length(project, item)
        if item.get("captionId") in moved and _spoken_line(project, item):
            ops.append({"op": "audio.update", "id": item["id"], "patch": {"start": r3(s + moved[item["captionId"]])}})
        elif not _over(s, e, st):
            continue
        elif item.get("shotId") and file and _file_of(project, item.get("takeId")) == file:
            ops += _split(project, "audio", "audio", item, st, mute=True)
        elif s >= st.a - EPS:  # music or a recording starting on the stretch keeps its place in it
            ops.append({"op": "audio.update", "id": item["id"], "patch": {"start": r3(st.at(s))}})
    for item in project.get("overlays") or []:
        s = float(item.get("start") or 0.0)
        e = s + float(item.get("length") or 0.0)
        if not _over(s, e, st):
            continue
        video = ((project.get("media") or {}).get(item.get("mediaId")) or {}).get("kind") == "video"
        if video and not _is_still(project, item):
            ops += _split(project, "overlays", "overlay", item, st, mute=False)
        else:
            ops.append({"op": "overlay.update", "id": item["id"], "patch": _stretched(item, s, e, st)})
    for item in project.get("adjustments") or []:
        s = float(item.get("start") or 0.0)
        e = s + float(item.get("length") or 0.0)
        if _over(s, e, st):
            ops.append({"op": "adjust.update", "id": item["id"], "patch": _stretched(item, s, e, st)})
    return ops


def plan_ops(project: dict, cap: dict, duration: float, speaker: str | None = None) -> Plan:
    """The ops fitting the footage under `cap` to a new line `duration` seconds long (before the voice-over
    itself goes in), with the caption moved onto it."""
    reg = locate(project, cap)
    new_len = r3(max(duration, reg.base))
    speed = round((reg.src_out - reg.src_in) / new_len, 6)
    if speed < MIN_SPEED - 1e-9:
        raise AppError(f"新語音 {duration:.1f} 秒，比原本的 {reg.base:.1f} 秒長太多（畫面最多只能放慢到四分之一），"
                       "請縮短字幕文字或拉長字幕時間")
    shot_ops, shot_id = _shot_ops(project, reg, speed)
    st = Stretch(reg.start, reg.start + reg.length, new_len / reg.length)
    file = _file_of(project, reg.clip["take"]["id"])
    ops: list[dict] = [{"op": "linked", "ops": shot_ops}, *_fixups(project, cap["id"], st, file)]
    row = cap.get("track")
    later = [st.at(float(c["start"])) for c in project.get("captions") or []
             if c["id"] != cap["id"] and c.get("track") == row and float(c["start"]) > float(cap["start"]) + EPS]
    end = max(st.at(float(cap["end"])), min([reg.start + new_len, *later]))
    patch = {"start": reg.start, "end": r3(end), **({"speaker": speaker} if speaker else {})}
    ops.append({"op": "caption.update", "id": cap["id"], "patch": patch})
    return Plan(ops, shot_id, reg.start, new_len, r3(new_len - reg.length))


def sound_of(project: dict, reg: Region, caption_id: str) -> tuple[float, dict | None]:
    """The level and 壓縮器 the lecturer's sound plays with under the region, for the new line to match."""
    repair = _repair(project, caption_id) or {}
    shot = reg.clip["shot"]
    level, comp = float(shot.get("volume", 1.0)), shot.get("comp")
    if shot.get("audioDetached"):
        file = _file_of(project, reg.clip["take"]["id"])
        for item in project.get("audio") or []:
            s = float(item.get("start") or 0.0)
            if item.get("shotId") and _file_of(project, item.get("takeId")) == file \
                    and s <= reg.start + EPS < s + audio_length(project, item):
                level, comp = float(item.get("volume", 1.0)), item.get("comp")
                break
    if reg.refit or level <= 0:
        level = float(repair.get("level") or 1.0)
    return level, comp


# ---------------------------------------------------------------- the lecturer's voice
def voice_name(take: dict) -> str:
    label = take.get("label") or Path(take.get("file") or "").stem or "講師"
    return re.sub(r'[\\/:*?"<>|]', "", f"VC-{label}")[:60]


def reference_span(project: dict, cap: dict, file: str | None) -> tuple[float, float]:
    """(source second, seconds) of the lecturer speaking plainly on `file`, near the caption: a run of
    captions on one clip with short pauses, up to REF_MAX long; the caption being fixed, overlapping lines
    and lines already voiced by AI are never part of it."""
    clips = _clips(project)
    repaired = _repaired_shots(project)
    voiced = {a.get("captionId") for a in project.get("audio") or [] if a.get("captionId") and _spoken_line(project, a)}
    runs: list[list] = []
    cur: list | None = None
    prev_end = -math.inf
    for c in sorted(project.get("captions") or [], key=lambda c: float(c.get("start") or 0.0)):
        s, e = float(c.get("start") or 0.0), float(c.get("end") or 0.0)
        clip = _clip_at(clips, s + EPS)
        ok = (c["id"] != cap["id"] and c["id"] not in voiced and (c.get("text") or "").strip() and s >= prev_end - EPS
              and clip is not None and clip["source"] == "video" and clip["take"].get("hasAudio")
              and clip["shot"]["id"] not in repaired and not clip["shot"].get("disabled")
              and _file_of(project, clip["take"]["id"]) == file and e <= clip["start"] + clip["length"] + EPS)
        prev_end = max(prev_end, e)
        if ok and cur and cur[0] is clip and s - cur[2] < REF_GAP and e - cur[1] <= REF_MAX:
            cur[2] = e
            continue
        if cur:
            runs.append(cur)
        cur = [clip, s, e] if ok else None
    if cur:
        runs.append(cur)
    at = float(cap["start"])
    long = [r for r in runs if r[2] - r[1] >= REF_WANT]
    if long:
        clip, s, e = min(long, key=lambda r: abs((r[1] + r[2]) / 2 - at))
    else:
        if not runs or max(r[2] - r[1] for r in runs) < REF_MIN:
            raise AppError(f"找不到講師連續講話 {REF_MIN:.0f} 秒以上的片段可以擷取聲音（字幕之間停頓要短於 {REF_GAP} 秒）")
        clip, s, e = max(runs, key=lambda r: r[2] - r[1])
    s = max(clip["start"], s - REF_PAD)
    e = min(clip["start"] + clip["length"], e + REF_PAD)
    return r3(clip["in"] + (s - clip["start"]) * clip["speed"]), r3((e - s) * clip["speed"])


def _short(text: str) -> str:
    return text if len(text) <= 16 else text[:15] + "…"


class VoiceRepair:
    def __init__(self, store: ProjectStore, client, media: Callable[[], Media]):
        self._store = store
        self._client = client  # voice.Audio8Voice
        self._media = media

    def prepare(self, project: dict, caption_id: str, lane: str) -> dict:
        cap, text = caption_of(project, caption_id)
        locate(project, cap)  # says now why it cannot be done, not after the queue
        return {"title": f"修正語音：「{_short(text)}」", "lane": lane, "shotId": None,
                "payload": {"captionId": caption_id, "repair": True}}

    def _voice(self, ref: Path, name: str, tick: Callable[[str], None]) -> dict:
        """Audio8Voice's voice made from the lecturer's footage, imported the first time."""
        def find() -> dict | None:
            return next((v for v in self._client.voices() if v.get("name") == name or v.get("id") == f"user:{name}"),
                        None)
        voice = find()
        if voice is None:
            tick(f"匯入講師聲音到 Audio8Voice：{name}")
            try:
                voice = self._client.import_voice(ref, name)
            except AppError:
                voice = find()  # imported meanwhile (the name is taken): use that one
                if voice is None:
                    raise
        if not voice.get("prepared"):
            tick(f"Audio8Voice 轉錄參考音：{name}")
            self._client.prepare(voice["id"])
        return voice

    def execute(self, ctl: JobControl) -> dict:
        from .voice import BACKEND, _ticker, replace_ops, voice_char_times  # noqa: PLC0415 (voice.py imports this module)

        caption_id = ctl.payload["captionId"]
        project = self._store.get(ctl.pid)
        cap, text = caption_of(project, caption_id)
        reg = locate(project, cap)
        take = reg.clip["take"]
        file = _file_of(project, take["id"])
        level, comp = sound_of(project, reg, caption_id)
        name = voice_name(take)
        pdir = self._store.project_dir(ctl.pid)
        media = self._media()
        tick = _ticker(ctl)
        work = pdir / "media" / "cache" / f"job-{ctl.id}"
        work.mkdir(parents=True, exist_ok=True)
        try:
            at, seconds = reference_span(project, cap, file)
            ctl.progress(0.03, f"擷取講師原聲 {seconds:.1f} 秒")
            ref = work / "ref.wav"
            media.run(["-ss", f"{at:.3f}", "-t", f"{seconds:.3f}", "-i", str(pdir / file), "-vn", "-ac", "1",
                       "-ar", "44100", str(ref)])
            self._client.ensure(tick)
            voice = self._voice(ref, name, tick)
            ctl.check()
            member = lecturer_of(self._store.get(ctl.pid), voice["id"])
            speed = float((member or {}).get("speed") or 1.0)
            reading = repair_reading(member)
            ctl.progress(0.4, f"Audio8Voice 合成中：{_short(text)}")
            wav = self._client.synthesize(text, voice["id"], speed, reading)
            ctl.check()
            ctl.progress(0.8, "剪開畫面、加入音軌")
            out = work / "voice.wav"
            out.write_bytes(wav)
            mid = new_id("m")
            staged = stage_file(media, pdir, out, IMPORT_DIR, mid)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        try:
            return self._place(ctl, caption_id, text, voice, staged, mid, comp, level, take, speed, reading,
                               BACKEND, replace_ops, voice_char_times)
        except AppError:
            for key in ("file", "thumb", "strip", "wave"):
                if staged.get(key):
                    (pdir / staged[key]).unlink(missing_ok=True)
            raise

    def _place(self, ctl: JobControl, caption_id: str, text: str, voice: dict, staged: dict, mid: str,
               comp: dict | None, level: float, take: dict, speed: float, reading: dict, backend: str,
               replace_ops, char_times_of) -> dict:
        pdir = self._store.project_dir(ctl.pid)
        project = self._store.get(ctl.pid)  # as it is now: it may have changed during the synthesis
        cap, now_text = caption_of(project, caption_id)
        if now_text != text:
            raise AppError("字幕文字在生成期間改了，請再按一次修正語音", 409)
        cast_ops: list[dict] = []
        member = lecturer_of(project, voice["id"])
        if member is None:
            member = {"id": new_id("p"), "name": f"講師原聲（{take.get('label') or '講師'}）"[:40],
                      "voice": voice["id"], "voiceName": str(voice.get("name") or "")[:80], "speed": speed,
                      "volume": 1.0, **reading}
            cast_ops.append({"op": "cast.add", "item": member})
        elif _never_read(member) and reading == REPAIR_READING:
            # a member from before repairs read with one gets the reading this line was said with
            cast_ops.append({"op": "cast.update", "id": member["id"], "patch": dict(REPAIR_READING)})
        duration = float(staged.get("duration") or 0.0)
        reg = locate(project, cap)
        plan = plan_ops(project, cap, duration, member["id"])
        source = {"backend": backend, "captionId": caption_id, "castId": member["id"], "voice": member["voice"],
                  "voiceName": member.get("voiceName") or "", "text": text, "speed": speed, **reading,
                  **({"say": text} if (cap.get("say") or "").strip() else {}),
                  "repair": {"shot": plan.shot, "speed": reg.clip["speed"] if not reg.refit else
                             (_repair(project, caption_id) or {}).get("speed", 1.0), "level": round(level, 4)}}
        label = f"{member['name']}：{text}"[:120]
        item = {**new_media(staged, label, mid), "source": source}
        times = char_times_of(self._media(), pdir / staged["file"], text)
        if times is not None:
            item["charTimes"] = times
        clip = {"id": new_id("a"), "mediaId": mid, "name": label, "start": plan.start, "volume": round(level, 4),
                "captionId": caption_id, **({"comp": comp} if comp else {})}
        ops = [*replace_ops(project, caption_id), *cast_ops, *plan.ops, {"op": "media.add", "media": item},
               {"op": "audio.add", "item": clip}]
        self._store.apply(ctl.pid, ops, origin="job", undoable=True, label="修正語音")
        message = f"修正語音完成：{duration:.1f} 秒"
        if plan.added > 0.05:
            message += f"，畫面放慢延長 {plan.added:.1f} 秒"
        elif plan.added < -0.05:
            message += f"，畫面縮回 {-plan.added:.1f} 秒"
        else:
            message += "，畫面長度不變（原聲已靜音）"
        log.info("voice repair %s: %.2fs line, %+.2fs", caption_id, duration, plan.added)
        return {"mediaIds": [mid], "message": message}
