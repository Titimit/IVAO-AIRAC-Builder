let sessionData = null;
let selectedFile = null;
let activeTab = "overview";
let visibleRows = [];
let selectedUid = null;
let currentSelectedRow = null;
let zoomPct = 100;
let pollTimer = null;


/* ==========================================================================
   PARAMÈTRES DE L'ÉCRAN SCINDÉ
   ========================================================================== */

const SPLIT_STORAGE_KEY = "ivao-airac-left-pane-width";
const SPLIT_DEFAULT_PERCENT = 59;
const SPLIT_MIN_PERCENT = 30;
const SPLIT_MAX_PERCENT = 75;
const SPLIT_KEYBOARD_STEP = 2;

let currentSplitPercent = SPLIT_DEFAULT_PERCENT;
let splitIsDragging = false;
let activePointerId = null;


/* ==========================================================================
   OUTILS GÉNÉRAUX
   ========================================================================== */

const $ = (id) => document.getElementById(id);

const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (character) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[character]
  );


function clamp(value, minimum, maximum) {
  return Math.min(maximum, Math.max(minimum, value));
}


/* ==========================================================================
   BADGES
   ========================================================================== */

function badgeHtml(label) {
  const safeLabel = String(label ?? "");

  const map = {
    "Important": "b-imp",
    "À vérifier": "b-verif",
    "Routine": "b-rout",
    "Pagination": "b-pag",
    "Supprimée (NIL)": "b-nil",
    "Nouvelle": "b-new",
    "Carte": "b-new",
    "Tableau DATA": "b-data",
    "Texte AD 2": "b-txt",
    "FIXs": "b-cat",
    "VOR / NDB": "b-cat",
    "Airways": "b-cat",
    "Zones P / R / D": "b-cat",
    "Espaces ATS": "b-cat",
    "Autres": "b-pag",
    "Auto": "b-auto",
    "Manuel": "b-man",
  };

  let cssClass = map[safeLabel] || "b-pag";

  if (safeLabel.includes("Ajout")) {
    cssClass = "b-add";
  } else if (safeLabel.includes("Suppression")) {
    cssClass = "b-del";
  }

  return `<span class="badge ${cssClass}">${esc(safeLabel)}</span>`;
}


/* ==========================================================================
   INITIALISATION
   ========================================================================== */

