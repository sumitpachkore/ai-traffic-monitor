"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const SVGNS = "http://www.w3.org/2000/svg";
const LEVELS = ["free", "moderate", "heavy", "jammed"];
const LEVEL_TEXT = { free: "Free flow", moderate: "Moderate", heavy: "Heavy", jammed: "Jammed" };
const LEVEL_COLOR = { free: "#8FCB9F", moderate: "#EFC44A", heavy: "#DD7A36", jammed: "#9E2A2B" };
const DIR_COLOR = ["#1F5F99", "#C0517F"];
const MAX_ZONES = 4;
const MAX_GATES = 6;

const S = {
  video: null,     // metadata from the server
  setup: null,
  localUrl: null,  // object URL of the file the user picked, so it plays without downloading it back
  job: null,
  result: null,
  mode: "line",
  draft: null,     // points of a zone being drawn
  rate: null,      // seconds of analysis per analysed frame, learned from the last run
  live: null,      // the camera monitor, when watching a live camera
  liveOn: false,   // whether this server accepts camera addresses
};

/* ---------- helpers ---------- */

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const k of kids) if (k != null) n.append(k);
  return n;
}
function svg(tag, attrs = {}) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  return n;
}
function clock(s) {
  s = Math.max(0, s || 0);
  return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
}
function plural(n, word) { return `${n} ${word}${n === 1 ? "" : "s"}`; }
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  let body = null;
  try { body = await res.json(); } catch { /* not JSON */ }
  if (!res.ok) throw new Error((body && body.detail) || `Something went wrong (${res.status}). Try again.`);
  return body;
}
function show(id) {
  $$(".view").forEach(v => v.classList.toggle("hidden", v.id !== id));
  $("#new-video").classList.toggle("hidden", id === "v-start");
  window.scrollTo(0, 0);
}
function showError(id, msg) {
  const e = $(id);
  e.textContent = msg || "";
  e.classList.toggle("hidden", !msg);
}
function levelTag(level) {
  return el("span", { class: "level" }, el("i", { class: `l-${level}` }), LEVEL_TEXT[level]);
}

/* ---------- start ---------- */

const drop = $("#drop");
$("#choose").addEventListener("click", () => $("#file").click());
$("#file").addEventListener("change", e => { if (e.target.files[0]) upload(e.target.files[0]); e.target.value = ""; });
["dragenter", "dragover"].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", e => { const f = e.dataTransfer.files[0]; if (f) upload(f); });

$("#sample").addEventListener("click", async () => {
  showError("#start-error");
  try {
    const r = await api("/api/sample");
    openSetup(r.video, r.setup, null);
  } catch (err) { showError("#start-error", err.message); }
});

