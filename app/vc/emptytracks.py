"""Tracks with nothing on them go away on their own.

After an edit, every upper picture track (project["layers"]) with no clip and every extra caption row
(project["captionTracks"]) with no caption is deleted in the same undo step (store.apply), so a track whose
last clip was moved off, cut or deleted does not linger. Tracks the edit itself added or changed (layer.add,
layer.update, layer.move, captionTrack.add, captionTrack.update) stay: 新增軌道 makes an empty track for the next drop, and
hiding or renaming an empty track should not make it vanish. The fixed rows (畫面, 原聲, the first caption row)
are not in these lists; music tracks have no list of their own, they exist only while a clip names them.
"""

from __future__ import annotations

from typing import Any

_KEEP_OPS = {"layer.add": "layer", "layer.update": "id", "layer.move": "id", "captionTrack.add": "track",
             "captionTrack.update": "id"}


def _touched(ops: Any, out: set[str]) -> bool:
    """Collect the track ids the ops add or change; False when a project.replace makes pruning moot."""
    for op in ops if isinstance(ops, list) else []:
        if not isinstance(op, dict):
            continue
        name = op.get("op")
        if name == "project.replace":
            return False
        if name in ("batch", "linked"):
            if not _touched(op.get("ops"), out):
                return False
            continue
        key = _KEEP_OPS.get(name)
        if key:
            ref = op.get(key)
            tid = ref.get("id") if isinstance(ref, dict) else ref
            if isinstance(tid, str):
                out.add(tid)
    return True


def prune_ops(project: dict, ops: Any) -> list[dict]:
    """layer.delete / captionTrack.delete ops for the empty tracks of project (already edited by ops)."""
    keep: set[str] = set()
    if not _touched(ops, keep):
        return []
    used_layers = {o.get("layer") for o in project.get("overlays") or []}
    used_rows = {c.get("track") for c in project.get("captions") or []}
    out = [{"op": "layer.delete", "id": ly["id"]} for ly in project.get("layers") or []
           if ly.get("id") not in used_layers and ly.get("id") not in keep]
    out += [{"op": "captionTrack.delete", "id": t["id"]} for t in project.get("captionTracks") or []
            if t.get("id") not in used_rows and t.get("id") not in keep]
    return out
