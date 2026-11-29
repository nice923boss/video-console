// 修改分鏡表 (vc/revision_report.py): pick the ZIP a client sent back from the review page and turn it into a web
// page beside it, one card per note on the review video's frame with the client's marks, and every picture or clip
// they attached shown and openable. Works without opening the project: the ZIP says where its notes belong.
import { html, useState } from "../lib/h.js";
import { api } from "../lib/api.js";
import { fmtTime } from "../lib/format.js";
import { openModal, Modal } from "../components/overlay.js";
import { Button, Empty, Spinner } from "../components/ui.js";
import { toastError } from "../components/toast.js";

const baseName = (path) => String(path || "").split(/[\\/]/).pop();

function Facts({ report, video }) {
  const source = video
    ? `${baseName(video.path)}（你選的影片，長 ${fmtTime(video.duration)}）`
    : report.found ? baseName(report.found) : "找不到";
  return html`<dl class="kv">
    <div><dt>壓縮檔</dt><dd title=${report.zip}>${baseName(report.zip)}</dd></div>
    <div><dt>影片</dt><dd>${report.name || "（未命名）"}</dd></div>
    <div><dt>審稿人</dt><dd>${report.by || "客戶"}，${report.at} 回傳</dd></div>
    <div><dt>意見</dt><dd>${report.notes} 則，附件 ${report.attachments} 個</dd></div>
    <div><dt>專案</dt><dd>${report.project ? report.project.name : "找不到原專案（可能已刪除或在別台電腦）"}</dd></div>
    <div><dt>擷取畫面</dt><dd title=${video ? video.path : report.found || ""}>${source}</dd></div>
  </dl>`;
}

function RevisionReportBody({ close }) {
  const [report, setReport] = useState(null);
  const [video, setVideo] = useState(null); // a video picked here, used over the one found
  const [busy, setBusy] = useState("");
  const [result, setResult] = useState(null);

  const run = async (label, fn, fallback) => {
    setBusy(label);
    try {
      await fn();
    } catch (err) {
      toastError(err, fallback);
    } finally {
      setBusy("");
    }
  };
  const pickZip = () => run("請在跳出的視窗選擇壓縮檔…", async () => {
    const { report: picked } = await api.post("/api/revision-report/pick");
    if (!picked) return;
    setReport(picked);
    setVideo(null);
    setResult(null);
  }, "讀不到這個壓縮檔");
  const pickVideo = () => run("請在跳出的視窗選擇審稿影片…", async () => {
    const { video: picked } = await api.post("/api/revision-report/pick-video", { zip: report.zip });
    if (!picked) return;
    setVideo(picked);
    setResult(null); // made from the other video: make it again from this one
  }, "無法使用這個影片");
  const build = () => run("正在擷取畫面並產生網頁…", async () => {
    setResult(await api.post("/api/revision-report", { zip: report.zip, video: video ? video.path : null }));
  }, "無法產生修改分鏡表");
  const open = (reveal) => run("", () => api.post("/api/revision-report/open", { page: result.page, reveal }),
    reveal ? "無法在檔案總管顯示" : "無法開啟網頁");

  let body;
  if (!report) {
    body = html`<${Empty} icon="message" title="把客戶回傳的 ZIP 變成修改分鏡表"
        actions=${html`<${Button} kind="primary" icon="upload" disabled=${!!busy} onClick=${pickZip}>選擇 ZIP…<//>`}>
      ${"每則意見一張卡片：審稿影片在那個時間點的畫面、客戶畫的紅框箭頭、說明文字，附上的照片與影片可直接點開。"
        + "網頁存在 ZIP 旁邊的資料夾，可以整個資料夾轉給別人看。"}<//>`;
  } else {
    const noVideo = !video && !report.found;
    body = html`<div class="rr-body">
      <${Facts} report=${report} video=${video} />
      ${!video && report.foundNote && html`<div class="note note-info"><span class="note-text">${report.foundNote}</span></div>`}
      ${noVideo && html`<div class="note note-warn"><span class="note-text">
        找不到審稿影片，卡片會改用專案目前的鏡頭縮圖（不是客戶看到的那一格）。手上有審稿影片的話，按「選擇審稿影片」。
      </span></div>`}
      ${result && html`<div class="note note-ok"><span class="note-text">
        <b>已產生修改分鏡表</b>：${result.notes} 則意見、${result.frames} 張畫面，存在「${baseName(result.folder)}」。
      </span></div>`}
      ${result && result.warnings.filter((w) => w !== report.foundNote).map((w) => html`<div class="note note-warn">
        <span class="note-text">${w}</span></div>`)}
    </div>`;
  }

  const footer = html`<span class="modal-foot-note dim">${busy && html`<${Spinner} size=${13} /> ${busy}`}</span>
    ${report && html`<${Button} icon="upload" disabled=${!!busy} onClick=${pickZip}>換一個 ZIP…<//>
      <${Button} icon="film" disabled=${!!busy} onClick=${pickVideo}>選擇審稿影片…<//>`}
    ${result ? html`<${Button} icon="folder-open" disabled=${!!busy} onClick=${() => open(true)}>在檔案總管顯示<//>
        <${Button} kind="primary" icon="external" disabled=${!!busy} onClick=${() => open(false)}>開啟網頁<//>`
      : report && html`<${Button} kind="primary" icon="grid" disabled=${!!busy} onClick=${build}>產生修改分鏡表<//>`}
    <${Button} onClick=${() => close(null)}>關閉<//>`;
  return html`<${Modal} title="修改分鏡表" width=${700} footer=${footer} onClose=${() => close(null)}
      backdropClose=${!busy}>
    ${body}
  <//>`;
}

export function openRevisionReport() {
  return openModal((close) => html`<${RevisionReportBody} close=${close} />`);
}
