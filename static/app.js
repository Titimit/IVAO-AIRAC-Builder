let sessionData = null;
let selectedFile = null;
let activeTab = "overview";
let visibleRows = [];
let selectedUid = null;
let currentSelectedRow = null;
let zoomPct = 100;
let pollTimer = null;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function badgeHtml(label) {
  const map = {
    "Important": "b-imp", "À vérifier": "b-verif", "Routine": "b-rout", "Pagination": "b-pag",
    "Supprimée (NIL)": "b-nil", "Nouvelle": "b-new",
    "Carte": "b-new", "Tableau DATA": "b-data", "Texte AD 2": "b-txt",
    "FIXs": "b-cat", "VOR / NDB": "b-cat", "Airways": "b-cat", "Zones P / R / D": "b-cat", "Espaces ATS": "b-cat", "Autres": "b-pag",
    "Auto": "b-auto", "Manuel": "b-man",
  };
  let cls = map[label] || "b-pag";
  if (label.includes("Ajout")) cls = "b-add";
  else if (label.includes("Suppression")) cls = "b-del";
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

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

async function loadSession() {
  sessionData = await fetch("/api/session").then((r) => r.json());
  refreshHeaderAndCounters();
  renderOverview();
  switchTab(activeTab);
}

function refreshHeaderAndCounters() {
  const { meta, kpis } = sessionData;
  $("cycleBadge").textContent = `AIRAC ${meta.full_cycle} • ${meta.eff_date || ""}`;
  $("cycleBadge").classList.remove("hidden");
  $("tabEnrouteCount").textContent = kpis.enroute_total;
  $("tabAirportsCount").textContent = kpis.airports_total;
  $("tabMilitaryCount").textContent = kpis.military_total || 0;
  $("tabCheckedCount").textContent = kpis.checked_total || 0;
  $("tabExcludedCount").textContent = kpis.excluded_total;

  const failed = kpis.ai_failed || 0;
  $("failedCount").textContent = failed;
  $("retryAiBtn").classList.toggle("hidden", failed === 0);
}

function renderOverview() {
  const { kpis, meta, ad_summary, enroute_summary } = sessionData;
  const civilTotal = (kpis.enroute_total || 0) + (kpis.airports_total || 0);
  $("kpiGrid").innerHTML = [
    ["Cycle AIRAC", meta.full_cycle, `Entrée en vigueur : ${meta.eff_date || "Voir p.1"}`],
    ["Volume PDF", `${kpis.total_pages} p.`, `Bulletin : p. 1 à ${meta.bulletin_end_page}`],
    ["En-Route (FRAO)", kpis.enroute_total, `dont ${kpis.enroute_important} important(s)`],
    ["Aéroports Civils", kpis.airports_total, `${kpis.airports_count} terrain(s) • ${kpis.airports_important} important(s)`],
    ["Relevées ✓", kpis.checked_total || 0, `sur ${civilTotal} modif(s) civiles actives`],
    ["Militaire (SO)", kpis.military_total || 0, `${kpis.military_airports_count || 0} base(s) • onglet 4`],
  ].map(([l, v, s]) => `<div class="kpi-card"><div class="kpi-label">${esc(l)}</div><div class="kpi-val">${esc(v)}</div><div class="kpi-sub">${esc(s)}</div></div>`).join("");

  $("adSummaryBody").innerHTML = ad_summary.length
    ? ad_summary.map((a) => `
        <tr>
          <td><span class="ad-link" data-oaci="${esc(a.oaci)}">${esc(a.oaci)}</span></td>
          <td>${esc(a.name)}</td><td>${a.new}</td><td>${a.mod}</td><td>${a.del}</td><td>${a.data}</td><td>${a.txt}</td><td>${esc(a.diag)}</td>
        </tr>`).join("")
    : `<tr><td colspan="8" style="color:#64748b">Aucun changement d'aérodrome civil actif.</td></tr>`;

  $("adSummaryBody").querySelectorAll(".ad-link").forEach((el) => {
    el.addEventListener("click", () => {
      switchTab("airports");
      $("groupFilter").value = el.dataset.oaci;
      renderSplitTable();
    });
  });

  $("enrouteSummaryBody").innerHTML = enroute_summary.length
    ? enroute_summary.map((c) => `
        <tr>
          <td><span class="ad-link" data-cat="${esc(c.category)}">${esc(c.category)}</span></td>
          <td><strong>${c.total}</strong></td>
          <td>${c.important}</td>
        </tr>`).join("")
    : `<tr><td colspan="3" style="color:#64748b">Aucun changement En-Route actif.</td></tr>`;

  $("enrouteSummaryBody").querySelectorAll(".ad-link").forEach((el) => {
    el.addEventListener("click", () => {
      switchTab("enroute");
      $("groupFilter").value = el.dataset.cat;
      renderSplitTable();
    });
  });
}

function setupWorkspaceEvents() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  ["searchInput", "groupFilter", "subFilter", "impFilter", "hideCheckedCheck"].forEach((id) => {
    $(id).addEventListener("input", renderSplitTable);
    $(id).addEventListener("change", renderSplitTable);
  });

  $("zoomInBtn").addEventListener("click", () => applyZoom(Math.min(240, zoomPct + 20), false));
  $("zoomOutBtn").addEventListener("click", () => applyZoom(Math.max(50, zoomPct - 20), false));
  $("zoomFitBtn").addEventListener("click", () => applyZoom(100, true));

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
  $("subFilter").value = "";
  $("hideCheckedCheck").checked = false;

  const isWorkTab = tab === "enroute" || tab === "airports" || tab === "military";
  $("hideCheckedLabel").classList.toggle("hidden", !isWorkTab);

  if (tab === "enroute") {
    const cats = [...new Set(sessionData.items.filter((r) => !r.excluded && r.scope === "enroute").map((r) => r.category))];
    $("groupFilter").innerHTML = `<option value="">Toutes catégories En-Route</option>` + cats.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("");
    $("subFilter").classList.add("hidden");
    $("impFilter").classList.remove("hidden");
  } else if (tab === "airports" || tab === "military") {
    const targetScope = tab === "military" ? "military" : "airport";
    const oacis = [...new Set(sessionData.items.filter((r) => !r.excluded && r.scope === targetScope).map((r) => r.oaci).filter(Boolean))].sort();
    const labelAll = tab === "military" ? "Toutes bases militaires" : "Tous les aérodromes civils";
    $("groupFilter").innerHTML = `<option value="">${labelAll}</option>` + oacis.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("");
    $("subFilter").innerHTML = `<option value="">Tous types (Cartes + DATA + Texte)</option><option value="Carte">Cartes</option><option value="Tableau DATA">Tableaux DATA</option><option value="Texte AD 2">Textes AD 2</option>`;
    $("subFilter").classList.remove("hidden");
    $("impFilter").classList.remove("hidden");
  } else if (tab === "checked") {
    $("groupFilter").innerHTML = `<option value="">Toutes sections relevées</option><option value="enroute">En-Route (FRAO)</option><option value="airport">Aéroports Civils</option><option value="military">Militaire (SO)</option>`;
    $("subFilter").classList.add("hidden");
    $("impFilter").classList.remove("hidden");
  } else {
    $("groupFilter").innerHTML = `<option value="">Tous les écartés</option><option value="manual">Supprimés manuellement</option><option value="auto">Écartés automatiquement</option>`;
    $("subFilter").classList.add("hidden");
    $("impFilter").classList.add("hidden");
  }

  selectedUid = null;
  currentSelectedRow = null;
  resetPreview();
  renderSplitTable();
}