async function init() {
  setupUploadEvents();
  setupWorkspaceEvents();
  setupSplitResizer();

  const status = await fetch("/api/status").then((response) =>
    response.json()
  );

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


/* ==========================================================================
   ÉCRAN SCINDÉ REDIMENSIONNABLE
   ========================================================================== */

function loadSavedSplitPercent() {
  try {
    const storedValue = window.localStorage.getItem(
      SPLIT_STORAGE_KEY
    );

    const parsedValue = Number.parseFloat(storedValue);

    if (Number.isFinite(parsedValue)) {
      return clamp(
        parsedValue,
        SPLIT_MIN_PERCENT,
        SPLIT_MAX_PERCENT
      );
    }
  } catch (error) {
    console.warn(
      "Impossible de lire la position enregistrée de la séparation.",
      error
    );
  }

  return SPLIT_DEFAULT_PERCENT;
}


function saveSplitPercent(percent) {
  try {
    window.localStorage.setItem(
      SPLIT_STORAGE_KEY,
      String(percent)
    );
  } catch (error) {
    console.warn(
      "Impossible d'enregistrer la position de la séparation.",
      error
    );
  }
}


function applySplitPercent(
  percent,
  {
    save = false,
    recenter = false,
  } = {}
) {
  const panel = $("panel-split");
  const resizer = $("splitResizer");

  if (!panel || !resizer) {
    return;
  }

  currentSplitPercent = clamp(
    percent,
    SPLIT_MIN_PERCENT,
    SPLIT_MAX_PERCENT
  );

  panel.style.setProperty(
    "--left-pane-width",
    `${currentSplitPercent}%`
  );

  resizer.setAttribute(
    "aria-valuenow",
    String(Math.round(currentSplitPercent))
  );

  resizer.setAttribute(
    "aria-valuetext",
    `Liste : ${Math.round(currentSplitPercent)} %, aperçu PDF : ${Math.round(
      100 - currentSplitPercent
    )} %`
  );

  if (save) {
    saveSplitPercent(currentSplitPercent);
  }

  if (recenter) {
    recenterPreviewAfterSplitResize();
  }
}


function splitPercentFromPointer(clientX) {
  const panel = $("panel-split");

  if (!panel) {
    return currentSplitPercent;
  }

  const rectangle = panel.getBoundingClientRect();

  if (rectangle.width <= 0) {
    return currentSplitPercent;
  }

  const relativeX = clientX - rectangle.left;
  const percentage = (relativeX / rectangle.width) * 100;

  return clamp(
    percentage,
    SPLIT_MIN_PERCENT,
    SPLIT_MAX_PERCENT
  );
}


function recenterPreviewAfterSplitResize() {
  if (!currentSelectedRow) {
    return;
  }

  const image = $("previewImg");

  if (!image || image.classList.contains("hidden")) {
    return;
  }

  window.requestAnimationFrame(() => {
    window.requestAnimationFrame(() => {
      centerPreviewOnBox(currentSelectedRow);
    });
  });
}


function stopSplitResize(pointerId = null) {
  if (!splitIsDragging) {
    return;
  }

  const resizer = $("splitResizer");

  splitIsDragging = false;
  document.body.classList.remove("split-resizing");

  if (resizer) {
    resizer.classList.remove("is-dragging");

    if (
      pointerId !== null &&
      typeof resizer.hasPointerCapture === "function" &&
      resizer.hasPointerCapture(pointerId)
    ) {
      try {
        resizer.releasePointerCapture(pointerId);
      } catch (error) {
        // Le navigateur peut avoir déjà libéré le pointeur.
      }
    }
  }

  activePointerId = null;

  saveSplitPercent(currentSplitPercent);
  recenterPreviewAfterSplitResize();
}


function focusSplitResizer() {
  const resizer = $("splitResizer");

  if (!resizer) {
    return;
  }

  try {
    resizer.focus({
      preventScroll: true,
    });
  } catch (error) {
    resizer.focus();
  }
}


function setupSplitResizer() {
  const panel = $("panel-split");
  const resizer = $("splitResizer");

  if (!panel || !resizer) {
    return;
  }

  const savedPercent = loadSavedSplitPercent();

  applySplitPercent(savedPercent, {
    save: false,
    recenter: false,
  });

  /*
   * Début du déplacement à la souris.
   *
   * Le focus explicite est important : sans lui, Safari ne permet pas
   * toujours d'utiliser les flèches du clavier après un clic.
   */
  resizer.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) {
      return;
    }

    event.preventDefault();

    focusSplitResizer();

    splitIsDragging = true;
    activePointerId = event.pointerId;

    document.body.classList.add("split-resizing");
    resizer.classList.add("is-dragging");

    try {
      resizer.setPointerCapture(event.pointerId);
    } catch (error) {
      // La capture améliore le glissement mais n'est pas indispensable.
    }

    applySplitPercent(
      splitPercentFromPointer(event.clientX),
      {
        save: false,
        recenter: false,
      }
    );
  });

  /*
   * Ce gestionnaire garantit également le focus lors d'un simple clic.
   */
  resizer.addEventListener("click", () => {
    focusSplitResizer();
  });

  resizer.addEventListener("pointermove", (event) => {
    if (
      !splitIsDragging ||
      event.pointerId !== activePointerId
    ) {
      return;
    }

    event.preventDefault();

    applySplitPercent(
      splitPercentFromPointer(event.clientX),
      {
        save: false,
        recenter: false,
      }
    );
  });

  resizer.addEventListener("pointerup", (event) => {
    if (event.pointerId !== activePointerId) {
      return;
    }

    event.preventDefault();
    stopSplitResize(event.pointerId);

    /*
     * Conserve le focus après le glissement pour permettre
     * un ajustement fin immédiat avec ← et →.
     */
    focusSplitResizer();
  });

  resizer.addEventListener("pointercancel", (event) => {
    stopSplitResize(event.pointerId);
  });

  resizer.addEventListener("lostpointercapture", () => {
    if (splitIsDragging) {
      stopSplitResize(activePointerId);
    }
  });

  /*
   * Double-clic : retour à 59 %.
   */
  resizer.addEventListener("dblclick", (event) => {
    event.preventDefault();

    focusSplitResizer();

    applySplitPercent(
      SPLIT_DEFAULT_PERCENT,
      {
        save: true,
        recenter: true,
      }
    );
  });

  /*
   * Commandes clavier :
   *
   * ← : réduire le panneau gauche
   * → : agrandir le panneau gauche
   * Home : 30 %
   * End : 75 %
   * Entrée / Espace : 59 %
   */
  resizer.addEventListener("keydown", (event) => {
    let newPercent = currentSplitPercent;
    let handled = true;

    switch (event.key) {
      case "ArrowLeft":
        newPercent -= SPLIT_KEYBOARD_STEP;
        break;

      case "ArrowRight":
        newPercent += SPLIT_KEYBOARD_STEP;
        break;

      case "Home":
        newPercent = SPLIT_MIN_PERCENT;
        break;

      case "End":
        newPercent = SPLIT_MAX_PERCENT;
        break;

      case "Enter":
      case " ":
        newPercent = SPLIT_DEFAULT_PERCENT;
        break;

      default:
        handled = false;
        break;
    }

    if (!handled) {
      return;
    }

    event.preventDefault();
    event.stopPropagation();

    applySplitPercent(
      newPercent,
      {
        save: true,
        recenter: true,
      }
    );
  });

  window.addEventListener("resize", () => {
    applySplitPercent(
      currentSplitPercent,
      {
        save: false,
        recenter: true,
      }
    );
  });
}


/* ==========================================================================
   IMPORT DU PDF
   ========================================================================== */

function setupUploadEvents() {
  const dropZone = $("dropZone");
  const fileInput = $("fileInput");

  dropZone.addEventListener("click", () => {
    fileInput.click();
  });

  dropZone.addEventListener("dragover", (event) => {
    event.preventDefault();
    dropZone.classList.add("dragover");
  });

  dropZone.addEventListener("dragleave", () => {
    dropZone.classList.remove("dragover");
  });

  dropZone.addEventListener("drop", (event) => {
    event.preventDefault();
    dropZone.classList.remove("dragover");

    if (event.dataTransfer.files[0]) {
      setSelectedFile(event.dataTransfer.files[0]);
    }
  });

  fileInput.addEventListener("change", () => {
    if (fileInput.files[0]) {
      setSelectedFile(fileInput.files[0]);
    }
  });

  $("startBtn").addEventListener(
    "click",
    uploadAndAnalyze
  );

  $("backToSessionBtn").addEventListener(
    "click",
    showWorkspaceView
  );

  $("newPdfBtn").addEventListener(
    "click",
    () => showUploadView(Boolean(sessionData))
  );

  $("retryAiBtn").addEventListener(
    "click",
    retryFailedAi
  );
}