function upload(file) {
  showError("#start-error");
  if (file.size > 300 * 1024 * 1024) return showError("#start-error", "The video is larger than 300 MB.");
  const box = $("#upload"), bar = $("#upload-bar"), text = $("#upload-text");
  box.classList.remove("hidden");
  $$("#drop .btn").forEach(b => (b.disabled = true));
  const xhr = new XMLHttpRequest();
  const form = new FormData();
  form.append("file", file);
  xhr.upload.onprogress = e => {
    if (!e.lengthComputable) return;
    const p = e.loaded / e.total;
    bar.style.width = `${Math.round(p * 100)}%`;
    text.textContent = p < 1 ? `Uploading ${Math.round(p * 100)}%` : "Checking the video…";
  };
  xhr.onload = () => {
    box.classList.add("hidden");
    $$("#drop .btn").forEach(b => (b.disabled = false));
    let body = null;
    try { body = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
    if (xhr.status !== 200) return showError("#start-error", (body && body.detail) || "The upload failed. Try again.");
    if (S.localUrl) URL.revokeObjectURL(S.localUrl);
    openSetup(body.video, body.setup, URL.createObjectURL(file));
  };
  xhr.onerror = () => {
    box.classList.add("hidden");
    $$("#drop .btn").forEach(b => (b.disabled = false));
    showError("#start-error", "The upload failed. Check your connection and try again.");
  };
  xhr.open("POST", "/api/videos");
  xhr.send(form);
}

/* ---------- setup ---------- */

function openSetup(video, setup, localUrl, monitor = null) {
  S.video = video;
  S.live = monitor;
  S.setup = JSON.parse(JSON.stringify(setup));
  S.setup.gates = S.setup.gates || [];
  if (localUrl !== undefined) S.localUrl = localUrl;
  S.mode = "line";
  S.draft = null;
  const isLive = !!monitor;
  if (isLive) history.replaceState(null, "", location.pathname);
  else history.replaceState(null, "", `#v=${video.id}`);
  $("#video-name").textContent = video.name;
  $("#video-meta").textContent = isLive ? `Live camera, ${video.width}×${video.height}` : `${clock(video.duration)} long, ${video.width}×${video.height}`;
  $$("#window .live-only").forEach(o => { o.hidden = !isLive; o.disabled = !isLive; });
  $("#run").textContent = isLive ? "Start watching" : "Count vehicles";
  $("#dir-a").value = S.setup.line.names[0];
  $("#dir-b").value = S.setup.line.names[1];
  $(`input[name=fps][value="${S.setup.fps === 5 ? 5 : 10}"]`).checked = true;
  $("#window").value = String(S.setup.window);
  $("#tiled").checked = !!S.setup.tiled;
  const img = $("#frame");
  img.src = isLive ? `/api/live/${video.id}/first.jpg` : `/api/videos/${video.id}/frame.jpg`;
  $("#draw").setAttribute("viewBox", `0 0 ${video.width} ${video.height}`);
  showError("#setup-error");
  show("v-setup");
  setMode("line");
  renderZonesList();
  renderGatesList();
  estimate();
  img.decode().then(draw).catch(draw);
}

function px(p) { return [p[0] * S.video.width, p[1] * S.video.height]; }
function scale() {
  const w = $("#draw").clientWidth || S.video.width;
  return S.video.width / w;
}

function draw() {
  const root = $("#draw");
  if (!S.video || !root.clientWidth) return;
  root.replaceChildren();
  const k = scale();
  const r = 10 * k;
  S.setup.zones.forEach((z, zi) => {
    const pts = z.points.map(px);
    root.append(svg("polygon", { class: "zone", points: pts.map(p => p.join(",")).join(" ") }));
    const cx = pts.reduce((a, p) => a + p[0], 0) / pts.length, cy = pts.reduce((a, p) => a + p[1], 0) / pts.length;
    const label = svg("text", { class: "zone-label", x: cx, y: cy, "text-anchor": "middle" });
    label.style.fontSize = `${15 * k}px`;
    label.style.strokeWidth = `${3 * k}px`;
    label.textContent = z.name;
    root.append(label);
    if (S.mode === "line") pts.forEach((p, pi) => {
      const v = svg("circle", { class: "vertex", cx: p[0], cy: p[1], r: r * 0.75 });
      grab(v, pt => { S.setup.zones[zi].points[pi] = pt; });
      root.append(v);
    });
  });
  if (S.draft && S.mode === "zone") {
    const pts = S.draft.map(px);
    root.append(svg("polyline", { class: "zone active", points: pts.map(p => p.join(",")).join(" ") }));
    pts.forEach((p, i) => {
      const v = svg("circle", { class: "vertex", cx: p[0], cy: p[1], r: r * (i === 0 && pts.length >= 3 ? 1 : 0.75) });
      if (i === 0 && pts.length >= 3) v.addEventListener("pointerdown", e => { e.stopPropagation(); finishZone(); });
      root.append(v);
    });
  }
  S.setup.gates.forEach((g, gi) => {
    const ga = px(g.a), gb = px(g.b);
    root.append(svg("line", { class: "gate-shadow", x1: ga[0], y1: ga[1], x2: gb[0], y2: gb[1] }));
    root.append(svg("line", { class: "gate", x1: ga[0], y1: ga[1], x2: gb[0], y2: gb[1] }));
    const label = svg("text", { class: "gate-label", x: (ga[0] + gb[0]) / 2, y: (ga[1] + gb[1]) / 2 - 12 * k });
    label.style.fontSize = `${14 * k}px`;
    label.style.strokeWidth = `${4 * k}px`;
    label.textContent = g.name;
    root.append(label);
    if (S.mode === "line") [["a", ga], ["b", gb]].forEach(([key, p]) => {
      const h = svg("circle", { class: "ghandle", cx: p[0], cy: p[1], r: r * 0.8 });
      grab(h, pt => { S.setup.gates[gi][key] = pt; });
      root.append(h);
    });
  });
  if (S.mode === "gate" && S.draft && S.draft.length === 1) {
    const p = px(S.draft[0]);
    root.append(svg("circle", { class: "ghandle", cx: p[0], cy: p[1], r: r * 0.8 }));
  }
  // The counting line, with A and B shown on the side each direction crosses towards.
  const a = px(S.setup.line.a), b = px(S.setup.line.b);
  root.append(svg("line", { class: "cline-shadow", x1: a[0], y1: a[1], x2: b[0], y2: b[1] }));
  root.append(svg("line", { class: "cline", x1: a[0], y1: a[1], x2: b[0], y2: b[1] }));
  const mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2;
  const len = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
  const nx = -(b[1] - a[1]) / len, ny = (b[0] - a[0]) / len; // direction A crosses towards +n
  [[1, "a", "A"], [-1, "b", "B"]].forEach(([sgn, cls, txt]) => {
    const cx = mx + sgn * nx * 34 * k, cy = my + sgn * ny * 34 * k;
    const tail = [mx - sgn * nx * 4 * k, my - sgn * ny * 4 * k];
    const tip = [mx + sgn * nx * 18 * k, my + sgn * ny * 18 * k];
    root.append(svg("line", { class: "dir-arrow", x1: tail[0], y1: tail[1], x2: tip[0], y2: tip[1] }));
    root.append(svg("circle", { class: `dir-${cls}`, cx, cy, r: 13 * k }));
    const t = svg("text", { class: "dir-tag", x: cx, y: cy });
    t.style.fontSize = `${14 * k}px`;
    t.textContent = txt;
    root.append(t);
  });
  if (S.mode === "line") [["a", a], ["b", b]].forEach(([key, p]) => {
    const h = svg("circle", { class: "handle", cx: p[0], cy: p[1], r });
    grab(h, pt => { S.setup.line[key] = pt; });
    root.append(h);
  });
}

function toPoint(e) {
  const box = $("#draw").getBoundingClientRect();
  const x = Math.min(1, Math.max(0, (e.clientX - box.left) / box.width));
  const y = Math.min(1, Math.max(0, (e.clientY - box.top) / box.height));
  return [Math.round(x * 10000) / 10000, Math.round(y * 10000) / 10000];
}

function grab(node, set) {
  node.addEventListener("pointerdown", e => {
    e.preventDefault();
    e.stopPropagation();
    const target = $("#draw");
    target.setPointerCapture(e.pointerId);
    const move = ev => { set(toPoint(ev)); draw(); };
    const up = () => {
      target.removeEventListener("pointermove", move);
      target.removeEventListener("pointerup", up);
      target.removeEventListener("pointercancel", up);
      estimate();
    };
    target.addEventListener("pointermove", move);
    target.addEventListener("pointerup", up);
    target.addEventListener("pointercancel", up);
  });
}

$("#draw").addEventListener("pointerdown", e => {
  if (S.mode === "zone") {
    S.draft.push(toPoint(e));
    draw();
    zoneHint();
  } else if (S.mode === "gate") {
    S.draft.push(toPoint(e));
    if (S.draft.length === 2) return finishGate();
    draw();
    gateHint();
  }
});

function setMode(mode) {
  S.mode = mode;
  S.draft = mode === "line" ? null : [];
  const drawing = mode !== "line";
  $("#stage").classList.toggle("drawing", drawing);
  $$(".tools [data-mode]").forEach(b => b.classList.toggle("on", b.dataset.mode === mode));
  $("#finish-zone").classList.toggle("hidden", mode !== "zone");
  $("#cancel-zone").classList.toggle("hidden", !drawing);
  $("#add-zone").disabled = mode !== "zone" && S.setup.zones.length >= MAX_ZONES;
  $("#add-gate").disabled = mode !== "gate" && S.setup.gates.length >= MAX_GATES;
  runReady();
  if (mode === "zone") zoneHint();
  else if (mode === "gate") gateHint();
  else $("#hint").textContent = "Drag the ends of the yellow line to where vehicles cross the road. Drag the corners of zones and the ends of gates to adjust them.";
  draw();
}
function runReady() {
  $("#run").disabled = S.mode !== "line" || S.setup.gates.length === 1;
}
function gateHint() {
  $("#hint").textContent = S.draft.length === 0
    ? "Click one edge of a road leading into the junction."
    : "Now click the other edge of that road.";
}
function finishGate() {
  const [a, b] = S.draft;
  if (Math.hypot(a[0] - b[0], a[1] - b[1]) < 0.03) { S.draft = []; draw(); return gateHint(); }
  S.setup.gates.push({ name: `Arm ${S.setup.gates.length + 1}`, a, b });
  setMode("line");
  renderGatesList();
  const inputs = $$("#gates input");
  inputs[inputs.length - 1].select();
}
function zoneHint() {
  const n = S.draft.length;
  $("#finish-zone").disabled = n < 3;
  $("#hint").textContent = n === 0 ? "Click the corners of a stretch of road, one by one."
    : n < 3 ? `Corner ${n} placed. Add at least ${3 - n} more.`
    : "Keep adding corners, or click the first corner to finish.";
}
function finishZone() {
  if (!S.draft || S.draft.length < 3) return;
  S.setup.zones.push({ name: `Zone ${S.setup.zones.length + 1}`, points: S.draft });
  setMode("line");
  renderZonesList();
  const inputs = $$("#zones input");
  inputs[inputs.length - 1].select();
}

$$(".tools [data-mode]").forEach(b => b.addEventListener("click", () => {
  if (b.dataset.mode === "zone" && S.setup.zones.length >= MAX_ZONES) return;
  if (b.dataset.mode === "gate" && S.setup.gates.length >= MAX_GATES) return;
  setMode(b.dataset.mode);
}));
$("#finish-zone").addEventListener("click", finishZone);
$("#cancel-zone").addEventListener("click", () => setMode("line"));
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && S.mode !== "line" && !$("#v-setup").classList.contains("hidden")) setMode("line");
  if (e.key === "Enter" && S.mode === "zone" && S.draft.length >= 3) finishZone();
});

