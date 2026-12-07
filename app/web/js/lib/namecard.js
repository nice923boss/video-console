// Animated name card (vc/namecard.py): a unit band over a name band, the two boxes left/right aligned with the
// same width. The name's job title follows it on the same baseline, smaller; the unit text is sized so its
// width matches the name line. Drawn on a 2D canvas: the inspector's preview and the render page
// (namecard.html, drawn frame by frame in headless Edge into a transparent WebM) share this file.
// Layout units are a 1920x1080 frame, scaled to the canvas; the card sits at the lower left.

export const NAMECARD_DEFAULTS = {
  unit: "", name: "", title: "",
  unitFill: "#FFFFFF", unitInk: "#1B3D6E", nameFill: "#1E2B3C", nameInk: "#FFFFFF", strip: "#3A9AD9",
  len: 5.5,
};
export const NAMECARD_COLORS = [
  ["unitFill", "單位框底色"], ["unitInk", "單位字色"], ["nameFill", "姓名框底色"], ["nameInk", "姓名字色"],
  ["strip", "左側色條"],
];
export const NAMECARD_MAX = { unit: 60, name: 30, title: 30 };

const FONT = '"Microsoft JhengHei", "Noto Sans TC", sans-serif';
const NAME = { size: 72, weight: 900, spacing: 10 };
const TITLE = { size: 40, weight: 700, spacing: 3 };
const UNIT = { size: 32, weight: 700, spacing: 2, min: 20, max: 56 };
const TITLE_GAP = 22, PAD_X = 44, PAD_Y = 22, STRIP = 10, BAND_GAP = 6, LEFT = 120, BOTTOM = 180;
const REF_W = 1920, REF_H = 1080;

const clamp01 = (v) => Math.min(1, Math.max(0, v));
const seg = (t, a, b) => clamp01((t - a) / (b - a));
const easeOut = (p) => 1 - Math.pow(1 - p, 3);
const easeIn = (p) => p * p * p;

function setFont(ctx, o) {
  ctx.font = `${o.weight} ${o.size}px ${FONT}`;
  ctx.letterSpacing = `${o.spacing}px`;
}

// Width of s without the spacing after its last letter; ascent/descent for centring it in a box.
function measure(ctx, s, o) {
  if (!s) return { w: 0, asc: 0, desc: 0 };
  setFont(ctx, o);
  const m = ctx.measureText(s);
  return { w: Math.max(0, m.width - o.spacing), asc: m.actualBoundingBoxAscent, desc: m.actualBoundingBoxDescent };
}

// The card's boxes and text positions in layout units for a frame of width x height pixels.
export function nameCardLayout(ctx, card, width = REF_W, height = REF_H) {
  const k = Math.min(width / REF_W, height / REF_H);
  const frameW = width / k, frameH = height / k;
  const unitText = String(card.unit || "").trim(), nameText = String(card.name || "").trim();
  const titleText = String(card.title || "").trim();
  let name = { ...NAME }, title = { ...TITLE };
  let nm = measure(ctx, nameText, name), tm = measure(ctx, titleText, title);
  let contentW = nm.w + (titleText ? TITLE_GAP + tm.w : 0);
  const room = frameW - LEFT * 2 - PAD_X * 2 - STRIP;
  let f = 1;
  if (contentW > room) { // a long name shrinks so the card stays in the frame
    f = room / contentW;
    name = { ...name, size: name.size * f, spacing: name.spacing * f };
    title = { ...title, size: title.size * f, spacing: title.spacing * f };
    nm = measure(ctx, nameText, name);
    tm = measure(ctx, titleText, title);
    contentW = nm.w + (titleText ? TITLE_GAP * f + tm.w : 0);
  }
  let unit = null, um = null;
  if (unitText) {
    const base = measure(ctx, unitText, UNIT);
    const want = base.w > 0 ? UNIT.size * contentW / base.w : UNIT.size;
    const size = Math.min(UNIT.max, Math.max(UNIT.min, want));
    unit = { ...UNIT, size, spacing: UNIT.spacing * size / UNIT.size };
    um = measure(ctx, unitText, unit);
    if (um.w > room) { // even the smallest size is too wide: shrink to fit
      const f = room / um.w;
      unit = { ...unit, size: unit.size * f, spacing: unit.spacing * f };
      um = measure(ctx, unitText, unit);
    }
  }
  const boxW = Math.max(contentW, um ? um.w : 0) + PAD_X * 2 + STRIP;
  const unitH = unit ? Math.round(unit.size * 1.8) : 0;
  const nameH = name.size * 1.22 + PAD_Y * 2;
  const totalH = unitH + (unit ? BAND_GAP : 0) + nameH;
  const x = LEFT, unitY = frameH - BOTTOM - totalH, nameY = unitY + unitH + (unit ? BAND_GAP : 0);
  return {
    k, x, boxW, textX: x + STRIP + PAD_X, unitY, unitH, nameY, nameH, frameW, frameH,
    unit: unit && { text: unitText, o: unit, baseline: unitY + unitH / 2 + (um.asc - um.desc) / 2 },
    name: { text: nameText, o: name, w: nm.w, baseline: nameY + nameH / 2 + (nm.asc - nm.desc) / 2 },
    title: titleText ? { text: titleText, o: title, gap: TITLE_GAP * f } : null,
  };
}