function rowClasses(r) {
  const cls = [];
  if (r.checked && activeTab !== "excluded") cls.push("checked");
  if (r.uid === selectedUid) cls.push("selected");
  return cls.join(" ");
}

function actionBtnsHtml(r) {
  const chkCls = r.checked ? "btn-check is-checked" : "btn-check";
  const chkTitle = r.checked ? "Retirer des relevées" : "Marquer comme relevée (vert)";
  return `<div class="row-actions">
    <button class="${chkCls}" data-check="${r.uid}" title="${chkTitle}">✓</button>
    <button class="btn-del" data-del="${r.uid}" title="Écarter / supprimer ce changement">✕</button>
  </div>`;
}

function renderSplitTable() {
  const q = $("searchInput").value.trim().toLowerCase();
  const grp = $("groupFilter").value;
  const sub = $("subFilter").value;
  const imp = $("impFilter").value;
  const hideChecked = $("hideCheckedCheck").checked;

  const matchQuery = (r) => !q || `${r.oaci} ${r.ad_name} ${r.category} ${r.chapitre} ${r.ref_aip} ${r.action} ${r.nature} ${r.summary} ${r.extrait_brut} ${r.exclude_reason}`.toLowerCase().includes(q);

  if (activeTab === "enroute") {
    $("splitTableHead").innerHTML = `<tr><th>Catégorie</th><th>Référence</th><th>Page</th><th>Action</th><th>Importance</th><th>Synthèse du changement</th><th style="width:66px"></th></tr>`;
    visibleRows = sessionData.items.filter((r) => {
      if (r.excluded || r.scope !== "enroute") return false;
      if (hideChecked && r.checked) return false;
      if (grp && r.category !== grp) return false;
      if (imp && r.importance !== imp) return false;
      return matchQuery(r);
    });
    $("splitTableBody").innerHTML = visibleRows.map((r) => {
      const errTag = r.ai_status === "failed" ? `<span class="badge b-err">IA à relancer</span> ` : "";
      return `
        <tr data-uid="${r.uid}" class="${rowClasses(r)}">
          <td>${badgeHtml(r.category)}</td>
          <td style="white-space:nowrap"><strong>${esc(r.ref_aip)}</strong></td>
          <td style="white-space:nowrap">${esc(r.page_label)}</td>
          <td>${badgeHtml(r.action)}</td>
          <td>${badgeHtml(r.importance)}</td>
          <td>${errTag}${esc(r.summary || r.extrait_brut.slice(0, 150))}</td>
          <td>${actionBtnsHtml(r)}</td>
        </tr>`;
    }).join("");
  } else if (activeTab === "airports" || activeTab === "military") {
    const targetScope = activeTab === "military" ? "military" : "airport";
    $("splitTableHead").innerHTML = `<tr><th>OACI</th><th>Type</th><th>Carte / Page</th><th>Page</th><th>Action</th><th>Importance</th><th>Détail / Synthèse</th><th style="width:66px"></th></tr>`;
    visibleRows = sessionData.items.filter((r) => {
      if (r.excluded || r.scope !== targetScope) return false;
      if (hideChecked && r.checked) return false;
      if (grp && r.oaci !== grp) return false;
      if (sub && r.category !== sub) return false;
      if (imp && r.importance !== imp) return false;
      return matchQuery(r);
    });
    $("splitTableBody").innerHTML = visibleRows.map((r) => {
      const errTag = r.ai_status === "failed" ? `<span class="badge b-err">IA à relancer</span> ` : "";
      return `
        <tr data-uid="${r.uid}" class="${rowClasses(r)}">
          <td><strong>${esc(r.oaci)}</strong><br /><small style="color:#64748b">${esc(r.ad_name)}</small></td>
          <td>${badgeHtml(r.category)}</td>
          <td><strong>${esc(r.ref_aip)}</strong></td>
          <td style="white-space:nowrap">${esc(r.page_label)}</td>
          <td>${badgeHtml(r.action)}</td>
          <td>${badgeHtml(r.importance)}</td>
          <td>${errTag}${esc(r.summary || r.extrait_brut.slice(0, 150))}</td>
          <td>${actionBtnsHtml(r)}</td>
        </tr>`;
    }).join("");
  } else if (activeTab === "checked") {
    $("splitTableHead").innerHTML = `<tr><th>Section</th><th>Référence / Carte</th><th>Page</th><th>Action</th><th>Importance</th><th>Détail / Synthèse</th><th style="width:92px"></th></tr>`;
    visibleRows = sessionData.items.filter((r) => {
      if (r.excluded || !r.checked) return false;
      if (grp && r.scope !== grp) return false;
      if (imp && r.importance !== imp) return false;
      return matchQuery(r);
    });
    $("splitTableBody").innerHTML = visibleRows.length
      ? visibleRows.map((r) => {
          const secLabel = r.scope === "enroute"
            ? badgeHtml(r.category)
            : `<strong>${esc(r.oaci)}</strong><br />${badgeHtml(r.category)}`;
          return `
            <tr data-uid="${r.uid}" class="${rowClasses(r)}">
              <td>${secLabel}</td>
              <td><strong>${esc(r.ref_aip)}</strong></td>
              <td style="white-space:nowrap">${esc(r.page_label)}</td>
              <td>${badgeHtml(r.action)}</td>
              <td>${badgeHtml(r.importance)}</td>
              <td>${esc(r.summary || r.extrait_brut.slice(0, 150))}</td>
              <td><button class="btn-restore" data-uncheck="${r.uid}" title="Retirer des relevées et remettre à l'état normal">↩ Retirer</button></td>
            </tr>`;
        }).join("")
      : `<tr><td colspan="7" style="color:#64748b;padding:20px;text-align:center">Aucune modification relevée pour le moment. Clique sur ✓ dans les onglets 2, 3 ou 4 pour les ajouter ici.</td></tr>`;
  } else {
    $("splitTableHead").innerHTML = `<tr><th>Origine</th><th>Raison</th><th>Section</th><th>Référence</th><th>Page</th><th>Détail</th><th style="width:95px"></th></tr>`;
    visibleRows = sessionData.items.filter((r) => {
      if (!r.excluded) return false;
      if (grp && r.exclude_source !== grp) return false;
      return matchQuery(r);
    });
    $("splitTableBody").innerHTML = visibleRows.map((r) => {
      const secLabel = r.scope === "airport" ? `Civil (${r.oaci})` : (r.scope === "military" ? `Militaire (${r.oaci})` : `En-Route (${r.category})`);
      return `
        <tr data-uid="${r.uid}" class="${r.uid === selectedUid ? "selected" : ""}">
          <td>${badgeHtml(r.exclude_source === "manual" ? "Manuel" : "Auto")}</td>
          <td><strong>${esc(r.exclude_reason)}</strong></td>
          <td>${esc(secLabel)}</td>
          <td>${esc(r.ref_aip)}</td>
          <td style="white-space:nowrap">${esc(r.page_label)}</td>
          <td>${esc((r.summary || r.extrait_brut).slice(0, 130))}</td>
          <td><button class="btn-restore" data-restore="${r.uid}" title="Remettre dans son onglet d'origine">↩ Restaurer</button></td>
        </tr>`;
    }).join("");
  }

  $("visibleCount").textContent = `${visibleRows.length} élément(s)`;

  $("splitTableBody").querySelectorAll("tr[data-uid]").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      const row = visibleRows.find((r) => r.uid === tr.dataset.uid);
      if (row) selectRow(row);
    });
  });

  $("splitTableBody").querySelectorAll("[data-check]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const row = sessionData.items.find((it) => it.uid === btn.dataset.check);
      if (row) toggleCheck(row.uid, !row.checked);
    });
  });
  $("splitTableBody").querySelectorAll("[data-uncheck]").forEach((btn) => {
    btn.addEventListener("click", (e) => { e.stopPropagation(); toggleCheck(btn.dataset.uncheck, false); });
  });
  $("splitTableBody").querySelectorAll("[data-del]").forEach((btn) => {
    btn.addEventListener("click", (e) => { e.stopPropagation(); toggleExclude(btn.dataset.del, true); });
  });
  $("splitTableBody").querySelectorAll("[data-restore]").forEach((btn) => {
    btn.addEventListener("click", (e) => { e.stopPropagation(); toggleExclude(btn.dataset.restore, false); });
  });
}

