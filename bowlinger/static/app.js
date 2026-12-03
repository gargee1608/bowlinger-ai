const uploadForm = document.querySelector("#upload-form");
const uploadError = document.querySelector("#upload-error");
const uploadButton = document.querySelector("#upload-button");
const statusPanel = document.querySelector("#status-panel");
const statusPill = document.querySelector("#status-pill");
const sessionIdEl = document.querySelector("#session-id");
const jobError = document.querySelector("#job-error");
const resultEl = document.querySelector("#result");
const userKeyInput = document.querySelector("#user-key");

const storageLine = document.querySelector("#storage-line");
const storedKey = localStorage.getItem("bowlinger_user_key");
if (storedKey) {
  userKeyInput.value = storedKey;
  refreshStorage();
}

const demoButton = document.querySelector("#demo-button");
const demoError = document.querySelector("#demo-error");
const lookupForm = document.querySelector("#lookup-form");
const lookupId = document.querySelector("#lookup-id");
const lookupError = document.querySelector("#lookup-error");

let pollTimer = null;

function sessionFromLocation() {
  const query = new URLSearchParams(location.search).get("session");
  if (query) return query;
  const match = location.pathname.match(/^\/s\/([^/]+)/);
  return match ? decodeURIComponent(match[1]) : null;
}

demoButton.addEventListener("click", async () => {
  demoError.hidden = true;
  demoButton.disabled = true;
  const body = new FormData();
  if (userKeyInput.value.trim()) body.set("user_key", userKeyInput.value.trim());
  try {
    const response = await fetch("/api/demo", { method: "POST", body });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "Demo failed");
    remember(payload);
    showSession(payload);
    poll(payload.session_id);
  } catch (error) {
    demoError.hidden = false;
    demoError.textContent = error.message;
  } finally {
    demoButton.disabled = false;
  }
});

lookupForm.addEventListener("submit", (event) => {
  event.preventDefault();
  lookupError.hidden = true;
  openSession(lookupId.value.trim());
});

const youtubeButton = document.querySelector("#youtube-button");
const youtubeUrl = document.querySelector("#youtube-url");
const youtubeError = document.querySelector("#youtube-error");

youtubeButton.addEventListener("click", async () => {
  youtubeError.hidden = true;
  youtubeButton.disabled = true;
  const body = new FormData();
  body.set("url", youtubeUrl.value.trim());
  body.set("preview", "1");
  if (userKeyInput.value.trim()) body.set("user_key", userKeyInput.value.trim());
  try {
    const response = await fetch("/api/sessions/youtube", { method: "POST", body });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "YouTube download failed");
    remember(payload);
    showSession(payload);
    if (payload.status === "preview") showPreview(payload);
    else poll(payload.session_id);
  } catch (error) {
    youtubeError.hidden = false;
    youtubeError.textContent = error.message;
  } finally {
    youtubeButton.disabled = false;
  }
});

uploadForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  uploadError.hidden = true;
  uploadButton.disabled = true;
  const body = new FormData(uploadForm);
  body.set("preview", "1");
  if (!userKeyInput.value.trim()) body.delete("user_key");
  try {
    const response = await fetch("/api/sessions", { method: "POST", body });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "Upload failed");
    remember(payload);
    showSession(payload);
    if (payload.status === "preview") showPreview(payload);
    else poll(payload.session_id);
  } catch (error) {
    uploadError.hidden = false;
    uploadError.textContent = error.message;
  } finally {
    uploadButton.disabled = false;
  }
});

function formatBytes(bytes) {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${bytes} B`;
}

async function refreshStorage() {
  const key = userKeyInput.value.trim();
  if (!key) return;
  const response = await fetch(`/api/users/${encodeURIComponent(key)}`);
  if (!response.ok) return;
  const usage = await response.json();
  storageLine.hidden = false;
  storageLine.textContent = `${formatBytes(usage.used_bytes)} of ${formatBytes(usage.quota_bytes)} used. The oldest session is removed first when a new video does not fit.`;
}

function remember(payload) {
  if (!payload.user_key) return;
  localStorage.setItem("bowlinger_user_key", payload.user_key);
  userKeyInput.value = payload.user_key;
  refreshStorage();
}

async function openSession(sessionId) {
  const response = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}`);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    lookupError.hidden = false;
    lookupError.textContent = payload.detail || "Session not found";
    return;
  }
  showSession(payload);
  if (payload.status === "preview") showPreview(payload);
  else if (payload.status === "queued" || payload.status === "running") poll(payload.session_id);
}

