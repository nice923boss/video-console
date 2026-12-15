"""AI voice-over through Audio8Voice (local) or VoAI (cloud), and the "voice" job that speaks one caption.

A caption names a speaker (a cast member: name, engine, voice, speed, volume; a VoAI member also has
a style and a model version, an Audio8Voice member may set its reading: temperature, sentence pause,
clause pause, pitch, treble, loudness). The job asks the member's engine for the line, stages the WAV as project media and puts it
on the audio track at the caption's start, replacing the caption's previous voice-over. What is said is
the caption's "say" (念法: punctuation, readings of names) when it has one, else its text.

A voice job with {"captionId": first, "through": last} speaks the captions from first to last (one
caption track, in time order) as one line, so the voice keeps its flow across them (AU-16): the clip
starts at the first caption and carries the captions' ids in its media source; each caption after the
first moves to where the voice reaches its words. Voicing any caption of such a span again voices the
whole span. Audio8Voice jobs share the "comfy" lane so they never run on the GPU at the same time as a
ComfyUI render; VoAI jobs run on a cloud lane of their own.

A voice job with payload {"prepare": voice} speaks nothing: it has Audio8Voice transcribe and encode
that voice's reference clip now (Whisper on the GPU, hence the same lane), so the voice's first line
does not hold the queue for it.

Every Audio8Voice job first makes sure the engine is up (Audio8Voice.ensure): when nothing answers on
this machine's default port, VC starts Audio8Voice from its folder and waits for the model to load.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from . import net
from .chartimes import char_times
from .jobs import JobControl
from .media import NO_WINDOW, Media
from .paths import ROOT_DIR
from .secrets import SecretStore
from .settings import SettingsStore
from .store import ProjectStore
from .takes import IMPORT_DIR, new_media, stage_file
from .util import AppError, new_id
from .voicefix import VoiceRepair, is_repair

log = logging.getLogger("vc.voice")

BACKEND = "audio8voice"
LANE = "comfy"
LIST_TIMEOUT = 15
SYNTH_TIMEOUT = 600  # the first line of an unprepared voice also transcribes its reference clip
PREPARE_TIMEOUT = 1800  # about 30 s on an idle GPU; 180 s and 600 s measured while ComfyUI held the GPU
A8V_PORT = 18301  # Audio8Voice's fixed API port; VC only starts it for this address on this machine
A8V_EXE = "pythonw_audio8voice.exe"
A8V_SCRIPT = "launcher.py"
LAUNCH_WAIT = 300  # seconds for the model to load after a start (about 20 s measured)
CONNECT_WAIT = 90  # seconds for its API to answer at all once the process runs
LAUNCH_POLL = 2.0

VOAI_BACKEND = "voai"
VOAI_LANE = "provider:voai"
VOAI_URL = "https://connect.voai.ai"
VOAI_KEY = "voai.api_key"
VOAI_TIMEOUT = 120
VOAI_SPEED = (0.5, 1.5)
VOAI_RETRIES = 3  # 529 means too many requests at once: back off and retry
READING = ("temperature", "pause", "comma", "pitch", "treble", "loudness")  # an Audio8Voice member's reading, sent as is
SPAN_MAX = 40  # captions in one span
SPAN_CHARS = 1000  # characters said in one span
SPACES = re.compile(r"[ \u3000]+")
CJK = "\u3400-\u9fff\uf900-\ufaff"
PHRASE_GAP = re.compile(rf"(?<=[{CJK}])[ \u3000]+(?=[{CJK}])")  # a space between two hanzi parts two phrases
STOPS = "，。！？、；：,.!?;:…"  # a piece ending in one of these (closing quotes after it aside) needs no comma
CLOSERS = "」』）)】》\"”’"
VOAI_BACKOFF = 2.0  # seconds before the first retry, doubling after
VOAI_GAIN = 10 ** (6 / 20)  # VoAI lines come back quiet, so they go on the track 6 dB up
SPEAKER_TTL = 600  # the speaker list changes with the contract, not between two lines


class Audio8Voice:
    """Client for Audio8Voice's local HTTP API."""

    def __init__(self, settings: SettingsStore):
        self._settings = settings

    def url(self) -> str:
        return self._settings.section("voice")["url"]

    def _get(self, path: str, base: str | None = None) -> Any:
        base = base or self.url()
        try:
            return net.get_json(base + path, timeout=LIST_TIMEOUT)
        except net.HttpError as exc:
            raise _explain(exc, base) from None

    def health(self, base: str | None = None) -> dict:
        return self._get("/health", base)

    def status(self) -> dict:
        url = self.url()
        try:
            return {"online": True, "url": url, **self.health()}
        except AppError as exc:
            return {"online": False, "url": url, "error": exc.message, "launchable": self.launchable(url) is not None}

    def start(self) -> bool:
        """Start Audio8Voice without waiting for it; False when it already runs or VC cannot start it."""
        folder = self.launchable()
        if folder is None or _health(self.url()) is not None or _running():
            return False
        _launch(folder)
        log.info("started Audio8Voice from %s", folder)
        return True

    def voices(self) -> list[dict]:
        return self._get("/voices")

    def presets(self) -> list[dict]:
        return self._get("/presets")

    def synthesize(self, text: str, voice: str, speed: float, reading: dict | None = None) -> bytes:
        """reading: temperature / pause / comma / pitch / treble / loudness (an Audio8Voice without one ignores it)."""
        base = self.url()
        body = {"text": text, "voice": voice, "speed": speed, **(reading or {})}
        try:
            resp = net.request("POST", base + "/synthesize", json_body=body,
                               timeout=SYNTH_TIMEOUT, max_bytes=200 * 1024 * 1024)
        except net.HttpError as exc:
            raise _explain(exc, base) from None
        if not resp.body.startswith(b"RIFF"):
            raise AppError("Audio8Voice 回傳的不是 WAV 音檔", 502)
        return resp.body

    def prepare(self, voice: str) -> dict:
        base = self.url()
        try:
            return net.post_json(base + "/prepare", {"voice": voice}, timeout=PREPARE_TIMEOUT)
        except net.HttpError as exc:
            raise _explain(exc, base) from None

    def folder(self) -> Path:
        configured = self._settings.section("voice").get("folder") or ""
        return Path(configured) if configured else ROOT_DIR.parent / "Audio8Voice"

    def launchable(self, base: str | None = None) -> Path | None:
        """Audio8Voice's folder when VC can start it: the address is this machine's default port and the
        folder has its launcher; None otherwise (another computer or port: the user starts it there)."""
        parts = urlsplit(base or self.url())
        try:
            port = parts.port
        except ValueError:
            return None
        if parts.hostname not in ("127.0.0.1", "localhost") or port != A8V_PORT:
            return None
        folder = self.folder()
        return folder if (folder / A8V_EXE).is_file() and (folder / A8V_SCRIPT).is_file() else None

    def ensure(self, tick: Callable[[str], None]) -> None:
        """Make sure Audio8Voice answers with its model loaded, starting it when nothing listens and VC knows
        where it is. tick(message) reports progress and raises to cancel the wait."""
        base = self.url()
        state = _health(base)
        if state is None:
            folder = self.launchable(base)
            if folder is None:
                raise AppError(f"連不到 Audio8Voice（{base}），請先啟動 Audio8Voice", 502)
            if _running():
                tick("Audio8Voice 已開啟，等它的服務回應")
            else:
                tick("Audio8Voice 沒有開啟，正在啟動")
                _launch(folder)
                log.info("started Audio8Voice from %s", folder)
        started = time.monotonic()
        while state is None or state.get("ready") is False:
            status = str((state or {}).get("status") or "")
            if status.startswith("載入失敗"):
                raise AppError(f"Audio8Voice 模型{status}", 502)
            waited = time.monotonic() - started
            if state is None and waited > CONNECT_WAIT:
                raise AppError(f"Audio8Voice 已在執行，但 {base} 等了 {CONNECT_WAIT} 秒都沒有回應，"
                               "請從系統匣結束 Audio8Voice 後再試", 504)
            if waited > LAUNCH_WAIT:
                raise AppError(f"Audio8Voice 等了 {LAUNCH_WAIT // 60} 分鐘還沒載入完成（{status}），請稍後再試", 504)
            tick(f"等待 Audio8Voice 載入模型：{status or '啟動中'}")
            time.sleep(LAUNCH_POLL)
            state = _health(base)

    def import_voice(self, path: Path, name: str, replace: bool = False) -> dict:
        """Add an audio file to Audio8Voice's own voices ({id, name, group, prepared})."""
        base = self.url()
        try:
            return net.post_json(base + "/import", {"path": str(path), "name": name, "replace": replace},
                                 timeout=LIST_TIMEOUT * 4)
        except net.HttpError as exc:
            if exc.code in (404, 405) and net.upstream_message(exc.body) in ("Not Found", "Method Not Allowed", ""):
                raise AppError("這版 Audio8Voice 還不能匯入聲音，請更新並重新啟動 Audio8Voice", 502) from None
            raise _explain(exc, base) from None