async function toggleCheck(uid, checked) {
  const res = await fetch(`/api/item/${uid}/check`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ checked }),
  });
  if (!res.ok) return;
  const data = await res.json();

  const idx = sessionData.items.findIndex((it) => it.uid === uid);
  if (idx >= 0) sessionData.items[idx] = data.item;
  sessionData.kpis = data.kpis;

  refreshHeaderAndCounters();
  renderOverview();
  if ((activeTab === "checked" && !checked) || ($("hideCheckedCheck").checked && checked)) {
    if (selectedUid === uid) {
      selectedUid = null;
      currentSelectedRow = null;
      resetPreview();
    }
  }
  renderSplitTable();
}

async function toggleExclude(uid, excluded) {
  const res = await fetch(`/api/item/${uid}/exclude`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ excluded }),
  });
  if (!res.ok) return;
  const data = await res.json();

  const idx = sessionData.items.findIndex((it) => it.uid === uid);
  if (idx >= 0) sessionData.items[idx] = data.item;
  sessionData.kpis = data.kpis;
  sessionData.ad_summary = data.ad_summary;
  sessionData.enroute_summary = data.enroute_summary;

  refreshHeaderAndCounters();
  renderOverview();
  if (selectedUid === uid) {
    selectedUid = null;
    currentSelectedRow = null;
    resetPreview();
  }
  renderSplitTable();
}

