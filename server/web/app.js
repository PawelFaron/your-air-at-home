"use strict";

// order requested: temperature & humidity first, air quality after
const METRICS = [
  { k: "temp",     t: "Temperatura",  u: "°C",    i: "🌡️", d: 1, c: "#f59e0b" },
  { k: "humidity", t: "Wilgotność",   u: "%",     i: "💧", d: 1, c: "#22d3ee" },
  { k: "pm25",     t: "PM2.5",        u: "µg/m³", i: "🌫️", d: 1, c: "#3b82f6" },
  { k: "pm10",     t: "PM10",         u: "µg/m³", i: "💨", d: 1, c: "#06b6d4" },
  { k: "voc",      t: "VOC",          u: "idx",   i: "🧪", d: 0, c: "#a855f7" },
  { k: "pressure", t: "Ciśnienie",    u: "hPa",   i: "🧭", d: 1, c: "#10b981" },
];
const MMAP = Object.fromEntries(METRICS.map(m => [m.k, m]));
const RANGES = [["1h", 1], ["6h", 6], ["24h", 24], ["7 dni", 168]];

let HOURS = 24;
let DATE = null;            // "YYYY-MM-DD" or null
let CURRENT = null;         // uuid
let CURRENT_NAME = null;
let CHARTS = {};            // history charts by metric key
let CMP_CHART = null;

function categorize(pm) {
  if (pm == null) return ["#8b95b2", "Brak danych", "—"];
  if (pm <= 13)  return ["#2ecc71", "Bardzo dobre",  "Powietrze czyste"];
  if (pm <= 35)  return ["#a3d949", "Dobre",         "W normie"];
  if (pm <= 55)  return ["#f1c40f", "Umiarkowane",   "Akceptowalne"];
  if (pm <= 75)  return ["#e67e22", "Dostateczne",   "Wrażliwi ostrożnie"];
  if (pm <= 110) return ["#e74c3c", "Złe",           "Ogranicz wietrzenie"];
  return ["#8e44ad", "Bardzo złe", "Unikaj ekspozycji"];
}
const fmt = (v, d = 1) => (v == null ? "—" : Number(v).toFixed(d));
function ago(s) {
  if (s == null) return "";
  if (s < 90) return s + " s temu";
  if (s < 5400) return Math.round(s / 60) + " min temu";
  if (s < 172800) return Math.round(s / 3600) + " h temu";
  return Math.round(s / 86400) + " dni temu";
}
function signalBars(rssi) {
  let lvl = 0;
  if (rssi != null) {
    if (rssi >= -55) lvl = 4;
    else if (rssi >= -65) lvl = 3;
    else if (rssi >= -75) lvl = 2;
    else lvl = 1;
  }
  let bars = "";
  for (let i = 1; i <= 4; i++) bars += `<i class="${i <= lvl ? "on" : ""}"></i>`;
  return `<span class="sig" title="${rssi ?? "?"} dBm">${bars}</span>`;
}
function gauge(pm) {
  const [col] = categorize(pm);
  const r = 56, C = 2 * Math.PI * r, arc = 0.75 * C;
  const frac = pm == null ? 0 : Math.min(pm / 75, 1);
  return `
    <div class="gauge">
      <svg width="132" height="132" viewBox="0 0 132 132">
        <g transform="rotate(135 66 66)">
          <circle cx="66" cy="66" r="${r}" fill="none" stroke="#27324f" stroke-width="11"
                  stroke-linecap="round" stroke-dasharray="${arc} ${C}"/>
          <circle cx="66" cy="66" r="${r}" fill="none" stroke="${col}" stroke-width="11"
                  stroke-linecap="round" stroke-dasharray="${frac * arc} ${C}"
                  style="transition:stroke-dasharray .6s ease, stroke .3s ease"/>
        </g>
      </svg>
      <div class="val"><div class="num" style="color:${col}">${fmt(pm)}</div><div class="un">PM2.5 µg/m³</div></div>
    </div>`;
}
function safeText(value) {
  const node = document.createElement("span");
  node.textContent = String(value ?? "");
  return node.innerHTML.replaceAll('"', "&quot;");
}
function deviceCard(dev) {
  dev = { ...dev, name: safeText(dev.name), uuid: safeText(dev.uuid), fw: safeText(dev.fw),
          rssi: dev.rssi == null ? null : Number(dev.rssi) };
  const [col, label, hint] = categorize(dev.pm25);
  const off = dev.age_sec == null || dev.age_sec > 180;
  const tiles = METRICS.map(m => {
    return `
    <div class="tile">
      <div class="ic">${m.i}</div>
      <div class="k">${m.t}</div>
      <div class="v">${fmt(dev[m.k], m.d)}<span class="u"> ${m.u}</span></div>
    </div>`;
  }).join("");
  return `
    <article class="card">
      <div class="card-head">
        <span class="card-name">${dev.name}</span>
        <span class="head-actions">
          <button class="rename" data-uuid="${dev.uuid}" data-name="${(dev.name || "").replaceAll('"', "&quot;")}" title="Zmień nazwę">✎</button>
          <span class="badge ${off ? "off" : "on"}"><span class="d"></span>${off ? "offline" : "online"}</span>
        </span>
      </div>
      <div class="card-sub">
        ${signalBars(dev.rssi)} <span>${dev.rssi ?? "?"} dBm</span>
        <span>·</span><span>${ago(dev.age_sec)}</span>
        ${dev.fw ? `<span>·</span><span>fw ${dev.fw}</span>` : ""}
      </div>
      <div class="hero">
        ${gauge(dev.pm25)}
        <div class="hero-meta">
          <div class="cat" style="color:${col}">${label}</div>
          <div class="cat-sub">${hint}</div>
        </div>
      </div>
      <div class="tiles">${tiles}</div>
    </article>`;
}

