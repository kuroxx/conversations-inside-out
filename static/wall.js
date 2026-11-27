// Conversations Inside Out: one glowing ball per conversation, coloured by its blend of emotions.
// Active balls float at the top, inactive ones sink and dim, sealed ones rest on the shelves.

const canvas = document.getElementById("wall");
const ctx = canvas.getContext("2d");

const RADIUS = { active: 58, inactive: 46, sealing: 40, sealed: 30 };
const ALPHA = { active: 1, inactive: 0.42, sealing: 0.75, sealed: 0.92 };
const SHELF_HEIGHT = 92;
const SHELF_BOTTOM = 40; // room for the bottom shelf's labels
const SHELF_ROWS = 2; // past this, the shelves scroll sideways
const SHELF_MARGIN = 60;

let emotions = [];
let rgb = {};
const balls = new Map();
let width = 0;
let height = 0;
let scale = 1;
let obstacles = []; // top-right boxes live balls keep clear of, measured on resize
let emotionCounts = "";
let shelfScroll = 0;
let shelfFollow = true; // keep the newest memory in view
let shelfShift = 0; // scroll since the last frame, applied straight to sealed balls
const filter = { person: "", emotions: new Set() };
let filterCount = "";

async function init() {
  const config = await fetch("/api/config").then((r) => r.json());
  emotions = config.emotions;
  rgb = Object.fromEntries(emotions.map((e) => [e.id, hexToRgb(e.color)]));
  renderChrome(config);
  resize();
  window.addEventListener("resize", resize);
  canvas.addEventListener("click", onClick);
  canvas.addEventListener("mousemove", onHover);
  canvas.addEventListener("wheel", onWheel, { passive: false });
  document.getElementById("panel-close").addEventListener("click", closePanel);
  document.getElementById("add-memory").addEventListener("click", () => addMemory());
  document.getElementById("panel-add").addEventListener("click", () => openId && addMemory(openId));
  document.getElementById("close-all").addEventListener("click", closeAll);
  document.getElementById("clear-examples").addEventListener("click", clearExamples);
  document.getElementById("show-qr").addEventListener("click", toggleQr);
  const recall = document.getElementById("recall");
  document.getElementById("show-recall").addEventListener("click", () => toggleOverlay("recall"));
  recall.addEventListener("click", (e) => e.target === recall && toggleOverlay("recall", false));
  document.getElementById("recall-people").addEventListener("click", (e) => {
    const button = e.target.closest("[data-ball]");
    if (button) choosePerson(button.dataset.ball);
  });
  document.getElementById("recall-form").addEventListener("submit", recallMemories);
  document.getElementById("legend").addEventListener("click", toggleEmotionFilter);
  document.getElementById("filter-person").addEventListener("input", (e) => {
    filter.person = e.target.value.trim().toLowerCase();
    shelfFollow = true;
    findPeople(e.target.value);
  });
  window.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    closePanel();
    toggleQr(false);
    toggleOverlay("recall", false);
  });
  connect();
  requestAnimationFrame(frame);
}

function renderChrome(config) {
  const cta = document.getElementById("cta");
  cta.innerHTML = `Text or call <strong>${escapeHtml(formatPhone(config.phone_number))}</strong> to add your memory`;
  document.getElementById("qr-phone").textContent = formatPhone(config.phone_number);
  document.getElementById("inactive-after").textContent =
    `texts, after ${config.inactive_timeout_minutes} min quiet`;
  document.getElementById("closed-after").textContent =
    `on hang-up or after ${config.closed_timeout_minutes} min, tap to open`;
  document.getElementById("legend").innerHTML = emotions
    .map(
      (e) =>
        `<li><button type="button" class="legend-chip" data-emotion="${e.id}" aria-pressed="false">` +
        `<i style="background:${e.color};color:${e.color}"></i><span>${e.label}</span>` +
        `<span class="bar"><span style="background:${e.color}"></span></span><span class="count">0</span>` +
        `</button></li>`,
    )
    .join("");
}

