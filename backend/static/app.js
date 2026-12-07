"use strict";

const $ = (sel) => document.querySelector(sel);
const BUSY = ["en attente", "création", "suppression"];
let options = null;
let pendingDelete = null;
let openLogsId = null;

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

async function api(path, init = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...init });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error("API"), { body, status: res.status });
  return body;
}

async function loadOptions() {
  options = await api("/api/options");
  $("#machine-types").innerHTML = Object.entries(options.machine_types).map(([k, v], i) => `
    <label><input type="radio" name="machine_type" value="${esc(k)}" ${i === 0 ? "checked" : ""}>
    <span>${esc(v)}</span></label>`).join("");
  $("#framework").innerHTML = Object.entries(options.frameworks)
    .map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("");
  $("#size").innerHTML = Object.entries(options.sizes)
    .map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("");
  $("#meta").textContent = `Nœuds : ${options.nodes.join(", ")} · Pool IP : ${options.ip_pool}`;
}

function statusClass(s) {
  if (s === "en ligne") return "s-online";
  if (s === "échec") return "s-failed";
  return "s-busy";
}

function fmtDate(iso) {
  try { return new Date(iso).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }); }
  catch { return iso; }
}

function render(apps) {
  const list = $("#apps-list");
  if (!apps.length) {
    list.innerHTML = '<p class="empty">Aucune application pour le moment.</p>';
    return;
  }
  list.innerHTML = apps.map((a) => {
    const busy = BUSY.includes(a.status);
    const fw = options?.frameworks[a.framework] ?? a.framework;
    const mt = a.machine_type === "lxc" ? "LXC" : "VM";
    const link = a.status === "en ligne"
      ? `<a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.url)}</a>` : esc(a.url);
    return `
    <article class="app">
      <div class="app-top">
        <span class="app-name">${esc(a.name)}</span>
        <span class="badge ${statusClass(a.status)}">${esc(a.status)}</span>
      </div>
      <dl class="facts">
        <div><dt>Adresse</dt><dd>${link}</dd></div>
        <div><dt>Machine</dt><dd>${mt} ${esc(a.vm_id)} sur ${esc(a.node)}</dd></div>
        <div><dt>Framework</dt><dd>${esc(fw)}</dd></div>
        <div><dt>Ressources</dt><dd>${esc(a.cores)} vCPU · ${esc(a.memory)} Mo · ${esc(a.disk)} Go</dd></div>
        <div><dt>Dépôt</dt><dd title="${esc(a.repo_url)}">${esc(a.repo_url.replace("https://github.com/", ""))} (${esc(a.branch)})</dd></div>
        <div><dt>Créée</dt><dd>${fmtDate(a.created_at)}${a.duration_s ? ` · ${Math.round(a.duration_s)} s` : ""}</dd></div>
      </dl>
      ${a.error ? `<p class="app-error">${esc(a.error)}</p>` : ""}
      <div class="actions">
        <button class="ghost small" data-logs="${esc(a.id)}" data-name="${esc(a.name)}">Journal</button>
        <button class="danger small" data-delete="${esc(a.id)}" data-name="${esc(a.name)}" ${busy ? "disabled" : ""}>Supprimer</button>
      </div>
    </article>`;
  }).join("");
}

async function refresh() {
  try {
    render(await api("/api/deployments"));
    $("#refresh").textContent = `Mise à jour automatique toutes les 3 s · ${new Date().toLocaleTimeString("fr-FR")}`;
    if (openLogsId) await loadLogs(openLogsId, false);
  } catch {
    $("#refresh").textContent = "Backend injoignable, nouvelle tentative…";
  }
}

async function loadLogs(id, scroll = true) {
  const pre = $("#logs-content");
  const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
  try {
    const data = await api(`/api/deployments/${encodeURIComponent(id)}/logs?lines=400`);
    pre.textContent = data.lines.join("\n") || "(journal vide)";
  } catch {
    pre.textContent = "Journal indisponible (déploiement supprimé ?).";
  }
  if (scroll || atBottom) pre.scrollTop = pre.scrollHeight;
}

function showErrors(errors) {
  const box = $("#form-errors");
  if (!errors?.length) { box.hidden = true; box.innerHTML = ""; return; }
  box.innerHTML = `<ul>${errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>`;
  box.hidden = false;
}

$("#deploy-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const data = Object.fromEntries(new FormData(ev.target).entries());
  const btn = $("#submit-btn");
  btn.disabled = true; btn.textContent = "Envoi…";
  try {
    await api("/api/deploy", { method: "POST", body: JSON.stringify(data) });
    showErrors([]);
    ev.target.reset();
    ev.target.querySelector('input[name="machine_type"]').checked = true;
    await refresh();
  } catch (err) {
    showErrors(err.body?.errors ?? ["Erreur de communication avec le backend."]);
  } finally {
    btn.disabled = false; btn.textContent = "Déployer";
  }
});

$("#apps-list").addEventListener("click", (ev) => {
  const logsBtn = ev.target.closest("[data-logs]");
  const delBtn = ev.target.closest("[data-delete]");
  if (logsBtn) openLogs(logsBtn.dataset.logs, logsBtn.dataset.name);
  if (delBtn) {
    pendingDelete = delBtn.dataset.delete;
    $("#confirm-text").textContent =
      `La machine de « ${delBtn.dataset.name} » sera détruite par Terraform et son adresse IP libérée.`;
    $("#confirm-dialog").showModal();
  }
});

$("#logs-close").addEventListener("click", () => $("#logs-dialog").close());
$("#logs-dialog").addEventListener("close", () => { openLogsId = null; });
$("#confirm-cancel").addEventListener("click", () => $("#confirm-dialog").close());
$("#confirm-ok").addEventListener("click", async () => {
  $("#confirm-dialog").close();
  if (!pendingDelete) return;
  try { await api(`/api/deployments/${encodeURIComponent(pendingDelete)}`, { method: "DELETE" }); }
  catch (err) { alert((err.body?.errors ?? ["Suppression impossible."]).join("\n")); }
  pendingDelete = null;
  refresh();
});

function openLogs(id, name) {
  openLogsId = id;
  $("#logs-title").textContent = `Journal – ${name}`;
  $("#logs-content").textContent = "Chargement…";
  if (!$("#logs-dialog").open) $("#logs-dialog").showModal();
  loadLogs(id);
}

// Lien direct vers un journal : /#journal=<id>
async function openFromHash() {
  const m = location.hash.match(/^#journal=([0-9a-f]{8})$/);
  if (!m) return;
  try {
    const dep = await api(`/api/deployments/${m[1]}`);
    openLogs(dep.id, dep.name);
  } catch { /* déploiement inconnu */ }
}

loadOptions().then(refresh).then(openFromHash);
setInterval(refresh, 3000);
