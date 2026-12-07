// Animated name card (vc/namecard_job.py): a unit band over a name band, left/right aligned with the same width,
// the title after the name. Type the words, pick the five colours, and a "namecard" job draws it into a
// transparent WebM on the top picture track at the playhead. Opened with a media item that has `namecard`, it
// draws that card again with the new words or colours and swaps the clip's file (one undo step).
import { html, useState, useEffect, useRef } from "../lib/h.js";
import { getState, useStore } from "../lib/store.js";
import { clock } from "../lib/clock.js";
import { fmtTime } from "../lib/format.js";
import { submitJob } from "../lib/jobs-actions.js";
import { drawNameCard, NAMECARD_DEFAULTS, NAMECARD_COLORS, NAMECARD_MAX } from "../lib/namecard.js";
import { openModal, Modal } from "../components/overlay.js";
import { Button, Field, TextInput, NumberInput } from "../components/ui.js";
import { toast } from "../components/toast.js";

const Swatch = ({ value, label, onChange }) => html`<label class="route-color cs-color" style=${`--route:${value}`} title=${label}>
  <input type="color" value=${value} onInput=${(e) => onChange(e.currentTarget.value.toUpperCase())} /></label>`;

// The card drawn at half the project's frame size; still at the moment it is fully in, or playing once.
function Preview({ card, width, height, play }) {
  const ref = useRef(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return undefined;
    const ctx = canvas.getContext("2d");
    const still = Math.min(1.5, card.len / 2);
    if (!play) {
      drawNameCard(ctx, card, still, card.len);
      return undefined;
    }
    const t0 = performance.now();
    let frame = 0;
    const tick = (now) => {
      const t = (now - t0) / 1000;
      drawNameCard(ctx, card, Math.min(t, card.len), card.len);
      if (t < card.len) frame = requestAnimationFrame(tick);
      else drawNameCard(ctx, card, still, card.len);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [card, play]);
  return html`<div class="cs-stage"><div class="cs-sample" style=${`aspect-ratio:${width / height}`}
      title="預覽；實際效果以時間軸畫面為準">
    <canvas ref=${ref} width=${Math.round(width / 2)} height=${Math.round(height / 2)} class="nc-canvas"></canvas>
  </div></div>`;
}

function NameCardDialog({ close, media }) {
  const { settings } = getState().project;
  const width = settings.width || 1920, height = settings.height || 1080;
  const at = clock.time;
  const [card, setCard] = useState(() => ({ ...NAMECARD_DEFAULTS, ...((media && media.namecard) || {}) }));
  const [play, setPlay] = useState(0);
  const [busy, setBusy] = useState(false);
  const edit = (patch) => setCard({ ...card, ...patch });

  const send = async () => {
    if (!card.name.trim()) {
      toast("請輸入姓名", { level: "warn" });
      return;
    }
    setBusy(true);
    const job = await submitJob("namecard", null, media ? { card, media: media.id } : { card, start: at });
    setBusy(false);
    if (!job) return;
    close(true);
    toast(media ? "重畫完成後會自動換上新的字卡，可以復原" : "畫好後會放在最上層畫面軌，約需 10 到 30 秒",
      { title: "人名字卡" });
  };

  const footer = html`
    <span class="modal-foot-note dim">${media ? "改完按「重畫」，完成後換上新影片" : `加在播放頭 ${fmtTime(at)} 的最上層畫面軌`}</span>
    <span class="grow"></span>
    <${Button} onClick=${() => close(false)}>取消<//>
    <${Button} kind="primary" icon=${media ? "refresh" : "type"} busy=${busy} onClick=${send}>${media ? "重畫" : "加入"}<//>`;

  return html`<${Modal} title=${media ? "編輯人名字卡" : "人名字卡（動畫）"} width=${760} footer=${footer}
      onClose=${() => close(false)} class="cs-dialog">
    <div class="cs-editor">
      <${Preview} card=${card} width=${width} height=${height} play=${play} />
      <div class="row"><${Button} size="sm" kind="ghost" icon="play" onClick=${() => setPlay((n) => n + 1)}>播放預覽<//>
        <span class="dim">上下兩框左右對齊、同寬；單位字級自動縮放到和「姓名加職稱」一樣寬</span></div>
      <div class="cs-fields">
        <${Field} label="單位（上框，可留空）" class="cs-span2"><${TextInput} value=${card.unit} maxlength=${NAMECARD_MAX.unit}
          placeholder="臺北市政府原住民族事務委員會" onChange=${(unit) => edit({ unit })} /><//>
        <${Field} label="姓名"><${TextInput} value=${card.name} maxlength=${NAMECARD_MAX.name} placeholder="王小明"
          onChange=${(name) => edit({ name })} /><//>
        <${Field} label="職稱（接在姓名後，較小）"><${TextInput} value=${card.title} maxlength=${NAMECARD_MAX.title}
          placeholder="主任委員" onChange=${(title) => edit({ title })} /><//>
        ${NAMECARD_COLORS.map(([key, label]) => html`<${Field} key=${key} label=${label}>
          <${Swatch} value=${card[key]} label=${label} onChange=${(v) => edit({ [key]: v })} /><//>`)}
        <${Field} label="顯示秒數"><${NumberInput} value=${card.len} min=${1} max=${30} step=${0.5} digits=${1} suffix="秒"
          onCommit=${(len) => edit({ len })} /><//>
      </div>
      <p class="field-hint">字卡會畫成透明背景的影片放在畫面軌，可以像其他畫面片段一樣拖曳、調整位置與大小。
        之後要改字或顏色，選取片段後在屬性面板按「編輯人名字卡…」。</p>
    </div>
  <//>`;
}

export const openNameCardDialog = (media = null) =>
  openModal((close) => html`<${NameCardDialog} close=${close} media=${media} />`);

// An animated name card (vc/namecard_job.py): its words, and a button that opens the card editor to draw it again.
export function NameCardField({ media }) {
  const { pid, jobs } = useStore((s) => ({ pid: s.pid, jobs: s.jobs }));
  const card = media.namecard;
  const job = jobs.find((j) => j.pid === pid && j.kind === "namecard" && j.payload && j.payload.media === media.id
    && (j.status === "queued" || j.status === "running"));
  const label = !job ? "編輯人名字卡…" : job.status === "running" ? `重畫中 ${Math.round((job.progress || 0) * 100)}%` : "排隊中";
  return html`<${Field} label="人名字卡" hint="改字或顏色後重畫，完成後自動換上新影片，可以復原">
    <div class="src-info dim"><span class="grow">${[card.unit, [card.name, card.title].filter(Boolean).join(" ")]
      .filter(Boolean).join("／")}</span></div>
    <${Button} size="sm" icon="type" disabled=${!!job} onClick=${() => openNameCardDialog(media)}>${label}<//>
  <//>`;
}