function resize() {
  const dpr = window.devicePixelRatio || 1;
  width = window.innerWidth;
  height = window.innerHeight;
  canvas.width = width * dpr;
  canvas.height = height * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  obstacles = [".controls-group", ".sidebar"].map((sel) => document.querySelector(sel).getBoundingClientRect());
}

let retry = 0;

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/wall`);
  const status = document.getElementById("status");
  ws.onopen = () => {
    retry = 0;
    status.hidden = true;
  };
  ws.onmessage = (msg) => handleEvent(JSON.parse(msg.data));
  ws.onclose = () => {
    status.hidden = false;
    setTimeout(connect, Math.min(1000 * 2 ** retry++, 10000));
  };
}

function handleEvent({ type, data }) {
  if (type === "wall.snapshot") {
    balls.clear();
    data.balls.forEach((b) => upsert(b, { instant: true }));
    return;
  }

  if (type === "balls.removed") {
    for (const id of data.ids) balls.delete(id);
    if (data.ids.includes(openId)) closePanel();
    return;
  }

  const sprite = upsert(data);
  switch (type) {
    case "ball.created":
      tick(data, data.previous_ball_id ? "came back with their memories" : "joined the conversation");
      break;
    case "ball.emotion":
      sprite.pulse = 1;
      tick(data, `is feeling ${labelOf(dominant(data.emotion))}`);
      break;
    case "ball.inactive":
      tick(data, "went quiet, summarising…");
      break;
    case "ball.summary":
      sprite.sparkle = 1;
      break;
    case "ball.named":
      sprite.flash = 1;
      tick(data, "shared their name");
      break;
    case "ball.reopened":
      sprite.flash = 1;
      tick(data, "is back, picking up where they left off");
      break;
    case "ball.sealing":
      tick(data, "conversation closed, saving memories…");
      break;
    case "ball.sealed":
      sprite.flash = 0.6;
      shelfFollow = true;
      tick(data, "memory sealed");
      break;
    case "ball.call_ended":
      sprite.ripple = 1;
      break;
    case "ball.escalated":
      sprite.flash = 1;
      tick(data, "is calling a friend");
      break;
  }
  if (openId === data.id) showPanel(data.id);
}

function upsert(data, { instant = false } = {}) {
  let sprite = balls.get(data.id);
  const weights = weightsOf(data.emotion);
  if (!sprite) {
    const prev = data.previous_ball_id && balls.get(data.previous_ball_id);
    sprite = {
      x: prev ? prev.x : width * (0.15 + Math.random() * 0.7),
      y: prev ? prev.y : height * 0.35,
      vx: (Math.random() - 0.5) * 0.6,
      vy: (Math.random() - 0.5) * 0.6,
      seed: Math.random() * 1000,
      weights: weights.slice(),
      r: instant ? RADIUS[data.status] : 0,
      alpha: instant ? ALPHA[data.status] : 0,
      pulse: 0,
      flash: instant ? 0 : 0.8,
      sparkle: 0,
      ripple: 0,
      edge: 1,
    };
    balls.set(data.id, sprite);
  }
  sprite.data = data;
  sprite.target = weights;
  return sprite;
}

function tick(data, text) {
  const list = document.getElementById("ticker");
  const li = document.createElement("li");
  li.textContent = `${data.label} ${text}`;
  list.prepend(li);
  while (list.children.length > 4) list.lastChild.remove();
}

function shelfSlots() {
  const all = [...balls.values()].filter((s) => s.data.status === "sealed");
  const sealed = all
    .filter((s) => matchesFilter(s.data))
    .sort((a, b) => a.data.created_at.localeCompare(b.data.created_at));
  const spacing = RADIUS.sealed * 2.6 * scale;
  const view = width - SHELF_MARGIN * 2;
  const fit = Math.max(1, Math.floor(view / spacing));
  // One row until it's full, then columns of two, oldest first; they scroll once they overflow.
  const rows = sealed.length > fit ? SHELF_ROWS : 1;
  const cols = Math.ceil(sealed.length / rows);
  const maxScroll = Math.max(0, cols * spacing - view);
  shelfScroll = shelfFollow ? maxScroll : clamp(shelfScroll, 0, maxScroll);
  const x0 = maxScroll
    ? SHELF_MARGIN + spacing / 2 - shelfScroll
    : width / 2 - ((cols - 1) * spacing) / 2;
  const slots = new Map();
  sealed.forEach((s, i) => {
    slots.set(s, {
      x: x0 + Math.floor(i / rows) * spacing,
      y: height - SHELF_BOTTOM - (i % rows) * SHELF_HEIGHT - RADIUS.sealed * scale - 2,
    });
  });
  return { slots, rows: sealed.length ? rows : 0, maxScroll, shown: sealed.length, total: all.length };
}

function step(t) {
  const live = [...balls.values()].filter((s) => s.data.status !== "sealed").length;
  scale = Math.max(0.55, Math.min(1, 9 / Math.max(live, 9) + 0.15));
  const { slots, rows, shown, total } = shelfSlots();
  showFilterCount(shown, total);
  showEmotionCounts();
  const floor = height - SHELF_BOTTOM - Math.max(rows, 1) * SHELF_HEIGHT - 20;

  for (const s of balls.values()) {
    const status = s.data.status;
    const targetR = RADIUS[status] * scale;
    s.r += (targetR - s.r) * 0.08;
    s.alpha += (ALPHA[status] - s.alpha) * 0.05;
    for (let i = 0; i < s.weights.length; i++) s.weights[i] += (s.target[i] - s.weights[i]) * 0.04;
    s.pulse *= 0.94;
    s.flash *= 0.95;
    s.sparkle *= 0.97;
    s.ripple *= 0.97;

    const slot = slots.get(s);
    if (slot) {
      s.x -= shelfShift;
      s.vx = (slot.x - s.x) * 0.06;
      s.vy = (slot.y - s.y) * 0.06;
    } else if (status === "sealed") {
      s.vx = 0;
      s.vy = 0;
    } else {
      const speed = status === "active" ? 0.05 : 0.015;
      s.vx += Math.cos(t * 0.0004 + s.seed) * speed;
      s.vy += Math.sin(t * 0.0005 + s.seed * 1.3) * speed;
      const band = status === "active" ? height * 0.38 : floor - s.r - 10;
      s.vy += (band - s.y) * (status === "active" ? 0.0004 : 0.0012);
      s.vx *= 0.97;
      s.vy *= 0.97;
    }
  }

  const list = [...balls.values()].filter((s) => s.data.status !== "sealed");
  for (let i = 0; i < list.length; i++) {
    for (let j = i + 1; j < list.length; j++) {
      const a = list[i];
      const b = list[j];
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.hypot(dx, dy) || 1;
      const min = a.r + b.r + 24;
      if (dist < min) {
        const push = ((min - dist) / dist) * 0.02;
        a.vx -= dx * push;
        a.vy -= dy * push;
        b.vx += dx * push;
        b.vy += dy * push;
      }
    }
  }

  shelfShift = 0;

  for (const s of balls.values()) {
    s.x += s.vx;
    s.y += s.vy;
    const inside = Math.min(s.x - SHELF_MARGIN, width - SHELF_MARGIN - s.x);
    const edge = slots.has(s) ? clamp((inside + s.r) / (2 * s.r), 0, 1) : s.data.status === "sealed" ? 0 : 1;
    s.edge += (edge - s.edge) * 0.2;
    if (s.data.status !== "sealed") {
      const top = 150 + s.r;
      const right = Math.min(width, ...obstacles.filter((o) => s.y - s.r < o.bottom + 20).map((o) => o.left)) - 20;
      s.x = clamp(s.x, s.r + 20, right - s.r);
      s.y = clamp(s.y, top, Math.max(top, floor - s.r));
    }
  }
}

function frame(t) {
  step(t);
  ctx.clearRect(0, 0, width, height);
  drawShelves();
  drawThreads();
  const ordered = [...balls.values()].sort((a, b) => ALPHA[a.data.status] - ALPHA[b.data.status]);
  for (const s of ordered) drawBall(s, t);
  requestAnimationFrame(frame);
}

function drawShelves() {
  const { rows } = shelfSlots();
  ctx.save();
  for (let row = 0; row < Math.max(rows, 1); row++) {
    const y = height - SHELF_BOTTOM - row * SHELF_HEIGHT;
    const grad = ctx.createLinearGradient(60, 0, width - 60, 0);
    grad.addColorStop(0, "rgba(255,255,255,0)");
    grad.addColorStop(0.5, "rgba(255,255,255,0.16)");
    grad.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = grad;
    ctx.fillRect(60, y, width - 120, 2);
  }
  ctx.restore();
}

function drawThreads() {
  ctx.save();
  ctx.setLineDash([3, 6]);
  ctx.lineWidth = 1.5;
  for (const s of balls.values()) {
    const prev = s.data.previous_ball_id && balls.get(s.data.previous_ball_id);
    if (!prev) continue;
    ctx.strokeStyle = `rgba(255,255,255,${0.25 * Math.min(s.alpha * s.edge, prev.alpha * prev.edge)})`;
    ctx.beginPath();
    ctx.moveTo(prev.x, prev.y);
    ctx.quadraticCurveTo((prev.x + s.x) / 2, Math.min(prev.y, s.y) - 60, s.x, s.y);
    ctx.stroke();
  }
  ctx.restore();
}

function drawBall(s, t) {
  const status = s.data.status;
  const breathe = status === "active" ? 1 + 0.025 * Math.sin(t * 0.003 + s.seed) : 1;
  const r = Math.max(0.1, s.r * breathe * (1 + 0.14 * s.pulse));
  const layers = emotions
    .map((e, i) => ({ id: e.id, w: s.weights[i] }))
    .sort((a, b) => b.w - a.w);
  const [lead] = layers;
  const [lr, lg, lb] = rgb[lead.id];

  ctx.save();
  ctx.globalAlpha = s.alpha * s.edge;

  ctx.shadowColor = `rgba(${lr},${lg},${lb},${0.9 * s.alpha})`;
  ctx.shadowBlur = (status === "active" ? 38 : 16) + 40 * s.pulse + 50 * s.flash;
  const base = ctx.createRadialGradient(s.x - r * 0.3, s.y - r * 0.3, r * 0.1, s.x, s.y, r);
  base.addColorStop(0, rgba(lighten(rgb[lead.id], 0.35), 1));
  base.addColorStop(1, rgba(darken(rgb[lead.id], 0.35), 1));
  ctx.fillStyle = base;
  ctx.beginPath();
  ctx.arc(s.x, s.y, r, 0, Math.PI * 2);
  ctx.fill();
  ctx.shadowBlur = 0;

  ctx.save();
  ctx.beginPath();
  ctx.arc(s.x, s.y, r, 0, Math.PI * 2);
  ctx.clip();
  ctx.globalCompositeOperation = "screen";
  const spin = status === "active" ? 0.0006 : 0.00015;
  layers.slice(1, 5).forEach((layer, i) => {
    if (layer.w < 0.04) return;
    const angle = s.seed + t * spin * (i % 2 ? -1 : 1) + (i * Math.PI * 2) / 4;
    const bx = s.x + Math.cos(angle) * r * 0.45;
    const by = s.y + Math.sin(angle) * r * 0.45;
    const br = r * (0.45 + layer.w);
    const blob = ctx.createRadialGradient(bx, by, 0, bx, by, br);
    blob.addColorStop(0, rgba(rgb[layer.id], Math.min(0.95, layer.w * 2.2)));
    blob.addColorStop(1, rgba(rgb[layer.id], 0));
    ctx.fillStyle = blob;
    ctx.fillRect(s.x - r, s.y - r, r * 2, r * 2);
  });
  ctx.restore();

  const shine = ctx.createRadialGradient(s.x - r * 0.4, s.y - r * 0.45, 0, s.x - r * 0.4, s.y - r * 0.45, r * 0.6);
  shine.addColorStop(0, "rgba(255,255,255,0.55)");
  shine.addColorStop(1, "rgba(255,255,255,0)");
  ctx.fillStyle = shine;
  ctx.beginPath();
  ctx.arc(s.x, s.y, r, 0, Math.PI * 2);
  ctx.fill();

  if (status === "sealing") {
    ctx.strokeStyle = "rgba(255,255,255,0.7)";
    ctx.lineWidth = 2;
    ctx.setLineDash([6, 8]);
    ctx.lineDashOffset = -t * 0.03;
    ctx.beginPath();
    ctx.arc(s.x, s.y, r + 7, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);
  }
  if (status === "sealed") {
    ctx.strokeStyle = "rgba(255,255,255,0.75)";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(s.x, s.y, r, 0, Math.PI * 2);
    ctx.stroke();
  }
  if (s.data.on_call) {
    const phase = (t * 0.0012 + s.seed) % 1;
    ctx.strokeStyle = `rgba(255,255,255,${0.5 * (1 - phase)})`;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(s.x, s.y, r + 6 + phase * 26, 0, Math.PI * 2);
    ctx.stroke();
  }
  if (s.ripple > 0.02) {
    ctx.strokeStyle = `rgba(255,255,255,${s.ripple * 0.6})`;
    ctx.beginPath();
    ctx.arc(s.x, s.y, r + (1 - s.ripple) * 80, 0, Math.PI * 2);
    ctx.stroke();
  }
  if (s.sparkle > 0.02) {
    for (let i = 0; i < 6; i++) {
      const a = s.seed + i + t * 0.002;
      const d = r + 10 + (1 - s.sparkle) * 30;
      ctx.fillStyle = `rgba(255,255,255,${s.sparkle})`;
      ctx.beginPath();
      ctx.arc(s.x + Math.cos(a) * d, s.y + Math.sin(a) * d, 2.2, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  if (r > 12) {
    ctx.globalAlpha = Math.max(0.5, s.alpha) * s.edge;
    ctx.fillStyle = "rgba(243,240,255,0.85)";
    ctx.font = `${status === "sealed" ? 11 : 14}px Inter, Helvetica, Arial, sans-serif`;
    ctx.textAlign = "center";
    const label = s.data.escalation === "accepted" ? `${s.data.label} ♥` : s.data.label;
    ctx.fillText(label, s.x, s.y + r + (status === "sealed" ? 17 : 22));
  }
  ctx.restore();
}

let openId = null;

function hit(x, y) {
  let found = null;
  for (const s of balls.values()) {
    if (s.edge > 0.5 && Math.hypot(s.x - x, s.y - y) <= s.r + 6) found = s;
  }
  return found;
}

function onHover(e) {
  canvas.style.cursor = hit(e.clientX, e.clientY) ? "pointer" : "default";
}

function onWheel(e) {
  const { rows, maxScroll } = shelfSlots();
  const shelfTop = height - SHELF_BOTTOM - rows * SHELF_HEIGHT - 20;
  if (!maxScroll || e.clientY < shelfTop) return;
  e.preventDefault();
  const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
  const before = shelfScroll;
  shelfScroll = clamp(shelfScroll + delta * (e.deltaMode === 1 ? 16 : 1), 0, maxScroll);
  shelfFollow = shelfScroll >= maxScroll - 1;
  shelfShift += shelfScroll - before;
}

function toggleEmotionFilter(e) {
  const chip = e.target.closest("[data-emotion]");
  if (!chip) return;
  const id = chip.dataset.emotion;
  if (filter.emotions.has(id)) filter.emotions.delete(id);
  else filter.emotions.add(id);
  chip.setAttribute("aria-pressed", String(filter.emotions.has(id)));
  e.currentTarget.classList.toggle("filtering", filter.emotions.size > 0);
  shelfFollow = true;
}

function matchesPerson(b) {
  return !filter.person || b.label.toLowerCase().includes(filter.person);
}

function matchesFilter(b) {
  return matchesPerson(b) && (!filter.emotions.size || filter.emotions.has(dominant(b.emotion)));
}

function showEmotionCounts() {
  const counts = Object.fromEntries(emotions.map((e) => [e.id, 0]));
  for (const s of balls.values()) {
    if (s.data.status === "sealed" && matchesPerson(s.data)) counts[dominant(s.data.emotion)]++;
  }
  const key = Object.values(counts).join();
  if (key === emotionCounts) return;
  emotionCounts = key;
  const max = Math.max(1, ...Object.values(counts));
  for (const chip of document.querySelectorAll("#legend [data-emotion]")) {
    const n = counts[chip.dataset.emotion];
    chip.querySelector(".bar span").style.width = `${(n / max) * 100}%`;
    chip.querySelector(".count").textContent = n;
  }
}

function showFilterCount(shown, total) {
  const active = filter.person || filter.emotions.size;
  const text = !active ? "" : shown ? `${shown} of ${total} memories` : "No memories match";
  if (text !== filterCount) document.getElementById("filter-count").textContent = filterCount = text;
}

function onClick(e) {
  const s = hit(e.clientX, e.clientY);
  if (!s) return;
  showPanel(s.data.id);
  if (s.data.status === "sealed" && !s.data.memories.length) {
    // Twilio may still be writing observations; ask the server to look again.
    fetch(`/api/balls/${encodeURIComponent(s.data.id)}/refresh`, { method: "POST" }).catch(() => {});
  }
}

function showPanel(id) {
  const s = balls.get(id);
  if (!s) return;
  const b = s.data;
  openId = id;
  const panel = document.getElementById("panel");
  panel.hidden = false;

  const top = emotions
    .map((e) => ({ ...e, w: b.emotion[e.id] || 0 }))
    .sort((x, y) => y.w - x.w)
    .filter((e) => e.w > 0.04)
    .slice(0, 4);
  const orb = document.getElementById("panel-orb");
  // Each emotion gets a band as wide as its share of the blend, dominant at the centre.
  const total = top.reduce((a, e) => a + e.w, 0);
  let acc = 0;
  const stops = top.map((e) => {
    const stop = `${e.color} ${Math.round((acc / total) * 100)}%`;
    acc += e.w;
    return stop;
  });
  orb.style.background = top.length
    ? `radial-gradient(circle at 35% 30%, ${stops.join(", ")}, ${top.at(-1).color} 100%)`
    : "#333";

  document.getElementById("panel-title").textContent = b.label;
  document.getElementById("panel-handoff").hidden = b.escalation !== "accepted";
  document.getElementById("panel-add").title = `Add another memory for ${b.label}`;
  const channels = b.channels.map((c) => c.toLowerCase()).join(" + ") || "—";
  document.getElementById("panel-meta").innerHTML =
    `<code>${escapeHtml(b.id)}</code><br>${b.message_count} messages via ${escapeHtml(channels)}`;

  setText("panel-summary", b.summary, b.status === "active" ? "Still talking…" : "Twilio is writing the summary…");

  const memories = document.getElementById("panel-memories");
  memories.innerHTML = b.memories.length
    ? b.memories.slice(0, 3).map((m) => `<li>${escapeHtml(m)}</li>`).join("")
    : `<li class="placeholder">${b.status === "sealed" ? "No memories saved yet." : "Memories are saved when the conversation closes."}</li>`;

  document.getElementById("panel-intelligence").innerHTML = intelligenceRows(b)
    .map(intelRow(b))
    .join("");
}

function intelligenceRows(b) {
  const topicsPlaceholder = {
    sealing: "Twilio is analysing…",
    sealed: "No topics found",
  }[b.status];
  return [
    { name: "Emotion", cadence: "every message", kind: "emotion" },
    { name: "Trajectory", cadence: "every 3 turns", kind: "trend", history: b.trajectory.map((p) => p.label) },
    {
      name: "Topics",
      cadence: "on close",
      kind: "tags",
      tags: b.topics,
      placeholder: topicsPlaceholder ?? "Runs when the conversation closes",
    },
  ];
}

const TREND_ARROW = { improving: "↗", steady: "→", worsening: "↘" };

function intelRow(b) {
  return (r) => {
    let body;
    if (r.kind === "emotion") body = emotionStrip(b);
    else if (r.kind === "trend")
      body = r.history.length
        ? `<span class="trend">${r.history.map((t) => `<span class="trend-step trend-${t}" title="${t}">${TREND_ARROW[t]}</span>`).join("")}</span>` +
          `<span class="intel-now">${r.history.at(-1)}</span>`
        : `<span class="placeholder">Needs 3 turns</span>`;
    else
      body = r.tags.length
        ? r.tags.map((t) => `<span class="chip">${escapeHtml(t)}</span>`).join(" ")
        : `<span class="placeholder">${escapeHtml(r.placeholder)}</span>`;
    return `<li class="intel-row"><div class="intel-head"><span>${escapeHtml(r.name)}</span>` +
      `<small>${escapeHtml(r.cadence)}</small></div>${body}</li>`;
  };
}

function emotionStrip(b) {
  if (!b.timeline.length) return `<span class="placeholder">No messages scored yet</span>`;
  const bars = b.timeline
    .map((p) => {
      const w = weightsOf(p.scores);
      const total = w.reduce((a, v) => a + v, 0) || 1;
      const segments = emotions
        .map((e, i) => (w[i] > 0 ? `<span style="flex:${w[i] / total};background:${e.color}"></span>` : ""))
        .join("");
      const when = new Date(p.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      return `<div class="bar" title="${when} · ${labelOf(dominant(p.scores))}">${segments}</div>`;
    })
    .join("");
  const label = `Emotion per message: ${b.timeline.map((p) => labelOf(dominant(p.scores))).join(", ")}`;
  return `<div class="timeline" role="img" aria-label="${escapeHtml(label)}">${bars}</div>` +
    `<div class="timeline-axis"><span>message 1</span><span>${b.timeline.length}</span></div>`;
}

// New balls arrive over the WebSocket like any other, so the response isn't needed here.
async function addMemory(samePersonAs = null) {
  const buttons = document.querySelectorAll(".add-memory");
  buttons.forEach((b) => (b.disabled = true));
  try {
    await fetch("/api/examples", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ same_person_as: samePersonAs }),
    });
  } catch (err) {
    console.error("Couldn't add a memory", err);
  } finally {
    setTimeout(() => buttons.forEach((b) => (b.disabled = false)), 600);
  }
}

// Closing can't be undone: Twilio seals every open conversation and writes its memories.
async function closeAll() {
  const open = [...balls.values()].filter((s) => ["active", "inactive"].includes(s.data.status));
  if (!open.length || !confirm(`Close ${open.length} open conversation${open.length > 1 ? "s" : ""}?`)) return;
  const button = document.getElementById("close-all");
  button.disabled = true;
  button.textContent = "Closing…";
  try {
    const result = await fetch("/api/close-all", { method: "POST" }).then((r) => r.json());
    button.textContent = result.failed.length
      ? `Closed ${result.closed}, ${result.failed.length} failed`
      : `Closed ${result.closed}`;
  } catch (err) {
    console.error("Couldn't close conversations", err);
    button.textContent = "Couldn't close";
  }
  setTimeout(() => {
    button.disabled = false;
    button.textContent = "Close all conversations";
  }, 2500);
}

function toggleOverlay(name, show = document.getElementById(name).hidden) {
  document.getElementById(name).hidden = !show;
  document.getElementById(`show-${name}`).setAttribute("aria-expanded", String(show));
  if (show && name === "recall") openRecall();
}

function toggleQr(show) {
  const pop = document.getElementById("qr");
  const open = typeof show === "boolean" ? show : pop.hidden;
  pop.hidden = !open;
  document.getElementById("show-qr").setAttribute("aria-expanded", String(open));
  document.getElementById("show-qr").textContent = open ? "Hide QR code" : "Show QR code";
  resize();
}

let recallPeople = [];
let recallPerson = null; // ball id standing in for the chosen person's profile
let peopleSearch = 0; // ignores answers to searches that have since been replaced

async function findPeople(name) {
  const search = ++peopleSearch;
  const people = name.trim()
    ? await fetch(`/api/people?name=${encodeURIComponent(name)}`).then((r) => r.json())
    : [];
  if (search !== peopleSearch) return;
  recallPeople = people;
  document.getElementById("show-recall").disabled = !people.length;
}

function openRecall() {
  const several = recallPeople.length > 1;
  document.getElementById("recall-pick").hidden = !several;
  document.getElementById("recall-form").hidden = true;
  document.getElementById("recall-people").innerHTML = recallPeople
    .map((p) => {
      const color = emotions.find((e) => e.id === dominant(p.emotion))?.color;
      const seen = new Date(p.last_seen).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
      const chats = `${p.conversations} conversation${p.conversations === 1 ? "" : "s"}`;
      return (
        `<li><button type="button" class="recall-person" data-ball="${escapeHtml(p.ball_id)}" aria-pressed="false">` +
        `<i style="background:${color};color:${color}"></i>${escapeHtml(p.label)}<small>${chats} · last seen ${seen}</small></button></li>`
      );
    })
    .join("");
  if (several) document.querySelector("#recall-people button").focus();
  else choosePerson(recallPeople[0].ball_id);
}

function choosePerson(ballId) {
  recallPerson = ballId;
  for (const b of document.querySelectorAll("#recall-people [data-ball]")) {
    b.setAttribute("aria-pressed", String(b.dataset.ball === ballId));
  }
  const label = recallPeople.find((p) => p.ball_id === ballId)?.label;
  document.getElementById("recall-form-step").textContent = `Search ${label}'s memories`;
  document.getElementById("recall-form").hidden = false;
  document.getElementById("recall-results").innerHTML = "";
  document.getElementById("recall-query").focus();
}

