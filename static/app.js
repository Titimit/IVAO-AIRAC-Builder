let sessionData = null;
let selectedFile = null;
let activeTab = "overview";
let visibleRows = [];
let selectedUid = null;
let zoomPct = 100;
let pollTimer = null;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function badgeHtml(label) {
  const map = {
    "Important": "b-imp", "À vérifier": "b-verif", "Routine": "b-rout",
    "Pagination": "b-pag", "Supprimée (NIL)": "b-nil", "Nouvelle": "b-new",
  };
  return `<span class="badge ${map[label] || "b-pag"}">${esc(label)}</span>`;
}

// ============================================================================
// INITIALISATION & DRAG-AND-DROP
// ============================================================================
async function init() {
  setupUploadEvents();
  setupWorkspaceEvents();

  const status = await fetch("/api/status").then((r) => r.json());
  if (status.running) {
    showUploadView(false);
    startPolling();
  } else if (status.has_session) {
    await loadSession();
    showWorkspaceView();
  } else {
    showUploadView(false);
  }
}

function setupUploadEvents() {
  const dropZone = $("dropZone");
  const fileInput = $("fileInput");

  dropZone.addEventListener("click", () => fileInput.click());
  dropZone.addEventListener("dragover", (e) => { e.preventDefault(); dropZone.classList.add("dragover"); });
  dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragover"));
  dropZone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropZone.classList.remove("dragover");
    if (e.dataTransfer.files[0]) setSelectedFile(e.dataTransfer.files[0]);
  });
  fileInput.addEventListener("change", () => {
    if (fileInput.files[0]) setSelectedFile(fileInput.files[0]);
  });

  $("startBtn").addEventListener("click", uploadAndAnalyze);
  $("backToSessionBtn").addEventListener("click", () => showWorkspaceView());
  $("newPdfBtn").addEventListener("click", () => showUploadView(Boolean(sessionData)));
  $("retryAiBtn").addEventListener("click", retryFailedAi);
}

function setSelectedFile(file) {
  if (!file.name.toLowerCase().endsWith(".pdf")) {
    showError("Merci de sélectionner un fichier au format .pdf.");
    return;
  }
  hideError();
  selectedFile = file;
  const mb = (file.size / (1024 * 1024)).toFixed(1);
  $("dropLabel").innerHTML = `<strong>${esc(file.name)}</strong><br /><span>${mb} Mo — prêt à analyser</span>`;
  $("startBtn").disabled = false;
}

async function uploadAndAnalyze() {
  if (!selectedFile) return;
  hideError();
  $("startBtn").disabled = true;
  $("progressBox").classList.remove("hidden");
  $("progressFill").style.width = "3%";
  $("progressMsg").textContent = "Envoi du PDF vers le moteur local...";

  const fd = new FormData();
  fd.append("file", selectedFile);
  fd.append("use_ai", $("useAiCheckbox").checked ? "true" : "false");

  const res = await fetch("/api/analyze", { method: "POST", body: fd });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showError(err.detail || "Erreur lors de l'envoi du PDF.");
    $("startBtn").disabled = false;
    return;
  }
  startPolling();
}

async function retryFailedAi() {
  $("retryAiBtn").disabled = true;
  const res = await fetch("/api/retry-ai", { method: "POST" });
  if (!res.ok) {
    $("retryAiBtn").disabled = false;
    return;
  }
  $("liveBanner").classList.remove("hidden");
  startPolling(true);
}

function startPolling(inWorkspace = false) {
  clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    const st = await fetch("/api/status").then((r) => r.json());
    if (inWorkspace) {
      $("liveBannerMsg").textContent = `${st.message} (${st.progress}%)`;
    } else {
      $("progressBox").classList.remove("hidden");
      $("progressFill").style.width = `${st.progress}%`;
      $("progressMsg").textContent = st.message;
    }

    if (!st.running) {
      clearInterval(pollTimer);
      $("liveBanner").classList.add("hidden");
      $("retryAiBtn").disabled = false;
      if (st.error) {
        if (!inWorkspace) {
          showError(st.error);
          $("startBtn").disabled = false;
        } else {
          alert("Erreur IA : " + st.error);
        }
        return;
      }
      if (st.has_session) {
        await loadSession();
        showWorkspaceView();
      }
    }
  }, 800);
}

function showUploadView(canReturn) {
  $("uploadView").classList.remove("hidden");
  $("workspaceView").classList.add("hidden");
  $("newPdfBtn").classList.add("hidden");
  $("backToSessionBtn").classList.toggle("hidden", !canReturn);
}

function showWorkspaceView() {
  $("uploadView").classList.add("hidden");
  $("workspaceView").classList.remove("hidden");
  $("newPdfBtn").classList.remove("hidden");
  $("progressBox").classList.add("hidden");
  $("startBtn").disabled = !selectedFile;
}

function showError(msg) { $("errorBanner").textContent = msg; $("errorBanner").classList.remove("hidden"); }
function hideError() { $("errorBanner").classList.add("hidden"); }