function setSelectedFile(file) {
  if (!file.name.toLowerCase().endsWith(".pdf")) {
    showError(
      "Merci de sélectionner un fichier au format .pdf."
    );
    return;
  }

  hideError();
  selectedFile = file;

  const megabytes = (
    file.size /
    (1024 * 1024)
  ).toFixed(1);

  $("dropLabel").innerHTML = `
    <strong>${esc(file.name)}</strong>
    <br />
    <span>${megabytes} Mo — prêt à analyser</span>
  `;

  $("startBtn").disabled = false;
}


async function uploadAndAnalyze() {
  if (!selectedFile) {
    return;
  }

  hideError();

  $("startBtn").disabled = true;
  $("progressBox").classList.remove("hidden");
  $("progressFill").style.width = "3%";
  $("progressMsg").textContent =
    "Envoi du PDF vers le moteur local...";

  const formData = new FormData();

  formData.append(
    "file",
    selectedFile
  );

  formData.append(
    "use_ai",
    $("useAiCheckbox").checked ? "true" : "false"
  );

  const response = await fetch(
    "/api/analyze",
    {
      method: "POST",
      body: formData,
    }
  );

  if (!response.ok) {
    const error = await response
      .json()
      .catch(() => ({}));

    showError(
      error.detail ||
      "Erreur lors de l'envoi du PDF."
    );

    $("startBtn").disabled = false;
    return;
  }

  startPolling();
}


async function retryFailedAi() {
  $("retryAiBtn").disabled = true;

  const response = await fetch(
    "/api/retry-ai",
    {
      method: "POST",
    }
  );

  if (!response.ok) {
    $("retryAiBtn").disabled = false;
    return;
  }

  $("liveBanner").classList.remove("hidden");
  startPolling(true);
}


/* ==========================================================================
   SUIVI DU TRAITEMENT
   ========================================================================== */

function startPolling(inWorkspace = false) {
  clearInterval(pollTimer);

  pollTimer = setInterval(async () => {
    const status = await fetch(
      "/api/status"
    ).then((response) => response.json());

    if (inWorkspace) {
      $("liveBannerMsg").textContent =
        `${status.message} (${status.progress}%)`;
    } else {
      $("progressBox").classList.remove("hidden");
      $("progressFill").style.width =
        `${status.progress}%`;
      $("progressMsg").textContent =
        status.message;
    }

    if (!status.running) {
      clearInterval(pollTimer);

      $("liveBanner").classList.add("hidden");
      $("retryAiBtn").disabled = false;

      if (status.error) {
        if (!inWorkspace) {
          showError(status.error);
          $("startBtn").disabled = false;
        } else {
          alert(
            `Erreur IA : ${status.error}`
          );
        }

        return;
      }

      if (status.has_session) {
        await loadSession();
        showWorkspaceView();
      }
    }
  }, 800);
}


/* ==========================================================================
   AFFICHAGE DES VUES
   ========================================================================== */

function showUploadView(canReturn) {
  $("uploadView").classList.remove("hidden");
  $("workspaceView").classList.add("hidden");
  $("newPdfBtn").classList.add("hidden");

  $("backToSessionBtn").classList.toggle(
    "hidden",
    !canReturn
  );
}


function showWorkspaceView() {
  $("uploadView").classList.add("hidden");
  $("workspaceView").classList.remove("hidden");
  $("newPdfBtn").classList.remove("hidden");
  $("progressBox").classList.add("hidden");

  $("startBtn").disabled = !selectedFile;

  applySplitPercent(
    currentSplitPercent,
    {
      save: false,
      recenter: false,
    }
  );
}


function showError(message) {
  $("errorBanner").textContent = message;
  $("errorBanner").classList.remove("hidden");
}


function hideError() {
  $("errorBanner").classList.add("hidden");
}


/* ==========================================================================
   CHARGEMENT DE LA SESSION
   ========================================================================== */

async function loadSession() {
  sessionData = await fetch(
    "/api/session"
  ).then((response) => response.json());

  refreshHeaderAndCounters();
  renderOverview();
  switchTab(activeTab);
}


function refreshHeaderAndCounters() {
  const { meta, kpis } = sessionData;

  $("cycleBadge").textContent =
    `AIRAC ${meta.full_cycle} • ${meta.eff_date || ""}`;

  $("cycleBadge").classList.remove("hidden");

  $("tabEnrouteCount").textContent =
    kpis.enroute_total;

  $("tabAirportsCount").textContent =
    kpis.airports_total;

  $("tabMilitaryCount").textContent =
    kpis.military_total || 0;

  $("tabCheckedCount").textContent =
    kpis.checked_total || 0;

  $("tabExcludedCount").textContent =
    kpis.excluded_total;

  const failed = kpis.ai_failed || 0;

  $("failedCount").textContent = failed;

  $("retryAiBtn").classList.toggle(
    "hidden",
    failed === 0
  );
}