function renderZonesList() {
  const list = $("#zones");
  list.replaceChildren(...S.setup.zones.map((z, i) => el("li", {},
    el("span", { class: "swatch", "aria-hidden": "true" }),
    el("input", { value: z.name, maxlength: "40", "aria-label": `Name of zone ${i + 1}`,
      oninput: e => { z.name = e.target.value; draw(); } }),
    el("button", { type: "button", "aria-label": `Remove ${z.name}`, title: "Remove zone",
      onclick: () => { S.setup.zones.splice(i, 1); renderZonesList(); setMode("line"); estimate(); } },
      (() => { const s = svg("svg", { viewBox: "0 0 24 24", width: "18", height: "18", "aria-hidden": "true" });
        s.append(svg("path", { d: "M6 6l12 12M18 6L6 18", stroke: "currentColor", "stroke-width": "2.2", "stroke-linecap": "round" })); return s; })()))));
  $("#no-zones").classList.toggle("hidden", S.setup.zones.length > 0);
  $("#add-zone").disabled = S.setup.zones.length >= MAX_ZONES;
}

function removeIcon() {
  const s = svg("svg", { viewBox: "0 0 24 24", width: "18", height: "18", "aria-hidden": "true" });
  s.append(svg("path", { d: "M6 6l12 12M18 6L6 18", stroke: "currentColor", "stroke-width": "2.2", "stroke-linecap": "round" }));
  return s;
}
function renderGatesList() {
  const list = $("#gates");
  list.replaceChildren(...S.setup.gates.map((g, i) => el("li", {},
    el("span", { class: "swatch", "aria-hidden": "true" }),
    el("input", { value: g.name, maxlength: "40", "aria-label": `Name of gate ${i + 1}`,
      oninput: e => { g.name = e.target.value; draw(); } }),
    el("button", { type: "button", "aria-label": `Remove ${g.name}`, title: "Remove gate",
      onclick: () => { S.setup.gates.splice(i, 1); renderGatesList(); setMode("line"); } }, removeIcon()))));
  const n = S.setup.gates.length;
  $("#gates-note").textContent = n === 0 ? "Put a gate across each arm of a junction to count turns."
    : n === 1 ? "Add at least one more gate. Turns are counted between gates." : "";
  $("#gates-note").classList.toggle("hidden", n >= 2);
  $("#add-gate").disabled = n >= MAX_GATES;
  runReady();
}

$("#dir-a").addEventListener("input", e => { S.setup.line.names[0] = e.target.value; });
$("#dir-b").addEventListener("input", e => { S.setup.line.names[1] = e.target.value; });
$("#swap").addEventListener("click", () => {
  const l = S.setup.line;
  [l.a, l.b] = [l.b, l.a];
  draw();
});
$$("input[name=fps]").forEach(r => r.addEventListener("change", () => { S.setup.fps = Number(r.value); estimate(); }));
$("#window").addEventListener("change", e => { S.setup.window = Number(e.target.value); });
$("#tiled").addEventListener("change", e => { S.setup.tiled = e.target.checked; estimate(); });

function estimate() {
  if (!S.video) return;
  if (S.live) {
    $("#estimate").textContent = "Counts keep running until you stop watching.";
    return;
  }
  const frames = S.video.duration * S.setup.fps;
  const per = (S.rate || 0.3) * (S.setup.tiled ? 3 : 1);
  const secs = frames * per;
  $("#estimate").textContent = secs < 60 ? `Takes about ${Math.max(10, Math.round(secs / 10) * 10)} seconds`
    : `Takes about ${Math.round(secs / 60)} minute${Math.round(secs / 60) === 1 ? "" : "s"}`;
}
window.addEventListener("resize", () => { if (!$("#v-setup").classList.contains("hidden")) draw(); });

/* ---------- running ---------- */

