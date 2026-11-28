"""Green-screen presenters in front of the upper tracks (tracks.personAbove), as a weather presenter stands in front
of the map: the keyed person of every keyed shot shows above the chosen upper track, while the shot's backdrop stays
at the bottom of the picture. Wherever a clip with its 滿版 (full-frame) switch on plays on that track or on a shown
track under it, the person goes back behind the upper tracks, and comes back over them when that clip ends; hidden
tracks do not count. The preview mirrors it in app/web/js/lib/person-layer.js."""
from __future__ import annotations

from .framegrid import frame_at


def person_layer(project: dict) -> str | None:
    """The id of the upper track the keyed person shows above; None (under every upper track) when it is unset,
    names a track that was deleted, or the picture track is hidden (its person hides with it)."""
    tracks = project.get("tracks") or {}
    lid = tracks.get("personAbove")
    if not lid or tracks.get("videoHidden"):
        return None
    return lid if any(ly.get("id") == lid for ly in project.get("layers") or []) else None


def retreat_frames(project: dict, layer_id: str, total: float) -> list[tuple[int, int]]:
    """Merged [first, end) output frames where the person goes back behind the upper tracks: those of every 滿版 clip
    on layer_id or a shown track under it, cut at the end of the timeline."""
    fps = float(project["settings"]["fps"])
    media = project.get("media") or {}
    spans = []
    for layer in project.get("layers") or []:
        if not layer.get("hidden"):
            for item in project.get("overlays") or []:
                m = media.get(item.get("mediaId") or "")
                if (item.get("layer") != layer.get("id") or not item.get("full") or item.get("disabled")
                        or not m or m.get("kind") not in ("image", "video")):
                    continue
                start = float(item.get("start") or 0.0)
                a, b = frame_at(start, fps), frame_at(min(start + float(item.get("length") or 0.0), total), fps)
                if b > a:
                    spans.append((a, b))
        if layer.get("id") == layer_id:
            break
    merged: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def split_frames(first: int, end: int, retreats: list[tuple[int, int]]) -> tuple[list[tuple[int, int]],
                                                                             list[tuple[int, int]]]:
    """A clip's frames [first, end) as (above, behind): the ranges where its person shows over the upper tracks and
    those where it stays on the picture track."""
    above, behind = [], []
    at = first
    for a, b in retreats:
        a, b = max(a, first), min(b, end)
        if b <= a:
            continue
        if a > at:
            above.append((at, a))
        behind.append((a, b))
        at = b
    if end > at:
        above.append((at, end))
    return above, behind


def frames_on(ranges: list[tuple[int, int]], rate: float, offset: int = 0) -> str:
    """An ffmpeg timeline enable expression true on the output frames of ranges ([first, end)), on a clock that
    starts at frame offset, each bound halfway between two frames as framegrid.frame_bounds sets them."""
    return "+".join(f"gte(t,{(a - offset - 0.5) / rate:.4f})*lt(t,{(b - offset - 0.5) / rate:.4f})"
                    for a, b in ranges)


DIPS = ("fade_black", "fade_white")


def person_fades(clips: list[dict], frames: list[tuple[int, int]], i: int, rate: float) -> str:
    """Alpha fades (with a trailing comma) on clip i's person shown over the upper tracks, on its own clock: it fades
    in and out over the transitions it shares with its neighbours, while the picture track's xfade blends the
    backdrops below; over a dip to black or white only in the half where its clip shows. The preview fades it the
    same way (player-engine.js)."""
    out = []
    n = frames[i][1] - frames[i][0]
    if i > 0 and clips[i - 1]["transition"]["type"] != "cut":
        d = frames[i - 1][1] - frames[i][0]
        dip = clips[i - 1]["transition"]["type"] in DIPS
        if d > 0:
            out.append(f"fade=t=in:st={(d / 2 if dip else 0) / rate:.4f}:d={(d / 2 if dip else d) / rate:.4f}:alpha=1")
    if i + 1 < len(clips) and clips[i]["transition"]["type"] != "cut":
        d = frames[i][1] - frames[i + 1][0]
        dip = clips[i]["transition"]["type"] in DIPS
        if d > 0:
            out.append(f"fade=t=out:st={(n - d) / rate:.4f}:d={(d / 2 if dip else d) / rate:.4f}:alpha=1")
    return "".join(f"{f}," for f in out)
