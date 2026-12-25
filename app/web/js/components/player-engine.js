// Imperative half of the preview player. Two picture slots take turns (clip i plays in slot i % 2, shifted by
// one after a loop wraps an odd clip count), so the next clip is already loaded when its transition starts. Transitions, captions, the project fade
// and the audio mix follow export.py (ffmpeg xfade, ASS styles, afade lengths), so the preview matches
// the exported file. Picture-in-picture clips sit above the picture and below the captions, bottom track
// first; the track switches (hide, mute) apply here as they do in the export. Driven by the playback
// clock; nothing here re-renders through Preact. The sound is played by player-audio.js.
import { fileUrl } from "../lib/format.js";
import { clipIndexAt, clipSpeed, SOURCE_TRACK, sequenceDuration, overlayHeight, overlayShape, framed, fullFit } from "../lib/sequence.js";
import { valueAt, steppedAt } from "../lib/keyframes.js";
import { resolveStyle, anchorOf, textCss, boxCss, blockCss, zonePad, stackDragged, lineCount, shownCaptions } from "../lib/caption-style.js";
import { litCount, fillCaption, ktvMarks, fillKtv, paintKtv } from "../lib/karaoke.js";
import { motionKind, fillTyped, paintMotion } from "../lib/caption-motion.js";
import { releaseFocus } from "../lib/keys.js";
import { filterMarkup, isNeutral } from "../lib/grade.js";
import { chromaMarkup } from "../lib/chroma.js";
import { eraseBaked, maskMarkup, masksAt } from "../lib/masks.js";
import { placeCss } from "../lib/transform.js";
import { personLayer, retreatsAt, personFade } from "../lib/person-layer.js";
import { routeGain, unroute, setMonitor } from "../lib/audio-mix.js";
import { release, seekTo, follow, compVoice, DRIFT_PAUSED, CUE_LEAD, MAX_RATE } from "./player-media.js";
import { createSound, clipSounds, clipFades, clipLevel } from "./player-audio.js";
import { createMover } from "./player-move.js";

// Seconds a video clip plays hidden before its cut while the sample clock leads (PB-01), so its first frame is
// decoded when the cut comes instead of a few frames late.
const PREROLL = 0.35;
const EDGE = 0.001;
const IDEO_SPACE = String.fromCharCode(0x3000);
const ZONES = ["top", "middle", "bottom"];
const DRAG_START_PX = 3;
const HOLD_MS = 2000;
const SLATE_FADE = 0.2; // export.py's ad(200,200) on slate text

const clamp01 = (v) => Math.min(1, Math.max(0, v));
let engineSeq = 0; // keeps SVG filter ids unique when more than one player exists

function el(tag, cls, parent) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (parent) parent.appendChild(node);
  return node;
}

function slateText(clip) {
  const n = clip.index + 1;
  const name = (clip.shot.name || "").trim();
  return name ? `#${n}${IDEO_SPACE}${name}` : `鏡頭 ${n}`;
}

// liftHost: the picture-in-picture box, where the slot's keyed person goes over the upper tracks (liftSlots).
function makeSlot(host, liftHost, rerender) {
  const root = el("div", "pl-slot", host);
  const video = el("video", "pl-video", root);
  video.preload = "auto";
  video.playsInline = true;
  video.disablePictureInPicture = true;
  const img = el("img", "pl-img", root);
  img.alt = "";
  img.draggable = false;
  const slate = el("div", "pl-slate", root);
  const title = el("div", "pl-slate-title", slate);
  const sub = el("div", "pl-slate-sub", slate);
  const masks = el("div", "pl-masks", root);
  const lift = el("div", "pl-lift", liftHost);
  const slot = { root, video, img, title, sub, masks, lift, lifted: false, key: "", clip: null, mode: "",
    pendingSeek: null, filterCss: "", maskKey: "", placeKey: "" };

  const setMode = (mode) => {
    slot.mode = mode;
    root.className = `pl-slot is-${mode}`;
  };
  const fail = (message) => {
    if (!slot.clip) return;
    title.textContent = slateText(slot.clip);
    sub.textContent = message;
    setMode("error");
  };
  video.addEventListener("error", () => video.hasAttribute("src") && fail("無法播放這個影片檔"));
  img.addEventListener("error", () => img.hasAttribute("src") && fail("無法載入這張圖片"));
  video.addEventListener("seeked", () => {
    if (slot.pendingSeek != null) seekTo(video, slot, slot.pendingSeek);
    else rerender();
  });
  video.addEventListener("loadedmetadata", rerender);

  slot.load = (clip, pid, scale) => {
    slot.clip = clip;
    const take = clip ? clip.take : null;
    const off = clip && (clip.shot.disabled || clip.shot.pictureHidden);
    const file = take ? playFile(take, scale) : "";
    const key = clip ? `${off ? "off" : clip.source}|${file}|${slateText(clip)}` : "";
    if (key === slot.key) return;
    slot.key = key;
    slot.pendingSeek = null;
    if (!clip || off) {
      // A disabled shot, or one whose picture is hidden (its sound still plays), keeps its place as black, as in the export.
      release(video);
      img.removeAttribute("src");
      setMode(off ? "off" : "none");
    } else if (clip.source === "video") {
      img.removeAttribute("src");
      video.src = fileUrl(pid, file);
      setMode("video");
    } else if (clip.source === "image") {
      release(video);
      img.src = fileUrl(pid, take.file);
      setMode("image");
    } else {
      release(video);
      img.removeAttribute("src");
      title.textContent = slateText(clip);
      sub.textContent = "尚未產生畫面";
      setMode("slate");
    }
  };
  return slot;
}

// The smaller preview copy at this scale (PV-06, lowres.py) once it is made; the original until then.
function playFile(item, scale) {
  return (scale > 1 && item[`preview${scale}`]) || item.file;
}

function resetLook(slot, z) {
  const s = slot.root.style;
  s.visibility = "visible";
  s.zIndex = String(z);
  s.opacity = "";
  s.transform = "";
  s.clipPath = "";
}