$("#run").addEventListener("click", async () => {
  showError("#setup-error");
  const setup = { ...S.setup, line: { ...S.setup.line, names: [$("#dir-a").value, $("#dir-b").value] } };
  $("#run").disabled = true;
  if (S.live) {
    try {
      const m = await api(`/api/live/${S.live.id}/start`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(setup),
      });
      S.setup = setup;
      openLive(m);
    } catch (err) {
      showError("#setup-error", err.message);
    } finally {
      runReady();
    }
    return;
  }
  try {
    const job = await api(`/api/videos/${S.video.id}/jobs`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(setup),
    });
    S.setup = setup;
    S.job = job;
    $("#run-frame").src = `/api/videos/${S.video.id}/frame.jpg`;
    $("#run-bar").style.width = "0";
    $("#run-text").textContent = "Starting…";
    show("v-run");
    poll(job.id);
  } catch (err) {
    showError("#setup-error", err.message);
  } finally {
    $("#run").disabled = false;
  }
});

async function poll(id) {
  if (!S.job || S.job.id !== id) return;
  let j;
  try { j = await api(`/api/jobs/${id}`); } catch (err) {
    show("v-setup");
    return showError("#setup-error", err.message);
  }
  if (!S.job || S.job.id !== id) return;
  S.job = j;
  if (j.status === "done") return openResult(j.result);
  if (j.status === "failed") { show("v-setup"); return showError("#setup-error", j.error); }
  if (j.status === "cancelled") return show("v-setup");
  $("#run-bar").style.width = `${Math.round(j.progress * 100)}%`;
  $("#run-text").textContent = j.status === "queued"
    ? (j.position > 1 ? `Waiting for ${plural(j.position - 1, "other video")} to finish…` : "Waiting to start…")
    : j.remaining != null ? `Counting vehicles: ${Math.round(j.progress * 100)}%, about ${j.remaining < 60 ? plural(Math.max(1, j.remaining), "second") : plural(Math.round(j.remaining / 60), "minute")} left`
    : `Counting vehicles: ${Math.round(j.progress * 100)}%`;
  setTimeout(() => poll(id), 1000);
}

$("#cancel").addEventListener("click", async () => {
  const j = S.job;
  S.job = null;
  show("v-setup");
  if (j) try { await api(`/api/jobs/${j.id}`, { method: "DELETE" }); } catch { /* already gone */ }
});

/* ---------- results ---------- */

const video = $("#video");
const canvas = $("#overlay");
let started = false;
let lastCount = -1;
let raf = 0;

function openResult(result) {
  S.result = result;
  S.rate = result.meta.frames_analysed ? result.meta.seconds / result.meta.frames_analysed / (result.setup.tiled ? 3 : 1) : S.rate;
  S.setup = JSON.parse(JSON.stringify(result.setup));
  started = false;
  lastCount = -1;
  const src = S.localUrl && !S.video.sample ? S.localUrl : `/api/videos/${S.video.id}/file`;
  if (video.getAttribute("src") !== src) video.src = src;
  video.currentTime = 0;
  show("v-result");
  $("#delete").classList.toggle("hidden", !!S.video.sample);
  renderStatic();
  renderChart();
  renderJunction(result, $("#junction-block"), $("#junction"));
  update();
}

function eventsUntil(t) { return S.result.events.filter(e => e.t <= t + 0.05); }
function windowAt(t) {
  const w = S.result.windows;
  return w.find(x => t >= x.start && t < x.end) || w[w.length - 1];
}

function renderStatic() {
  const r = S.result, t = r.totals;
  $("#classes").replaceChildren(...Object.entries(t.by_class).map(([k, n]) =>
    el("li", {}, el("b", { text: n }), `${k}${n === 1 ? "" : k === "bus" ? "es" : "s"}`)));
  if (!Object.keys(t.by_class).length) $("#classes").append(el("li", { text: "No vehicles crossed the line" }));
  $("#summary").replaceChildren(...r.summary.map(s => el("li", { text: s })));
  $("#run-meta").textContent = `Checked ${r.meta.frames_analysed} frames (${r.meta.sample_fps} a second) in ${Math.round(r.meta.seconds)} seconds.`;
  const body = $("#events");
  if (!r.events.length) {
    body.replaceChildren(el("tr", { class: "empty-row" }, el("td", { colspan: "3", text: "No vehicles crossed the counting line. Try moving it." })));
  } else {
    body.replaceChildren(...r.events.map(e => el("tr", { "data-t": e.t },
      el("td", {}, el("button", { type: "button", text: clock(e.t), "aria-label": `Go to ${clock(e.t)}`, onclick: () => seek(Math.max(0, e.t - 1.5), true) })),
      el("td", { text: e.label }),
      el("td", {}, el("span", { class: "dirdot", "aria-hidden": "true" }), t.names[e.direction]))));
    $$("#events .dirdot").forEach((d, i) => { d.style.background = DIR_COLOR[r.events[i].direction]; });
  }
  $("#flow-legend").replaceChildren(
    ...t.names.map((n, i) => { const li = el("li", {}, el("i"), n); li.firstChild.style.background = DIR_COLOR[i]; return li; }),
    ...(r.zones.length ? LEVELS.map(l => el("li", {}, el("i", { class: `l-${l}` }), LEVEL_TEXT[l])) : []));
}

function update() {
  if (!S.result) return;
  const r = S.result, t = r.totals;
  const cur = video.currentTime || 0;
  const live = started ? eventsUntil(cur) : r.events;
  const n = live.length;
  const tally = $("#tally");
  if (n !== lastCount) {
    tally.textContent = n;
    if (started && n > lastCount && lastCount >= 0) { tally.classList.remove("bump"); void tally.offsetWidth; tally.classList.add("bump"); }
    lastCount = n;
    $$("#events tr[data-t]").forEach(row => {
      const past = !started || Number(row.dataset.t) <= cur + 0.05;
      row.classList.toggle("past", past);
      row.classList.toggle("future", !past);
    });
  }
  $("#tally-of").textContent = started && n < t.vehicles ? `of ${plural(t.vehicles, "vehicle")} counted` : (t.vehicles === 1 ? "vehicle counted" : "vehicles counted");
  const byDir = [0, 1].map(d => live.filter(e => e.direction === d).length);
  $("#split").replaceChildren(...t.names.map((name, i) =>
    el("li", {}, el("span", { class: `arrow ${i ? "b" : "a"}`, text: i ? "B" : "A", "aria-hidden": "true" }), el("span", { text: name }), el("b", { text: byDir[i] }))));
  const w = windowAt(cur);
  $("#zone-now").replaceChildren(...(w ? w.zones : []).map(z =>
    el("li", {}, el("span", { text: z.name }), levelTag(started ? z.level : r.zones.find(x => x.name === z.name).worst))));
  if (r.zones.length) $("#zone-now").prepend(el("li", { class: "zn-head", text: started ? `Now, ${clock(w.start)} to ${clock(w.end)}` : "At its busiest" }));
  $("#clock").textContent = `${clock(cur)} / ${clock(video.duration || r.meta.duration)}`;
  $("#seek").value = video.duration ? Math.round((cur / video.duration) * 1000) : 0;
  const ph = $("#chart .playhead");
  if (ph && S.chartX) { const x = S.chartX(cur); ph.setAttribute("x1", x); ph.setAttribute("x2", x); }
  paint(cur);
}

