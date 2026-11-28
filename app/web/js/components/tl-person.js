// 人物層級 on the 畫面 track header (tracks.personAbove, lib/person-layer.js): the upper track green-screen
// presenters show above, as a weather presenter stands in front of the map. Offered once a shot is keyed and an
// upper track exists; a 滿版 clip on that track or a shown one under it sends the person back while it plays.
import { html } from "../lib/h.js";
import { ops } from "../lib/actions.js";
import { openMenu } from "./overlay.js";
import { IconButton } from "./ui.js";

// layers: the upper tracks, bottom first; nameOf(layer): the name the timeline shows for it.
export function PersonLayerButton({ project, layers, nameOf }) {
  if (!layers.length || !(project.shots || []).some((s) => s.chroma && s.chroma.on)) return null;
  const tracks = project.tracks || {};
  const above = layers.find((l) => l.id === tracks.personAbove) || null;
  const set = (layer) => {
    if ((layer ? layer.id : null) === (above ? above.id : null)) return;
    ops([{ op: "project.update", patch: { tracks: { personAbove: layer ? layer.id : null } } }],
      { label: layer ? `去背人物移到${nameOf(layer)}之上` : "去背人物回到投影片下方" });
  };
  return html`<${IconButton} icon="presenter" size=${14} active=${!!above}
    title=${above ? `人物層級：${nameOf(above)}之上（點一下更改）` : "人物層級：投影片下方（點一下讓去背人物顯示在投影片之上）"}
    onClick=${(e) => openMenu(e, [
      { header: "去背人物顯示在" },
      ...[...layers].reverse().map((layer) => ({ label: `${nameOf(layer)}之上`, checked: above === layer,
        title: "這條或下方的軌道播放「滿版」片段時，人物暫時退到後面", onClick: () => set(layer) })),
      { label: "投影片下方（預設）", checked: !above, onClick: () => set(null) },
    ])} />`;
}