function setConn(ok) {
  const c = document.getElementById("conn");
  c.className = "conn " + (ok ? "ok" : "err");
  document.getElementById("conn-txt").textContent = ok ? "połączono" : "brak połączenia";
}

async function renameDevice(uuid, currentName) {
  const name = prompt("Nowa nazwa urządzenia:", currentName || "");
  if (name == null) return;
  const trimmed = name.trim();
  if (!trimmed) return;
  try {
    await fetch("/api/rename", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ uuid, name: trimmed }),
    });
    if (CURRENT === uuid) CURRENT_NAME = trimmed;
    await loadLatest(true);
  } catch (e) { /* offline */ }
}

async function loadLatest(force) {
  let data;
  try { data = await (await fetch("/api/latest")).json(); setConn(true); }
  catch (e) { setConn(false); return; }

  const box = document.getElementById("cards");
  if (!data.length) { box.innerHTML = `<div class="empty">Brak danych z czujników (jeszcze).</div>`; return; }
  box.innerHTML = data.map(deviceCard).join("");
  box.querySelectorAll(".rename").forEach(b =>
    b.addEventListener("click", () => renameDevice(b.dataset.uuid, b.dataset.name)));

  if (!CURRENT || force && !data.some(d => d.uuid === CURRENT)) {
    CURRENT = data[0].uuid; CURRENT_NAME = data[0].name;
    buildTabs(data);
    onDeviceChange();
  } else {
    // keep CURRENT_NAME in sync in case the device was renamed
    const cur = data.find(d => d.uuid === CURRENT);
    if (cur) CURRENT_NAME = cur.name;
    buildTabs(data);
    setDeviceLabels();
  }
  document.getElementById("updated").textContent = "Aktualizacja " + new Date().toLocaleTimeString("pl-PL");
}

function buildTabs(devs) {
  const t = document.getElementById("devTabs");
  const sig = devs.map(d => d.uuid + ":" + d.name).join("|");
  if (t.dataset.sig !== sig) {
    t.dataset.sig = sig;
    t.innerHTML = "";
    devs.forEach(d => {
      const b = document.createElement("button");
      b.textContent = d.name;
      b.dataset.uuid = d.uuid;
      b.onclick = () => {
        CURRENT = d.uuid; CURRENT_NAME = d.name;
        highlightTabs();
        setDeviceLabels();
        onDeviceChange();
      };
      t.appendChild(b);
    });
  }
  highlightTabs();
}

function highlightTabs() {
  const t = document.getElementById("devTabs");
  [...t.children].forEach(b => { b.className = b.dataset.uuid === CURRENT ? "on" : ""; });
}