function paint(cur) {
  const r = S.result;
  const box = $("#screen").getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(box.width * dpr) || canvas.height !== Math.round(box.height * dpr)) {
    canvas.width = Math.round(box.width * dpr);
    canvas.height = Math.round(box.height * dpr);
  }
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  const u = dpr;
  // Zones, tinted by their level at this moment.
  const w = windowAt(cur);
  r.setup.zones.forEach((z, i) => {
    ctx.beginPath();
    z.points.forEach(([x, y], j) => (j ? ctx.lineTo(x * W, y * H) : ctx.moveTo(x * W, y * H)));
    ctx.closePath();
    const level = started && w ? w.zones[i].level : "free";
    ctx.fillStyle = started ? LEVEL_COLOR[level] + "33" : "rgba(14,90,138,.16)";
    ctx.fill();
    ctx.setLineDash([6 * u, 4 * u]);
    ctx.lineWidth = 1.5 * u;
    ctx.strokeStyle = "rgba(255,255,255,.75)";
    ctx.stroke();
    ctx.setLineDash([]);
  });
  (r.setup.gates || []).forEach(g => {
    ctx.lineCap = "round";
    ctx.strokeStyle = "rgba(255,255,255,.9)"; ctx.lineWidth = 6 * u;
    ctx.beginPath(); ctx.moveTo(g.a[0] * W, g.a[1] * H); ctx.lineTo(g.b[0] * W, g.b[1] * H); ctx.stroke();
    ctx.strokeStyle = "#0E5A8A"; ctx.lineWidth = 3.5 * u;
    ctx.beginPath(); ctx.moveTo(g.a[0] * W, g.a[1] * H); ctx.lineTo(g.b[0] * W, g.b[1] * H); ctx.stroke();
  });
  // Counting line: flashes when a vehicle crosses.
  const recent = r.events.some(e => started && cur >= e.t && cur - e.t < 0.45);
  const [ax, ay] = r.setup.line.a, [bx, by] = r.setup.line.b;
  ctx.lineCap = "round";
  ctx.strokeStyle = "rgba(0,0,0,.45)"; ctx.lineWidth = (recent ? 10 : 7) * u;
  ctx.beginPath(); ctx.moveTo(ax * W, ay * H); ctx.lineTo(bx * W, by * H); ctx.stroke();
  ctx.strokeStyle = recent ? "#FFF3B0" : "#F2C230"; ctx.lineWidth = (recent ? 6 : 3.5) * u;
  ctx.beginPath(); ctx.moveTo(ax * W, ay * H); ctx.lineTo(bx * W, by * H); ctx.stroke();
  if (!$("#show-boxes").checked) return;
  // Vehicle boxes from the nearest analysed frame.
  const f = frameAt(cur);
  if (!f) return;
  const counted = new Set(r.events.filter(e => e.t <= cur + 0.05).map(e => e.id));
  const names = r.meta.classes;
  ctx.font = `600 ${11 * u}px Bahnschrift, "Segoe UI", sans-serif`;
  ctx.textBaseline = "bottom";
  for (const [id, cls, x1, y1, x2, y2] of f.v) {
    const c = counted.has(id);
    ctx.strokeStyle = c ? "#F2C230" : "rgba(255,255,255,.9)";
    ctx.lineWidth = (c ? 2.5 : 1.5) * u;
    ctx.strokeRect(x1 * W, y1 * H, (x2 - x1) * W, (y2 - y1) * H);
    const label = names[cls] || "vehicle";
    const tw = ctx.measureText(label).width + 8 * u;
    ctx.fillStyle = c ? "#F2C230" : "rgba(28,37,48,.8)";
    ctx.fillRect(x1 * W, y1 * H - 15 * u, tw, 15 * u);
    ctx.fillStyle = c ? "#1C2530" : "#fff";
    ctx.fillText(label, x1 * W + 4 * u, y1 * H - 2 * u);
  }
}

function frameAt(t) {
  const fr = S.result.frames;
  let lo = 0, hi = fr.length - 1, best = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (fr[mid].t <= t + 0.02) { best = mid; lo = mid + 1; } else hi = mid - 1;
  }
  if (best < 0) return null;
  const gap = 1.6 / (S.result.meta.sample_fps || 5);
  return t - fr[best].t <= gap ? fr[best] : null;
}

function loop() {
  update();
  if (!video.paused && !video.ended) raf = requestAnimationFrame(loop);
}
video.addEventListener("play", () => {
  started = true;
  $("#play-icon").setAttribute("d", "M7 4h4v16H7zM14 4h4v16h-4z");
  $("#play").setAttribute("aria-label", "Pause");
  cancelAnimationFrame(raf);
  loop();
});
video.addEventListener("pause", () => {
  $("#play-icon").setAttribute("d", "M7 4l13 8-13 8z");
  $("#play").setAttribute("aria-label", "Play");
  update();
});
video.addEventListener("ended", update);
video.addEventListener("seeked", update);
video.addEventListener("loadedmetadata", update);
$("#play").addEventListener("click", () => (video.paused ? video.play() : video.pause()));
$("#screen").addEventListener("click", () => (video.paused ? video.play() : video.pause()));
$("#seek").addEventListener("input", e => { started = true; seek((e.target.value / 1000) * (video.duration || 0)); });
$("#show-boxes").addEventListener("change", update);
window.addEventListener("resize", () => { if (S.result && !$("#v-result").classList.contains("hidden")) { renderChart(); update(); } });