def _health(base: str) -> dict | None:
    """Audio8Voice's /health, None when nothing answers; an answer that is not a health report (an old
    version, a busy GPU) counts as ready, so the request itself says what is wrong."""
    try:
        state = net.get_json(base + "/health", timeout=LIST_TIMEOUT)
    except net.HttpError as exc:
        if exc.code == 0 and not exc.message.startswith("連線逾時"):
            return None
        return {}
    return state if isinstance(state, dict) else {}


def _running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {A8V_EXE}", "/NH"], capture_output=True,
                             timeout=15, creationflags=NO_WINDOW).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("tasklist failed: %s", exc)
        return False
    return A8V_EXE.lower() in out.lower()


def _launch(folder: Path) -> None:
    """Start Audio8Voice as start.bat does: its renamed pythonw with launcher.py, detached from VC's
    standard handles (ShellExecute), so it keeps running after VC exits."""
    try:
        os.startfile(str(folder / A8V_EXE), arguments=f'"{folder / A8V_SCRIPT}"', cwd=str(folder))
    except OSError as exc:
        raise AppError(f"無法啟動 Audio8Voice（{folder}）：{exc}", 502) from None


def _explain(exc: net.HttpError, base: str) -> AppError:
    if exc.code == 0 and exc.message.startswith("連線逾時"):
        return AppError(f"Audio8Voice（{base}）太久沒有回應，顯示卡可能正被 ComfyUI 等其他程式佔用，請稍後再試", 504)
    if exc.code == 0:
        return AppError(f"連不到 Audio8Voice（{base}），請先啟動 Audio8Voice", 502)
    return AppError(f"Audio8Voice：{net.upstream_message(exc.body) or exc.message}", 502)