function showSession(payload) {
  statusPanel.hidden = false;
  sessionIdEl.textContent = payload.session_id;
  lookupId.value = payload.session_id;
  const next = `/s/${payload.session_id}`;
  if (location.pathname !== next) history.replaceState(null, "", next);
  setStatus(payload.status);
  const sessionHint = document.querySelector("#session-hint");
  if (sessionHint) {
    sessionHint.textContent = payload.status === "preview"
      ? "Draw a detection box on the preview, or leave it empty to use the whole frame, then start analysis."
      : "Save this id. Anyone with it can open the result. This page keeps asking until the job finishes.";
  }
  const previewPanel = document.querySelector("#preview-panel");
  if (previewPanel && payload.status !== "preview") previewPanel.hidden = true;
  const progressLine = document.querySelector("#progress-line");
  if (progressLine) {
    const moving = payload.status === "running" || payload.status === "queued";
    if (moving && !payload.result) {
      const progress = payload.progress;
      progressLine.hidden = false;
      progressLine.textContent = progress
        ? `${progress.stage} — ${progress.percent}%`
        : "Starting analysis… — 0%";
    } else if (payload.status === "running") {
      const progress = payload.progress;
      progressLine.hidden = false;
      progressLine.textContent = progress
        ? `${progress.stage} — ${progress.percent}%`
        : "Starting analysis… — 0%";
    } else {
      progressLine.hidden = true;
    }
  }
  jobError.hidden = !payload.error;
  jobError.textContent = payload.error || "";
  const rerunAudio = document.querySelector("#rerun-audio");
  if (rerunAudio) rerunAudio.hidden = payload.status !== "completed";
  renderResult(payload.result);
}

const rerunAudioButton = document.querySelector("#rerun-audio");
if (rerunAudioButton) {
  rerunAudioButton.addEventListener("click", async () => {
    const progressLine = document.querySelector("#progress-line");
    setStatus("running");
    if (progressLine) {
      progressLine.hidden = false;
      progressLine.textContent = "Scoring audio — 0%";
    }
    const response = await fetch(`/api/sessions/${encodeURIComponent(sessionIdEl.textContent)}/audio/rerun`, { method: "POST" });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      jobError.hidden = false;
      jobError.textContent = (payload && payload.detail) || "Could not re-run audio";
      return;
    }
    showSession(payload);
    if (payload.status === "queued" || payload.status === "running") poll(payload.session_id);
  });
}

function setStatus(status) {
  statusPill.textContent = status;
  statusPill.className = `pill ${status}`;
}

function poll(sessionId) {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    const response = await fetch(`/api/sessions/${sessionId}`);
    if (!response.ok) return;
    const payload = await response.json();
    showSession(payload);
    if (payload.status === "completed" || payload.status === "failed") {
      clearInterval(pollTimer);
    }
  }, 800);
}

const initial = sessionFromLocation();
if (initial) openSession(initial);