async function recallMemories(e) {
  e.preventDefault();
  const results = document.getElementById("recall-results");
  results.innerHTML = `<li class="placeholder">Recalling…</li>`;
  try {
    const response = await fetch("/api/recall", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ball_id: recallPerson, query: document.getElementById("recall-query").value }),
    });
    if (!response.ok) throw new Error(response.statusText);
    const { memories } = await response.json();
    results.innerHTML = memories.length
      ? memories.map((m) => `<li>${escapeHtml(m)}</li>`).join("")
      : `<li class="placeholder">No memories found yet.</li>`;
  } catch {
    results.innerHTML = `<li class="placeholder">Couldn't reach Conversation Memory. Try again.</li>`;
  }
}

async function clearExamples() {
  const button = document.getElementById("clear-examples");
  const flash = (text) => {
    button.textContent = text;
    setTimeout(() => {
      button.disabled = false;
      button.textContent = "Clear examples";
    }, 2500);
  };
  button.disabled = true;
  try {
    const { count } = await fetch("/api/examples").then((r) => r.json());
    if (!count) return flash("No examples");
    if (!confirm(`Remove ${count} example memor${count > 1 ? "ies" : "y"}? Real conversations stay.`)) {
      button.disabled = false;
      return;
    }
    button.textContent = "Clearing…";
    const { cleared } = await fetch("/api/examples", { method: "DELETE" }).then((r) => r.json());
    flash(`Cleared ${cleared}`);
  } catch (err) {
    console.error("Couldn't clear examples", err);
    flash("Couldn't clear");
  }
}