class VoAI:
    """Client for the VoAI cloud TTS (https://connect.voai.ai/docs/). The API key never leaves this side."""

    def __init__(self, secrets: SecretStore):
        self._secrets = secrets
        self._lock = threading.Lock()
        self._cache: tuple[float, str, list[dict]] | None = None  # (fetched at, key used, models)

    def configured(self) -> bool:
        return bool(self._secrets.get(VOAI_KEY))

    def _key(self) -> str:
        key = self._secrets.get(VOAI_KEY)
        if not key:
            raise AppError("還沒有設定 VoAI API 金鑰，請到「引擎 › 配音」貼上金鑰")
        return key

    def models(self, refresh: bool = False) -> list[dict]:
        """[{version, remark, speakers: [{name, styles, gender, age, category}]}], cached for SPEAKER_TTL."""
        key = self._key()
        with self._lock:
            cached = self._cache
        if cached and not refresh and cached[1] == key and time.monotonic() - cached[0] < SPEAKER_TTL:
            return cached[2]
        try:
            data = net.get_json(VOAI_URL + "/TTS/GetSpeaker", headers={"x-api-key": key}, timeout=LIST_TIMEOUT)
        except net.HttpError as exc:
            raise _explain_voai(exc) from None
        models = [{"version": m["info"]["version"], "remark": m["info"].get("remark") or "",
                   "speakers": [{k: s.get(k) for k in ("name", "styles", "gender", "age", "category")}
                                for s in m.get("speakers") or []]}
                  for m in data["data"]["models"]]
        with self._lock:
            self._cache = (time.monotonic(), key, models)
        return models

    def status(self, refresh: bool = False) -> dict:
        if not self.configured():
            return {"configured": False, "online": False, "error": "", "models": []}
        try:
            return {"configured": True, "online": True, "error": "", "models": self.models(refresh)}
        except AppError as exc:
            return {"configured": True, "online": False, "error": exc.message, "models": []}

    def synthesize(self, text: str, speaker: str, style: str, model: str, speed: float) -> tuple[bytes, str]:
        """(WAV bytes, points this line used)."""
        body = {"version": model, "text": text, "speaker": speaker, "style": style,
                "speed": min(max(speed, VOAI_SPEED[0]), VOAI_SPEED[1])}
        headers = {"x-api-key": self._key(), "x-output-format": "wav"}
        for attempt in range(VOAI_RETRIES):
            try:
                resp = net.request("POST", VOAI_URL + "/TTS/Speech", json_body=body, headers=headers,
                                   timeout=VOAI_TIMEOUT, max_bytes=200 * 1024 * 1024)
                break
            except net.HttpError as exc:
                if exc.code != 529 or attempt == VOAI_RETRIES - 1:
                    raise _explain_voai(exc) from None
                time.sleep(VOAI_BACKOFF * 2 ** attempt)
        if not resp.body.startswith(b"RIFF"):
            raise AppError("VoAI 回傳的不是 WAV 音檔", 502)
        return resp.body, resp.headers.get("x-used-quota", "")


