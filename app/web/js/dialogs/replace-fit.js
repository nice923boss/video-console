// Replace a shot's footage (ED-31): after the new video is picked, the shot either keeps its length on the timeline
// (the new video plays from its start for as long as the old footage did) or takes the whole new video, so its
// length follows the file. The old footage stays in the shot's takes.
import { html } from "../lib/h.js";
import { openModal, Modal } from "../components/overlay.js";
import { Button } from "../components/ui.js";

const CHOICES = [
  ["keep", "保留原長度", (secs) => `維持 ${secs} 秒，新影片從頭取用（不夠長就整段放入）`],
  ["full", "使用整段素材", () => "片段長度跟著新影片，後面的鏡頭跟著前後移"],
];

// name: the new file's name; length: the shot's length on the timeline now. Resolves to "keep", "full", or null
// when canceled.
export function pickReplaceFit(name, length) {
  const secs = length.toFixed(2);
  return openModal((close) => html`<${Modal} title="取代片段" width=${500} onClose=${() => close(null)}
      footer=${html`<span class="modal-foot-note dim">原本的畫面留在「版本」分頁，可以切回去</span>
        <${Button} onClick=${() => close(null)}>取消<//>`}>
    <p class="modal-text">用「${name}」取代這個鏡頭的畫面。</p>
    <div class="gain-choices fit-choices">
      ${CHOICES.map(([fit, label, hint], i) => html`<${Button} key=${fit} kind=${i ? "default" : "primary"}
          data-autofocus=${!i || undefined} onClick=${() => close(fit)}>
        <b>${label}</b><span class="gain-hint">${hint(secs)}</span>
      <//>`)}
    </div>
  <//>`);
}