function seek(t, play) {
  started = true;
  video.currentTime = t;
  if (play) video.play();
  update();
}

/* ---------- junction: where vehicles came from and went to ---------- */

function renderJunction(r, block, box) {
  const j = r.junction;
  block.classList.toggle("hidden", !j);
  if (!j) return;
  const max = Math.max(1, ...j.matrix.flat());
  const head = el("tr", {}, el("th", { class: "corner", scope: "col", text: "From ↓  To →" }),
    ...j.names.map(name => el("th", { scope: "col", text: name })));
  const rows = j.names.map((from, a) => el("tr", {}, el("th", { scope: "row", text: from }),
    ...j.names.map((to, b) => {
      if (a === b) return el("td", { class: "same", text: "–", "aria-label": "Same arm" });
      const v = j.matrix[a][b];
      const classes = Object.entries(j.by_class[a][b]).map(([k, c]) => `${c} ${k}`).join(", ");
      const td = el("td", { text: v, title: v ? `${from} to ${to}: ${classes}` : `${from} to ${to}: none` });
      if (v) {
        const k = v / max;
        td.style.background = `rgba(14, 90, 138, ${0.12 + 0.78 * k})`;
        if (k > 0.45) td.classList.add("hot");
      }
      return td;
    })));
  const partial = j.one_gate.reduce((a, b) => a + b, 0);
  box.replaceChildren(
    el("div", { class: "od-wrap" }, el("table", { class: "od" }, el("thead", {}, head), el("tbody", {}, ...rows))),
    el("p", { class: "od-note", text: `${plural(j.trips.length, "vehicle")} crossed two gates.` +
      (partial ? ` ${plural(partial, "other vehicle")} crossed only one gate, so where ${partial === 1 ? "it" : "they"} came from or went isn't known.` : "") }));
}

/* ---------- chart: flow per time step, then one congestion strip per zone ---------- */

function renderChart(r = S.result, box = $("#chart"), tipEl = $("#tip"), live = false) {
  const wins = r.windows;
  if (!wins.length) { box.replaceChildren(); return; }
  const W = Math.max(300, box.clientWidth);
  const narrow = W < 560;
  const left = narrow ? 30 : 40, right = 8, top = 8;
  const barH = narrow ? 140 : 180;
  const stripH = 22, stripGap = 6;
  const zoneLabelH = 18;
  const zonesTop = top + barH + 30;
  const H = zonesTop + r.zones.length * (stripH + stripGap + zoneLabelH) + 4;
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img",
    "aria-label": `Vehicles crossing the line per ${r.setup.window} seconds, and how busy each zone was` });
  const plotW = W - left - right;
  const colW = plotW / wins.length;
  const max = Math.max(1, ...wins.map(w => w.flow[0] + w.flow[1]));
  const step = max <= 5 ? 1 : max <= 10 ? 2 : max <= 25 ? 5 : 10;
  const yMax = Math.ceil(max / step) * step;
  const y = v => top + barH - (v / yMax) * barH;
  for (let v = 0; v <= yMax; v += step) {
    s.append(svg("line", { class: "grid", x1: left, x2: W - right, y1: y(v), y2: y(v) }));
    const tx = svg("text", { class: "axis", x: left - 8, y: y(v) + 4, "text-anchor": "end" });
    tx.textContent = v;
    s.append(tx);
  }
  const every = Math.ceil(wins.length / Math.floor(plotW / (narrow ? 44 : 56)));
  wins.forEach((w, i) => {
    const x = left + i * colW;
    const g = svg("g", { class: "col" });
    const bw = Math.max(3, Math.min(colW - 4, 46));
    const bx = x + (colW - bw) / 2;
    let base = 0;
    w.flow.forEach((n, d) => {
      if (!n) return;
      const y0 = y(base) - (base ? 2 : 0), y1 = y(base + n); // a 2px gap between the two directions
      g.append(svg("rect", { class: "m", x: bx, y: y1, width: bw, height: Math.max(1, y0 - y1), rx: 3, fill: DIR_COLOR[d] }));
      base += n;
    });
    if (i % every === 0) {
      const tx = svg("text", { class: "axis", x: x + 1, y: top + barH + 18, "text-anchor": "start" });
      tx.textContent = clock(w.start);
      g.append(tx);
    }
    r.zones.forEach((z, zi) => {
      const zy = zonesTop + zi * (stripH + stripGap + zoneLabelH) + zoneLabelH;
      g.append(svg("rect", { x: x + 1, y: zy, width: Math.max(1, colW - 2), height: stripH, rx: 3, fill: LEVEL_COLOR[w.zones[zi].level] }));
    });
    const hit = svg("rect", { class: "hit", x, y: 0, width: colW, height: H });
    hit.addEventListener("pointerenter", e => tip(e, w, g, r, tipEl, box));
    hit.addEventListener("pointermove", e => tip(e, w, g, r, tipEl, box));
    hit.addEventListener("pointerleave", () => { tipEl.classList.add("hidden"); g.classList.remove("hover"); });
    if (!live) hit.addEventListener("click", () => seek(w.start, true));
    g.append(hit);
    s.append(g);
  });
  r.zones.forEach((z, zi) => {
    const tx = svg("text", { class: "zlabel", x: left, y: zonesTop + zi * (stripH + stripGap + zoneLabelH) + 13 });
    tx.textContent = z.name;
    s.append(tx);
  });
  if (!live) {
    s.append(svg("line", { class: "playhead", x1: left, x2: left, y1: top, y2: H }));
    const span = wins.length * r.setup.window;
    S.chartX = t => left + Math.min(1, Math.max(0, t / span)) * plotW;
  }
  box.replaceChildren(s);
}