// ============================================================================
// CHARGEMENT SESSION & VUE D'ENSEMBLE
// ============================================================================
async function loadSession() {
  sessionData = await fetch("/api/session").then((r) => r.json());
  const { meta, kpis } = sessionData;

  $("cycleBadge").textContent = `AIRAC ${meta.full_cycle} • ${meta.eff_date || ""}`;
  $("cycleBadge").classList.remove("hidden");
  $("tabChartsCount").textContent = sessionData.charts.length;
  $("tabTextsCount").textContent = sessionData.texts.length;

  const failed = kpis.ai_failed || 0;
  $("failedCount").textContent = failed;
  $("retryAiBtn").classList.toggle("hidden", failed === 0);

  renderOverview();
  switchTab(activeTab);
}

function renderOverview() {
  const { kpis, meta, ad_summary, chapter_summary } = sessionData;
  $("kpiGrid").innerHTML = [
    ["Cycle AIRAC", meta.full_cycle, `Entrée en vigueur : ${meta.eff_date || "Voir p.1"}`],
    ["Volume PDF", `${kpis.total_pages} p.`, `Bulletin : p. 1 à ${meta.bulletin_end_page}`],
    ["Cartes AD 2", kpis.charts_total, `dont ${kpis.charts_important} importante(s)`],
    ["Blocs GEN / ENR / AD", kpis.texts_total, `dont ${kpis.texts_important} important(s)`],
    ["Pages pagination", kpis.pagination_pages, "Rééditées sans marqueur"],
    ["Blocs IA en échec", kpis.ai_failed, kpis.ai_failed ? "Relançables via le bouton orange" : "Synthèse 100 % complète"],
  ].map(([l, v, s]) => `<div class="kpi-card"><div class="kpi-label">${esc(l)}</div><div class="kpi-val">${esc(v)}</div><div class="kpi-sub">${esc(s)}</div></div>`).join("");

  $("adSummaryBody").innerHTML = ad_summary.length
    ? ad_summary.map((a) => `
        <tr>
          <td><span class="ad-link" data-oaci="${esc(a.oaci)}">${esc(a.oaci)}</span></td>
          <td>${esc(a.name)}</td><td>${a.new}</td><td>${a.mod}</td><td>${a.del}</td><td>${a.txt}</td><td>${esc(a.diag)}</td>
        </tr>`).join("")
    : `<tr><td colspan="7" style="color:#64748b">Aucun aérodrome AD 2 détecté.</td></tr>`;

  $("adSummaryBody").querySelectorAll(".ad-link").forEach((el) => {
    el.addEventListener("click", () => {
      switchTab("charts");
      $("groupFilter").value = el.dataset.oaci;
      renderSplitTable();
    });
  });

  $("chapSummaryBody").innerHTML = chapter_summary.map((c) => `
    <tr><td><strong>${esc(c.chapitre)}</strong></td><td>${c.ins}</td><td>${c.del}</td><td>${c.chg}</td><td>${c.pag}</td></tr>
  `).join("");
}

// ============================================================================
// ONGLETS, FILTRES ET APERÇU PDF
// ============================================================================
function setupWorkspaceEvents() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  ["searchInput", "groupFilter", "impFilter", "hidePagCheck"].forEach((id) => {
    $(id).addEventListener("input", renderSplitTable);
    $(id).addEventListener("change", renderSplitTable);
  });

  $("zoomInBtn").addEventListener("click", () => applyZoom(Math.min(240, zoomPct + 20)));
  $("zoomOutBtn").addEventListener("click", () => applyZoom(Math.max(50, zoomPct - 20)));
  $("zoomFitBtn").addEventListener("click", () => applyZoom(100));

  // Navigation rapide aux flèches haut/bas du clavier
  document.addEventListener("keydown", (e) => {
    if (activeTab === "overview" || document.activeElement.tagName === "INPUT") return;
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    if (!visibleRows.length) return;
    e.preventDefault();
    const cur = visibleRows.findIndex((r) => r.uid === selectedUid);
    const next = e.key === "ArrowDown" ? Math.min(visibleRows.length - 1, cur + 1) : Math.max(0, cur - 1);
    selectRow(visibleRows[next]);
  });
}

function switchTab(tab) {
  activeTab = tab;
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $("panel-overview").classList.toggle("hidden", tab !== "overview");
  $("panel-split").classList.toggle("hidden", tab === "overview");
  if (tab === "overview" || !sessionData) return;

  $("searchInput").value = "";
  $("impFilter").value = "";
  $("hidePagLabel").classList.toggle("hidden", tab !== "texts");

  const values = tab === "charts"
    ? [...new Set(sessionData.charts.map((r) => r.oaci).filter(Boolean))].sort()
    : [...new Set(sessionData.texts.map((r) => r.chapitre).filter(Boolean))].sort();

  const labelAll = tab === "charts" ? "Tous les aérodromes" : "Tous les chapitres";
  $("groupFilter").innerHTML = `<option value="">${labelAll}</option>` + values.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("");

  selectedUid = null;
  resetPreview();
  renderSplitTable();
}