function closePanel() {
  openId = null;
  document.getElementById("panel").hidden = true;
}

function weightsOf(scores = {}) {
  const raw = emotions.map((e) => Math.max(0, scores[e.id] || 0));
  const total = raw.reduce((a, v) => a + v, 0);
  if (!total) return emotions.map((e) => (e.id === "ennui" ? 1 : 0));
  return raw.map((v) => v / total);
}

function dominant(scores = {}) {
  return emotions.reduce((best, e) => ((scores[e.id] || 0) > (scores[best] || 0) ? e.id : best), "ennui");
}

function labelOf(id) {
  return emotions.find((e) => e.id === id)?.label ?? id;
}

function setText(id, text, placeholder) {
  const el = document.getElementById(id);
  el.textContent = text || placeholder;
  el.classList.toggle("placeholder", !text);
}

function hexToRgb(hex) {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

const lighten = ([r, g, b], k) => [r + (255 - r) * k, g + (255 - g) * k, b + (255 - b) * k];
const darken = ([r, g, b], k) => [r * (1 - k), g * (1 - k), b * (1 - k)];
const rgba = ([r, g, b], a) => `rgba(${r | 0},${g | 0},${b | 0},${a})`;
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function formatPhone(p) {
  const d = p.replace(/\D/g, "");
  return d.length === 11 && d[0] === "1" ? `+1 (${d.slice(1, 4)}) ${d.slice(4, 7)}-${d.slice(7)}` : p;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

init();