function tip(e, w, g, r, t, box) {
  t.replaceChildren(
    el("b", { text: `${clock(w.start)} to ${clock(w.end)}` }), el("br"),
    ...r.totals.names.flatMap((n, i) => [`${n}: ${w.flow[i]}`, el("br")]),
    ...(w.trips != null ? [`Through the junction: ${w.trips}`, el("br")] : []),
    ...w.zones.flatMap(z => [`${z.name}: ${LEVEL_TEXT[z.level]}, ${z.vehicles.toFixed(1)} vehicles, ${Math.round(z.occupancy * 100)}% covered`, el("br")]));
  t.lastChild.remove();
  t.classList.remove("hidden");
  $$(".col.hover", box).forEach(c => c.classList.remove("hover"));
  g.classList.add("hover");
  const block = t.parentElement.getBoundingClientRect();
  let x = e.clientX - block.left + 14, yy = e.clientY - block.top + 14;
  if (x + t.offsetWidth > block.width - 8) x = e.clientX - block.left - t.offsetWidth - 14;
  t.style.left = `${Math.max(8, x)}px`;
  t.style.top = `${yy}px`;
}

/* ---------- result actions ---------- */

$("#edit").addEventListener("click", () => { video.pause(); openSetup(S.video, S.result.setup); });

const exportBtn = $("#export"), exportMenu = $("#export-menu");
exportBtn.addEventListener("click", e => {
  e.stopPropagation();
  const open = exportMenu.classList.toggle("hidden") === false;
  exportBtn.setAttribute("aria-expanded", String(open));
  if (open) exportMenu.querySelector("button").focus();
});
document.addEventListener("click", () => { exportMenu.classList.add("hidden"); exportBtn.setAttribute("aria-expanded", "false"); });
document.addEventListener("keydown", e => { if (e.key === "Escape") { exportMenu.classList.add("hidden"); exportBtn.setAttribute("aria-expanded", "false"); } });