function renderResult(result) {
  resultEl.replaceChildren();
  if (!result) return;
  const video = result.video;
  if (video) {
    const table = document.createElement("table");
    table.className = "facts";
    const rows = [
      ["Frame rate", `${Number(video.fps).toFixed(2)} FPS`],
      ["Resolution", `${video.width}×${video.height}`],
      ["Frames", String(video.frame_count)],
      ["Duration", `${video.duration_s} s`],
      ["Audio stream", video.has_audio_stream ? "yes" : "no"],
    ];
    const pre = result.preanalysis;
    if (pre) {
      rows.push(
        ["Stumps", pre.stumps_detected ? `${pre.stump_count} uprights` : "not seen"],
        ["Ball", pre.ball_type],
        ["Batsman on crease", pre.batsman_on_crease ? "yes" : "no"],
        ["Audio present", pre.audio_present ? "yes" : "no"],
      );
    }
    const geometry = result.geometry;
    if (geometry && geometry.stumps) {
      const stumps = geometry.stumps;
      rows.push(["Stump box", stumps.locked ? `${stumps.source}, fixed` : "not locked"]);
      if (geometry.detection_box) {
        rows.push(["Detection box", geometry.detection_box.map((value) => Math.round(value)).join(", ")]);
      }
      const roles = geometry.roles || {};
      rows.push(
        ["Batsman label", roles.batsman ? "yes" : "no"],
        ["Bowler label", roles.bowler ? "yes" : "no"],
        ["Wicketkeeper", roles.wicketkeeper ? "yes" : "no"],
        ["Fielders", String((roles.fielder || []).length)],
      );
    }
    for (const [label, value] of rows) {
      const tr = document.createElement("tr");
      const th = document.createElement("td");
      const td = document.createElement("td");
      th.textContent = label;
      td.textContent = value;
      tr.append(th, td);
      table.append(tr);
    }
    resultEl.append(table);
  }
  for (const warning of (result.quality && result.quality.warnings) || []) {
    const note = document.createElement("p");
    note.className = "warn";
    note.textContent = warning;
    resultEl.append(note);
  }
  const deliveries = result.deliveries || [];
  if (!deliveries.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "No deliveries were found in this clip.";
    resultEl.append(empty);
    return;
  }
  const table = document.createElement("table");
  table.className = "deliveries";
  const head = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const label of ["#", "Release", "Ball release", "Contact", "Audio check", "Shot", "Runs", "Outcome"]) {
    const th = document.createElement("th");
    th.textContent = label;
    headRow.append(th);
  }
  head.append(headRow);
  const body = document.createElement("tbody");
  table.append(head, body);
  for (const delivery of deliveries) {
    const tr = document.createElement("tr");
    const contact = delivery.contact || {};
    const ballRelease = delivery.ball_release || {};
    const cells = [
      delivery.index,
      delivery.release_time_s == null ? "—" : `${delivery.release_time_s}s`,
      ballRelease.accepted ? ballRelease.source : "not accepted",
      contact.video_detected ? `${contact.time_s}s` : "none",
      contact.audio_confirmation || "—",
      delivery.shot || "—",
      delivery.virtual_runs == null ? "—" : String(delivery.virtual_runs),
      delivery.outcome ? `${delivery.outcome} (${delivery.outcome_runs})` : "—",
    ];
    const labels = ["#", "Release", "Ball release", "Contact", "Audio check", "Shot", "Runs", "Outcome"];
    cells.forEach((value, index) => {
      const td = document.createElement("td");
      td.dataset.label = labels[index];
      td.textContent = String(value);
      tr.append(td);
    });
    body.append(tr);
  }
  resultEl.append(table);
}

const previewVideo = document.querySelector("#preview-video");
const detectCanvas = document.querySelector("#detect-canvas");
const boxError = document.querySelector("#box-error");
let detectionBox = null;
let boxDrag = null;

function showPreview(payload) {
  const panel = document.querySelector("#preview-panel");
  panel.hidden = false;
  detectionBox = payload.detection_box ? payload.detection_box.slice() : null;
  const nextSrc = `/api/sessions/${encodeURIComponent(payload.session_id)}/video`;
  if (!previewVideo.src.endsWith(nextSrc)) {
    previewVideo.src = nextSrc;
  }
  previewVideo.onloadeddata = () => {
    fitDetectCanvas();
    if (previewVideo.currentTime < 0.05) previewVideo.currentTime = 0.1;
  };
}

function videoContent() {
  const rect = previewVideo.getBoundingClientRect();
  const frameWidth = previewVideo.videoWidth || 1;
  const frameHeight = previewVideo.videoHeight || 1;
  const scale = Math.min(rect.width / frameWidth, rect.height / frameHeight);
  const width = frameWidth * scale;
  const height = frameHeight * scale;
  return {
    left: (rect.width - width) / 2,
    top: (rect.height - height) / 2,
    scale,
    frameWidth,
    frameHeight,
    rect,
  };
}

function fitDetectCanvas() {
  const rect = previewVideo.getBoundingClientRect();
  detectCanvas.width = Math.max(1, Math.round(rect.width));
  detectCanvas.height = Math.max(1, Math.round(rect.height));
  paintDetection();
}

function eventToFrame(event) {
  const content = videoContent();
  const x = (event.clientX - content.rect.left - content.left) / content.scale;
  const y = (event.clientY - content.rect.top - content.top) / content.scale;
  return {
    x: Math.min(content.frameWidth, Math.max(0, x)),
    y: Math.min(content.frameHeight, Math.max(0, y)),
  };
}

function frameToCanvas(x, y) {
  const content = videoContent();
  return [content.left + x * content.scale, content.top + y * content.scale];
}

function normalBox(box) {
  return [Math.min(box[0], box[2]), Math.min(box[1], box[3]), Math.max(box[0], box[2]), Math.max(box[1], box[3])];
}

