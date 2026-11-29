// Where W (縮短換頁停頓, components/tl-edit.js) may act: only on a course video's timeline, with the speaker's
// video under the playhead, a slide there and captions. Anywhere else the key does nothing, so a slip in another
// project changes nothing. The slide track is the selected upper clip's track, else one named 投影片 (the course
// SKILL's track, its clips may be a screen recording), else the top one with a picture under the playhead, as
// the server picks it (vc/slidegap.py). Returns the track id, or null when this is not a slide change.
import { clipIndexAt } from "./sequence.js";

export function slideGapLayer(project, clips, sel, t) {
  const clip = clips[clipIndexAt(clips, t)];
  if (!clip || t >= clip.start + clip.length || clip.source !== "video" || !(project.captions || []).length) return null;
  const covers = (o) => Number(o.start || 0) - 1e-3 <= t && t < Number(o.start || 0) + Number(o.length || 0.1) - 1e-3;
  const under = [...(project.layers || [])].reverse()
    .flatMap((x) => (project.overlays || []).filter((o) => o.layer === x.id && covers(o)).map((o) => [x, o]));
  const named = ([x]) => (x.name || "").includes("投影片");
  const still = ([, o]) => ((project.media || {})[o.mediaId] || {}).kind === "image";
  const chosen = sel && sel.type === "overlay" && (project.overlays || []).find((o) => o.id === sel.id);
  const hit = chosen ? under.find((u) => u[0].id === chosen.layer && (named(u) || still(u)))
    : under.find(named) || under.find(still);
  return hit ? hit[0].id : null;
}