def _explain_voai(exc: net.HttpError) -> AppError:
    if exc.code == 0:
        return AppError(f"連不到 VoAI 雲端：{exc.message}", 502)
    if exc.code == 401:
        return AppError("VoAI 金鑰無效或已失效，請到「引擎 › 配音」重新貼上金鑰", 502)
    if exc.code == 529:
        return AppError("VoAI 同時進行中的請求太多，請稍後再試", 503)
    return AppError(f"VoAI：{net.upstream_message(exc.body) or exc.message}", 502)


def is_voai(member: dict) -> bool:
    return member.get("engine") == VOAI_BACKEND


def said(cap: dict) -> str:
    """What the voice says for one caption: its say (念法) when set, else its text."""
    return (cap.get("say") or "").strip() or (cap.get("text") or "").strip()


def span_piece(cap: dict) -> str:
    """A caption's words inside a span: a space between two hanzi parts phrases and is read as a comma; the
    spacing around latin words and digits (最後是 Claude 篇, 大約 20 秒) stays a space."""
    say = (cap.get("say") or "").strip()
    return say or SPACES.sub(" ", PHRASE_GAP.sub("，", (cap.get("text") or "").strip()))


def ends_phrase(text: str) -> bool:
    """Whether text ends in punctuation (closing quotes after it aside): 「拆圖層」 does not, 好吃。」 does."""
    bare = text.rstrip(CLOSERS)
    return not bare or bare[-1] in STOPS


def join_pieces(pieces: list[str], as_written: list[bool] | None = None) -> tuple[str, list[int]]:
    """The span's text, a comma between pieces that end without punctuation, and where each piece starts.
    A piece marked as_written (a caption's 念法) gets no comma after it: a 念法 ending without punctuation runs
    on into the next caption's words (Peel Studio 的每一個按鈕 / 都有對應的 A P I)."""
    text, starts, run_on = "", [], False
    for i, piece in enumerate(pieces):
        if text and piece and not run_on and not ends_phrase(text):
            text += "，"
        starts.append(len(text))
        text += piece
        if piece:
            run_on = bool(as_written and as_written[i])
    return text, starts