function csv(rows) {
  return rows.map(r => r.map(v => {
    const s = v == null ? "" : String(v);
    return /[",\n]/.test(s) || /^[=+\-@]/.test(s) ? `"${s.replace(/^([=+\-@])/, "'$1").replace(/"/g, '""')}"` : s;
  }).join(",")).join("\n");
}
function stepsCsv(r) {
  const names = r.totals.names;
  const head = ["start_seconds", "end_seconds", names[0], names[1], "level"];
  if (r.junction) head.push("through_junction");
  r.zones.forEach(z => head.push(z.name + " vehicles", z.name + " road covered", z.name + " level"));
  return csv([head, ...r.windows.map(w => [w.start, w.end, w.flow[0], w.flow[1], w.level,
    ...(r.junction ? [w.trips] : []), ...w.zones.flatMap(z => [z.vehicles, z.occupancy, z.level])])]);
}
function save(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = el("a", { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
$$("#export-menu [data-dl]").forEach(b => b.addEventListener("click", () => {
  const r = S.result, names = r.totals.names;
  const base = (S.video.name || "traffic").replace(/[^\w-]+/g, "-").slice(0, 40) || "traffic";
  if (b.dataset.dl === "crossings") {
    save(`${base}-crossings.csv`, csv([["time_seconds", "vehicle", "direction", "track"],
      ...r.events.map(e => [e.t, e.label, names[e.direction], e.id])]), "text/csv");
  } else if (b.dataset.dl === "windows") {
    save(base + "-time-steps.csv", stepsCsv(r), "text/csv");
  } else {
    save(`${base}-results.json`, JSON.stringify(r, null, 1), "application/json");
  }
}));

$("#delete").addEventListener("click", async () => {
  if (!confirm("Delete this video and its results from the server? This can't be undone.")) return;
  try {
    await api(`/api/videos/${S.video.id}`, { method: "DELETE" });
    goHome();
  } catch (err) { alert(err.message); }
});

/* ---------- live camera ---------- */

let liveTimer = 0, liveImgTimer = 0, liveCount = -1, liveWindows = "";
const LIVE_TEXT = { ready: "Ready", connecting: "Connecting", live: "Live", reconnecting: "Reconnecting", stopped: "Stopped", failed: "Stopped" };

function liveForm() {
  $("#live-url").disabled = !S.liveOn;
  $("#live-connect").disabled = !S.liveOn;
  $("#live-note").firstChild.textContent = S.liveOn ? "RTSP, RTMP, HTTP or HLS. " : "Camera addresses are turned off on this server. ";
}
fetch("/api/health").then(r => r.json()).then(h => { S.liveOn = !!h.live; liveForm(); }).catch(() => {});
$("#live-open").addEventListener("click", () => {
  const open = $("#live-form").classList.toggle("hidden") === false;
  $("#live-open").setAttribute("aria-expanded", String(open));
  if (open && S.liveOn) $("#live-url").focus();
});
$("#live-form").addEventListener("submit", e => { e.preventDefault(); connect($("#live-url").value.trim()); });
$("#live-sample").addEventListener("click", () => connect("sample"));

async function connect(url) {
  showError("#start-error");
  if (!url) return showError("#start-error", "Enter the camera's stream address.");
  const btn = $("#live-connect"), label = btn.textContent;
  btn.disabled = true;
  $("#live-sample").disabled = true;
  btn.textContent = "Connecting…";
  try {
    const r = await api("/api/live", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url }) });
    const m = r.monitor;
    openSetup({ id: m.id, name: m.sample ? "Sample clip as a live camera" : "Live camera", width: m.width, height: m.height,
      duration: 0, sample: false, live: true }, r.setup, null, m);
  } catch (err) {
    showError("#start-error", err.message);
  } finally {
    btn.textContent = label;
    $("#live-sample").disabled = false;
    liveForm();
  }
}

function openLive(m) {
  S.live = m;
  history.replaceState(null, "", `#live=${m.id}`);
  show("v-live");
  $("#live-source").textContent = m.source;
  $("#live-stop").disabled = false;
  $("#live-stop").textContent = "Stop watching";
  $("#live-img").src = `/api/live/${m.id}/first.jpg`;
  clearTimeout(liveTimer);
  clearTimeout(liveImgTimer);
  liveCount = -1;
  liveWindows = "";
  renderLive(m);
  pollLive(m.id);
  refreshLiveImage(m.id);
}

const liveDone = m => ["stopped", "failed"].includes(m.status);

async function pollLive(id) {
  if (!S.live || S.live.id !== id) return;
  try {
    const m = await api(`/api/live/${id}`);
    if (!S.live || S.live.id !== id) return;
    S.live = m;
    renderLive(m);
    if (liveDone(m)) return;
  } catch (err) {
    S.live = { ...S.live, status: "failed", error: err.message };
    renderLive(S.live);
    return;
  }
  liveTimer = setTimeout(() => pollLive(id), 1500);
}

function refreshLiveImage(id) {
  if (!S.live || S.live.id !== id || liveDone(S.live)) return;
  const next = new Image();
  next.onload = () => {
    if (S.live && S.live.id === id) $("#live-img").src = next.src;
    liveImgTimer = setTimeout(() => refreshLiveImage(id), 400);
  };
  next.onerror = () => { liveImgTimer = setTimeout(() => refreshLiveImage(id), 2000); };
  next.src = `/api/live/${id}/frame.jpg?t=${Date.now()}`;
}

function renderLive(m) {
  const pill = $("#live-status");
  pill.textContent = m.status === "failed" ? (m.error || "Stopped") : (LIVE_TEXT[m.status] || m.status);
  pill.classList.toggle("on", m.status === "live");
  pill.classList.toggle("warn", m.status === "reconnecting" || m.status === "connecting");
  $("#live-clock").textContent = clock(m.elapsed || 0);
  if (liveDone(m)) { $("#live-stop").disabled = true; $("#live-stop").textContent = "Stopped"; }
  const r = m.report;
  if (!r) return;
  const t = r.totals;
  const tally = $("#live-tally");
  if (t.vehicles !== liveCount) {
    tally.textContent = t.vehicles;
    if (liveCount >= 0 && t.vehicles > liveCount) { tally.classList.remove("bump"); void tally.offsetWidth; tally.classList.add("bump"); }
    liveCount = t.vehicles;
  }
  const span = r.windows.length ? r.windows[r.windows.length - 1].end - r.windows[0].start : 0;
  $("#live-of").textContent = r.windows.length && r.windows[0].start > 0 ? `vehicles in the last ${clock(span)}` : "vehicles so far";
  $("#live-split").replaceChildren(...t.names.map((name, i) =>
    el("li", {}, el("span", { class: `arrow ${i ? "b" : "a"}`, text: i ? "B" : "A", "aria-hidden": "true" }), el("span", { text: name }), el("b", { text: t.by_direction[i] }))));
  $("#live-classes").replaceChildren(...(Object.keys(t.by_class).length ? Object.entries(t.by_class).map(([k, n]) =>
    el("li", {}, el("b", { text: n }), `${k}${n === 1 ? "" : k === "bus" ? "es" : "s"}`)) : [el("li", { text: "Waiting for the first vehicle" })]));
  const w = r.windows[r.windows.length - 1];
  $("#live-zones").replaceChildren(...(w && w.zones.length ? [el("li", { class: "zn-head", text: "Right now" }),
    ...w.zones.map(z => el("li", {}, el("span", { text: z.name }), levelTag(z.level)))] : []));
  const key = JSON.stringify(r.windows);
  if (key !== liveWindows) {
    liveWindows = key;
    renderChart(r, $("#live-chart"), $("#live-tip"), true);
    renderJunction(r, $("#live-junction-block"), $("#live-junction"));
  }
  $("#live-legend").replaceChildren(
    ...t.names.map((n, i) => { const li = el("li", {}, el("i"), n); li.firstChild.style.background = DIR_COLOR[i]; return li; }),
    ...(r.zones.length ? LEVELS.map(l => el("li", {}, el("i", { class: `l-${l}` }), LEVEL_TEXT[l])) : []));
  const evs = r.events.slice().reverse();
  $("#live-events").replaceChildren(...(evs.length ? evs.map(e => el("tr", {},
    el("td", { text: clock(e.t) }), el("td", { text: e.label }),
    el("td", {}, (() => { const d = el("span", { class: "dirdot", "aria-hidden": "true" }); d.style.background = DIR_COLOR[e.direction]; return d; })(), t.names[e.direction])))
    : [el("tr", { class: "empty-row" }, el("td", { colspan: "3", text: "No vehicle has crossed the line yet." }))]));
}

$("#live-stop").addEventListener("click", async () => {
  if (!S.live) return;
  $("#live-stop").disabled = true;
  try { S.live = await api(`/api/live/${S.live.id}/stop`, { method: "POST" }); renderLive(S.live); }
  catch (err) { $("#live-stop").disabled = false; alert(err.message); }
});
$("#live-download").addEventListener("click", () => {
  if (S.live && S.live.report) save("live-camera-time-steps.csv", stepsCsv(S.live.report), "text/csv");
});

/* ---------- navigation ---------- */

function goHome() {
  video.pause();
  if (S.live && !liveDone(S.live) && S.live.status !== "ready") {
    fetch(`/api/live/${S.live.id}/stop`, { method: "POST" }).catch(() => {});
  }
  S.live = null;
  clearTimeout(liveTimer);
  clearTimeout(liveImgTimer);
  S.job = null;
  S.result = null;
  history.replaceState(null, "", location.pathname);
  show("v-start");
}
$("#new-video").addEventListener("click", goHome);
$("#home").addEventListener("click", e => { e.preventDefault(); goHome(); });
$("#privacy-open").addEventListener("click", () => $("#privacy").showModal());

(async function restore() {
  history.scrollRestoration = "manual";
  const lm = location.hash.match(/^#live=([0-9a-f]{32})$/);
  if (lm) {
    try { openLive(await api(`/api/live/${lm[1]}`)); } catch { history.replaceState(null, "", location.pathname); }
    return;
  }
  const m = location.hash.match(/^#v=(sample|[0-9a-f]{32})$/);
  if (!m) return;
  try {
    if (m[1] === "sample") {
      const r = await api("/api/sample");
      openSetup(r.video, r.setup, null);
    } else {
      const v = await api(`/api/videos/${m[1]}`);
      openSetup(v, defaultSetup(), null);
    }
  } catch { history.replaceState(null, "", location.pathname); }
})();

function defaultSetup() {
  return { line: { a: [0.05, 0.75], b: [0.95, 0.75], names: ["Direction A", "Direction B"] },
    zones: [{ name: "Road", points: [[0, 0.45], [1, 0.45], [1, 1], [0, 1]] }], fps: 5, window: 5, conf: 0.3, tiled: false };
}