/* ==========================================================================
   VUE D'ENSEMBLE
   ========================================================================== */

function renderOverview() {
  const {
    kpis,
    meta,
    ad_summary,
    enroute_summary,
  } = sessionData;

  const totalActive =
    (kpis.enroute_total || 0) +
    (kpis.airports_total || 0) +
    (kpis.military_total || 0);

  const values = [
    [
      "Cycle AIRAC",
      meta.full_cycle,
      `Entrée en vigueur : ${meta.eff_date || "Voir p.1"}`,
    ],
    [
      "Volume PDF",
      `${kpis.total_pages} p.`,
      `Bulletin : p. 1 à ${meta.bulletin_end_page}`,
    ],
    [
      "En-Route (FRAO)",
      kpis.enroute_total,
      `dont ${kpis.enroute_important} important(s)`,
    ],
    [
      "Aéroports Civils",
      kpis.airports_total,
      `${kpis.airports_count} terrain(s) • ${kpis.airports_important} important(s)`,
    ],
    [
      "Relevées ✓",
      kpis.checked_total || 0,
      `sur ${totalActive} modification(s) active(s)`,
    ],
    [
      "Militaire (SO)",
      kpis.military_total || 0,
      `${kpis.military_airports_count || 0} base(s) • onglet 4`,
    ],
  ];

  $("kpiGrid").innerHTML = values
    .map(
      ([label, value, subtitle]) => `
        <div class="kpi-card">
          <div class="kpi-label">${esc(label)}</div>
          <div class="kpi-val">${esc(value)}</div>
          <div class="kpi-sub">${esc(subtitle)}</div>
        </div>
      `
    )
    .join("");

  $("adSummaryBody").innerHTML =
    ad_summary.length
      ? ad_summary
          .map(
            (airport) => `
              <tr>
                <td>
                  <span
                    class="ad-link"
                    data-oaci="${esc(airport.oaci)}"
                  >
                    ${esc(airport.oaci)}
                  </span>
                </td>
                <td>${esc(airport.name)}</td>
                <td>${airport.new}</td>
                <td>${airport.mod}</td>
                <td>${airport.del}</td>
                <td>${airport.data}</td>
                <td>${airport.txt}</td>
                <td>${esc(airport.diag)}</td>
              </tr>
            `
          )
          .join("")
      : `
          <tr>
            <td colspan="8" style="color:#64748b">
              Aucun changement d'aérodrome civil actif.
            </td>
          </tr>
        `;

  $("adSummaryBody")
    .querySelectorAll(".ad-link")
    .forEach((element) => {
      element.addEventListener("click", () => {
        switchTab("airports");

        $("groupFilter").value =
          element.dataset.oaci;

        renderSplitTable();
      });
    });

  $("enrouteSummaryBody").innerHTML =
    enroute_summary.length
      ? enroute_summary
          .map(
            (category) => `
              <tr>
                <td>
                  <span
                    class="ad-link"
                    data-cat="${esc(category.category)}"
                  >
                    ${esc(category.category)}
                  </span>
                </td>
                <td>
                  <strong>${category.total}</strong>
                </td>
                <td>${category.important}</td>
              </tr>
            `
          )
          .join("")
      : `
          <tr>
            <td colspan="3" style="color:#64748b">
              Aucun changement En-Route actif.
            </td>
          </tr>
        `;

  $("enrouteSummaryBody")
    .querySelectorAll(".ad-link")
    .forEach((element) => {
      element.addEventListener("click", () => {
        switchTab("enroute");

        $("groupFilter").value =
          element.dataset.cat;

        renderSplitTable();
      });
    });
}


/* ==========================================================================
   ÉVÉNEMENTS DE L'ESPACE DE TRAVAIL
   ========================================================================== */

function setupWorkspaceEvents() {
  document
    .querySelectorAll(".tab")
    .forEach((button) => {
      button.addEventListener("click", () => {
        switchTab(button.dataset.tab);
      });
    });

  [
    "searchInput",
    "groupFilter",
    "subFilter",
    "impFilter",
    "hideCheckedCheck",
  ].forEach((id) => {
    $(id).addEventListener(
      "input",
      renderSplitTable
    );

    $(id).addEventListener(
      "change",
      renderSplitTable
    );
  });

  $("zoomInBtn").addEventListener(
    "click",
    () =>
      applyZoom(
        Math.min(240, zoomPct + 20),
        false
      )
  );

  $("zoomOutBtn").addEventListener(
    "click",
    () =>
      applyZoom(
        Math.max(50, zoomPct - 20),
        false
      )
  );

  $("zoomFitBtn").addEventListener(
    "click",
    () => applyZoom(100, true)
  );

  document.addEventListener("keydown", (event) => {
    /*
     * Si la poignée est active, son propre gestionnaire
     * doit recevoir les flèches du clavier.
     */
    if (
      event.target === $("splitResizer") ||
      document.activeElement === $("splitResizer")
    ) {
      return;
    }

    const activeTag =
      document.activeElement?.tagName || "";

    if (
      activeTab === "overview" ||
      ["INPUT", "SELECT", "TEXTAREA"].includes(activeTag)
    ) {
      return;
    }

    if (
      event.key !== "ArrowDown" &&
      event.key !== "ArrowUp"
    ) {
      return;
    }

    if (!visibleRows.length) {
      return;
    }

    event.preventDefault();

    const currentIndex =
      visibleRows.findIndex(
        (row) => row.uid === selectedUid
      );

    let nextIndex;

    if (event.key === "ArrowDown") {
      nextIndex =
        currentIndex < 0
          ? 0
          : Math.min(
              visibleRows.length - 1,
              currentIndex + 1
            );
    } else {
      nextIndex =
        currentIndex < 0
          ? 0
          : Math.max(
              0,
              currentIndex - 1
            );
    }

    selectRow(visibleRows[nextIndex]);
  });
}