function renderSplitTable() {
  const q = $("searchInput").value.trim().toLowerCase();
  const grp = $("groupFilter").value;
  const imp = $("impFilter").value;
  const hidePag = $("hidePagCheck").checked;

  if (activeTab === "charts") {
    $("splitTableHead").innerHTML = `<tr><th>OACI</th><th>Page</th><th>Carte</th><th>Action</th><th>Note CHG</th><th>Importance</th></tr>`;
    visibleRows = sessionData.charts.filter((r) => {
      if (grp && r.oaci !== grp) return false;
      if (imp && r.importance !== imp) return false;
      if (q && !`${r.oaci} ${r.ad_name} ${r.carte} ${r.note_chg} ${r.nature}`.toLowerCase().includes(q)) return false;
      return true;
    });
    $("splitTableBody").innerHTML = visibleRows.map((r) => `
      <tr data-uid="${r.uid}" class="${r.uid === selectedUid ? "selected" : ""}">
        <td><strong>${esc(r.oaci)}</strong><br /><small style="color:#64748b">${esc(r.ad_name)}</small></td>
        <td style="white-space:nowrap">${esc(r.page_label)}</td>
        <td><strong>${esc(r.carte)}</strong></td>
        <td>${badgeHtml(r.action)}</td>
        <td>${esc(r.note_chg)}</td>
        <td>${badgeHtml(r.importance)}</td>
      </tr>`).join("");
  } else {
    $("splitTableHead").innerHTML = `<tr><th>Référence</th><th>Page</th><th>Nature</th><th>Importance</th><th>Synthèse IA du changement</th></tr>`;
    visibleRows = sessionData.texts.filter((r) => {
      if (hidePag && r.is_pagination) return false;
      if (grp && r.chapitre !== grp) return false;
      if (imp && r.importance !== imp) return false;
      if (q && !`${r.chapitre} ${r.ref_aip} ${r.oaci} ${r.nature} ${r.synthese_ia} ${r.extrait_brut}`.toLowerCase().includes(q)) return false;
      return true;
    });
    $("splitTableBody").innerHTML = visibleRows.map((r) => {
      const errTag = r.ai_status === "failed" ? `<span class="badge b-err">IA à relancer</span> ` : "";
      return `
        <tr data-uid="${r.uid}" class="${r.uid === selectedUid ? "selected" : ""}">
          <td style="white-space:nowrap"><strong>${esc(r.ref_aip)}</strong>${r.oaci ? `<br /><small>${esc(r.oaci)}</small>` : ""}</td>
          <td style="white-space:nowrap">${esc(r.page_label)}</td>
          <td>${esc(r.nature)}</td>
          <td>${badgeHtml(r.importance)}</td>
          <td>${errTag}${esc(r.synthese_ia || r.extrait_brut.slice(0, 140))}</td>
        </tr>`;
    }).join("");
  }

  $("visibleCount").textContent = `${visibleRows.length} élément(s)`;
  $("splitTableBody").querySelectorAll("tr").forEach((tr) => {
    tr.addEventListener("click", () => {
      const row = visibleRows.find((r) => r.uid === tr.dataset.uid);
      if (row) selectRow(row);
    });
  });
}

function selectRow(row) {
  selectedUid = row.uid;
  $("splitTableBody").querySelectorAll("tr").forEach((tr) => {
    const active = tr.dataset.uid === row.uid;
    tr.classList.toggle("selected", active);
    if (active) tr.scrollIntoView({ block: "nearest" });
  });

  const title = activeTab === "charts"
    ? `${row.oaci} — ${row.carte} (${row.page_label})`
    : `${row.ref_aip} (${row.page_label}) — ${row.action}`;
  $("previewTitle").textContent = title;

  const detail = $("previewDetail");
  detail.classList.remove("hidden");
  if (activeTab === "charts") {
    detail.innerHTML = `<strong>Note CHG :</strong> ${esc(row.note_chg)} &nbsp;|&nbsp; <strong>Nature :</strong> ${esc(row.nature)}`;
  } else {
    detail.innerHTML = `
      <div><strong>Synthèse IA :</strong> ${esc(row.synthese_ia || "(Non résumée)")}</div>
      <details><summary>Voir l'extrait brut du PDF</summary><div style="margin-top:4px;white-space:pre-wrap">${esc(row.extrait_brut)}</div></details>
    `;
  }

  const boxParam = row.bbox ? `?box=${row.bbox.join(",")}` : "";
  const url = `/api/page/${sessionData.session_id}/${row.pdf_page_num}${boxParam}`;
  const img = $("previewImg");
  $("previewPlaceholder").classList.add("hidden");
  img.classList.remove("hidden");
  img.src = url;
  applyZoom(zoomPct);
}

function resetPreview() {
  $("previewTitle").textContent = "Sélectionne une ligne à gauche pour afficher la page PDF";
  $("previewDetail").classList.add("hidden");
  $("previewImg").classList.add("hidden");
  $("previewPlaceholder").classList.remove("hidden");
}

function applyZoom(pct) {
  zoomPct = pct;
  $("previewImg").style.width = `${pct}%`;
}

init();