def span_line(caps: list[dict]) -> tuple[str, list[int]]:
    """What a span of captions says, and where each caption's piece starts in it."""
    return join_pieces([span_piece(c) for c in caps], [bool((c.get("say") or "").strip()) for c in caps])


def own_span(cap: dict) -> tuple[int, int | None]:
    """Where a caption's own words begin and end in its 念法. A 念法 may lead in or go on with words the caption
    does not show (a title card read aloud), and the caption should show only while its own words are said:
    (where they begin, where the words after them begin, or None when nothing follows). (0, None) without a 念法
    or when its words cannot be found there (a 念法 that only changes how they are read)."""
    say = (cap.get("say") or "").strip()
    keep = [i for i, ch in enumerate(say) if ch.isalnum()]
    hay = "".join(say[i].lower() for i in keep)
    own = "".join(ch.lower() for ch in cap.get("text") or "" if ch.isalnum())
    size = min(4, len(own))
    tries = range(min(4, len(own) - size + 1))  # the first or last words may be read differently (20 → 二十)
    if not say or size < 2:
        return 0, None
    head = next(((at, w) for w in tries if (at := hay.find(own[w: w + size])) >= 0), None)
    if head is None:
        return 0, None
    first = max(0, head[0] - head[1])
    tail = next((at + size + w for w in tries if (at := hay.find(own[len(own) - w - size: len(own) - w], first)) >= 0),
                None)
    return keep[first], keep[tail] if tail is not None and tail < len(keep) else None


def time_at(times: list[float | None] | None, offset: int, length: int, duration: float) -> float:
    """When the voice says the character at offset: its char time, or by character count without one."""
    t = times[offset] if times and offset < len(times) and times[offset] is not None else None
    return float(t) if t is not None else duration * offset / max(1, length)


def span_ids(project: dict, caption_id: str) -> list[str] | None:
    """The captions of the span voice-over (AU-16) that covers caption_id, if one does."""
    for clip in project.get("audio") or []:
        source = ((project.get("media") or {}).get(clip.get("mediaId")) or {}).get("source") or {}
        if caption_id in (source.get("captionIds") or []):
            return list(source["captionIds"])
    return None


def voice_span(project: dict, first: str, last: str) -> list[dict]:
    """Captions from first to last (either order) on first's caption track, in time order."""
    caps = project.get("captions") or []
    head = next((c for c in caps if c.get("id") == first), None)
    tail = next((c for c in caps if c.get("id") == last), None)
    if head is None or tail is None:
        raise AppError("找不到這句字幕", 404)
    track = head.get("track") or ""
    if (tail.get("track") or "") != track:
        raise AppError("連成一段配音的字幕要在同一條字幕軌")
    row = sorted((c for c in caps if (c.get("track") or "") == track), key=lambda c: (float(c["start"]), c["id"]))
    i, j = sorted((row.index(head), row.index(tail)))
    span = row[i: j + 1]
    if len(span) > SPAN_MAX:
        raise AppError(f"一段配音最多 {SPAN_MAX} 句字幕，這段有 {len(span)} 句")
    return span