function hitHandle(point, box) {
  const content = videoContent();
  const limit = 12 / content.scale;
  const [x1, y1, x2, y2] = normalBox(box);
  const handles = { nw: [x1, y1], ne: [x2, y1], sw: [x1, y2], se: [x2, y2] };
  for (const [name, at] of Object.entries(handles)) {
    if (Math.hypot(point.x - at[0], point.y - at[1]) <= limit) return name;
  }
  return "";
}

function insideBox(point, box) {
  const [x1, y1, x2, y2] = normalBox(box);
  return point.x >= x1 && point.x <= x2 && point.y >= y1 && point.y <= y2;
}

function paintDetection() {
  const context = detectCanvas.getContext("2d");
  context.clearRect(0, 0, detectCanvas.width, detectCanvas.height);
  if (!detectionBox || !previewVideo.videoWidth) return;
  const [x1, y1, x2, y2] = normalBox(detectionBox);
  const [cx1, cy1] = frameToCanvas(x1, y1);
  const [cx2, cy2] = frameToCanvas(x2, y2);
  context.fillStyle = "rgba(224, 177, 92, 0.28)";
  context.fillRect(cx1, cy1, cx2 - cx1, cy2 - cy1);
  context.strokeStyle = "#e0b15c";
  context.lineWidth = 2;
  context.strokeRect(cx1, cy1, cx2 - cx1, cy2 - cy1);
  context.fillStyle = "#f3efe2";
  for (const [x, y] of [[cx1, cy1], [cx2, cy1], [cx1, cy2], [cx2, cy2]]) {
    context.fillRect(x - 5, y - 5, 10, 10);
  }
}

detectCanvas.addEventListener("pointerdown", (event) => {
  if (!previewVideo.videoWidth) return;
  const point = eventToFrame(event);
  detectCanvas.setPointerCapture(event.pointerId);
  if (detectionBox) {
    const handle = hitHandle(point, detectionBox);
    if (handle) {
      boxDrag = { mode: "resize", handle, box: detectionBox.slice() };
      return;
    }
    if (insideBox(point, detectionBox)) {
      boxDrag = { mode: "move", x: point.x, y: point.y, box: detectionBox.slice() };
      return;
    }
  }
  boxDrag = { mode: "new", x: point.x, y: point.y };
  detectionBox = [point.x, point.y, point.x, point.y];
  paintDetection();
});

detectCanvas.addEventListener("pointermove", (event) => {
  if (!boxDrag) return;
  const point = eventToFrame(event);
  if (boxDrag.mode === "new") {
    detectionBox = [boxDrag.x, boxDrag.y, point.x, point.y];
  } else if (boxDrag.mode === "move") {
    const dx = point.x - boxDrag.x;
    const dy = point.y - boxDrag.y;
    detectionBox = boxDrag.box.map((value, index) => value + (index % 2 === 0 ? dx : dy));
  } else {
    const [x1, y1, x2, y2] = boxDrag.box;
    const next = { nw: [point.x, point.y, x2, y2], ne: [x1, point.y, point.x, y2], sw: [point.x, y1, x2, point.y], se: [x1, y1, point.x, point.y] };
    detectionBox = next[boxDrag.handle];
  }
  paintDetection();
});

detectCanvas.addEventListener("pointerup", () => {
  if (detectionBox) detectionBox = normalBox(detectionBox);
  boxDrag = null;
  paintDetection();
});

window.addEventListener("resize", () => {
  if (!document.querySelector("#preview-panel").hidden) fitDetectCanvas();
});

document.querySelector("#clear-box").addEventListener("click", () => {
  detectionBox = null;
  paintDetection();
});

document.querySelector("#start-analysis").addEventListener("click", async () => {
  boxError.hidden = true;
  const button = document.querySelector("#start-analysis");
  button.disabled = true;
  const body = {};
  if (detectionBox && Math.hypot(detectionBox[2] - detectionBox[0], detectionBox[3] - detectionBox[1]) > 4) {
    body.detection_box = detectionBox.map((value) => Math.round(value * 100) / 100);
  }
  setStatus("running");
  const progressLine = document.querySelector("#progress-line");
  if (progressLine) {
    progressLine.hidden = false;
    progressLine.textContent = "Starting analysis… — 0%";
  }
  try {
    const response = await fetch(`/api/sessions/${encodeURIComponent(sessionIdEl.textContent)}/analyse`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error((payload && payload.detail) || "Could not start analysis");
    showSession(payload);
    if (payload.status !== "completed" && payload.status !== "failed") poll(payload.session_id);
  } catch (error) {
    boxError.hidden = false;
    boxError.textContent = error.message || "Could not start analysis";
  } finally {
    button.disabled = false;
  }
});

