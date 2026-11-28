// Green-screen presenters in front of the upper tracks (tracks.personAbove), as app/vc/personlayer.py puts them in
// the export: the keyed person of every keyed shot shows above the chosen upper track, its backdrop still at the
// bottom; while a clip with its 滿版 switch on plays on that track or a shown track under it, the person goes back
// behind the upper tracks. Pure, so tests run it in node.

const clamp01 = (v) => Math.min(1, Math.max(0, v));
const DIPS = ["fade_black", "fade_white"];

// The id of the upper track the keyed person shows above; null (under every upper track) when it is unset, names a
// track that was deleted, or the picture track is hidden.
export function personLayer(project) {
  const tracks = (project && project.tracks) || {};
  const id = tracks.personAbove;
  if (!id || tracks.videoHidden) return null;
  return (project.layers || []).some((l) => l.id === id) ? id : null;
}

// True while a 滿版 picture clip plays at timeline seconds t on track layerId or a shown track under it.
export function retreatsAt(project, layerId, t) {
  const media = project.media || {};
  for (const layer of project.layers || []) {
    if (!layer.hidden) {
      for (const item of project.overlays || []) {
        const m = media[item.mediaId || ""];
        if (item.layer !== layer.id || !item.full || item.disabled || !m || !["image", "video"].includes(m.kind)) continue;
        const start = Number(item.start || 0);
        if (t >= start && t < start + Number(item.length || 0)) return true;
      }
    }
    if (layer.id === layerId) break;
  }
  return false;
}

// Opacity of clip i's person over the upper tracks at timeline seconds t: it fades in and out over the transitions
// it shares with its neighbours (lib/sequence.js clips), over a dip to black or white only in the half where its
// clip shows, as person_fades does in the export.
export function personFade(clips, i, t) {
  const clip = clips[i];
  const local = t - clip.start;
  let a = 1;
  const before = i > 0 ? clips[i - 1].transition : null;
  if (before && before.type !== "cut" && before.duration > 0) {
    const d = before.duration;
    a = DIPS.includes(before.type) ? clamp01((local - d / 2) / (d / 2)) : clamp01(local / d);
  }
  const after = i + 1 < clips.length ? clip.transition : null;
  if (after && after.type !== "cut" && after.duration > 0) {
    const d = after.duration;
    const into = local - (clip.length - d);
    a = Math.min(a, 1 - clamp01(into / (DIPS.includes(after.type) ? d / 2 : d)));
  }
  return a;
}