/* ==========================================================================
   GESTION DES ONGLETS
   ========================================================================== */

function switchTab(tab) {
  activeTab = tab;

  document
    .querySelectorAll(".tab")
    .forEach((button) => {
      button.classList.toggle(
        "active",
        button.dataset.tab === tab
      );
    });

  $("panel-overview").classList.toggle(
    "hidden",
    tab !== "overview"
  );

  $("panel-split").classList.toggle(
    "hidden",
    tab === "overview"
  );

  if (tab === "overview" || !sessionData) {
    return;
  }

  $("searchInput").value = "";
  $("impFilter").value = "";
  $("subFilter").value = "";
  $("hideCheckedCheck").checked = false;

  const isWorkTab =
    tab === "enroute" ||
    tab === "airports" ||
    tab === "military";

  $("hideCheckedLabel").classList.toggle(
    "hidden",
    !isWorkTab
  );

  if (tab === "enroute") {
    const categories = [
      ...new Set(
        sessionData.items
          .filter(
            (row) =>
              !row.excluded &&
              row.scope === "enroute"
          )
          .map((row) => row.category)
      ),
    ];

    $("groupFilter").innerHTML =
      `<option value="">Toutes catégories En-Route</option>` +
      categories
        .map(
          (value) =>
            `<option value="${esc(value)}">${esc(value)}</option>`
        )
        .join("");

    $("subFilter").classList.add("hidden");
    $("impFilter").classList.remove("hidden");
  } else if (
    tab === "airports" ||
    tab === "military"
  ) {
    const targetScope =
      tab === "military"
        ? "military"
        : "airport";

    const oacis = [
      ...new Set(
        sessionData.items
          .filter(
            (row) =>
              !row.excluded &&
              row.scope === targetScope
          )
          .map((row) => row.oaci)
          .filter(Boolean)
      ),
    ].sort();

    const labelAll =
      tab === "military"
        ? "Toutes bases militaires"
        : "Tous les aérodromes civils";

    $("groupFilter").innerHTML =
      `<option value="">${labelAll}</option>` +
      oacis
        .map(
          (value) =>
            `<option value="${esc(value)}">${esc(value)}</option>`
        )
        .join("");

    $("subFilter").innerHTML = `
      <option value="">
        Tous types (Cartes + DATA + Texte)
      </option>
      <option value="Carte">Cartes</option>
      <option value="Tableau DATA">Tableaux DATA</option>
      <option value="Texte AD 2">Textes AD 2</option>
    `;

    $("subFilter").classList.remove("hidden");
    $("impFilter").classList.remove("hidden");
  } else if (tab === "checked") {
    $("groupFilter").innerHTML = `
      <option value="">Toutes sections relevées</option>
      <option value="enroute">En-Route (FRAO)</option>
      <option value="airport">Aéroports Civils</option>
      <option value="military">Militaire (SO)</option>
    `;

    $("subFilter").classList.add("hidden");
    $("impFilter").classList.remove("hidden");
  } else {
    $("groupFilter").innerHTML = `
      <option value="">Tous les écartés</option>
      <option value="manual">Supprimés manuellement</option>
      <option value="auto">Écartés automatiquement</option>
    `;

    $("subFilter").classList.add("hidden");
    $("impFilter").classList.add("hidden");
  }

  selectedUid = null;
  currentSelectedRow = null;

  resetPreview();
  renderSplitTable();

  applySplitPercent(
    currentSplitPercent,
    {
      save: false,
      recenter: false,
    }
  );
}


/* ==========================================================================
   CLASSES ET BOUTONS DES LIGNES
   ========================================================================== */

function rowClasses(row) {
  const classes = [];

  if (
    row.checked &&
    activeTab !== "excluded"
  ) {
    classes.push("checked");
  }

  if (row.uid === selectedUid) {
    classes.push("selected");
  }

  return classes.join(" ");
}


function actionButtonsHtml(row) {
  const checkClass = row.checked
    ? "btn-check is-checked"
    : "btn-check";

  const checkTitle = row.checked
    ? "Retirer des relevées"
    : "Marquer comme relevée (vert)";

  return `
    <div class="row-actions">
      <button
        class="${checkClass}"
        data-check="${row.uid}"
        title="${checkTitle}"
      >
        ✓
      </button>

      <button
        class="btn-del"
        data-del="${row.uid}"
        title="Écarter / supprimer ce changement"
      >
        ✕
      </button>
    </div>
  `;
}


/* ==========================================================================
   RENDU DU TABLEAU PRINCIPAL
   ========================================================================== */

