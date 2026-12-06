const tbody = document.querySelector("#instances tbody");
const statusEl = document.getElementById("status");
const filterEl = document.getElementById("filter");
const drawer = document.getElementById("drawer");
const emptyEl = document.getElementById("empty");
let rows = [];
let sortKey = "region";
let sortDir = 1;
let stateFilter = "all";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const usd = (n, d = 2) => (n == null ? "n/a" : "$" + n.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }));
const isStopped = (r) => r.state === "stopped" || r.state === "stopping";

async function load() {
  statusEl.textContent = "Reading the dataset…";
  const btn = document.getElementById("refresh");
  btn.disabled = true;
  try {
    const res = await fetch(`/api/runs/${RUN_ID}/instances`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    rows = data.instances;
    document.getElementById("errors").innerHTML = data.region_errors
      .map((e) => `<div>Couldn't read ${esc(e.region)}: ${esc(e.error)}</div>`).join("");
    statusEl.textContent = `Updated ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    render();
    loadSummary();
  } catch (e) {
    statusEl.textContent = "";
    document.getElementById("errors").innerHTML = `<div>${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false;
  }
}

async function loadSummary() {
  const el = document.getElementById("run-summary");
  try {
    const res = await fetch(`/api/runs/${RUN_ID}/summary`);
    const s = await res.json();
    if (!res.ok) throw new Error(s.error || res.statusText);
    const pct = s.total_ticks ? Math.round((100 * s.ticks_done) / s.total_ticks) : 0;
    const max = Math.max(0, ...s.daily_usd.map((d) => d.usd));
    const bars = s.daily_usd.map((d) => `<b title="Simulated day ${d.day}: ${usd(d.usd, 4)}" style="height:${max ? Math.max(4, Math.round((d.usd / max) * 100)) : 4}%"></b>`).join("");
    const parts = Object.entries(s.parts).map(([k, v]) => `<span>${esc(k)} <b>${usd(v, 4)}</b></span>`).join("");
    el.innerHTML = `
      <div class="stats run-stats">
        <div class="stat"><div class="label">Workload</div><div class="value">${esc(s.profile)}</div><div class="hint">seed ${esc(s.seed)} · ${esc(s.assignment_source)} · ${esc(s.region)}${s.demand_source ? " · " + esc(s.demand_source) : ""}</div></div>
        <div class="stat"><div class="label">Progress</div><div class="value">${s.ticks_done}<span class="hint"> / ${s.total_ticks} h</span></div><div class="hint">${pct}% of the simulated period · ${esc(s.status)}</div></div>
        <div class="stat"><div class="label">Cost at list price</div><div class="value">${s.has_cost ? usd(s.total_usd, 4) : "n/a"}</div><div class="hint">${s.has_cost ? "whole run so far" : "run scripts/list_cost.py to compute"}</div></div>
        <div class="stat"><div class="label">VM running</div><div class="value">${s.vm_running_hours ?? "n/a"}<span class="hint"> h</span></div><div class="hint">simulated hours it was up</div></div>
      </div>
      ${s.has_cost ? `<div class="stat" style="margin-bottom:6px"><div class="label">Cost per simulated day</div><div class="daily">${bars}</div><div class="cost-split">${parts}</div></div>` : ""}`;
  } catch (e) {
    el.innerHTML = `<div class="alert">${esc(e.message)}</div>`;
  }
}

function matches(r) {
  if (stateFilter === "running" && r.state !== "running") return false;
  if (stateFilter === "stopped" && !isStopped(r)) return false;
  const q = filterEl.value.trim().toLowerCase();
  return !q || Object.values(r).join(" ").toLowerCase().includes(q);
}

function meter(value, max) {
  const pct = value && max ? Math.max(6, Math.round((value / max) * 100)) : 0;
  return `<span class="meter">${value ?? "—"}<b><i style="width:${pct}%"></i></b></span>`;
}

function render() {
  const visible = rows.filter(matches).sort((a, b) => {
    const x = a[sortKey], y = b[sortKey];
    if (x == null) return 1;
    if (y == null) return -1;
    return (x > y ? 1 : x < y ? -1 : 0) * sortDir;
  });

  const maxCpu = Math.max(0, ...rows.map((r) => r.vcpus || 0));
  const maxMem = Math.max(0, ...rows.map((r) => r.memory_gib || 0));

  tbody.innerHTML = visible.map((r) => `
    <tr data-id="${esc(r.id)}" tabindex="0">
      <td><div class="vm-name">${esc(r.name) || "Unnamed"}</div><div class="vm-id">${esc(r.id)}</div></td>
      <td><span class="state ${esc(r.state)}"><i></i>${esc(r.state)}</span></td>
      <td class="mono">${esc(r.type)}</td>
      <td class="num">${meter(r.vcpus, maxCpu)}</td>
      <td class="num">${meter(r.memory_gib, maxMem)}<span class="vm-id"> GiB</span></td>
      <td class="os">${esc(r.os)}</td>
      <td class="num">${r.storage_gib} GiB</td>
      <td class="mono">${esc(r.region)}</td>
      <td class="num">${usd(r.hourly_usd, 4)}</td>
      <td class="num cost-cell">${usd(r.monthly_usd)}</td>
    </tr>`).join("");

  if (!visible.length) {
    emptyEl.hidden = false;
    emptyEl.textContent = rows.length
      ? "No machines match this filter."
      : "No virtual machine recorded for this run yet. The first hourly snapshot has probably not been uploaded.";
  } else {
    emptyEl.hidden = true;
  }

  document.querySelectorAll("#instances th").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.key === sortKey);
    th.classList.toggle("desc", th.dataset.key === sortKey && sortDir < 0);
  });

  renderStats();
  renderFleet();
}