def voice_line(project: dict, caption_id: str, through: str | None = None) -> tuple[list[dict], dict, str]:
    """(captions, cast member, text) for a line that is ready to be voiced; raises why it is not. through: the
    last caption of a span; without it a caption inside an earlier span voices that whole span again."""
    if through is None and (ids := span_ids(project, caption_id)):
        alive = [c for c in project.get("captions") or [] if c.get("id") in ids]
        if len(alive) > 1:
            alive.sort(key=lambda c: float(c["start"]))
            caption_id, through = alive[0]["id"], alive[-1]["id"]
    caps = voice_span(project, caption_id, through or caption_id)
    if len(caps) == 1:
        text = said(caps[0])
    else:
        text, _ = span_line(caps)
        if len(text) > SPAN_CHARS:
            raise AppError(f"一段配音最多 {SPAN_CHARS} 字，這段有 {len(text)} 字")
    if not text:
        raise AppError("這句字幕沒有文字可以配音")
    speaker = next((c.get("speaker") for c in caps if c.get("speaker")), None)  # captions without one join in
    if any(c.get("speaker") not in (None, "", speaker) for c in caps):
        raise AppError("連成一段配音的字幕要是同一個人物")
    member = next((m for m in project.get("cast") or [] if m.get("id") == speaker), None)
    if member is None:
        raise AppError("請先替這句字幕指定人物")
    if not member.get("voice") or (is_voai(member) and not (member.get("style") and member.get("model"))):
        raise AppError(f"人物「{member.get('name') or '未命名'}」還沒有設定配音聲音，請到人物表選擇")
    return caps, member, text


def span_times(project: dict, caps: list[dict], start: float, duration: float,
               times: list[float | None] | None) -> list[dict]:
    """caption.update ops moving each caption after the first of a span to where the voice (starting at start)
    says its own first word (the char times, or by character count without them) and ending every caption where
    the next one starts, or where the words its 念法 adds after its own begin; the last ends with the voice, but
    never past the next caption after the span."""
    text, starts = span_line(caps)
    spans = [own_span(c) for c in caps]
    at = [round(start + time_at(times, offset + own[0], len(text), duration), 3) for own, offset in zip(spans, starts)]
    stop = [None if own[1] is None else round(start + time_at(times, offset + own[1], len(text), duration), 3)
            for own, offset in zip(spans, starts)]
    at[0] = round(float(caps[0]["start"]), 3)
    for k in range(1, len(at)):
        at[k] = max(at[k], at[k - 1] + 0.1)
    span = {c["id"] for c in caps}
    track = caps[0].get("track") or ""
    later = [float(c["start"]) for c in project["captions"] if c["id"] not in span
             and (c.get("track") or "") == track and float(c["start"]) > float(caps[-1]["start"])]
    last_end = round(max(at[-1] + 0.1, min([start + duration, *later])), 3)
    if stop[-1] is not None:
        last_end = round(max(at[-1] + 0.1, min([stop[-1], *later])), 3)
    ops = []
    for k, cap in enumerate(caps):
        end = at[k + 1] if k + 1 < len(caps) else last_end
        if stop[k] is not None and k + 1 < len(caps):
            end = round(max(at[k] + 0.1, min(end, stop[k])), 3)
        patch = {"start": at[k], "end": end}
        patch = {key: v for key, v in patch.items() if abs(float(cap[key]) - v) > 1e-3}
        if patch:
            ops.append({"op": "caption.update", "id": cap["id"], "patch": patch})
    return ops


def voice_end(project: dict, cap: dict, duration: float) -> float:
    """Where a caption should end to cover its voice-over (AU-12): the voice's end, but never past the start of
    the next caption, so lines do not pile up; a caption already long enough keeps its end."""
    start, end = float(cap["start"]), float(cap["end"])
    later = [float(c["start"]) for c in project["captions"] if c["id"] != cap["id"] and float(c["start"]) >= start]
    return round(max(end, min([start + duration, *later])), 3)


def voice_char_times(media: Media, path: Path, text: str) -> list[float | None] | None:
    """Each character's start (seconds into the voice file) for karaoke captions (CP-13); None when the file
    cannot be read, so the backfill tries again later instead of the line losing its voice-over."""
    try:
        return char_times(path, text, media.pcm16)
    except (AppError, OSError, ValueError) as exc:
        log.warning("逐字時間分析失敗 %s：%s", path.name, exc)
        return None