function renderSplitTable() {
  const query =
    $("searchInput").value
      .trim()
      .toLowerCase();

  const group =
    $("groupFilter").value;

  const subGroup =
    $("subFilter").value;

  const importance =
    $("impFilter").value;

  const hideChecked =
    $("hideCheckedCheck").checked;

  const matchQuery = (row) => {
    if (!query) {
      return true;
    }

    const haystack = `
      ${row.oaci}
      ${row.ad_name}
      ${row.category}
      ${row.chapitre}
      ${row.ref_aip}
      ${row.action}
      ${row.nature}
      ${row.summary}
      ${row.extrait_brut}
      ${row.exclude_reason}
    `.toLowerCase();

    return haystack.includes(query);
  };

  if (activeTab === "enroute") {
    renderEnrouteTable(
      group,
      importance,
      hideChecked,
      matchQuery
    );
  } else if (
    activeTab === "airports" ||
    activeTab === "military"
  ) {
    renderAirportTable(
      group,
      subGroup,
      importance,
      hideChecked,
      matchQuery
    );
  } else if (activeTab === "checked") {
    renderCheckedTable(
      group,
      importance,
      matchQuery
    );
  } else {
    renderExcludedTable(
      group,
      matchQuery
    );
  }

  $("visibleCount").textContent =
    `${visibleRows.length} élément(s)`;

  attachTableEvents();
}


function renderEnrouteTable(
  group,
  importance,
  hideChecked,
  matchQuery
) {
  $("splitTableHead").innerHTML = `
    <tr>
      <th>Catégorie</th>
      <th>Référence</th>
      <th>Page</th>
      <th>Action</th>
      <th>Importance</th>
      <th>Synthèse du changement</th>
      <th style="width:66px"></th>
    </tr>
  `;

  visibleRows =
    sessionData.items.filter((row) => {
      if (
        row.excluded ||
        row.scope !== "enroute"
      ) {
        return false;
      }

      if (
        hideChecked &&
        row.checked
      ) {
        return false;
      }

      if (
        group &&
        row.category !== group
      ) {
        return false;
      }

      if (
        importance &&
        row.importance !== importance
      ) {
        return false;
      }

      return matchQuery(row);
    });

  $("splitTableBody").innerHTML =
    visibleRows
      .map((row) => {
        const errorTag =
          row.ai_status === "failed"
            ? `<span class="badge b-err">IA à relancer</span> `
            : "";

        return `
          <tr
            data-uid="${row.uid}"
            class="${rowClasses(row)}"
          >
            <td>${badgeHtml(row.category)}</td>

            <td style="white-space:nowrap">
              <strong>${esc(row.ref_aip)}</strong>
            </td>

            <td style="white-space:nowrap">
              ${esc(row.page_label)}
            </td>

            <td>${badgeHtml(row.action)}</td>
            <td>${badgeHtml(row.importance)}</td>

            <td>
              ${errorTag}
              ${esc(
                row.summary ||
                row.extrait_brut.slice(0, 150)
              )}
            </td>

            <td>${actionButtonsHtml(row)}</td>
          </tr>
        `;
      })
      .join("");
}


function renderAirportTable(
  group,
  subGroup,
  importance,
  hideChecked,
  matchQuery
) {
  const targetScope =
    activeTab === "military"
      ? "military"
      : "airport";

  $("splitTableHead").innerHTML = `
    <tr>
      <th>OACI</th>
      <th>Type</th>
      <th>Carte / Page</th>
      <th>Page</th>
      <th>Action</th>
      <th>Importance</th>
      <th>Détail / Synthèse</th>
      <th style="width:66px"></th>
    </tr>
  `;

  visibleRows =
    sessionData.items.filter((row) => {
      if (
        row.excluded ||
        row.scope !== targetScope
      ) {
        return false;
      }

      if (
        hideChecked &&
        row.checked
      ) {
        return false;
      }

      if (
        group &&
        row.oaci !== group
      ) {
        return false;
      }

      if (
        subGroup &&
        row.category !== subGroup
      ) {
        return false;
      }

      if (
        importance &&
        row.importance !== importance
      ) {
        return false;
      }

      return matchQuery(row);
    });

  $("splitTableBody").innerHTML =
    visibleRows
      .map((row) => {
        const errorTag =
          row.ai_status === "failed"
            ? `<span class="badge b-err">IA à relancer</span> `
            : "";

        return `
          <tr
            data-uid="${row.uid}"
            class="${rowClasses(row)}"
          >
            <td>
              <strong>${esc(row.oaci)}</strong>
              <br />
              <small style="color:#64748b">
                ${esc(row.ad_name)}
              </small>
            </td>

            <td>${badgeHtml(row.category)}</td>

            <td>
              <strong>${esc(row.ref_aip)}</strong>
            </td>

            <td style="white-space:nowrap">
              ${esc(row.page_label)}
            </td>

            <td>${badgeHtml(row.action)}</td>
            <td>${badgeHtml(row.importance)}</td>

            <td>
              ${errorTag}
              ${esc(
                row.summary ||
                row.extrait_brut.slice(0, 150)
              )}
            </td>

            <td>${actionButtonsHtml(row)}</td>
          </tr>
        `;
      })
      .join("");
}