function setDeviceLabels() {
  const txt = CURRENT_NAME ? "· " + CURRENT_NAME : "";
  document.getElementById("histDev").textContent = txt;
  document.getElementById("cmpDev").textContent = txt;
}

function onDeviceChange() {
  setDeviceLabels();
  refreshDateBounds();
  loadHistory(true);
  loadCompare();
}

function buildRange() {
  const r = document.getElementById("range");
  RANGES.forEach(([txt, h]) => {
    const b = document.createElement("button");
    b.textContent = txt;
    if (h === HOURS) b.className = "on";
    b.dataset.h = h;
    b.onclick = () => {
      HOURS = h; DATE = null;
      document.getElementById("datePick").value = "";
      document.getElementById("dateClear").hidden = true;
      [...r.children].forEach(c => c.className = c.dataset.h == h ? "on" : "");
      loadHistory(true);
    };
    r.appendChild(b);
  });
}

async function refreshDateBounds() {
  if (!CURRENT) return;
  try {
    const rg = await (await fetch(`/api/range?uuid=${CURRENT}`)).json();
    const dp = document.getElementById("datePick");
    if (rg.min) dp.min = rg.min;
    if (rg.max) dp.max = rg.max;
  } catch (e) { /* ignore */ }
}

function ensureChartCards() {
  const box = document.getElementById("charts");
  if (Object.keys(CHARTS).length) return;
  box.innerHTML = METRICS.map(m => `
    <div class="chart-card">
      <h3>${m.i} ${m.t} <span class="cdev" id="cdev_${m.k}"></span> <span class="now" id="now_${m.k}"></span></h3>
      <div class="chart-wrap"><canvas id="c_${m.k}"></canvas></div>
    </div>`).join("");
  METRICS.forEach(m => {
    CHARTS[m.k] = new Chart(document.getElementById("c_" + m.k), {
      type: "line",
      data: { labels: [], datasets: [
        { label: m.t, data: [], borderColor: m.c, backgroundColor: m.c + "22",
          fill: true, tension: .35, pointRadius: 0, borderWidth: 2.5 },
      ] },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        plugins: { legend: { display: false }, tooltip: { mode: "index", intersect: false } },
        scales: {
          x: { ticks: { color: "#8b95b2", maxTicksLimit: 7, maxRotation: 0 }, grid: { color: "#1c2540" } },
          y: { ticks: { color: "#8b95b2" }, grid: { color: "#1c2540" } },
        },
      },
    });
  });
}

async function loadHistory(animate) {
  if (!CURRENT) return;
  ensureChartCards();
  const reqUuid = CURRENT, reqName = CURRENT_NAME;
  let rows;
  const url = DATE
    ? `/api/history?uuid=${reqUuid}&date=${DATE}`
    : `/api/history?uuid=${reqUuid}&hours=${HOURS}`;
  try { rows = await (await fetch(url)).json(); } catch (e) { return; }
  if (reqUuid !== CURRENT) return; // device changed mid-flight; let the newer call win
  const dayView = !!DATE || HOURS <= 24;
  const labels = rows.map(x => {
    const d = new Date(x.device_time * 1000);
    return dayView
      ? d.toLocaleTimeString("pl-PL", { hour: "2-digit", minute: "2-digit" })
      : d.toLocaleString("pl-PL", { day: "2-digit", month: "2-digit", hour: "2-digit" });
  });
  METRICS.forEach(m => {
    const ch = CHARTS[m.k];
    const series = rows.map(x => x[m.k]);
    ch.data.labels = labels;
    ch.data.datasets[0].data = series;
    ch.update(animate ? undefined : "none");
    const last = series.length ? series[series.length - 1] : null;
    document.getElementById("now_" + m.k).textContent =
      last == null ? "" : `${fmt(last, m.d)} ${m.u}`;
    document.getElementById("cdev_" + m.k).textContent = reqName ? "· " + reqName : "";
  });
}

// ----------------------------------------------------------------- compare ---
function buildCmpMetricSelect() {
  const s = document.getElementById("cmpMetric");
  s.innerHTML = METRICS.map(m => `<option value="${m.k}">${m.i} ${m.t}</option>`).join("");
  s.value = "temp";
}