def replace_ops(project: dict, caption_id: str) -> list[dict]:
    """Ops removing a caption's earlier voice-over: its clips go, and generated media nothing else plays moves
    to the project trash (AU-14), where the library can put it back until the trash is emptied."""
    ops: list[dict] = []
    old = [c for c in project["audio"] if c.get("captionId") == caption_id or caption_id in (
        ((project["media"].get(c.get("mediaId")) or {}).get("source") or {}).get("captionIds") or [])]
    for clip in old:
        ops.append({"op": "audio.delete", "id": clip["id"]})
        media = project["media"].get(clip.get("mediaId")) or {}
        shared = any(c.get("mediaId") == media.get("id") and c not in old for c in project["audio"])
        if (media.get("source") or {}).get("backend") in (BACKEND, VOAI_BACKEND) and not shared:
            ops.append({"op": "media.update", "id": media["id"], "patch": {"trashed": True}})
    return ops


class VoiceJobs:
    def __init__(self, store: ProjectStore, client: Audio8Voice, media: Callable[[], Media], cloud: VoAI):
        self._store = store
        self._client = client
        self._media = media
        self._cloud = cloud
        self._repair = VoiceRepair(store, client, media)

    def prepare(self, project: dict, payload: dict) -> dict:
        voice = str(payload.get("prepare") or "")
        if voice:
            name = str(payload.get("name") or voice)[:80]
            return {"title": f"準備聲音：{name}", "lane": LANE, "shotId": None,
                    "payload": {"prepare": voice, "name": name}}
        caption_id = str(payload.get("captionId") or "")
        if payload.get("repair") or is_repair(project, caption_id):
            return self._repair.prepare(project, caption_id, LANE)
        through = str(payload.get("through") or "") or None
        caps, member, text = voice_line(project, caption_id, through)
        if is_voai(member) and not self._cloud.configured():
            raise AppError("還沒有設定 VoAI API 金鑰，請到「引擎 › 配音」貼上金鑰")
        short = text if len(text) <= 16 else text[:15] + "…"
        span = {"captionId": caps[0]["id"], "through": caps[-1]["id"]} if len(caps) > 1 else {"captionId": caps[0]["id"]}
        count = f"（{len(caps)} 句）" if len(caps) > 1 else ""
        return {"title": f"配音：{member.get('name') or '未命名'}「{short}」{count}",
                "lane": VOAI_LANE if is_voai(member) else LANE, "shotId": None, "payload": span}

    def execute(self, ctl: JobControl) -> dict:
        if ctl.payload.get("prepare"):
            return self._prepare_voice(ctl)
        if ctl.payload.get("repair"):
            return self._repair.execute(ctl)
        # read the captions again: their text or speaker may have changed while the job was queued
        caps, member, text = voice_line(self._store.get(ctl.pid), ctl.payload["captionId"], ctl.payload.get("through"))
        caption_id = caps[0]["id"]
        ids = [c["id"] for c in caps]
        speed = float(member.get("speed") or 1.0)
        source = {"backend": BACKEND, "captionId": caption_id, "castId": member["id"], "voice": member["voice"],
                  "voiceName": member.get("voiceName") or "", "text": text, "speed": speed}
        if len(caps) > 1:
            source.update(captionIds=ids, texts=[(c.get("text") or "").strip() for c in caps],
                          says=[(c.get("say") or "").strip() for c in caps])
        elif (caps[0].get("say") or "").strip():
            source["say"] = text
        reading = {k: member[k] for k in READING if not is_voai(member) and member.get(k) is not None}
        source.update(reading)
        quota = ""
        if is_voai(member):
            ctl.progress(0.1, f"VoAI 雲端合成中：{member.get('name')}")
            wav, quota = self._cloud.synthesize(text, member["voice"], member["style"], member["model"], speed)
            source.update(backend=VOAI_BACKEND, style=member["style"], model=member["model"])
        else:
            self._client.ensure(_ticker(ctl))
            ctl.progress(0.1, f"Audio8Voice 合成中：{member.get('name')}")
            wav = self._client.synthesize(text, member["voice"], speed, reading)
        ctl.check()
        ctl.progress(0.8, "加入音軌")
        pdir = self._store.project_dir(ctl.pid)
        work = pdir / "media" / "cache" / f"job-{ctl.id}"
        work.mkdir(parents=True, exist_ok=True)
        try:
            src = work / "voice.wav"
            src.write_bytes(wav)
            mid = new_id("m")
            staged = stage_file(self._media(), pdir, src, IMPORT_DIR, mid)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        name = f"{member.get('name') or '配音'}：{text}"[:120]
        if len(caps) > 1:
            name = f"{member.get('name') or '配音'}（{len(caps)} 句）：{text}"[:120]
        item = {**new_media(staged, name, mid), "source": source}
        times = voice_char_times(self._media(), pdir / staged["file"], text)
        if times is not None:
            item["charTimes"] = times
        project = self._store.get(ctl.pid)
        now = {c["id"]: c for c in project["captions"]}
        if any(i not in now for i in ids):
            raise AppError("字幕在配音期間被刪除了，配音沒有加入音軌", 410)
        volume = float(member.get("volume", 1.0))
        if is_voai(member):
            volume = min(4.0, volume * VOAI_GAIN)
        cap = now[caption_id]  # its times as they are now
        duration = float(staged.get("duration") or 0.0)
        # a 念法 leading in with words the caption does not show starts the voice that much earlier
        own = own_span(cap)  # a span's first caption starts the span's text
        lead = time_at(times, own[0], len(text), duration) if own[0] else 0.0
        begin = round(max(0.0, float(cap["start"]) - lead), 3)
        old: list[dict] = []
        for i in ids:
            old += [op for op in replace_ops(project, i) if op not in old]
        ops = [*old, {"op": "media.add", "media": item},
               {"op": "audio.add", "item": {"id": new_id("a"), "mediaId": mid, "name": name, "start": begin,
                                            "volume": round(volume, 4), "captionId": caption_id}}]
        if len(caps) > 1:
            moved = span_times(project, [now[i] for i in ids], begin, duration, times)
            ops += moved
            last = now[ids[-1]]
            end = next((float(op["patch"].get("end", last["end"])) for op in moved if op["id"] == ids[-1]),
                       float(last["end"]))
            over = begin + duration - end
            message = f"配音完成：{len(caps)} 句連成一段，{duration:.1f} 秒，字幕時間跟著配音調整 {len(moved)} 句"
        else:
            said_until = duration if own[1] is None else time_at(times, own[1], len(text), duration)
            end = voice_end(project, cap, begin + said_until - float(cap["start"]))
            if end > float(cap["end"]) + 1e-3:
                ops.append({"op": "caption.update", "id": caption_id, "patch": {"end": end}})
            over = begin + duration - end
            message = f"配音完成：{duration:.1f} 秒"
            if end > float(cap["end"]) + 0.05:
                message += f"，字幕延長 {end - float(cap['end']):.1f} 秒"
        self._store.apply(ctl.pid, ops, origin="job", undoable=False)
        if over > 0.3:
            message += f"，比字幕長 {over:.1f} 秒（下一句字幕擋住）"
        if quota:
            message += f"，VoAI 扣 {quota} 點"
        return {"mediaIds": [mid], "message": message}

    def _prepare_voice(self, ctl: JobControl) -> dict:
        name = ctl.payload["name"]
        self._client.ensure(_ticker(ctl))
        ctl.progress(0.1, f"Audio8Voice 轉錄參考音：{name}")
        done = self._client.prepare(ctl.payload["prepare"])
        return {"mediaIds": [], "message": f"聲音已準備好：{name}（{float(done.get('sec') or 0):.0f} 秒）"}


def _ticker(ctl: JobControl) -> Callable[[str], None]:
    def tick(message: str) -> None:
        ctl.check()
        ctl.progress(0.05, message)
    return tick
