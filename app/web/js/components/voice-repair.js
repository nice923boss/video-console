// 修正語音: a misspoken caption said again in the lecturer's own cloned voice (Audio8Voice). The server
// cuts the footage under the caption into a muted clip of its own, slows it to the new line, and moves
// the picture, captions and sound after it along, so nothing later shifts against the lecturer.
import { html } from "../lib/h.js";
import { buildSequence, clipIndexAt } from "../lib/sequence.js";
import { submitJob } from "../lib/jobs-actions.js";
import { voiceClip } from "../lib/voice.js";
import { Button } from "./ui.js";

const HINT = "用這段影片裡講師的聲音念出修改後的字幕：原聲靜音，畫面放慢到新語音的長度，後面的畫面、字幕與聲音跟著往後移";

// Whether the caption lies on the lecturer's own footage: a video clip with sound holding the whole line.
function onFootage(project, cap) {
  const clips = buildSequence(project);
  const clip = clips[clipIndexAt(clips, cap.start + 1e-3)];
  return !!clip && clip.source === "video" && !!clip.take && !!clip.take.hasAudio
    && cap.end <= clip.start + clip.length + 0.05;
}

export function VoiceRepair({ project, cap, busy }) {
  const clip = voiceClip(project, cap.id);
  const repaired = !!clip && !!(((project.media || {})[clip.mediaId] || {}).source || {}).repair;
  if (!repaired && !onFootage(project, cap)) return null;
  const blank = !(cap.text || "").trim();
  return html`<div class="voice-row">
    <span class="dim" title=${HINT}>講師講錯字？</span>
    <span class="grow"></span>
    <${Button} size="sm" kind="ghost" icon="wand" disabled=${busy || blank} title=${HINT}
      onClick=${() => submitJob("voice", null, { captionId: cap.id, repair: true })}>
      ${repaired ? "重新用講師原聲修正" : "用講師原聲修正"}<//>
  </div>`;
}
