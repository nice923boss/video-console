// Multicam panel (多機位) left of the preview: every camera that recorded the moment at the playhead, playing in step
// with the player, and per camera a 畫面 and a 聲音 button that switch the picture and the sound on their own from the
// playhead to the next switch point, each with a 整段 button that switches all of the selected camera clip, else
// of the stretch between the switch points around the playhead (POST /edit mcPicture, mcAudio, whole: true, id, in
// app/vc/multicam.py). Below, the shot's switch points as two rows (picture, sound);
// 對齊機位 runs the mcsync job that puts every file on one clock.
import { html, useEffect, useMemo, useRef, useState } from "../lib/h.js";
import { getState, setState, useStore } from "../lib/store.js";
import { api } from "../lib/api.js";
import { editCmd } from "../lib/actions.js";
import { submitJob } from "../lib/jobs-actions.js";
import { clock, onClock, setTime } from "../lib/clock.js";
import { fileUrl, fmtTime } from "../lib/format.js";
import { angleSpeed, angleTime, camLayers, levelGap, multicamAt, shotRows } from "../lib/multicam.js";
import { CAM_TRACK } from "../lib/sequence.js";
import { Button, IconButton } from "./ui.js";
import { Icon } from "./icons.js";
import { toast } from "./toast.js";

const PREVIEW_SCALE = 4;
const DRIFT = 0.25;        // seconds a playing card may drift from the player before it is put back
const LISTEN_MAX_DB = 36;  // most a quiet camera is brought up while auditioned
const LISTEN_SOLO = "mc:listen"; // a solo key no row has: the player's own sound stops while a camera is auditioned
const CAM_COLORS = ["#3b82f6", "#f59e0b", "#10b981", "#ec4899", "#8b5cf6", "#14b8a6", "#ef4444", "#84cc16"];

const requested = new Set(); // "pid:mediaId" asked for a 1/4 copy this session

// The file a card plays: the smallest preview copy, else the file itself.
const cardFile = (item) => item[`preview${PREVIEW_SCALE}`] || item.preview2 || item.file;
const hasCopy = (item) => !!(item[`preview${PREVIEW_SCALE}`] || item.preview2);

let audioCtx = null;
const routes = new WeakMap(); // video element -> GainNode

function listenGain(el, db) {
  audioCtx = audioCtx || new AudioContext();
  if (audioCtx.state === "suspended") audioCtx.resume();
  let gain = routes.get(el);
  if (!gain) {
    const src = audioCtx.createMediaElementSource(el);
    gain = audioCtx.createGain();
    const limit = audioCtx.createDynamicsCompressor();
    limit.threshold.value = -3;
    limit.ratio.value = 20;
    limit.attack.value = 0.003;
    limit.release.value = 0.1;
    src.connect(gain).connect(limit).connect(audioCtx.destination);
    routes.set(el, gain);
  }
  gain.gain.value = 10 ** (Math.min(LISTEN_MAX_DB, Math.max(-24, db)) / 20);
}

// The id of the selected timeline clip when it is a camera clip (a picture on a camera track, or a camera's sound).
function selectedCamClip(project) {
  const sel = getState().editSel;
  if (!sel) return undefined;
  if (sel.type === "overlay") {
    const o = (project.overlays || []).find((x) => x.id === sel.id);
    return o && camLayers(project).has(o.layer) ? o.id : undefined;
  }
  if (sel.type === "audio") {
    const a = (project.audio || []).find((x) => x.id === sel.id);
    return a && a.track === CAM_TRACK ? a.id : undefined;
  }
  return undefined;
}

// A key of what the panel shows, so the clock re-renders it only when that changes.
function viewKey(info) {
  if (!info) return "none";
  return [info.index, info.main ? info.main.root.id : "", info.angles.map((a) => a.mediaId).join(","),
    info.picture.mediaId, info.sound.mediaId, info.unsynced.map((o) => o.id).join(",")].join("|");
}

