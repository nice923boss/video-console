"""Voice cleanup on audio clips and on the shots' own sound: the stems pass behind 降噪 / 去回音, and the overview
of a clip's channels."""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from ..sequence import build_sequence
from ..server import Request, Router
from ..util import AppError
from ..voiceclean import channel_levels, claim, ensure_stems, quiet_sample, shot_sound

if TYPE_CHECKING:
    from ..app import App


def register(router: Router, app: App) -> None:
    store = app.store

    def audio_item(pid: str, req: Request) -> tuple[dict, dict]:
        """The audio clip with the request's id, or the own sound of the sequence shot with that id."""
        project = store.get(pid)
        aid = req.json_object().get("id")
        item = next((a for a in project.get("audio") or [] if a.get("id") == aid), None)
        if item is None:
            clip = next((c for c in build_sequence(project) if c["shot"]["id"] == aid and c["source"] == "video"
                         and c["take"].get("hasAudio")), None)
            if clip is None:
                raise AppError("找不到這段音訊", 404)
            item = shot_sound(clip)
        return project, item

    @router.route("POST", "/api/projects/{pid}/voice-clean")
    def voice_clean(req: Request) -> dict:
        """{id}: the stems of the noise reduction / echo remover of an audio clip (or of a shot's own sound, by
        the shot's id), running the pass when none cover it as it is now: {"stems": {file, from, to} or None}.
        While the pass runs, "voice-clean" events {pid, id, progress (0 to 1)} tell how far it got. A newer
        request for the same id stops this one (499)."""
        pid = req.params["pid"]
        project, item = audio_item(pid, req)
        stale = claim(f"{pid}/{item['id']}")

        def progress(frac: float) -> None:
            if not stale():
                app.bus.publish("voice-clean", {"pid": pid, "id": item["id"], "progress": round(frac, 3)})

        stems = ensure_stems(app.media(), project, store.project_dir(pid), item, stale, progress)
        return {"stems": stems}

    @router.route("POST", "/api/projects/{pid}/voice-channels")
    def voice_channels(req: Request) -> dict:
        """{id}: levels of every channel of the file of an audio clip (or of a shot's own sound), over the clip
        (voiceclean.channel_levels). A newer request in the project stops this one (499)."""
        pid = req.params["pid"]
        project, item = audio_item(pid, req)
        return {"streams": channel_levels(app.media(), project, store.project_dir(pid), item, claim(f"{pid}/channels"))}

    @router.route("POST", "/api/projects/{pid}/noise-sample")
    def noise_sample(req: Request) -> dict:
        """{id, at}: the noise sample taken at source second `at` of an audio clip (or of a shot's own sound): the
        pause around it, up to a second, stopping short of the speech (voiceclean.fit_pause): {"sample": {from, to}}."""
        pid = req.params["pid"]
        project, item = audio_item(pid, req)
        at = req.json_object().get("at")
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
            raise AppError("播放頭位置格式不正確")
        return {"sample": quiet_sample(app.media(), project, store.project_dir(pid), item, float(at))}