function renderCheckedTable(
  group,
  importance,
  matchQuery
) {
  $("splitTableHead").innerHTML = `
    <tr>
      <th>Section</th>
      <th>Référence / Carte</th>
      <th>Page</th>
      <th>Action</th>
      <th>Importance</th>
      <th>Détail / Synthèse</th>
      <th style="width:92px"></th>
    </tr>
  `;

  visibleRows =
    sessionData.items.filter((row) => {
      if (
        row.excluded ||
        !row.checked
      ) {
        return false;
      }

      if (
        group &&
        row.scope !== group
      ) {
        return false;
      }

      if (
        importance &&
        row.importance !== importance
      ) {
        return false;
      }

      return matchQuery(row);
    });

  $("splitTableBody").innerHTML =
    visibleRows.length
      ? visibleRows
          .map((row) => {
            const sectionLabel =
              row.scope === "enroute"
                ? badgeHtml(row.category)
                : `
                    <strong>${esc(row.oaci)}</strong>
                    <br />
                    ${badgeHtml(row.category)}
                  `;

            return `
              <tr
                data-uid="${row.uid}"
                class="${rowClasses(row)}"
              >
                <td>${sectionLabel}</td>

                <td>
                  <strong>${esc(row.ref_aip)}</strong>
                </td>

                <td style="white-space:nowrap">
                  ${esc(row.page_label)}
                </td>

                <td>${badgeHtml(row.action)}</td>
                <td>${badgeHtml(row.importance)}</td>

                <td>
                  ${esc(
                    row.summary ||
                    row.extrait_brut.slice(0, 150)
                  )}
                </td>

                <td>
                  <button
                    class="btn-restore"
                    data-uncheck="${row.uid}"
                    title="Retirer des relevées"
                  >
                    ↩ Retirer
                  </button>
                </td>
              </tr>
            `;
          })
          .join("")
      : `
          <tr>
            <td
              colspan="7"
              style="
                color:#64748b;
                padding:20px;
                text-align:center;
              "
            >
              Aucune modification relevée.
            </td>
          </tr>
        `;
}


function renderExcludedTable(
  group,
  matchQuery
) {
  $("splitTableHead").innerHTML = `
    <tr>
      <th>Origine</th>
      <th>Raison</th>
      <th>Section</th>
      <th>Référence</th>
      <th>Page</th>
      <th>Détail</th>
      <th style="width:95px"></th>
    </tr>
  `;

  visibleRows =
    sessionData.items.filter((row) => {
      if (!row.excluded) {
        return false;
      }

      if (
        group &&
        row.exclude_source !== group
      ) {
        return false;
      }

      return matchQuery(row);
    });

  $("splitTableBody").innerHTML =
    visibleRows
      .map((row) => {
        let sectionLabel;

        if (row.scope === "airport") {
          sectionLabel =
            `Civil (${row.oaci})`;
        } else if (row.scope === "military") {
          sectionLabel =
            `Militaire (${row.oaci})`;
        } else {
          sectionLabel =
            `En-Route (${row.category})`;
        }

        return `
          <tr
            data-uid="${row.uid}"
            class="${
              row.uid === selectedUid
                ? "selected"
                : ""
            }"
          >
            <td>
              ${badgeHtml(
                row.exclude_source === "manual"
                  ? "Manuel"
                  : "Auto"
              )}
            </td>

            <td>
              <strong>${esc(row.exclude_reason)}</strong>
            </td>

            <td>${esc(sectionLabel)}</td>
            <td>${esc(row.ref_aip)}</td>

            <td style="white-space:nowrap">
              ${esc(row.page_label)}
            </td>

            <td>
              ${esc(
                (
                  row.summary ||
                  row.extrait_brut
                ).slice(0, 130)
              )}
            </td>

            <td>
              <button
                class="btn-restore"
                data-restore="${row.uid}"
                title="Restaurer"
              >
                ↩ Restaurer
              </button>
            </td>
          </tr>
        `;
      })
      .join("");
}


/* ==========================================================================
   ÉVÉNEMENTS DU TABLEAU
   ========================================================================== */

function attachTableEvents() {
  $("splitTableBody")
    .querySelectorAll("tr[data-uid]")
    .forEach((tableRow) => {
      tableRow.addEventListener(
        "click",
        (event) => {
          if (event.target.closest("button")) {
            return;
          }

          const row = visibleRows.find(
            (item) =>
              item.uid === tableRow.dataset.uid
          );

          if (row) {
            selectRow(row);
          }
        }
      );
    });

  $("splitTableBody")
    .querySelectorAll("[data-check]")
    .forEach((button) => {
      button.addEventListener(
        "click",
        (event) => {
          event.stopPropagation();

          const row =
            sessionData.items.find(
              (item) =>
                item.uid === button.dataset.check
            );

          if (row) {
            toggleCheck(
              row.uid,
              !row.checked
            );
          }
        }
      );
    });

  $("splitTableBody")
    .querySelectorAll("[data-uncheck]")
    .forEach((button) => {
      button.addEventListener(
        "click",
        (event) => {
          event.stopPropagation();

          toggleCheck(
            button.dataset.uncheck,
            false
          );
        }
      );
    });

  $("splitTableBody")
    .querySelectorAll("[data-del]")
    .forEach((button) => {
      button.addEventListener(
        "click",
        (event) => {
          event.stopPropagation();

          toggleExclude(
            button.dataset.del,
            true
          );
        }
      );
    });

  $("splitTableBody")
    .querySelectorAll("[data-restore]")
    .forEach((button) => {
      button.addEventListener(
        "click",
        (event) => {
          event.stopPropagation();

          toggleExclude(
            button.dataset.restore,
            false
          );
        }
      );
    });
}