function renderStats() {
  const running = rows.filter((r) => r.state === "running");
  const cost = running.reduce((s, r) => s + (r.monthly_usd || 0), 0);
  const cpu = running.reduce((s, r) => s + (r.vcpus || 0), 0);
  const mem = running.reduce((s, r) => s + (r.memory_gib || 0), 0);
  document.getElementById("totals").innerHTML = `
    <div class="stat cost"><div class="label">Estimated per month</div><div class="value">${usd(cost)}</div><div class="hint">List price, running machine</div></div>
    <div class="stat"><div class="label">Running</div><div class="value">${running.length}<span class="hint"> of ${rows.length}</span></div><div class="hint">machines</div></div>
    <div class="stat"><div class="label">Capacity</div><div class="value">${cpu}<span class="hint"> vCPU</span></div><div class="hint">${mem.toFixed(1)} GiB RAM</div></div>`;
}

function renderFleet() {
  const byRegion = {};
  rows.forEach((r) => (byRegion[r.region] ||= []).push(r));
  const el = document.getElementById("regions");
  const names = Object.keys(byRegion).sort();
  el.innerHTML = names.length
    ? names.map((reg) => `
      <div class="region"><div class="rname">${esc(reg)} · ${byRegion[reg].length}</div>
        <div class="cells">${byRegion[reg].map((r) => `<button class="cell ${r.state === "running" ? "run" : r.state === "pending" || r.state === "stopping" ? "warn" : ""}" data-id="${esc(r.id)}" title="${esc(r.name || r.id)} · ${esc(r.type)} · ${esc(r.state)}" aria-label="${esc(r.name || r.id)}"></button>`).join("")}</div>
      </div>`).join("")
    : `<span class="empty-fleet">Nothing to map yet.</span>`;
}

function openDrawer(id) {
  const r = rows.find((x) => x.id === id);
  if (!r) return;
  drawer.innerHTML = `
    <div class="drawer-head">
      <div><h2>${esc(r.name || "Unnamed machine")}</h2><span class="state ${esc(r.state)}"><i></i>${esc(r.state)}</span> <span class="vm-id">${esc(r.id)}</span></div>
      <button class="close" id="close" aria-label="Close details">✕</button>
    </div>
    <dl class="kv">
      <dt>Type</dt><dd class="mono">${esc(r.type)}</dd>
      <dt>vCPU / RAM</dt><dd>${r.vcpus ?? "—"} vCPU · ${r.memory_gib ?? "—"} GiB</dd>
      <dt>Operating system</dt><dd>${esc(r.os)}</dd>
      <dt>Image</dt><dd>${esc(r.ami)}</dd>
      <dt>Architecture</dt><dd>${esc(r.arch)}</dd>
      <dt>Network</dt><dd>${esc(r.network)}</dd>
      <dt>Zone</dt><dd>${esc(r.az)}</dd>
      <dt>IP addresses</dt><dd>Not recorded, so the data can be public</dd>
      <dt>Launched</dt><dd>${esc(new Date(r.launched).toLocaleString())}</dd>
      <dt>Last snapshot</dt><dd>${esc(new Date(r.snapshot_at).toLocaleString())}</dd>
      <dt>Price</dt><dd>${usd(r.hourly_usd, 4)}/h · ${usd(r.monthly_usd)}/month</dd>
    </dl>
    <h3>Storage · ${r.storage_gib} GiB</h3>
    ${r.volumes.map((v) => `<div class="vol"><span class="mono">${esc(v.device)}</span><span>${v.size_gib} GiB ${esc(v.type)}</span></div>`).join("") || "<span class='muted'>No EBS volumes</span>"}`;
  document.body.classList.add("drawer-open");
  drawer.setAttribute("aria-hidden", "false");
  document.getElementById("close").focus();
  document.getElementById("close").addEventListener("click", closeDrawer);
}

function closeDrawer() {
  document.body.classList.remove("drawer-open");
  drawer.setAttribute("aria-hidden", "true");
}

tbody.addEventListener("click", (ev) => openDrawer(ev.target.closest("tr")?.dataset.id));
tbody.addEventListener("keydown", (ev) => { if (ev.key === "Enter") openDrawer(ev.target.closest("tr")?.dataset.id); });
document.getElementById("regions").addEventListener("click", (ev) => {
  const cell = ev.target.closest(".cell");
  if (cell) openDrawer(cell.dataset.id);
});
document.getElementById("scrim").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeDrawer(); });

document.querySelectorAll("#instances th").forEach((th) =>
  th.addEventListener("click", () => {
    const k = th.dataset.key;
    sortDir = k === sortKey ? -sortDir : 1;
    sortKey = k;
    render();
  }));
document.querySelectorAll(".chip").forEach((chip) =>
  chip.addEventListener("click", () => {
    stateFilter = chip.dataset.state;
    document.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", c === chip));
    render();
  }));
filterEl.addEventListener("input", render);
document.getElementById("refresh").addEventListener("click", load);
load();