function text(ctx, s, x, y, o, fill, alpha, shadow, k) {
  if (!s || alpha <= 0) return;
  ctx.save();
  setFont(ctx, o);
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  ctx.globalAlpha *= alpha;
  ctx.fillStyle = fill;
  if (shadow) { // shadow sizes are device pixels: the canvas transform does not scale them
    ctx.shadowColor = "rgba(0,0,0,0.35)";
    ctx.shadowBlur = 8 * k;
    ctx.shadowOffsetY = 2 * k;
  }
  ctx.fillText(s, x, y);
  ctx.restore();
}

// Draw the card at time t (seconds) of a clip dur seconds long: the boxes wipe in from the left, the texts slide
// in after them, and the card slides out to the left over the last 0.45 s. The canvas is cleared first.
export function drawNameCard(ctx, card, t, dur) {
  const { width, height } = ctx.canvas;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, width, height);
  if (!String(card.name || "").trim()) return;
  const c = { ...NAMECARD_DEFAULTS, ...card };
  const L = nameCardLayout(ctx, c, width, height);
  const { k, x, boxW, textX } = L;
  ctx.setTransform(k, 0, 0, k, 0, 0);
  const out = easeIn(seg(t, dur - 0.45, dur));
  ctx.translate(-(x + boxW + 80) * out, 0);
  ctx.globalAlpha = 1 - out * 0.6;

  const top = L.unit ? L.unitY : L.nameY;
  const pm = easeOut(seg(t, 0, 0.5));
  if (pm > 0) {
    ctx.save();
    ctx.beginPath();
    ctx.rect(x - 40, top - 40, (boxW + 80) * pm, L.nameY + L.nameH - top + 80);
    ctx.clip();
    const RU = [10, 10, 4, 4], RN = L.unit ? [4, 4, 10, 10] : [10];
    const boxes = () => {
      if (L.unit) { ctx.beginPath(); ctx.roundRect(x, L.unitY, boxW, L.unitH, RU); ctx.fill(); }
      ctx.beginPath();
      ctx.roundRect(x, L.nameY, boxW, L.nameH, RN);
      ctx.fill();
    };
    ctx.save(); // one soft shadow under both boxes
    ctx.shadowColor = "rgba(0,0,0,0.28)";
    ctx.shadowBlur = 24 * k;
    ctx.shadowOffsetY = 6 * k;
    ctx.fillStyle = c.nameFill;
    boxes();
    ctx.restore();
    if (L.unit) {
      ctx.fillStyle = c.unitFill;
      ctx.beginPath(); ctx.roundRect(x, L.unitY, boxW, L.unitH, RU); ctx.fill();
    }
    ctx.fillStyle = c.nameFill;
    ctx.beginPath(); ctx.roundRect(x, L.nameY, boxW, L.nameH, RN); ctx.fill();
    ctx.fillStyle = c.strip;
    if (L.unit) { ctx.beginPath(); ctx.roundRect(x, L.unitY, STRIP, L.unitH, [10, 0, 0, 4]); ctx.fill(); }
    ctx.beginPath(); ctx.roundRect(x, L.nameY, STRIP, L.nameH, L.unit ? [4, 0, 0, 10] : [10, 0, 0, 10]); ctx.fill();
    ctx.restore();
  }
  if (L.unit) {
    const pu = easeOut(seg(t, 0.3, 0.75));
    text(ctx, L.unit.text, textX - 20 * (1 - pu), L.unit.baseline, L.unit.o, c.unitInk, pu, false, k);
  }
  const pn = easeOut(seg(t, 0.4, 0.9));
  const nx = textX - 30 * (1 - pn);
  text(ctx, L.name.text, nx, L.name.baseline, L.name.o, c.nameInk, pn, true, k);
  if (L.title) text(ctx, L.title.text, nx + L.name.w + L.title.gap, L.name.baseline, L.title.o, c.nameInk, pn, true, k);
}