/* ==========================================================================
   COCHER UNE MODIFICATION
   ========================================================================== */

async function toggleCheck(uid, checked) {
  const response = await fetch(
    `/api/item/${uid}/check`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        checked,
      }),
    }
  );

  if (!response.ok) {
    return;
  }

  const data = await response.json();

  const index =
    sessionData.items.findIndex(
      (item) => item.uid === uid
    );

  if (index >= 0) {
    sessionData.items[index] =
      data.item;
  }

  sessionData.kpis = data.kpis;

  refreshHeaderAndCounters();
  renderOverview();

  if (
    (
      activeTab === "checked" &&
      !checked
    ) ||
    (
      $("hideCheckedCheck").checked &&
      checked
    )
  ) {
    if (selectedUid === uid) {
      selectedUid = null;
      currentSelectedRow = null;
      resetPreview();
    }
  }

  renderSplitTable();
}


/* ==========================================================================
   ÉCARTER OU RESTAURER UNE MODIFICATION
   ========================================================================== */

async function toggleExclude(uid, excluded) {
  const response = await fetch(
    `/api/item/${uid}/exclude`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        excluded,
      }),
    }
  );

  if (!response.ok) {
    return;
  }

  const data = await response.json();

  const index =
    sessionData.items.findIndex(
      (item) => item.uid === uid
    );

  if (index >= 0) {
    sessionData.items[index] =
      data.item;
  }

  sessionData.kpis =
    data.kpis;

  sessionData.ad_summary =
    data.ad_summary;

  sessionData.enroute_summary =
    data.enroute_summary;

  refreshHeaderAndCounters();
  renderOverview();

  if (selectedUid === uid) {
    selectedUid = null;
    currentSelectedRow = null;
    resetPreview();
  }

  renderSplitTable();
}


/* ==========================================================================
   SÉLECTION ET APERÇU PDF
   ========================================================================== */

function selectRow(row) {
  selectedUid = row.uid;
  currentSelectedRow = row;

  $("splitTableBody")
    .querySelectorAll("tr[data-uid]")
    .forEach((tableRow) => {
      const active =
        tableRow.dataset.uid === row.uid;

      tableRow.classList.toggle(
        "selected",
        active
      );

      if (active) {
        tableRow.scrollIntoView({
          block: "nearest",
        });
      }
    });

  const title =
    row.scope === "airport" ||
    row.scope === "military"
      ? `${row.oaci} (${row.category}) — ${row.ref_aip} (${row.page_label})`
      : `${row.category} — ${row.ref_aip} (${row.page_label})`;

  $("previewTitle").textContent = title;

  const detail = $("previewDetail");

  detail.classList.remove("hidden");

  detail.innerHTML = `
    <div>
      <strong>
        ${
          row.category === "Carte"
            ? "Note CHG"
            : "Synthèse"
        } :
      </strong>

      ${esc(
        row.summary ||
        "(Pas encore résumée)"
      )}
    </div>

    <details>
      <summary>Voir l'extrait brut du PDF</summary>

      <div
        style="
          margin-top:4px;
          white-space:pre-wrap;
        "
      >
        ${esc(row.extrait_brut)}
      </div>
    </details>
  `;

  const boxParameter =
    row.bbox
      ? `?box=${row.bbox.join(",")}`
      : "";

  const imageUrl =
    `/api/page/${sessionData.session_id}/${row.pdf_page_num}${boxParameter}`;

  const image = $("previewImg");

  $("previewPlaceholder").classList.add("hidden");
  image.classList.remove("hidden");

  image.onload = () => {
    centerPreviewOnBox(row);
  };

  image.src = imageUrl;
  image.style.width = `${zoomPct}%`;
}


function centerPreviewOnBox(row) {
  const canvas = $("previewCanvas");
  const image = $("previewImg");

  if (
    !row ||
    !row.bbox ||
    !row.page_h ||
    !image.offsetHeight
  ) {
    canvas.scrollTo({
      top: 0,
      behavior: "smooth",
    });

    return;
  }

  const middleY =
    (row.bbox[1] + row.bbox[3]) / 2;

  const ratioY =
    clamp(
      middleY / row.page_h,
      0,
      1
    );

  const targetTop =
    Math.max(
      0,
      image.offsetHeight * ratioY -
      canvas.clientHeight / 2 +
      16
    );

  canvas.scrollTo({
    top: targetTop,
    behavior: "smooth",
  });
}


function resetPreview() {
  $("previewTitle").textContent =
    "Sélectionne une ligne à gauche pour afficher la page PDF";

  $("previewDetail").classList.add("hidden");
  $("previewImg").classList.add("hidden");
  $("previewPlaceholder").classList.remove("hidden");
}


/* ==========================================================================
   ZOOM
   ========================================================================== */

function applyZoom(percent, recenter) {
  zoomPct = percent;

  $("previewImg").style.width =
    `${percent}%`;

  if (
    recenter &&
    currentSelectedRow
  ) {
    window.requestAnimationFrame(() => {
      centerPreviewOnBox(
        currentSelectedRow
      );
    });
  }
}


/* ==========================================================================
   LANCEMENT
   ========================================================================== */

init();