export function MulticamPanel({ project, clips, onClose }) {
  const jobs = useStore((s) => s.jobs);
  const pid = project.id;
  const [info, setInfo] = useState(() => multicamAt(project, clips, clock.time));
  const [listen, setListen] = useState(null);
  const keyRef = useRef("");
  const videos = useRef(new Map()); // card id -> {el, at(t), speed, live}
  const headRef = useRef(null);
  const savedSolo = useRef(undefined);

  // What the panel shows follows the playhead; the cards' pictures follow it every frame.
  useEffect(() => {
    // Whether what the panel shows changed; the re-render then puts the cards in step (their at() is per shot).
    const look = () => {
      const next = multicamAt(project, clips, clock.time);
      const key = viewKey(next);
      if (key === keyRef.current) return next;
      keyRef.current = key;
      setInfo(next);
      return null;
    };
    const follow = () => {
      const now = look();
      if (!now) return;
      if (headRef.current) {
        headRef.current.style.left = `${(100 * (clock.time - now.clip.start)) / Math.max(1e-3, now.clip.length)}%`;
      }
      for (const card of videos.current.values()) syncCard(card);
    };
    keyRef.current = "";
    follow();
    return onClock(follow);
  }, [project, clips]);

  // 1/4 preview copies of the angles shown, so several cards play as lightly as one.
  const angleIds = info ? info.angles.map((a) => a.mediaId) : [];
  useEffect(() => {
    const media = project.media || {};
    const want = angleIds.filter((id) => media[id] && !hasCopy(media[id]) && !requested.has(`${pid}:${id}`));
    if (!want.length) return;
    for (const id of want) requested.add(`${pid}:${id}`);
    api.post(`/api/projects/${encodeURIComponent(pid)}/preview-files`, { scale: PREVIEW_SCALE, mediaIds: want })
      .catch(() => { for (const id of want) requested.delete(`${pid}:${id}`); });
  }, [pid, angleIds.join(",")]);

  // Auditioning: only that camera is heard (the player's sound waits under a solo no row has).
  useEffect(() => {
    for (const [id, card] of videos.current) {
      if (card.el) card.el.muted = id !== listen;
    }
    const { solo } = getState();
    if (listen) {
      if (savedSolo.current === undefined) savedSolo.current = solo;
      setState({ solo: { pid, keys: [LISTEN_SOLO] } });
    } else if (savedSolo.current !== undefined) {
      setState({ solo: savedSolo.current });
      savedSolo.current = undefined;
    }
  }, [listen]);
  useEffect(() => () => {
    if (savedSolo.current !== undefined) setState({ solo: savedSolo.current });
  }, []);
  useEffect(() => { if (listen && !(info && info.angles.some((a) => a.mediaId === listen))) setListen(null); }, [info]);

  // The volume of an auditioned card follows its gap to the shot's own camera.
  useEffect(() => {
    const entry = listen && videos.current.get(listen);
    if (entry && entry.el && info) listenGain(entry.el, levelGap(info.main, (project.media || {})[listen]));
  }, [listen, info]);

  const syncJob = (jobs || []).find((j) => j.pid === pid && j.kind === "mcsync" && (j.status === "queued" || j.status === "running"));
  const align = () => submitJob("mcsync", null, {});

  const head = html`<div class="mc-head">
    <${Icon} name="camera" size=${16} />
    <b class="grow">多機位</b>
    <${Button} size="sm" kind="ghost" icon="link" busy=${!!syncJob} onClick=${align}
      title="比對所有影片的聲音，把同一時間錄的檔排到同一個時間上（只要做一次；加了新素材再做一次）">
      ${syncJob ? `對齊中 ${Math.round((syncJob.progress || 0) * 100)}%` : "對齊機位"}<//>
    <${IconButton} icon="x" size=${15} title="關閉多機位" onClick=${onClose} />
  </div>`;

  if (!info) return html`<aside class="mc-panel">${head}<p class="mc-note dim">播放頭這裡沒有鏡頭。</p></aside>`;
  const { clip, main, angles, picture, sound, unsynced } = info;
  const fps = Number(project.settings && project.settings.fps) || 30;
  const cmd = (name, mediaId) => editCmd({ cmd: name, t: clock.time, mediaId });
  // All of the selected camera clip, else of the stretch at the playhead; a camera that recorded only part of it
  // is said so (the rest stays as it was).
  const wholeCmd = (name, mediaId) => editCmd({
    cmd: name, t: clock.time, mediaId, whole: true, id: selectedCamClip(project),
  }).then((res) => {
    if (res && res.partial) toast(res.label.replace(/^多機位：/, ""), { level: "warn" });
  });

  const cams = [main ? main.root.sync.cam : "", ...angles.map((a) => a.cam)].filter(Boolean);
  const colorOf = (cam) => CAM_COLORS[Math.max(0, cams.indexOf(cam)) % CAM_COLORS.length];

  const register = (id, at, speed, live) => (el) => {
    if (!el) {
      videos.current.delete(id);
      return;
    }
    el.muted = id !== listen;
    const card = { el, at, speed, live };
    videos.current.set(id, card);
    syncCard(card);
  };

  const cards = [];
  if (clip.source === "video") {
    const take = clip.take;
    cards.push({
      id: "main", cam: main ? main.root.sync.cam : "", name: take.name || (main && main.root.name) || "", file: cardFile(take),
      live: hasCopy(take), at: (t) => clip.in + (t - clip.start) * clip.speed, speed: clip.speed, hasAudio: !!take.hasAudio,
      ratio: take.width && take.height ? `${take.width}/${take.height}` : "16/9",
    });
  }
  for (const a of angles) {
    const root = project.media[a.mediaId];
    cards.push({
      id: a.mediaId, cam: a.cam, name: a.name, file: cardFile(root), live: hasCopy(root),
      at: (t) => angleTime(project, clip, main, a.mediaId, t), speed: angleSpeed(clip, main, root), hasAudio: a.hasAudio,
      gap: levelGap(main, root), ratio: root.width && root.height ? `${root.width}/${root.height}` : "16/9",
    });
  }

  const card = (c) => {
    const isMain = c.id === "main";
    const onPic = picture.mediaId === c.id && !picture.cutaway;
    const onSnd = sound.mediaId === c.id;
    return html`<div key=${c.id} class=${`take mc-card ${onPic ? "is-active" : ""}`} style=${`--cam:${colorOf(c.cam)}`}>
      <div class="mc-thumb" style=${`aspect-ratio:${c.ratio}`} onClick=${() => cmd("mcPicture", c.id)}
          title=${`畫面切到${c.cam ? ` ${c.cam} 機` : "這個機位"}（從播放頭到下一個切換點）`}>
        <video ref=${register(c.id, c.at, c.speed, c.live)} src=${fileUrl(pid, c.file)} muted playsinline preload="auto"
          disablepictureinpicture></video>
        <span class="mc-cam">${c.cam ? `${c.cam} 機` : "主機位"}${isMain ? "・主" : ""}</span>
        <span class="mc-badges">
          ${onPic && html`<span class="take-badge mc-badge"><${Icon} name="video" size=${11} />畫面</span>`}
          ${onSnd && html`<span class="take-badge mc-badge mc-badge-snd"><${Icon} name="volume" size=${11} />聲音</span>`}
        </span>
        ${!c.live && !isMain && html`<span class="mc-wait" title="正在製作 1/4 預覽檔；做好前播放時小畫面會斷斷續續">預覽檔製作中</span>`}
      </div>
      <div class="take-meta"><span class="take-name" title=${c.name}>${c.name}</span></div>
      <div class="mc-foot">
        <span class="mc-pair">
          <${Button} size="sm" kind=${onPic ? "primary" : "default"} icon="video" onClick=${() => cmd("mcPicture", c.id)}
            title="畫面用這個機位（從播放頭到下一個切換點）">畫面<//>
          <${Button} size="sm" onClick=${() => wholeCmd("mcPicture", c.id)}
            title=${isMain ? "選取的機位片段整段切回主機位（沒選就是播放頭所在的那一段，前後切換點之間）"
              : "選取的機位片段整段換成這個機位（沒選就是播放頭所在的那一段；這台只錄到一部分時換它錄到的部分）"}>整段<//>
        </span>
        <span class="mc-pair">
          <${Button} size="sm" kind=${onSnd ? "primary" : "default"} icon="volume" disabled=${!c.hasAudio}
            onClick=${() => cmd("mcAudio", c.id)}
            title=${c.hasAudio ? "聲音用這個機位（從播放頭到下一個切換點，音量自動補到跟主機位一樣大）" : "這個檔沒有聲音"}>聲音<//>
          <${Button} size="sm" disabled=${!c.hasAudio} onClick=${() => wholeCmd("mcAudio", c.id)}
            title=${!c.hasAudio ? "這個檔沒有聲音" : isMain ? "選取的機位片段整段的聲音切回主機位（沒選就是播放頭所在的那一段）"
              : "選取的機位片段整段的聲音換成這個機位（沒選就是播放頭所在的那一段，音量自動補到跟主機位一樣大）"}>整段<//>
        </span>
        ${!isMain && html`
          <${IconButton} icon="headphones" size=${14} active=${listen === c.id} disabled=${!c.hasAudio}
            title=${listen === c.id ? "停止試聽" : `試聽：播放時只聽這個機位${c.gap > 0.5 ? `（自動放大 ${Math.min(LISTEN_MAX_DB, c.gap).toFixed(0)} dB）` : ""}`}
            onClick=${() => setListen(listen === c.id ? null : c.id)} />
          <${IconButton} icon="chevron-left" size=${14} title="這個機位提早 1 格（對不準時微調）"
            onClick=${() => editCmd({ cmd: "mcNudge", mediaId: c.id, delta: -1 / fps })} />
          <${IconButton} icon="chevron-right" size=${14} title="這個機位延後 1 格"
            onClick=${() => editCmd({ cmd: "mcNudge", mediaId: c.id, delta: 1 / fps })} />`}
      </div>
    </div>`;
  };

  return html`<aside class="mc-panel">
    ${head}
    <div class="mc-body">
      ${!main && html`<p class="mc-note">${clip.source === "video"
        ? "這個鏡頭的素材還沒對齊機位。按上方「對齊機位」，VC 會比對每個影片的聲音，把同時間錄的檔排到同一個時間上。"
        : "這個鏡頭不是影片，沒有其他機位。"}</p>`}
      ${main && !angles.length && html`<p class="mc-note dim">這個時間點沒有其他機位錄到。</p>`}
      ${picture.cutaway && html`<p class="mc-note dim">畫面現在是插入的 ${picture.cam} 機片段（拍攝時間跟這個鏡頭不同）；按某個機位的「畫面」會換掉它。</p>`}
      ${main && html`<${SwitchBar} project=${project} clip=${clip} colorOf=${colorOf} headRef=${headRef} />`}
      <div class="mc-grid">${cards.map(card)}</div>
      ${unsynced.length > 0 && html`<div class="mc-unsynced">
        <div class="dim">播放頭有還沒對齊的上層影片：已經手動對準下方鏡頭的，可以用它對齊整個檔。</div>
        ${unsynced.map((o) => html`<div key=${o.id} class="mc-unsynced-row">
          <span class="grow" title=${o.name || ""}>${o.name || "上層片段"}</span>
          <${Button} size="sm" icon="link" onClick=${() => editCmd({ cmd: "mcSyncFromOverlay", id: o.id })}
            title="照這個片段現在的位置對齊它的整個檔（聲音對不上時用）">用這段對齊<//>
        </div>`)}
      </div>`}
    </div>
  </aside>`;
}