function selectRow(row) {
  selectedUid = row.uid;
  currentSelectedRow = row;

  $("splitTableBody").querySelectorAll("tr[data-uid]").forEach((tr) => {
    const active = tr.dataset.uid === row.uid;
    tr.classList.toggle("selected", active);
    if (active) tr.scrollIntoView({ block: "nearest" });
  });

  const title = (row.scope === "airport" || row.scope === "military")
    ? `${row.oaci} (${row.category}) — ${row.ref_aip} (${row.page_label})`
    : `${row.category} — ${row.ref_aip} (${row.page_label})`;
  $("previewTitle").textContent = title;

  const detail = $("previewDetail");
  detail.classList.remove("hidden");
  detail.innerHTML = `
    <div><strong>${row.category === "Carte" ? "Note CHG" : "Synthèse"} :</strong> ${esc(row.summary || "(Pas encore résumée)")}</div>
    <details><summary>Voir l'extrait brut du PDF</summary><div style="margin-top:4px;white-space:pre-wrap">${esc(row.extrait_brut)}</div></details>
  `;

  const boxParam = row.bbox ? `?box=${row.bbox.join(",")}` : "";
  const url = `/api/page/${sessionData.session_id}/${row.pdf_page_num}${boxParam}`;
  const img = $("previewImg");
  $("previewPlaceholder").classList.add("hidden");
  img.classList.remove("hidden");

  img.onload = () => centerPreviewOnBox(row);
  img.src = url;
  img.style.width = `${zoomPct}%`;
}

function centerPreviewOnBox(row) {
  const canvas = $("previewCanvas");
  const img = $("previewImg");
  if (!row || !row.bbox || !row.page_h || !img.offsetHeight) {
    canvas.scrollTo({ top: 0, behavior: "smooth" });
    return;
  }
  const midY = (row.bbox[1] + row.bbox[3]) / 2;
  const ratioY = Math.max(0, Math.min(1, midY / row.page_h));
  const targetTop = Math.max(0, img.offsetHeight * ratioY - canvas.clientHeight / 2 + 16);
  canvas.scrollTo({ top: targetTop, behavior: "smooth" });
}

function resetPreview() {
  $("previewTitle").textContent = "Sélectionne une ligne à gauche pour afficher la page PDF";
  $("previewDetail").classList.add("hidden");
  $("previewImg").classList.add("hidden");
  $("previewPlaceholder").classList.remove("hidden");
}

function applyZoom(pct, recenter) {
  zoomPct = pct;
  $("previewImg").style.width = `${pct}%`;
  if (recenter && currentSelectedRow) {
    requestAnimationFrame(() => centerPreviewOnBox(currentSelectedRow));
  }
}

init();