function hide(slot) {
  slot.root.style.visibility = "hidden";
}

// hooks.onCaptionMove(caption, {x, y}): a caption was dragged to a new anchor (frame fractions); it returns
// the ops promise. hooks.captionDragLabel(caption): the text shown on the caption while it is dragged.
// hooks.dragDisabled(): true while captions cannot be dragged (watch mode); a press is then a click on the stage.
// hooks.sound false: every sound stays on media elements, never on the sample clock (the silent program window).
export function createEngine(host, hooks = {}) {
  // Adjustment layers grade the composed picture (clips, flashes, picture-in-picture) as export.py does
  // with lut3d, so captions and the project fade stay outside the graded box.
  const graded = el("div", "pl-graded", host);
  const layers = el("div", "pl-layers", graded);
  let slots = [];
  const flash = el("div", "pl-flash", graded);
  const pip = el("div", "pl-pip", graded);
  const defs = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  defs.setAttribute("class", "pl-grade-defs");
  defs.setAttribute("aria-hidden", "true");
  host.appendChild(defs);
  const filterPrefix = `vc-grade-${++engineSeq}`;
  const filters = new Map(); // adjustment id, "shot:" + shot id or "chroma:" + overlay id -> {key, fid, node}
  let filterSeq = 0;
  let filterCss = "";
  let capsFilterCss = "";
  let gradeDraft = null; // {id, grade} while a grade control (adjustment layer or shot) is being dragged
  let maskDraft = null; // {id, masks} while a shot's mask control is being dragged
  let transformDraft = null; // {id, transform} while a shot's transform control is being dragged (ED-30)
  let overlayDraft = null; // {id, patch} over an upper clip while its transform control is being dragged
  let compare = false; // grades filter only the right half of the picture (GR-06)
  // An adjustment layer's opacity (開頭淡入／結尾淡出 of every track under it) as black over the graded picture,
  // the geq export.py runs after the layers' LUTs; captions stay on top unless they are graded too.
  const dim = el("div", "pl-dim", host);
  let dimOpacity = 1;
  const caps = el("div", "pl-caps", host);
  const zones = Object.fromEntries(ZONES.map((z) => [z, el("div", `pl-cap-zone pos-${z}`, caps)]));
  const fade = el("div", "pl-fade", host);
  const pips = new Map();
  let project = null;
  let clips = [];
  let total = 0;
  let level = 1;
  let muted = false;
  let solo = []; // row keys heard alone; empty: every row
  let stems = {}; // audio clip id -> its 降噪 / 去回音 stems (lib/voice-stems.js)
  let monitor = null; // {id, mode}: that clip plays its source ("dry") or only what the cleanup takes out ("delta")
  let lead = false; // the sample clock leads (player-audio.js): elements whose sound it plays stay silent
  let looping = false; // the sample clock wraps at the end: the first clip waits after the last as any next clip does
  let flip = 0; // 1 after an odd number of wraps of an odd clip count, so clip 0 comes in the slot the last one left free
  let lastPic = 0;
  let scale = 1; // preview resolution: 1, 2 (half) or 4 (quarter)
  let capKey = "";
  let ktvCells = []; // [{start, cells}]: the KTV captions drawn now, repainted every frame (lib/karaoke.js)
  let moving = []; // [{node, cells, s, c}]: captions with a motion (CP-21), repainted every frame (lib/caption-motion.js)
  let legacy = 52;
  let shiftCache = { project: null, height: 0, shifts: new Map() }; // dragShifts() for this project and size
  let drag = null;
  let held = false; // a dropped caption stays put until the moved project arrives
  let last = { t: 0, playing: false, rate: 1, raw: 1 };

  const rerender = () => render(last.t, last.playing, last.raw);
  slots = [makeSlot(layers, pip, rerender), makeSlot(layers, pip, rerender)];
  // A shot's move and its mask boxes are drawn in CSS pixels (placeSlot, maskSlot), so a stage that changes
  // size (full screen, a resized window or panel) draws again, also while paused.
  const sized = new ResizeObserver(rerender);
  sized.observe(host);
  const sound = createSound(() => ({ project, clips, total, solo, stems, monitor }),
    { setGain, fade: projectFade, pictureReady: () => !waiting(), enabled: hooks.sound !== false });
  // The selected p5 card dragged or nudged in the preview (player-move.js); its outline sits over the captions.
  const mover = createMover({
    host, pip, pips, hooks, rerender,
    project: () => project,
    time: () => last.t,
    playing: () => last.playing,
    valueAt: (item, local) => ({ x: Number(valueAt(item, "x", local, 0)), y: Number(valueAt(item, "y", local, 0)) }),
  });

  function projectFade(t) {
    const fi = Math.min(10, Math.max(0, Number(project.settings.fadeIn) || 0));
    const fo = Math.min(10, Math.max(0, Number(project.settings.fadeOut) || 0));
    let g = 1;
    if (fi > 0 && t < fi) g = Math.min(g, t / fi);
    if (fo > 0 && t > total - fo) g = Math.min(g, (total - t) / fo);
    return clamp01(g);
  }

  // Original sound of a video clip at the shot's volume, with the same short fades export.py puts at each cut;
  // the version's volume keys (t in file seconds) scale it on top. Silent while the sample clock plays it.
  function clipGain(i, t) {
    const clip = clips[i];
    if (!clipSounds(clip) || (lead && sound.owns(`c:${clip.shot.id}`))) return 0;
    const local = t - clip.start;
    const [fi, fo] = clipFades(clips, i);
    return clamp01(Math.min(local / fi, (clip.length - local) / fo)) * clipLevel(clip, local);
  }

  // Sound goes through the Web Audio mix once it runs (it plays gains above 1 and feeds the meters);
  // before that, and where Web Audio is missing, through the element's own volume, capped at 1.
  // track: the timeline row the sound belongs to (its own meter, and silent when another row is soloed).
  function setGain(media, gain, track, voice = null, output = null) {
    if (solo.length && !solo.includes(track)) gain = 0;
    if (routeGain(media, gain, track, voice, output)) {
      media.volume = 1;
      media.muted = false;
    } else {
      media.volume = clamp01(gain * level);
      media.muted = muted || gain <= 0;
    }
  }

  function syncVideo(slot, t, playing, gain) {
    const { clip, video } = slot;
    if (slot.mode !== "video") return;
    // Before the clip's start (preroll) the file plays up to its in point.
    const target = Math.max(0, clip.in + Math.min(t - clip.start, Math.max(0, clip.length - EDGE)) * clip.speed);
    setGain(video, gain, SOURCE_TRACK, compVoice(clip.shot)); // the shot's 壓縮器 on its own sound
    if (playing) {
      follow(video, slot, target, Math.min(MAX_RATE, last.rate * clip.speed), lead);
    } else {
      if (!video.paused) video.pause();
      if (Math.abs(video.currentTime - target) > DRIFT_PAUSED) seekTo(video, slot, target);
    }
    slot.maskTime = playing ? video.currentTime : target; // take time of tracked mask boxes (maskSlot)
  }

  // Seconds of PREROLL the clip's file has before its in point.
  const preroll = (clip) => (clip.source === "video" ? Math.min(PREROLL, clip.in / (clip.speed || 1)) : 0);

  // The next clip waits hidden where it will start playing: its preroll start while the sample clock leads.
  function park(slot, clip) {
    slot.load(clip, project.id, scale);
    hide(slot);
    if (clip) syncVideo(slot, clip.start - (lead ? preroll(clip) : 0), false, 0);
  }

  // Draw the outgoing clip A and incoming clip B the way ffmpeg xfade does at progress p.
  function drawTransition(type, a, b, p) {
    resetLook(a, 1);
    resetLook(b, 2);
    if (type === "fade_black" || type === "fade_white") {
      flash.className = `pl-flash is-${type === "fade_white" ? "white" : "black"}`;
      flash.style.opacity = String(1 - Math.abs(2 * p - 1));
      hide(p < 0.5 ? b : a);
    } else if (type === "wipe_left") {
      b.root.style.clipPath = `inset(0 0 0 ${((1 - p) * 100).toFixed(3)}%)`;
    } else if (type === "slide_left") {
      a.root.style.transform = `translateX(${(-p * 100).toFixed(3)}%)`;
      b.root.style.transform = `translateX(${((1 - p) * 100).toFixed(3)}%)`;
    } else {
      b.root.style.opacity = String(p);
    }
  }

  // The last clip's transition with no clip after it (clip.ending, lib/sequence.js): its last seconds go into black
  // (white for 白色過場) as export.py's _plan_ending does, p from 0 to 1 over them.
  function drawEnding(slot, type, p) {
    flash.className = `pl-flash is-${type === "fade_white" ? "white" : "black"}`;
    if (type === "wipe_left" || type === "slide_left") {
      flash.style.opacity = "1";
      flash.style.clipPath = `inset(0 0 0 ${((1 - p) * 100).toFixed(3)}%)`;
      if (type === "slide_left") slot.root.style.transform = `translateX(${(-p * 100).toFixed(3)}%)`;
    } else {
      flash.style.opacity = String(p);
    }
  }

  function drawPicture(t, playing, g) {
    flash.style.opacity = "0";
    flash.style.clipPath = "";
    if (looping && playing && lastPic > total - 0.5 && t < 0.5) flip ^= clips.length % 2;
    lastPic = t;
    const ci = clipIndexAt(clips, t);
    if (ci < 0) {
      slots.forEach((s) => park(s, null));
      liftSlots(t, ci);
      return;
    }
    const cur = clips[ci];
    const prev = ci > 0 ? clips[ci - 1] : null;
    const curSlot = slots[(ci + flip) % 2];
    const other = slots[(ci + 1 + flip) % 2];
    curSlot.load(cur, project.id, scale);
    const overlap = prev && prev.transition.duration > 0 && t < prev.start + prev.length - 1e-6;
    if (overlap) {
      other.load(prev, project.id, scale);
      const p = clamp01((t - cur.start) / prev.transition.duration);
      drawTransition(prev.transition.type, other, curSlot, p);
      syncVideo(other, t, playing, clipGain(ci - 1, t) * g);
    } else {
      resetLook(curSlot, 2);
      const next = clips[ci + 1] || (looping && clips.length ? { ...clips[0], start: total + clips[0].start } : null);
      if (playing && lead && next && t >= next.start - preroll(next)) {
        other.load(next, project.id, scale);
        hide(other);
        syncVideo(other, t, true, 0);
      } else {
        park(other, next);
      }
    }
    const end = cur.ending;
    if (end && t > cur.start + cur.length - end.duration) {
      drawEnding(curSlot, end.type, clamp01((t - (cur.start + cur.length - end.duration)) / end.duration));
    }
    syncVideo(curSlot, t, playing, clipGain(ci, t) * g);
    slateFade(curSlot, ci, t);
    if (overlap) slateFade(other, ci - 1, t);
    slots.forEach(shadeSlot);
    slots.forEach(maskSlot);
    slots.forEach((slot) => placeSlot(slot, t));
    liftSlots(t, ci);
  }

  // The keyed person of each slot over the upper tracks (tracks.personAbove, lib/person-layer.js): its picture and
  // mask boxes move into the slot's lift box in the picture-in-picture stack, right over the chosen track's clips
  // (the incoming clip over the outgoing one), while the slot keeps its backdrop under every track. It fades over
  // transitions as export.py's person_fades does, and stays in the slot while a 滿版 clip covers the frame.
  function liftSlots(t, ci) {
    const lid = personLayer(project);
    const z = lid ? project.layers.findIndex((l) => l.id === lid) : -1;
    for (const slot of slots) {
      const clip = slot.clip;
      const i = clip ? clips.findIndex((c) => c.shot === clip.shot) : -1; // the loop's next clip is a moved copy
      const keyed = (slot.mode === "video" || slot.mode === "image") && clip.shot.chroma && clip.shot.chroma.on;
      const up = z >= 0 && i >= 0 && !!keyed && !retreatsAt(project, lid, Math.max(t, clip.start));
      if (up !== slot.lifted) {
        slot.lifted = up;
        if (up) {
          slot.lift.append(slot.video, slot.img, slot.masks);
        } else {
          slot.root.prepend(slot.video, slot.img);
          slot.root.append(slot.masks);
        }
      }
      slot.lift.className = up ? `pl-lift is-${slot.mode}` : "pl-lift";
      if (!up) continue;
      const s = slot.lift.style;
      s.zIndex = String(3 * z + (i === ci ? 3 : 2)); // pictures of track z sit at 3z + 1 (syncOverlays)
      s.visibility = slot.root.style.visibility;
      s.opacity = String(personFade(clips, i, t));
    }
  }

  // A shot's own grade (GR-01) on the picture of the slot showing it. It filters the video or picture element
  // alone, so letterbox bars stay black, as export.py grades the clip's source before fitting it to the frame.
  function shadeSlot(slot) {
    const shot = slot.clip && slot.clip.shot;
    let css = "";
    if (shot && (slot.mode === "video" || slot.mode === "image")) {
      const grade = gradeDraft && gradeDraft.id === shot.id ? gradeDraft.grade : shot.grade;
      if (grade && !isNeutral(grade)) css = `url(#${filterFor(`shot:${shot.id}`, grade)})`;
      // Green-screen key after the grade, as export.py keys the graded, fitted clip; placeSlot paints the backdrop.
      const chroma = shot.chroma && shot.chroma.on ? shot.chroma : null;
      if (chroma) css += ` url(#${cachedFilter(`key:${shot.id}`, JSON.stringify(chroma), (fid) => chromaMarkup(fid, chroma))})`;
    }
    if (css === slot.filterCss) return;
    slot.filterCss = css;
    slot.video.style.filter = css;
    slot.img.style.filter = css;
  }

  // An upper clip's own grade, then its key, on its picture alone: export.py (_plan_overlays) grades the clip's
  // file before keying and sizing it, so neither the shots below nor other tracks change. The scopes read this
  // filter off the element (lib/scope-frame.js).
  function shadeOverlay(ov) {
    const { item } = ov;
    const grade = gradeDraft && gradeDraft.id === item.id ? gradeDraft.grade : item.grade;
    let css = grade && !isNeutral(grade) ? `url(#${filterFor(`ograde:${item.id}`, grade)})` : "";
    const chroma = item.chroma && item.chroma.on ? item.chroma : null;
    if (chroma) css += `${css ? " " : ""}url(#${cachedFilter(`chroma:${item.id}`, JSON.stringify(chroma), (fid) => chromaMarkup(fid, chroma))})`;
    if (css === ov.filterCss) return;
    ov.filterCss = css;
    ov.node.style.filter = css;
  }

  // A shot's blur and mosaic boxes (GR-12) over the slot showing it, in the frame as export.py cuts them after
  // fitting; backdrop-filter works on what the slot paints under them, the graded picture.
  function maskSlot(slot) {
    const shot = slot.clip && slot.clip.shot;
    const shown = shot && (slot.mode === "video" || slot.mode === "image");
    const boxes = !shown ? [] : maskDraft && maskDraft.id === shot.id ? maskDraft.masks : shot.masks || [];
    // Erase boxes the playing copy already has taken out draw nothing (erase.py); the others show as 待擦除.
    const baked = slot.mode === "video" && eraseBaked(project, { ...shot, masks: boxes }, slot.clip.take);
    const own = baked ? boxes.filter((m) => m.mode !== "erase") : boxes;
    // Tracked boxes (masktrack.py) follow their path at the frame the slot's video shows, in take seconds.
    const list = slot.mode === "video" ? masksAt(own, slot.maskTime ?? slot.video.currentTime) : own;
    const { width, height } = project.settings;
    const px = list.length ? slot.root.clientHeight / Number(height) : 0; // CSS pixels per frame pixel
    const key = list.length ? `${px.toFixed(4)}|${JSON.stringify(list, (k, v) => (k === "track" ? undefined : v))}` : "";
    if (key === slot.maskKey) return;
    slot.maskKey = key;
    slot.masks.innerHTML = maskMarkup(list, Number(width), Number(height), px, () => `${filterPrefix}-${++filterSeq}`,
      (q) => `/api/projects/${encodeURIComponent(project.id)}/mask-sticker?${q}`);
  }

  // A shot's opacity, move, scale, rotate, trim and distort (ED-30) on the slot showing it: one matrix3d on the
  // picture and on its mask boxes, as export.py places the masked frame, the trim as a clip-path, and the slot
  // black behind it, as the export's main track is, so transitions blend the same flattened frames. Opacity keys
  // (shot.keyframes, 淡入、淡出) set its opacity at the time shown, now seconds of the timeline; a dragged control's
  // draft shows its value instead.
  function placeSlot(slot, now) {
    const shot = slot.clip && slot.clip.shot;
    const shown = shot && (slot.mode === "video" || slot.mode === "image");
    const draft = shown && transformDraft && transformDraft.id === shot.id;
    let t = !shown ? null : draft ? transformDraft.transform : shot.transform;
    if (shown && !draft && now != null && (shot.keyframes || []).some((k) => "opacity" in k)) {
      t = { ...(t || {}), opacity: Number(valueAt(shot, "opacity", now - slot.clip.start, 1)) };
    }
    const { width, height } = project.settings;
    const css = t ? placeCss(t, Number(width), Number(height), slot.root.clientWidth, slot.root.clientHeight) : null;
    // A keyed shot shows its backdrop picture (covering the frame, as export.py fits it) where the key opens it; an
    // unkeyed one with a backdrop shows it where its transform crops, shrinks or moves the picture away.
    const keyed = shown && shot.chroma && shot.chroma.on;
    const backed = keyed || (shown && !!shot.backdrop && !!css);
    const back = backed ? (project.media || {})[shot.backdrop || ""] : null;
    const backCss = back && back.kind === "image" ? `#000 url("${fileUrl(project.id, back.file)}") center / cover no-repeat` : keyed ? "#000" : "";
    const key = `${css ? `${css.transform}|${css.clipPath}|${css.opacity}` : ""}|${backCss}`;
    if (key === slot.placeKey) return;
    slot.placeKey = key;
    for (const node of [slot.video, slot.img, slot.masks]) {
      node.style.transform = css ? css.transform : "";
      node.style.transformOrigin = css ? "0 0" : "";
    }
    for (const node of [slot.video, slot.img]) {
      node.style.clipPath = css ? css.clipPath : "";
      node.style.opacity = css ? css.opacity : "";
    }
    slot.root.style.background = backCss || (css ? "#000" : "");
  }

  // Slate text as export.py burns it: off the frames a transition shares with a neighbour, fading at both ends.
  function slateFade(slot, i, t) {
    const clip = clips[i];
    let start = clip.start + (i > 0 ? clips[i - 1].transition.duration : 0);
    let end = clip.start + clip.length - clip.transition.duration;
    if (end - start < 0.3) [start, end] = [clip.start, clip.start + clip.length];
    // A playback error keeps its message up; export.py has no such slate.
    const a = slot.mode === "slate" ? String(clamp01(Math.min((t - start) / SLATE_FADE, (end - t) / SLATE_FADE))) : "";
    slot.title.style.opacity = a;
    slot.sub.style.opacity = a;
  }

  // How far each dragged caption moves so captions shown together do not cover each other (CP-08), measured
  // the way the export lays them out: each one's widest line by its lines one size apart around its anchor, grown
  // by its box padding. Worked out for every caption the export burns in, since one that is not showing now can
  // still push one that is; kept until the project or the preview's height changes.
  function dragShifts() {
    const height = caps.clientHeight;
    if (!height) return new Map(); // captions hidden
    if (shiftCache.project === project && shiftCache.height === height) return shiftCache.shifts;
    const k = 1080 / height;
    const frame = caps.getBoundingClientRect();
    const probes = [];
    shownCaptions(project).forEach((c) => {
      if (!(c.text || "").trim() || !(c.end > c.start) || c.disabled) return;
      const s = resolveStyle(project, c, legacy);
      const point = anchorOf(s, c);
      if (!point) return;
      const node = el("div", "pl-cap", caps);
      node.style.cssText = `${blockCss(s, point)};visibility:hidden`;
      const text = el("span", "pl-cap-text", node);
      text.style.cssText = textCss(s);
      text.textContent = c.text.trim();
      probes.push({ c, s, point, node, text });
    });
    const boxes = probes.map(({ c, s, point, node, text }) => {
      const r = node.getBoundingClientRect();
      const lines = lineCount(text.getClientRects());
      node.remove();
      const pad = s.box ? s.boxPadding : 0;
      const y = point.y * 1080;
      const h = lines * s.size;
      return { key: c.id, start: c.start, end: c.end, left: (r.left - frame.left) * k - pad,
        right: (r.right - frame.left) * k + pad, top: y - h / 2 - pad, bottom: y + h / 2 + pad };
    });
    shiftCache = { project, height, shifts: stackDragged(boxes) };
    return shiftCache.shifts;
  }

  // A boxed caption's boxes go on a copy of its filled text in the same grid cell, before (under) the text, so
  // no line's box covers the line above it (boxCss in lib/caption-style.js).
  function underlayBox(node, text, s) {
    const back = text.cloneNode(true);
    back.className = "pl-cap-box";
    back.style.cssText = boxCss(s);
    back.setAttribute("aria-hidden", "true");
    const layer = document.createElement("div");
    layer.className = "pl-cap-layer";
    layer.append(back);
    node.prepend(layer);
  }

  // Each caption in its style: in its top/middle/bottom row, or pinned where it was dragged (lib/caption-style.js),
  // moved off any dragged caption shown before it.
  function drawCaptions(t) {
    if (drag || held) return;
    const active = shownCaptions(project).filter((c) => c.start <= t && t < c.end && (c.text || "").trim() && !c.disabled);
    const shifts = dragShifts();
    const looks = active.map((c) => {
      const s = resolveStyle(project, c, legacy);
      const at = anchorOf(s, c);
      const point = at && { x: at.x, y: at.y + (shifts.get(c.id) || 0) / 1080 };
      const kt = s.highlight ? ktvMarks(c) : null; // KTV lyrics wipe; else CP-13 voice karaoke
      return { c, s, point, row: ZONES.includes(c.position) ? c.position : "bottom", kt,
        lit: s.highlight && !kt ? litCount(project, c, t) : null };
    });
    const key = JSON.stringify(looks.map((k) => [k.c.id, k.row, k.c.text, k.s, k.point, k.lit, k.kt, k.c.start, k.c.end]));
    if (key !== capKey) {
      capKey = key;
      ktvCells = [];
      moving = [];
      ZONES.forEach((z) => zones[z].replaceChildren());
      caps.querySelectorAll(":scope > .pl-cap").forEach((n) => n.remove());
      for (const look of looks) {
        const node = el("div", look.s.box ? "pl-cap has-box" : "pl-cap", look.point ? caps : zones[look.row]);
        node.style.cssText = blockCss(look.s, look.point);
        const text = el("span", "pl-cap-text", look.s.box ? el("div", "pl-cap-layer", node) : node);
        text.style.cssText = textCss(look.s);
        const kind = motionKind(look.s);
        let cells = null;
        if (look.kt) ktvCells.push({ start: look.c.start, cells: fillKtv(text, look.c.text.trim(), look.kt, look.s) });
        else if (kind === "type") cells = fillTyped(text, look.c.text.trim());
        else fillCaption(text, look.c.text.trim(), look.lit, look.s); // lit: CP-13 karaoke
        if (look.s.box) underlayBox(node, text, look.s);
        if (kind !== "none") moving.push({ node, cells, s: look.s, c: look.c });
        node.addEventListener("pointerdown", (e) => startDrag(e, node, look));
      }
      ZONES.forEach((z) => {
        zones[z].style.cssText = zonePad(z, looks.filter((k) => !k.point && k.row === z).map((k) => k.s));
      });
    }
    for (const k of ktvCells) paintKtv(k.cells, t - k.start);
    for (const m of moving) paintMotion(m.node, m.cells, m.s, m.c, t - m.c.start);
  }

  // Dragging a caption: it leaves its row, follows the pointer and is dropped at a new anchor. A press
  // without movement stays a click on the stage (play/pause).
  function startDrag(e, node, look) {
    if (e.button !== 0 || !hooks.onCaptionMove || drag || (hooks.dragDisabled && hooks.dragDisabled())) return;
    e.stopPropagation();
    e.preventDefault();
    releaseFocus();
    const box = caps.getBoundingClientRect();
    const r = node.getBoundingClientRect();
    const edge = { left: r.left, right: r.right }[look.s.align] ?? (r.left + r.right) / 2;
    drag = {
      node, look, box, id: e.pointerId, x0: e.clientX, y0: e.clientY, moved: false, point: null,
      ax: (edge - box.left) / box.width, ay: ((r.top + r.bottom) / 2 - box.top) / box.height,
    };
    window.addEventListener("pointermove", onDragMove);
    window.addEventListener("pointerup", onDragEnd);
    window.addEventListener("pointercancel", onDragEnd);
  }

  function onDragMove(e) {
    const d = drag;
    if (!d || e.pointerId !== d.id) return;
    const dx = e.clientX - d.x0;
    const dy = e.clientY - d.y0;
    if (!d.moved && Math.hypot(dx, dy) < DRAG_START_PX) return;
    if (!d.moved) {
      d.moved = true;
      caps.appendChild(d.node);
      d.node.classList.add("is-dragging");
      d.node.dataset.scope = hooks.captionDragLabel ? hooks.captionDragLabel(d.look.c) : "";
    }
    d.point = { x: clamp01(d.ax + dx / d.box.width), y: clamp01(d.ay + dy / d.box.height) };
    d.node.style.cssText = blockCss(d.look.s, d.point);
    d.node.classList.toggle("label-below", d.point.y < 0.15);
  }

  function onDragEnd(e) {
    const d = drag;
    if (!d || e.pointerId !== d.id) return;
    drag = null;
    window.removeEventListener("pointermove", onDragMove);
    window.removeEventListener("pointerup", onDragEnd);
    window.removeEventListener("pointercancel", onDragEnd);
    if (!d.moved) return;
    swallowClick();
    d.node.classList.remove("is-dragging", "label-below");
    capKey = "";
    if (e.type !== "pointerup" || !d.point) {
      rerender();
      return;
    }
    held = true;
    const unhold = () => {
      if (!held) return;
      held = false;
      capKey = "";
      rerender();
    };
    // Normally setProject ends the hold; this covers a failed or unchanged move.
    Promise.resolve(hooks.onCaptionMove(d.look.c, d.point)).then(
      (res) => (res && res.changed ? setTimeout(unhold, HOLD_MS) : unhold()),
      unhold,
    );
  }

  // The click that follows a drag must not reach the stage, which would toggle playback.
  function swallowClick() {
    const stop = (ev) => ev.stopPropagation();
    window.addEventListener("click", stop, { capture: true, once: true });
    setTimeout(() => window.removeEventListener("click", stop, { capture: true }), 0);
  }

  // One element per picture-in-picture clip, stacked by track; a clip whose file changed gets a new one.
  function syncOverlays() {
    const seen = new Set();
    (project.layers || []).forEach((layer, z) => {
      for (const item of project.overlays || []) {
        const media = (project.media || {})[item.mediaId];
        if (item.layer !== layer.id || !media || !["image", "video"].includes(media.kind) || item.disabled) continue;
        seen.add(item.id);
        const src = fileUrl(project.id, playFile(media, scale));
        let ov = pips.get(item.id);
        if (ov && ov.src !== src) {
          if (ov.video) release(ov.node);
          unroute(ov.node);
          ov.node.remove();
          ov = null;
        }
        if (!ov) {
          const video = media.kind === "video";
          const node = el(video ? "video" : "img", "pl-pip-item", pip);
          ov = { node, src, video, pendingSeek: null };
          if (video) {
            node.preload = "auto";
            node.playsInline = true;
            node.disablePictureInPicture = true;
            const holder = ov;
            node.addEventListener("seeked", () => (holder.pendingSeek != null ? seekTo(node, holder, holder.pendingSeek) : rerender()));
            node.addEventListener("loadedmetadata", rerender);
          } else {
            node.alt = "";
            node.draggable = false;
          }
          if (!video) node.src = src; // a video loads near the playhead, see drawOverlays
          pips.set(item.id, ov);
        }
        ov.raw = item;
        ov.item = framed(item, media, project.settings.width, project.settings.height);
        ov.layer = layer;
        ov.media = media;
        ov.node.style.zIndex = String(3 * z + 1); // a lifted person goes between tracks (liftSlots)
        shadeOverlay(ov);
        place(ov, 0);
      }
    });
    for (const [id, ov] of pips) {
      if (seen.has(id)) continue;
      if (ov.video) release(ov.node);
      unroute(ov.node);
      ov.node.remove();
      pips.delete(id);
    }
  }

  // Position, size and opacity of a picture-in-picture clip local seconds into it (keyframes move them).
  function place(ov, local) {
    const { media, node } = ov;
    const item = overlayDraft && overlayDraft.id === ov.raw.id
      ? framed({ ...ov.raw, ...overlayDraft.patch }, media, project.settings.width, project.settings.height) : ov.item;
    const { width, height } = project.settings;
    const pct = (v) => `${(Number(v) * 100).toFixed(3)}%`;
    const w = Number(valueAt(item, "w", local, 0.35));
    const st = node.style;
    const moved = mover.draftFor(item.id); // being dragged or nudged
    st.left = pct(moved ? moved.x : valueAt(item, "x", local, 0));
    st.top = pct(moved ? moved.y : valueAt(item, "y", local, 0));
    st.width = pct(w);
    st.height = pct(overlayHeight({ w }, media, width, height));
    st.opacity = String(clamp01(Number(valueAt(item, "opacity", local, 1))));
    Object.assign(st, overlayShape(item, Number(valueAt(item, "rotation", local, 0)) || 0));
    // A shrunk 滿版 clip fills the frame around it with its colour, fading with it (backdrop in overlayshape.py).
    st.boxShadow = item.full && item.fullBg && fullFit(item) < 1 ? `0 0 0 100vmax ${item.fullBg}` : "";
  }

  // An SVG filter kept under id, rebuilt from markup(filter id) under a new filter id whenever key changes.
  function cachedFilter(id, key, markup) {
    let f = filters.get(id);
    if (f && f.key === key) return f.fid;
    if (f) f.node.remove();
    const fid = `${filterPrefix}-${++filterSeq}`;
    defs.insertAdjacentHTML("beforeend", markup(fid));
    f = { key, fid, node: defs.lastElementChild };
    filters.set(id, f);
    return fid;
  }

  // The SVG filter of one adjustment's or shot's grade.
  function filterFor(id, grade) {
    return cachedFilter(id, `${compare}${JSON.stringify(grade)}`, (fid) => filterMarkup(fid, grade, compare));
  }

  function dropUnusedFilters() {
    const ids = new Set((project.adjustments || []).map((a) => a.id));
    for (const s of project.shots || []) if (s.grade) ids.add(`shot:${s.id}`);
    for (const o of project.overlays || []) if (o.chroma && o.chroma.on) ids.add(`chroma:${o.id}`);
    for (const o of project.overlays || []) if (o.grade) ids.add(`ograde:${o.id}`);
    for (const s of project.shots || []) if (s.chroma && s.chroma.on) ids.add(`key:${s.id}`);
    for (const [id, f] of filters) {
      if (ids.has(id)) continue;
      f.node.remove();
      filters.delete(id);
    }
  }

  // Every adjustment layer over t, earliest start first (the order export.py chains its LUTs in).
  function drawGrade(t) {
    const refs = [];
    let op = 1;
    if (!(project.tracks || {}).adjustHidden) {
      const active = (project.adjustments || [])
        .filter((a) => !a.hidden && t >= Number(a.start || 0) && t < Number(a.start || 0) + Number(a.length || 0))
        .sort((a, b) => Number(a.start || 0) - Number(b.start || 0));
      const fps = Math.max(1, Number(project.settings.fps) || 24);
      for (const a of active) {
        const start = Number(a.start || 0);
        const grade = gradeDraft && gradeDraft.id === a.id
          ? gradeDraft.grade
          : steppedAt(a, "grade", t - start, Math.min(Number(a.length || 0), total - start), fps);
        if (!isNeutral(grade)) refs.push(`url(#${filterFor(a.id, grade)})`);
        op *= clamp01(Number(valueAt(a, "opacity", t - start, 1)));
      }
    }
    if (op !== dimOpacity) {
      dimOpacity = op;
      dim.style.opacity = op < 1 ? String(1 - op) : "";
    }
    const capsOp = project.settings.gradeCaptions && op < 1 ? String(op) : "";
    if (caps.style.opacity !== capsOp) caps.style.opacity = capsOp;
    const css = refs.join(" ");
    const capsCss = project.settings.gradeCaptions ? css : "";
    if (css !== filterCss) {
      filterCss = css;
      graded.style.filter = css;
    }
    if (capsCss !== capsFilterCss) {
      capsFilterCss = capsCss;
      caps.style.filter = capsCss;
    }
  }

  // A hidden track keeps its sound and a muted one its picture, as in the export.
  function drawOverlays(t, playing, g) {
    for (const ov of pips.values()) {
      const { item, layer, node } = ov;
      const local = t - Number(item.start || 0);
      const on = local >= 0 && local < Number(item.length || 0) && t < total;
      node.style.display = on && !layer.hidden ? "block" : "";
      if (on && ((item.keyframes && item.keyframes.length) || mover.draftFor(item.id) || ov.stale)) {
        place(ov, local);
        ov.stale = false;
      }
      if (on) shadeOverlay(ov); // a grade being dragged (gradeDraft) shows without a project change
      if (!ov.video) continue;
      const clipRate = clipSpeed(item, "video"); // file seconds per timeline second
      const speed = Math.min(MAX_RATE, last.rate * clipRate);
      if (!on || !playing) {
        if (!node.paused) node.pause();
        if (!on) {
          // A clip about to come on waits at its in point; any other lets go of its file (CUE_LEAD).
          if (local < 0 && local > -CUE_LEAD * speed) {
            if (!node.hasAttribute("src")) node.src = ov.src;
            if (Math.abs(node.currentTime - Number(item.in || 0)) > DRIFT_PAUSED) seekTo(node, ov, Number(item.in || 0));
          } else if (node.hasAttribute("src")) {
            release(node);
          }
          continue;
        }
      }
      if (!node.hasAttribute("src")) node.src = ov.src;
      const target = Number(item.in || 0) + local * clipRate;
      const silent = layer.muted || (lead && sound.owns(`p:${item.id}`)); // the sample clock plays its sound
      setGain(node, silent ? 0 : Number(valueAt(item, "volume", local, 1)) * g, layer.id);
      if (playing) {
        follow(node, ov, target, speed, lead);
      } else if (Math.abs(node.currentTime - target) > DRIFT_PAUSED) {
        seekTo(node, ov, target);
      }
    }
  }

  // rate: the clock's playback speed (J/L pressed again plays faster). While the sound's start waits for its
  // first second (player-audio.js), picture and sound hold where they are.
  function render(t, playing, rate = 1) {
    last = { t, playing, rate: Math.max(1, Math.abs(rate)), raw: rate };
    if (!project) return;
    lead = playing && sound.leads(rate);
    const moving = sound.draw(t, playing, lead, last.rate);
    const g = projectFade(t);
    const flags = project.tracks || {};
    drawPicture(t, moving, flags.videoMuted ? 0 : g);
    layers.style.opacity = flags.videoHidden ? "0" : "";
    // The playhead parked at the end shows the export's last frame, as the shot picture holds its own.
    const fps = Math.max(1, Number(project.settings.fps) || 24);
    const shown = total > 0 && t >= total ? Math.max(0, (Math.ceil(total * fps - 1e-6) - 1) / fps) : t;
    drawOverlays(shown, moving, g);
    drawGrade(shown);
    drawCaptions(shown);
    fade.style.opacity = String(1 - g);
    mover.draw();
  }

  // Frames the browser dropped (P2-5) since the last call with restart; an element that loads another file
  // counts again from 0, so a smaller count than last time is all new.
  let seenDrops = new WeakMap();
  let drops = 0;
  function droppedFrames(restart) {
    if (restart) {
      seenDrops = new WeakMap();
      drops = 0;
    }
    const videos = slots.map((s) => s.video);
    for (const ov of pips.values()) if (ov.video) videos.push(ov.node);
    for (const v of videos) {
      const n = v.getVideoPlaybackQuality().droppedVideoFrames;
      const was = restart ? n : seenDrops.get(v) || 0;
      drops += n >= was ? n - was : n;
      seenDrops.set(v, n);
    }
    return drops;
  }

  // True while a visible video is still seeking or buffering; the player holds the clock meanwhile.
  // Near the end of a file there is no "future data" to buffer, so that is not counted as waiting.
  function waiting() {
    return slots.some((s) => {
      const v = s.video;
      if (s.mode !== "video" || s.root.style.visibility === "hidden") return false;
      if (v.seeking) return true;
      return v.readyState < 3 && !v.ended && !(v.duration - v.currentTime < 0.25);
    });
  }

  return {
    render,
    // nextLegacy: the old export caption size, still the size of the built-in caption look.
    setProject(next, nextClips, nextLegacy = 52) {
      project = next;
      clips = nextClips;
      legacy = nextLegacy;
      total = sequenceDuration(clips);
      capKey = "";
      held = false;
      sound.sync();
      mover.sync();
      syncOverlays();
      dropUnusedFilters();
      rerender();
    },
    // id: the overlay the preview may drag and nudge (the selected p5 card), null for none.
    setMovable(id) {
      mover.setMovable(id);
    },
    // draft: {id, grade} shown in place of that adjustment's, shot's or upper clip's saved grade while it is edited;
    // null ends it.
    setGradeDraft(draft) {
      gradeDraft = draft;
      rerender();
    },
    // draft: {id, masks} shown in place of that shot's saved masks while one is being edited; null ends it.
    setMaskDraft(draft) {
      maskDraft = draft;
      rerender();
    },
    // draft: {id, transform} shown in place of that shot's saved transform while it is being edited; null ends it.
    setTransformDraft(draft) {
      transformDraft = draft;
      rerender();
    },
    // draft: {id, patch} laid over that upper clip while its transform is being edited; null ends it.
    setOverlayDraft(draft) {
      for (const d of [overlayDraft, draft]) if (d && pips.has(d.id)) pips.get(d.id).stale = true;
      overlayDraft = draft;
      rerender();
    },
    // on: every grade (shots and adjustment layers) shows on the right half only, the left half ungraded.
    setCompare(on) {
      compare = !!on;
      rerender();
    },
    setSolo(keys) {
      solo = keys || [];
      rerender();
    },
    // next: the store's voiceStems; mode: its voiceMonitor.
    setVoice(next, mode) {
      stems = next || {};
      monitor = mode;
      rerender();
    },
    setPreviewScale(n) {
      scale = n;
      if (project) syncOverlays();
      rerender();
    },
    setVolume(nextLevel, nextMuted) {
      level = clamp01(Number(nextLevel));
      muted = !!nextMuted;
      setMonitor(level, muted);
      rerender();
    },
    isWaiting: waiting,
    droppedFrames,
    // The sample clock (player-audio.js) leads at clock rate `rate`; soundStart starts it at timeline seconds t,
    // soundTime gives the timeline seconds heard at rAF time `now` (null while its start waits).
    soundLeads(rate) {
      return !!project && sound.leads(rate);
    },
    soundStart(t, loop) {
      looping = !!loop;
      sound.start(t, loop);
    },
    soundTime(now, loop) {
      looping = !!loop;
      return project ? sound.time(now, loop) : null;
    },
    // The paused playhead moved to timeline seconds t: a short piece of the sound there plays (P2-3).
    scrub(t) {
      if (project) sound.scrub(t);
    },
    // Playing backwards at clock rate `rate`, at timeline seconds t (null: not playing backwards): the sound plays
    // backwards with it (P2-4).
    reverse(t, rate) {
      sound.reverse(project ? t : null, rate);
    },
    // While the clock is held, sound and picture-in-picture wait with it; left playing they ran ahead and jumped
    // back when it moved on, heard as a stutter.
    hold() {
      sound.hold();
      for (const ov of pips.values()) if (ov.video && !ov.node.paused) ov.node.pause();
    },
    destroy() {
      sized.disconnect();
      if (drag) onDragEnd({ pointerId: drag.id, type: "pointercancel" });
      mover.destroy();
      const drop = (media) => {
        release(media);
        unroute(media);
      };
      slots.forEach((s) => drop(s.video));
      sound.destroy();
      pips.forEach((ov) => ov.video && drop(ov.node));
      pips.clear();
      host.replaceChildren();
    },
  };
}