// Keeps a card's video in step with the player: seeks while paused, plays along (at the camera's speed) while playing.
function syncCard({ el, at, speed, live }) {
  if (!el) return;
  const s = at(clock.time);
  const dur = el.duration || Infinity;
  if (s == null || s < 0 || s > dur) {
    if (!el.paused) el.pause();
    return;
  }
  const playing = clock.playing && clock.rate > 0 && live;
  if (!playing) {
    if (!el.paused) el.pause();
    if (Math.abs(el.currentTime - s) > 0.02) el.currentTime = s; // a new seek replaces one under way
    return;
  }
  const rate = Math.min(16, Math.max(0.0625, speed * clock.rate));
  if (Math.abs(el.playbackRate - rate) > 1e-3) el.playbackRate = rate;
  if (el.paused) {
    el.currentTime = s;
    el.play().catch(() => {});
  } else if (Math.abs(el.currentTime - s) > DRIFT && !el.seeking) {
    el.currentTime = s;
  }
}

// The shot's switch points: picture and sound, each piece in its camera's color; click to move the playhead there.
function SwitchBar({ project, clip, colorOf, headRef }) {
  const rows = useMemo(() => shotRows(project, clip), [project, clip]);
  const lo = clip.start;
  const len = Math.max(1e-3, clip.length);
  const seek = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    setTime(lo + (len * (e.clientX - r.left)) / Math.max(1, r.width));
  };
  const row = (label, pieces) => html`<div class="mc-row">
    <span class="mc-row-label dim">${label}</span>
    <div class="mc-row-lane" onClick=${seek}>
      ${pieces.map((p) => html`<i key=${p.a} class=${p.cutaway ? "is-cutaway" : ""}
        style=${`left:${(100 * (p.a - lo)) / len}%;width:${(100 * (p.b - p.a)) / len}%;background-color:${colorOf(p.cam)}`}
        title=${`${p.cam ? `${p.cam} 機` : "主機位"}${p.cutaway ? "（插入畫面，不同時間）" : ""}　${fmtTime(p.a)}～${fmtTime(p.b)}`}></i>`)}
    </div>
  </div>`;
  return html`<div class="mc-bar">
    ${row("畫面", rows.picture)}
    ${row("聲音", rows.sound)}
    <div class="mc-bar-head"><b ref=${headRef} style=${`left:${(100 * (clock.time - lo)) / len}%`}></b></div>
  </div>`;
}