async function loadCompare() {
  if (!CURRENT) return;
  const metric = document.getElementById("cmpMetric").value || "temp";
  const groupby = document.getElementById("cmpGroup").value || "dow";
  const m = MMAP[metric];
  let res;
  try { res = await (await fetch(`/api/compare?uuid=${CURRENT}&metric=${metric}&groupby=${groupby}`)).json(); }
  catch (e) { return; }
  const b = res.buckets || [];
  const empty = document.getElementById("cmpEmpty");
  const wrap = document.querySelector(".cmp-card .chart-wrap");
  if (!b.length) {
    empty.hidden = false;
    wrap.style.display = "none";
    if (CMP_CHART) { CMP_CHART.destroy(); CMP_CHART = null; }
    return;
  }
  empty.hidden = true;
  wrap.style.display = "";

  const labels = b.map(x => x.label);
  const c = m.c;
  const ds = [
    { label: "min–max", data: b.map(x => [x.min, x.max]), backgroundColor: c + "22",
      borderWidth: 0, grouped: false, barPercentage: 0.5, categoryPercentage: 0.85, order: 4 },
    { label: "IQR", data: b.map(x => [x.p25, x.p75]), backgroundColor: c + "99",
      borderWidth: 0, grouped: false, barPercentage: 0.5, categoryPercentage: 0.85, order: 3 },
    { type: "line", label: "mediana", data: b.map(x => x.p50), showLine: false,
      pointRadius: 5, pointStyle: "rectRot", borderColor: "#fff", backgroundColor: "#fff", order: 1 },
    { type: "line", label: "średnia", data: b.map(x => x.avg), borderColor: "#e8ecf6",
      borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0, tension: .25, order: 2 },
  ];
  const stats = b;
  const opts = {
    responsive: true, maintainAspectRatio: false, animation: false,
    plugins: {
      legend: { display: false },
      tooltip: {
        callbacks: {
          title: (it) => labels[it[0].dataIndex],
          label: () => "",
          afterBody: (it) => {
            const s = stats[it[0].dataIndex];
            return [
              `średnia: ${s.avg} ${m.u}`,
              `mediana: ${s.p50} ${m.u}`,
              `25–75 pct: ${s.p25} – ${s.p75} ${m.u}`,
              `min–max: ${s.min} – ${s.max} ${m.u}`,
              `próbek: ${s.n}`,
            ];
          },
        },
      },
    },
    scales: {
      x: { ticks: { color: "#8b95b2", maxRotation: 0, autoSkip: true, maxTicksLimit: 16 }, grid: { color: "#1c2540" } },
      y: { ticks: { color: "#8b95b2" }, grid: { color: "#1c2540" }, title: { display: true, text: m.u, color: "#8b95b2" } },
    },
  };
  if (CMP_CHART) {
    CMP_CHART.data.labels = labels;
    CMP_CHART.data.datasets = ds;
    CMP_CHART.options = opts;
    CMP_CHART.update("none");
  } else {
    CMP_CHART = new Chart(document.getElementById("cmpChart"), { type: "bar", data: { labels, datasets: ds }, options: opts });
  }
}

function start() {
  buildRange();
  buildCmpMetricSelect();
  document.getElementById("cmpMetric").addEventListener("change", loadCompare);
  document.getElementById("cmpGroup").addEventListener("change", loadCompare);
  document.getElementById("datePick").addEventListener("change", (e) => {
    DATE = e.target.value || null;
    document.getElementById("dateClear").hidden = !DATE;
    if (DATE) [...document.getElementById("range").children].forEach(c => c.className = "");
    loadHistory(true);
  });
  document.getElementById("dateClear").addEventListener("click", () => {
    DATE = null;
    document.getElementById("datePick").value = "";
    document.getElementById("dateClear").hidden = true;
    [...document.getElementById("range").children].forEach(c => c.className = c.dataset.h == HOURS ? "on" : "");
    loadHistory(true);
  });
  loadLatest();
  setInterval(loadLatest, 30000);
  setInterval(() => { loadHistory(false); }, 30000);
}

if (document.readyState !== "loading") start();
else document.addEventListener("DOMContentLoaded", start);
