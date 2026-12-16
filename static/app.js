"use strict";


/* ==========================================================================
   ÉTAT GLOBAL
   ========================================================================== */

let sessionData = null;
let selectedFile = null;
let activeTab = "overview";
let pollTimer = null;

/* Menu d'accueil */
let savedAnalyses = [];
let selectedAnalysisId = null;

/* Tableau principal */
let visibleRows = [];
let selectedUid = null;
let currentSelectedRow = null;
let zoomPct = 100;

/* Bulletin */
let bulletinVisibleRows = [];
let selectedBulletinUid = null;
let currentBulletinPage = null;
let bulletinZoomPct = 100;

/* Recherche globale */
let globalResults = [];
let globalActiveIndex = -1;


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
  return Math.min(
    maximum,
    Math.max(minimum, value)
  );
}


function addListener(
  elementId,
  eventName,
  handler
) {
  const element = $(elementId);

  if (!element) {
    console.error(
      `Élément HTML absent : #${elementId}`
    );
    return;
  }

  element.addEventListener(
    eventName,
    handler
  );
}


function showElement(id) {
  $(id)?.classList.remove("hidden");
}


function hideElement(id) {
  $(id)?.classList.add("hidden");
}


function scrollRowIntoView(
  selector,
  attributeName,
  uid
) {
  document
    .querySelectorAll(selector)
    .forEach((row) => {
      const selected =
        row.dataset[attributeName] === uid;

      row.classList.toggle(
        "selected",
        selected
      );

      if (selected) {
        row.scrollIntoView({
          block: "nearest",
          inline: "nearest",
          behavior: "auto",
        });
      }
    });
}


function formatAnalysisOption(analysis) {
  const cycle =
    analysis.full_cycle ||
    "Cycle inconnu";

  const filename =
    analysis.filename ||
    "PDF sans nom";

  return `AIRAC ${cycle} — ${filename}`;
}


/* ==========================================================================
   ÉCRANS SCINDÉS REDIMENSIONNABLES
   ========================================================================== */

const mainSplitConfig = {
  containerId: "panel-split",
  resizerId: "splitResizer",
  cssVariable: "--left-pane-width",
  storageKey: "ivao-airac-main-split",
  defaultPercent: 59,
  minimumPercent: 30,
  maximumPercent: 75,
  keyboardStep: 2,
  currentPercent: 59,
  dragging: false,
  pointerId: null,

  recenter: () => {
    if (currentSelectedRow) {
      centerMainPreview(
        currentSelectedRow
      );
    }
  },
};


const bulletinSplitConfig = {
  containerId: "bulletinSplit",
  resizerId: "bulletinResizer",
  cssVariable: "--bulletin-left-pane-width",
  storageKey: "ivao-airac-bulletin-split",
  defaultPercent: 58,
  minimumPercent: 30,
  maximumPercent: 75,
  keyboardStep: 2,
  currentPercent: 58,
  dragging: false,
  pointerId: null,

  recenter: () => {
    if (currentBulletinPage) {
      centerBulletinPreview(
        currentBulletinPage
      );
    }
  },
};


function getSavedSplit(config) {
  try {
    const value = Number.parseFloat(
      window.localStorage.getItem(
        config.storageKey
      )
    );

    if (Number.isFinite(value)) {
      return clamp(
        value,
        config.minimumPercent,
        config.maximumPercent
      );
    }
  } catch (error) {
    console.warn(
      "Impossible de lire la disposition enregistrée.",
      error
    );
  }

  return config.defaultPercent;
}


function saveSplit(config) {
  try {
    window.localStorage.setItem(
      config.storageKey,
      String(config.currentPercent)
    );
  } catch (error) {
    console.warn(
      "Impossible d'enregistrer la disposition.",
      error
    );
  }
}


function applySplit(
  config,
  percent,
  save = false,
  recenter = false
) {
  const container = $(config.containerId);
  const resizer = $(config.resizerId);

  if (!container || !resizer) {
    return;
  }

  config.currentPercent = clamp(
    percent,
    config.minimumPercent,
    config.maximumPercent
  );

  container.style.setProperty(
    config.cssVariable,
    `${config.currentPercent}%`
  );

  resizer.setAttribute(
    "aria-valuenow",
    String(
      Math.round(config.currentPercent)
    )
  );

  if (save) {
    saveSplit(config);
  }

  if (recenter) {
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        config.recenter();
      });
    });
  }
}


function getPointerSplitPercent(
  config,
  clientX
) {
  const container = $(config.containerId);

  if (!container) {
    return config.currentPercent;
  }

  const rectangle =
    container.getBoundingClientRect();

  if (!rectangle.width) {
    return config.currentPercent;
  }

  const relativePosition =
    clientX - rectangle.left;

  return clamp(
    (
      relativePosition /
      rectangle.width
    ) * 100,
    config.minimumPercent,
    config.maximumPercent
  );
}


function focusResizer(config) {
  const resizer = $(config.resizerId);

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


function stopResize(
  config,
  pointerId = null
) {
  if (!config.dragging) {
    return;
  }

  const resizer = $(config.resizerId);

  config.dragging = false;
  config.pointerId = null;

  document.body.classList.remove(
    "split-resizing"
  );

  if (resizer) {
    resizer.classList.remove(
      "is-dragging"
    );

    if (
      pointerId !== null
      && typeof resizer.hasPointerCapture
        === "function"
      && resizer.hasPointerCapture(pointerId)
    ) {
      try {
        resizer.releasePointerCapture(
          pointerId
        );
      } catch (error) {
        /* Le navigateur a peut-être déjà libéré le pointeur. */
      }
    }
  }

  applySplit(
    config,
    config.currentPercent,
    true,
    true
  );
}


function setupResizableSplit(config) {
  const container = $(config.containerId);
  const resizer = $(config.resizerId);

  if (!container || !resizer) {
    console.error(
      "Écran scindé incomplet :",
      config
    );
    return;
  }

  applySplit(
    config,
    getSavedSplit(config)
  );

  resizer.addEventListener(
    "pointerdown",
    (event) => {
      if (event.button !== 0) {
        return;
      }

      event.preventDefault();
      focusResizer(config);

      config.dragging = true;
      config.pointerId = event.pointerId;

      document.body.classList.add(
        "split-resizing"
      );

      resizer.classList.add(
        "is-dragging"
      );

      try {
        resizer.setPointerCapture(
          event.pointerId
        );
      } catch (error) {
        /* La capture du pointeur n'est pas obligatoire. */
      }

      applySplit(
        config,
        getPointerSplitPercent(
          config,
          event.clientX
        )
      );
    }
  );

  resizer.addEventListener(
    "pointermove",
    (event) => {
      if (
        !config.dragging
        || event.pointerId !== config.pointerId
      ) {
        return;
      }

      event.preventDefault();

      applySplit(
        config,
        getPointerSplitPercent(
          config,
          event.clientX
        )
      );
    }
  );

  resizer.addEventListener(
    "pointerup",
    (event) => {
      if (
        event.pointerId !== config.pointerId
      ) {
        return;
      }

      event.preventDefault();
      stopResize(config, event.pointerId);
      focusResizer(config);
    }
  );

  resizer.addEventListener(
    "pointercancel",
    (event) => {
      stopResize(config, event.pointerId);
    }
  );

  resizer.addEventListener(
    "lostpointercapture",
    () => {
      if (config.dragging) {
        stopResize(config, config.pointerId);
      }
    }
  );

  resizer.addEventListener(
    "click",
    () => {
      focusResizer(config);
    }
  );

  resizer.addEventListener(
    "dblclick",
    (event) => {
      event.preventDefault();

      applySplit(
        config,
        config.defaultPercent,
        true,
        true
      );
    }
  );

  resizer.addEventListener(
    "keydown",
    (event) => {
      let targetPercent =
        config.currentPercent;

      switch (event.key) {
        case "ArrowLeft":
          targetPercent -= config.keyboardStep;
          break;

        case "ArrowRight":
          targetPercent += config.keyboardStep;
          break;

        case "Home":
          targetPercent = config.minimumPercent;
          break;

        case "End":
          targetPercent = config.maximumPercent;
          break;

        case "Enter":
        case " ":
          targetPercent = config.defaultPercent;
          break;

        default:
          return;
      }

      event.preventDefault();
      event.stopPropagation();

      applySplit(
        config,
        targetPercent,
        true,
        true
      );
    }
  );
}


/* ==========================================================================
   BADGES
   ========================================================================== */

function badgeHtml(label) {
  const safeLabel = String(label ?? "");

  const classes = {
    Important: "b-imp",
    "À vérifier": "b-verif",
    Routine: "b-rout",
    Pagination: "b-pag",
    "Supprimée (NIL)": "b-nil",
    Nouvelle: "b-new",
    Carte: "b-new",
    "Tableau DATA": "b-data",
    "Texte AD 2": "b-txt",
    FIXs: "b-cat",
    "VOR / NDB": "b-cat",
    Airways: "b-cat",
    "Zones P / R / D": "b-cat",
    "Espaces ATS": "b-cat",
    Autres: "b-pag",
    Auto: "b-auto",
    Manuel: "b-man",
  };

  let cssClass =
    classes[safeLabel] || "b-pag";

  if (safeLabel.includes("Ajout")) {
    cssClass = "b-add";
  } else if (safeLabel.includes("Suppression")) {
    cssClass = "b-del";
  }

  return `
    <span class="badge ${cssClass}">
      ${esc(safeLabel)}
    </span>
  `;
}


/* ==========================================================================
   INITIALISATION
   ========================================================================== */

async function init() {
  setupStartupEvents();
  setupUploadEvents();
  setupWorkspaceEvents();
  setupBulletinEvents();
  setupGlobalSearch();

  setupResizableSplit(mainSplitConfig);
  setupResizableSplit(bulletinSplitConfig);

  window.addEventListener(
    "resize",
    () => {
      applySplit(
        mainSplitConfig,
        mainSplitConfig.currentPercent,
        false,
        true
      );

      applySplit(
        bulletinSplitConfig,
        bulletinSplitConfig.currentPercent,
        false,
        true
      );
    }
  );

  showStartView();

  try {
    const response = await fetch("/api/status");
    const status = await response.json();

    if (status.running) {
      showStartStatus(
        status.progress,
        status.message
      );

      startPolling(false, false);
    } else {
      await refreshAnalyses(
        status.current_analysis_id
      );
    }
  } catch (error) {
    console.error(error);
    showStartError(
      "Impossible de charger le menu de démarrage. "
      + "Vérifie que le serveur local fonctionne."
    );
  }
}


/* ==========================================================================
   MENU DE DÉMARRAGE
   ========================================================================== */

function setupStartupEvents() {
  addListener(
    "refreshAnalysesBtn",
    "click",
    () => refreshAnalyses()
  );

  addListener(
    "savedAnalysisSelect",
    "change",
    updateSelectedAnalysis
  );

  addListener(
    "openAnalysisBtn",
    "click",
    openSelectedAnalysis
  );

  addListener(
    "reanalyzeSavedBtn",
    "click",
    reanalyzeSelectedAnalysis
  );

  addListener(
    "resetTrackingBtn",
    "click",
    resetSelectedAnalysisTracking
  );

  addListener(
    "deleteAnalysisBtn",
    "click",
    deleteSelectedAnalysis
  );

  addListener(
    "shutdownAppBtn",
    "click",
    shutdownApplication
  );
}


function formatAnalysisOption(analysis) {
  return (
    `AIRAC ${
      analysis.full_cycle || "Cycle inconnu"
    } — ${
      analysis.filename || "PDF sans nom"
    }`
  );
}


async function refreshAnalyses(
  preferredAnalysisId = null
) {
  const select = $("savedAnalysisSelect");

  if (!select) {
    console.error(
      "Liste des analyses sauvegardées absente."
    );
    return;
  }

  select.disabled = true;
  clearStartError();

  try {
    const response = await fetch("/api/analyses");

    if (!response.ok) {
      const body = await response
        .json()
        .catch(() => ({}));

      throw new Error(
        body.detail ||
        "Impossible de charger les analyses."
      );
    }

    const data = await response.json();

    savedAnalyses =
      Array.isArray(data.analyses)
        ? data.analyses
        : [];

    const previousSelection =
      preferredAnalysisId
      || select.value
      || selectedAnalysisId;

    select.innerHTML = "";

    if (!savedAnalyses.length) {
      const option =
        document.createElement("option");

      option.value = "";
      option.textContent =
        "Aucune analyse sauvegardée";

      select.appendChild(option);
      select.disabled = true;
      selectedAnalysisId = null;

      updateSelectedAnalysis();
      return;
    }

    for (const analysis of savedAnalyses) {
      const option =
        document.createElement("option");

      option.value =
        analysis.analysis_id;

      option.textContent =
        formatAnalysisOption(analysis);

      select.appendChild(option);
    }

    const preferredExists =
      savedAnalyses.some(
        (analysis) =>
          analysis.analysis_id ===
          previousSelection
      );

    select.value =
      preferredExists
        ? previousSelection
        : savedAnalyses[0].analysis_id;

    select.disabled = false;
    selectedAnalysisId =
      select.value || null;

    updateSelectedAnalysis();
  } catch (error) {
    console.error(error);

    savedAnalyses = [];
    selectedAnalysisId = null;

    select.innerHTML = "";

    const option =
      document.createElement("option");

    option.value = "";
    option.textContent =
      "Erreur de chargement des analyses";

    select.appendChild(option);
    select.disabled = true;

    updateSelectedAnalysis();
    showStartError(error.message);
  }
}


function getSelectedAnalysis() {
  const select =
    $("savedAnalysisSelect");

  if (!select || !select.value) {
    return null;
  }

  return (
    savedAnalyses.find(
      (analysis) =>
        analysis.analysis_id ===
        select.value
    ) || null
  );
}


function updateSelectedAnalysis() {
  const select =
    $("savedAnalysisSelect");

  if (!select) {
    return;
  }

  selectedAnalysisId =
    select.value || null;

  const analysis =
    getSelectedAnalysis();

  if (!analysis) {
    $("savedAnalysisDetails")
      .textContent =
        "Sélectionne une analyse sauvegardée pour la reprendre.";

    $("openAnalysisBtn").disabled = true;
    $("reanalyzeSavedBtn").disabled = true;
    $("resetTrackingBtn").disabled = true;
    $("deleteAnalysisBtn").disabled = true;

    return;
  }

  const hasPdf =
    Boolean(analysis.pdf_exists);

  const processing =
    analysis.status === "processing";

  const canOpen =
    hasPdf
    && !processing
    && analysis.status !== "error";

  $("openAnalysisBtn").disabled =
    !canOpen;

  $("reanalyzeSavedBtn").disabled =
    !hasPdf || processing;

  $("resetTrackingBtn").disabled =
    !canOpen;

  $("deleteAnalysisBtn").disabled =
    processing;

  const label =
    formatAnalysisOption(analysis);

  if (!hasPdf) {
    $("savedAnalysisDetails")
      .textContent =
        `${label} — PDF source introuvable.`;
    return;
  }

  if (processing) {
    $("savedAnalysisDetails")
      .textContent =
        `${label} — traitement en cours.`;
    return;
  }

  if (analysis.status === "error") {
    $("savedAnalysisDetails")
      .textContent =
        `${label} — analyse interrompue. Tu peux réanalyser le PDF.`;
    return;
  }

  $("savedAnalysisDetails")
    .textContent =
      `${label} — analyse et PDF sauvegardés localement.`;
}


async function openSelectedAnalysis() {
  const analysis =
    getSelectedAnalysis();

  if (!analysis) {
    return;
  }

  if (!analysis.pdf_exists) {
    showStartError(
      "Le PDF source de cette analyse est introuvable."
    );
    return;
  }

  clearStartError();
  setStartupButtonsDisabled(true);

  try {
    const response = await fetch(
      `/api/analyses/${
        encodeURIComponent(
          analysis.analysis_id
        )
      }/open`,
      {
        method: "POST",
      }
    );

    if (!response.ok) {
      const body = await response
        .json()
        .catch(() => ({}));

      throw new Error(
        body.detail ||
        "Impossible d'ouvrir cette analyse."
      );
    }

    await loadCurrentSession();
    showWorkspaceView();
  } catch (error) {
    console.error(error);

    setStartupButtonsDisabled(false);
    showStartError(error.message);
  }
}


async function deleteSelectedAnalysis() {
  const analysis =
    getSelectedAnalysis();

  if (!analysis) {
    return;
  }

  const confirmed =
    window.confirm(
      `Supprimer définitivement « ${
        formatAnalysisOption(analysis)
      } » ainsi que son PDF source ?`
    );

  if (!confirmed) {
    return;
  }

  clearStartError();
  setStartupButtonsDisabled(true);

  try {
    const response = await fetch(
      `/api/analyses/${
        encodeURIComponent(
          analysis.analysis_id
        )
      }`,
      {
        method: "DELETE",
      }
    );

    if (!response.ok) {
      const body = await response
        .json()
        .catch(() => ({}));

      throw new Error(
        body.detail ||
        "Impossible de supprimer cette analyse."
      );
    }

    selectedAnalysisId = null;

    await refreshAnalyses();

    $("savedAnalysisDetails")
      .textContent =
        "L'analyse et son PDF source ont été supprimés.";
  } catch (error) {
    console.error(error);
    showStartError(error.message);
  } finally {
    setStartupButtonsDisabled(false);
    updateSelectedAnalysis();
  }
}


async function reanalyzeSelectedAnalysis() {
  const analysis =
    getSelectedAnalysis();

  if (!analysis) {
    return;
  }

  const confirmed =
    window.confirm(
      `Réanalyser « ${
        formatAnalysisOption(analysis)
      } » ?\n\nLes coches et exclusions manuelles actuelles seront remplacées.`
    );

  if (!confirmed) {
    return;
  }

  const formData = new FormData();

  formData.append(
    "use_ai",
    $("useAiCheckbox").checked
      ? "true"
      : "false"
  );

  startSavedAnalysisJob(
    `/api/analyses/${
      encodeURIComponent(
        analysis.analysis_id
      )
    }/reanalyze`,
    formData,
    "Nouvelle analyse du PDF..."
  );
}


async function resetSelectedAnalysisTracking() {
  const analysis =
    getSelectedAnalysis();

  if (!analysis) {
    return;
  }

  const confirmed =
    window.confirm(
      `Réinitialiser le suivi de « ${
        formatAnalysisOption(analysis)
      } » ?\n\nToutes les coches et exclusions manuelles seront annulées. Les exclusions automatiques seront recalculées. L’IA utilisera le cache disponible.`
    );

  if (!confirmed) {
    return;
  }

  const formData = new FormData();

  formData.append(
    "use_ai",
    $("useAiCheckbox").checked
      ? "true"
      : "false"
  );

  startSavedAnalysisJob(
    `/api/analyses/${
      encodeURIComponent(
        analysis.analysis_id
      )
    }/reset-tracking`,
    formData,
    "Réinitialisation du suivi..."
  );
}


async function startSavedAnalysisJob(
  url,
  formData,
  message
) {
  if (!getSelectedAnalysis()) {
    return;
  }

  clearStartError();
  setStartupButtonsDisabled(true);

  showStartStatus(
    2,
    message
  );

  try {
    const response = await fetch(
      url,
      {
        method: "POST",
        body: formData,
      }
    );

    if (!response.ok) {
      const body = await response
        .json()
        .catch(() => ({}));

      throw new Error(
        body.detail ||
        "Impossible de lancer cette opération."
      );
    }

    startPolling(false, true);
  } catch (error) {
    console.error(error);

    setStartupButtonsDisabled(false);
    showStartError(error.message);
  }
}


async function shutdownApplication() {
  const confirmed =
    window.confirm(
      "Arrêter le serveur local ? Le navigateur restera ouvert, mais l’application cessera de fonctionner."
    );

  if (!confirmed) {
    return;
  }

  try {
    await fetch(
      "/api/shutdown",
      {
        method: "POST",
      }
    );
  } catch (error) {
    /*
     * Le serveur peut s'arrêter avant que le navigateur
     * ne reçoive sa réponse.
     */
  }

  $("startStatusCard")
    .classList.remove("hidden");

  $("progressBox")
    .classList.add("hidden");

  $("errorBanner")
    .classList.remove("hidden");

  $("errorBanner").textContent =
    "Arrêt du serveur demandé. Tu peux fermer cet onglet. Pour relancer l’application, démarre web_app.py depuis VS Code.";
}


/* ==========================================================================
   PROGRESSION
   ========================================================================== */

function showStartView() {
  closeGlobalSearch();

  $("startView")
    .classList.remove("hidden");

  $("workspaceView")
    .classList.add("hidden");

  $("globalSearchWrap")
    ?.classList.add("hidden");

  $("newPdfBtn")
    .classList.add("hidden");

  clearStartStatus();
}


function showWorkspaceView() {
  $("startView")
    .classList.add("hidden");

  $("workspaceView")
    .classList.remove("hidden");

  $("globalSearchWrap")
    ?.classList.remove("hidden");

  $("newPdfBtn")
    .classList.remove("hidden");

  $("progressBox")
    .classList.add("hidden");

  applySplit(
    mainSplitConfig,
    mainSplitConfig.currentPercent
  );

  applySplit(
    bulletinSplitConfig,
    bulletinSplitConfig.currentPercent
  );
}


function showStartStatus(
  percentage,
  message
) {
  $("startStatusCard")
    .classList.remove("hidden");

  $("progressBox")
    .classList.remove("hidden");

  $("progressFill").style.width =
    `${clamp(percentage, 0, 100)}%`;

  $("progressMsg").textContent =
    message;
}


function clearStartStatus() {
  $("progressBox")
    ?.classList.add("hidden");

  $("startStatusCard")
    ?.classList.add("hidden");
}


function showStartError(message) {
  $("startStatusCard")
    .classList.remove("hidden");

  $("errorBanner").textContent =
    message;

  $("errorBanner")
    .classList.remove("hidden");
}


function clearStartError() {
  $("errorBanner")
    ?.classList.add("hidden");

  $("errorBanner")
    ?.textContent = "";
}


function setStartupButtonsDisabled(disabled) {
  const ids = [
    "refreshAnalysesBtn",
    "openAnalysisBtn",
    "reanalyzeSavedBtn",
    "resetTrackingBtn",
    "deleteAnalysisBtn",
    "startBtn",
    "clearSelectedPdfBtn",
    "shutdownAppBtn",
  ];

  for (const id of ids) {
    const element = $(id);

    if (element) {
      element.disabled = disabled;
    }
  }
}


function startPolling(
  inWorkspace = false,
  openWorkspaceOnSuccess = true
) {
  clearInterval(pollTimer);

  pollTimer = window.setInterval(
    async () => {
      try {
        const response = await fetch(
          "/api/status"
        );

        const status =
          await response.json();

        if (inWorkspace) {
          $("liveBannerMsg").textContent =
            `${status.message} (${status.progress}%)`;
        } else {
          showStartStatus(
            status.progress,
            status.message
          );
        }

        if (status.running) {
          return;
        }

        clearInterval(pollTimer);

        $("retryAiBtn").disabled =
          false;

        setStartupButtonsDisabled(
          false
        );

        await refreshAnalyses(
          status.analysis_id
        );

        if (status.error) {
          if (inWorkspace) {
            showError(status.error);
          } else {
            showStartError(status.error);
          }

          return;
        }

        if (
          openWorkspaceOnSuccess
          && status.has_session
        ) {
          await loadCurrentSession();
          showWorkspaceView();
        } else {
          showStartView();
        }
      } catch (error) {
        clearInterval(pollTimer);

        console.error(error);

        setStartupButtonsDisabled(
          false
        );

        if (inWorkspace) {
          showError(error.message);
        } else {
          showStartError(error.message);
        }
      }
    },
    800
  );
}


/* ==========================================================================
   CHARGEMENT D'UNE SESSION ACTIVE
   ========================================================================== */

async function loadCurrentSession() {
  const response = await fetch(
    "/api/session"
  );

  if (!response.ok) {
    const body = await response.text();

    throw new Error(
      `Impossible de charger la session : ${body}`
    );
  }

  sessionData =
    await response.json();

  sessionData.items =
    sessionData.items || [];

  sessionData.bulletin_events =
    sessionData.bulletin_events || [];

  sessionData.bulletin_pages =
    sessionData.bulletin_pages || [];

  closeGlobalSearch();

  activeTab = "overview";

  refreshCounters();
  renderOverview();
  renderBulletinInventory();
  switchTab("overview");
}


/* ==========================================================================
   COMPTEURS ET VUE D’ENSEMBLE
   ========================================================================== */

function refreshCounters() {
  const metadata =
    sessionData.meta || {};

  const kpis =
    sessionData.kpis || {};

  $("cycleBadge").textContent =
    `AIRAC ${
      metadata.full_cycle || "—"
    } • ${metadata.eff_date || ""}`;

  $("cycleBadge").classList.remove(
    "hidden"
  );

  $("tabEnrouteCount").textContent =
    kpis.enroute_total || 0;

  $("tabAirportsCount").textContent =
    kpis.airports_total || 0;

  $("tabMilitaryCount").textContent =
    kpis.military_total || 0;

  $("tabCheckedCount").textContent =
    kpis.checked_total || 0;

  $("tabExcludedCount").textContent =
    kpis.excluded_total || 0;

  $("bulletinOverviewCount")
    .textContent =
      sessionData.bulletin_pages.length;

  const failed =
    kpis.ai_failed || 0;

  $("failedCount").textContent =
    failed;

  $("retryAiBtn").classList.toggle(
    "hidden",
    failed === 0
  );
}


function renderOverview() {
  const metadata =
    sessionData.meta || {};

  const kpis =
    sessionData.kpis || {};

  const airportSummary =
    sessionData.ad_summary || [];

  const enrouteSummary =
    sessionData.enroute_summary || [];

  const activeTotal =
    (kpis.enroute_total || 0)
    + (kpis.airports_total || 0)
    + (kpis.military_total || 0);

  const indicators = [
    [
      "Cycle AIRAC",
      metadata.full_cycle || "—",
      `Entrée en vigueur : ${
        metadata.eff_date || "—"
      }`,
    ],
    [
      "Volume PDF",
      `${kpis.total_pages || 0} p.`,
      `${
        kpis.bulletin_pages_total ||
        sessionData.bulletin_pages.length
      } page(s) de bulletin`,
    ],
    [
      "En-Route",
      kpis.enroute_total || 0,
      `${
        kpis.enroute_important || 0
      } important(s)`,
    ],
    [
      "Aéroports civils",
      kpis.airports_total || 0,
      `${
        kpis.airports_count || 0
      } terrain(s)`,
    ],
    [
      "Militaire",
      kpis.military_total || 0,
      `${
        kpis.military_airports_count || 0
      } base(s)`,
    ],
    [
      "Relevées ✓",
      kpis.checked_total || 0,
      `sur ${activeTotal} active(s)`,
    ],
  ];

  $("kpiGrid").innerHTML =
    indicators
      .map(
        ([label, value, subtitle]) => `
          <div class="kpi-card">
            <div class="kpi-label">
              ${esc(label)}
            </div>

            <div class="kpi-val">
              ${esc(value)}
            </div>

            <div class="kpi-sub">
              ${esc(subtitle)}
            </div>
          </div>
        `
      )
      .join("");

  $("adSummaryBody").innerHTML =
    airportSummary.length
      ? airportSummary
          .map(
            (airport) => `
              <tr>
                <td>
                  <span
                    class="ad-link"
                    data-oaci="${esc(
                      airport.oaci
                    )}"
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
            <td
              colspan="8"
              class="empty-table-message"
            >
              Aucun changement civil.
            </td>
          </tr>
        `;

  $("enrouteSummaryBody").innerHTML =
    enrouteSummary.length
      ? enrouteSummary
          .map(
            (category) => `
              <tr>
                <td>
                  <span
                    class="ad-link"
                    data-category="${esc(
                      category.category
                    )}"
                  >
                    ${esc(category.category)}
                  </span>
                </td>

                <td>${category.total}</td>
                <td>${category.important}</td>
              </tr>
            `
          )
          .join("")
      : `
          <tr>
            <td
              colspan="3"
              class="empty-table-message"
            >
              Aucun changement En-Route.
            </td>
          </tr>
        `;

  document
    .querySelectorAll(
      "#adSummaryBody [data-oaci]"
    )
    .forEach((element) => {
      element.addEventListener(
        "click",
        () => {
          closeGlobalSearch();
          switchTab("airports");

          $("groupFilter").value =
            element.dataset.oaci;

          renderMainTable();
        }
      );
    });

  document
    .querySelectorAll(
      "#enrouteSummaryBody [data-category]"
    )
    .forEach((element) => {
      element.addEventListener(
        "click",
        () => {
          closeGlobalSearch();
          switchTab("enroute");

          $("groupFilter").value =
            element.dataset.category;

          renderMainTable();
        }
      );
    });
}


/* ==========================================================================
   BULLETIN
   ========================================================================== */

function setupBulletinEvents() {
  addListener(
    "bulletinSearchInput",
    "input",
    renderBulletinInventory
  );

  addListener(
    "bulletinZoomInBtn",
    "click",
    () => {
      applyBulletinZoom(
        Math.min(
          240,
          bulletinZoomPct + 20
        ),
        false
      );
    }
  );

  addListener(
    "bulletinZoomOutBtn",
    "click",
    () => {
      applyBulletinZoom(
        Math.max(
          50,
          bulletinZoomPct - 20
        ),
        false
      );
    }
  );

  addListener(
    "bulletinZoomFitBtn",
    "click",
    () => {
      applyBulletinZoom(
        100,
        true
      );
    }
  );
}


function renderBulletinInventory() {
  if (!sessionData) {
    return;
  }

  const query =
    $("bulletinSearchInput")
      .value
      .trim()
      .toLowerCase();

  bulletinVisibleRows =
    sessionData.bulletin_pages.filter(
      (page) => {
        if (!query) {
          return true;
        }

        return (
          page.search_text || ""
        ).includes(query);
      }
    );

  $("bulletinVisibleCount")
    .textContent =
      `${bulletinVisibleRows.length} page(s)`;

  if (!bulletinVisibleRows.length) {
    $("bulletinTableBody")
      .innerHTML = `
        <tr>
          <td
            colspan="6"
            class="empty-table-message"
          >
            Aucune page du bulletin ne correspond à la recherche.
          </td>
        </tr>
      `;

    return;
  }

  $("bulletinTableBody")
    .innerHTML =
      bulletinVisibleRows
        .map(
          (page) => `
            <tr
              data-bulletin-uid="${page.uid}"
              class="${
                page.uid === selectedBulletinUid
                  ? "selected"
                  : ""
              }"
            >
              <td class="page-cell">
                <strong>
                  ${esc(page.page_label)}
                </strong>
              </td>

              <td>${page.total_entries}</td>
              <td>${page.replacements}</td>
              <td>${page.new_pages}</td>
              <td>${page.deletions}</td>
              <td>${esc(page.content_label)}</td>
            </tr>
          `
        )
        .join("");

  $("bulletinTableBody")
    .querySelectorAll(
      "tr[data-bulletin-uid]"
    )
    .forEach((tableRow) => {
      tableRow.addEventListener(
        "click",
        () => {
          const page =
            bulletinVisibleRows.find(
              (candidate) =>
                candidate.uid ===
                tableRow.dataset.bulletinUid
            );

          if (page) {
            selectBulletinPage(page);
          }
        }
      );
    });
}


function selectBulletinPage(page) {
  selectedBulletinUid = page.uid;
  currentBulletinPage = page;

  scrollRowIntoView(
    "#bulletinTableBody tr[data-bulletin-uid]",
    "bulletinUid",
    page.uid
  );

  $("bulletinPreviewTitle")
    .textContent =
      `${page.page_label} — ${
        page.total_entries
      } ligne(s)`;

  $("bulletinPreviewDetail")
    .classList.remove("hidden");

  $("bulletinPreviewDetail")
    .innerHTML = `
      <div>
        <strong>Contenu :</strong>
        ${esc(page.content_label)}
      </div>

      <div>
        <strong>Remplacements :</strong>
        ${page.replacements}
        &nbsp; | &nbsp;
        <strong>Nouvelles :</strong>
        ${page.new_pages}
        &nbsp; | &nbsp;
        <strong>Suppressions :</strong>
        ${page.deletions}
      </div>
    `;

  const image =
    $("bulletinPreviewImg");

  image.onload = () => {
    centerBulletinPreview(page);
  };

  /* Bulletin affiché sans cadre ni fond mauve. */
  image.src =
    `/api/page/${
      sessionData.session_id
    }/${
      page.pdf_page_num
    }`;

  image.style.width =
    `${bulletinZoomPct}%`;

  image.classList.remove("hidden");

  $("bulletinPreviewPlaceholder")
    .classList.add("hidden");
}


function centerBulletinPreview(page) {
  const canvas =
    $("bulletinPreviewCanvas");

  const image =
    $("bulletinPreviewImg");

  if (
    !page?.bbox ||
    !image.offsetHeight
  ) {
    canvas.scrollTo({
      top: 0,
      behavior: "auto",
    });

    return;
  }

  const pageHeight =
    page.page_h || 842;

  const middleY =
    (
      page.bbox[1] +
      page.bbox[3]
    ) / 2;

  const ratio =
    clamp(
      middleY / pageHeight,
      0,
      1
    );

  const target = Math.max(
    0,
    image.offsetHeight * ratio -
      canvas.clientHeight / 2 +
      16
  );

  canvas.scrollTo({
    top: target,
    behavior: "auto",
  });
}


function applyBulletinZoom(
  percentage,
  recenter
) {
  bulletinZoomPct = percentage;

  $("bulletinPreviewImg")
    .style.width =
      `${percentage}%`;

  if (
    recenter &&
    currentBulletinPage
  ) {
    window.requestAnimationFrame(
      () => {
        centerBulletinPreview(
          currentBulletinPage
        );
      }
    );
  }
}


/* ==========================================================================
   RECHERCHE GLOBALE
   ========================================================================== */

function setupGlobalSearch() {
  const input =
    $("globalSearchInput");

  const clearButton =
    $("globalSearchClear");

  if (!input || !clearButton) {
    console.error(
      "Barre de recherche globale absente."
    );

    return;
  }

  input.addEventListener(
    "focus",
    openGlobalSearchPanel
  );

  input.addEventListener(
    "input",
    renderGlobalSearch
  );

  input.addEventListener(
    "keydown",
    handleGlobalSearchKeydown
  );

  clearButton.addEventListener(
    "click",
    () => {
      input.value = "";

      openGlobalSearchPanel();
      renderGlobalSearch();

      input.focus();
    }
  );

  $("globalSearchBackdrop")
    ?.addEventListener(
      "click",
      closeGlobalSearch
    );

  document.addEventListener(
    "pointerdown",
    (event) => {
      const panel =
        $("globalSearchPanel");

      const wrap =
        $("globalSearchWrap");

      if (
        !panel
        || !wrap
        || panel.classList.contains("hidden")
      ) {
        return;
      }

      if (
        !panel.contains(event.target)
        && !wrap.contains(event.target)
      ) {
        closeGlobalSearch();
      }
    }
  );
}


function openGlobalSearchPanel() {
  if (!sessionData) {
    return;
  }

  $("globalSearchBackdrop")
    ?.classList.remove("hidden");

  $("globalSearchPanel")
    ?.classList.remove("hidden");

  $("globalSearchHint")
    ?.classList.remove("hidden");

  renderGlobalSearch();
}


function closeGlobalSearch() {
  $("globalSearchPanel")
    ?.classList.add("hidden");

  $("globalSearchBackdrop")
    ?.classList.add("hidden");

  $("globalSearchHint")
    ?.classList.add("hidden");

  globalResults = [];
  globalActiveIndex = -1;
}


function getSearchableItemFields(item) {
  return {
    oaci: item.oaci || "",
    reference: item.ref_aip || "",
    airportName: item.ad_name || "",
    category: item.category || "",
    chapter: item.chapitre || "",
    page: item.page_label || "",
    action: item.action || "",
    nature: item.nature || "",
    importance: item.importance || "",
    summary: item.summary || "",
    raw: item.extrait_brut || "",
    excludeReason:
      item.exclude_reason || "",
  };
}


function recordMatchesTokens(
  fields,
  tokens
) {
  const values = Array.isArray(fields)
    ? fields
    : Object.values(fields);

  const normalizedValues =
    values.map(normalizeSearchText);

  const compactValues =
    values.map(compactSearchText);

  return tokens.every((token) => {
    const compactToken =
      compactSearchText(token);

    return (
      normalizedValues.some(
        (value) =>
          value.includes(token)
      )
      || (
        compactToken.length >= 2
        && compactValues.some(
          (value) =>
            value.includes(compactToken)
        )
      )
    );
  });
}


function getRecordMatch(
  fields,
  tokens
) {
  const values = Array.isArray(fields)
    ? fields
    : Object.values(fields);

  /* Niveau exact */
  if (
    recordMatchesTokens(
      values,
      tokens
    )
  ) {
    return {
      tier: 0,
      matchedPrefix: "",
    };
  }

  /*
   * Les niveaux de repli ne concernent que les requêtes OACI
   * complètes, par exemple LFPG.
   */
  const oaciToken =
    tokens.find(
      (token) =>
        /^LF[A-Z]{2}$/i.test(
          compactSearchText(token)
        )
    );

  if (!oaciToken) {
    return null;
  }

  const compactOaci =
    compactSearchText(oaciToken);

  const otherTokens =
    tokens.filter(
      (token) =>
        token !== oaciToken
    );

  if (
    !recordMatchesTokens(
      values,
      otherTokens
    )
  ) {
    return null;
  }

  /*
   * Pour un OACI approximatif, ne tester que les références,
   * l'OACI, le nom du terrain et le chapitre.
   * On évite ainsi que les champs longs d'observations rendent
   * presque tous les résultats pertinents.
   */
  let identityFields;

  if (!Array.isArray(fields)) {
    identityFields = [
      fields.oaci || "",
      fields.reference || "",
      fields.airportName || "",
      fields.chapter || "",
    ];
  } else {
    identityFields = fields;
  }

  const compactIdentityFields =
    identityFields.map(
      compactSearchText
    );

  /* Exemple LFPG -> LFP */
  const nearPrefix =
    compactOaci.slice(0, 3);

  if (
    nearPrefix.length === 3
    && compactIdentityFields.some(
      (value) =>
        value.includes(nearPrefix)
    )
  ) {
    return {
      tier: 1,
      matchedPrefix: nearPrefix,
    };
  }

  /* Exemple LFPG -> LF */
  const broadPrefix =
    compactOaci.slice(0, 2);

  if (
    broadPrefix.length === 2
    && compactIdentityFields.some(
      (value) =>
        value.includes(broadPrefix)
    )
  ) {
    return {
      tier: 2,
      matchedPrefix: broadPrefix,
    };
  }

  return null;
}


function getProximityScore(
  value,
  query
) {
  const compactValue =
    compactSearchText(value);

  const compactQuery =
    compactSearchText(query);

  if (
    !compactValue
    || !compactQuery
  ) {
    return 0;
  }

  if (compactValue === compactQuery) {
    return 100;
  }

  if (
    compactValue.includes(
      compactQuery
    )
  ) {
    return 85;
  }

  if (
    compactQuery.includes(compactValue)
    && compactValue.length >= 3
  ) {
    return 65;
  }

  if (
    compactQuery.length >= 4
    && compactValue.includes(
      compactQuery.slice(0, 3)
    )
  ) {
    return 55;
  }

  if (
    compactQuery.length >= 3
    && compactValue.includes(
      compactQuery.slice(0, 2)
    )
  ) {
    return 25;
  }

  return 0;
}


function getItemDestination(item) {
  if (item.excluded) {
    return "excluded";
  }

  if (item.scope === "enroute") {
    return "enroute";
  }

  if (item.scope === "airport") {
    return "airports";
  }

  if (item.scope === "military") {
    return "military";
  }

  return "enroute";
}


function getDestinationLabel(destination) {
  const labels = {
    enroute: "En-Route",
    airports: "Aéroports",
    military: "Militaire",
    excluded: "Écartés",
    overview: "Vue d’ensemble",
  };

  return labels[destination] || "Cycle";
}


function getItemScopeLabel(item) {
  if (item.scope === "airport") {
    return (
      `Aéroport civil ${item.oaci || ""}`
    ).trim();
  }

  if (item.scope === "military") {
    return (
      `Militaire ${item.oaci || ""}`
    ).trim();
  }

  if (item.scope === "enroute") {
    return (
      `En-Route ${item.category || ""}`
    ).trim();
  }

  return "Modification";
}


function getItemPriority(
  item,
  fields,
  query,
  tier
) {
  const tierBase = {
    0: 3000,
    1: 2000,
    2: 1000,
  }[tier] || 0;

  const scores = [
    getProximityScore(
      fields.oaci,
      query
    ) * 2,

    getProximityScore(
      fields.reference,
      query
    ) * 1.6,

    getProximityScore(
      fields.airportName,
      query
    ),

    getProximityScore(
      fields.summary,
      query
    ) * 0.55,

    getProximityScore(
      fields.raw,
      query
    ) * 0.25,
  ];

  let priority =
    tierBase
    + Math.max(...scores);

  if (
    compactSearchText(fields.oaci)
    === compactSearchText(query)
  ) {
    priority += 120;
  }

  if (
    compactSearchText(fields.reference)
      .includes(
        compactSearchText(query)
      )
  ) {
    priority += 60;
  }

  if (
    item.importance === "Important"
    && !item.excluded
  ) {
    priority += 8;
  }

  if (item.checked) {
    priority += 4;
  }

  if (item.excluded) {
    priority -= 20;
  }

  if (item.scope === "military") {
    priority -= 5;
  }

  return priority;
}


function getBulletinPriority(
  page,
  query,
  tier
) {
  const tierBase = {
    0: 2400,
    1: 1500,
    2: 600,
  }[tier] || 0;

  const references =
    Array.isArray(page.references)
      ? page.references
      : [];

  const referenceScore = Math.max(
    0,
    ...references.map(
      (reference) =>
        getProximityScore(
          reference,
          query
        )
    )
  );

  return (
    tierBase
    + referenceScore * 1.4
  );
}


function buildGlobalResults(query) {
  const tokens =
    getQueryTokens(query);

  if (!tokens.length) {
    return {
      results: [],
      totalItems: 0,
      totalBulletin: 0,
      tier: null,
      matchedPrefix: "",
    };
  }

  const itemCandidates = [];

  for (const item of sessionData.items) {
    const fields =
      getSearchableItemFields(item);

    const match =
      getRecordMatch(
        fields,
        tokens
      );

    if (!match) {
      continue;
    }

    const destination =
      getItemDestination(item);

    itemCandidates.push({
      type: "item",
      uid: item.uid,
      item,
      fields,
      title:
        item.ref_aip
        || item.category
        || "Modification",
      detail:
        item.summary
        || item.extrait_brut
        || "",
      scopeLabel:
        getItemScopeLabel(item),
      category: item.category,
      importance: item.importance,
      checked: Boolean(item.checked),
      excluded: Boolean(item.excluded),
      pageLabel: item.page_label,
      destination,
      destinationLabel:
        getDestinationLabel(destination),
      tier: match.tier,
      matchedPrefix:
        match.matchedPrefix,
      priority: getItemPriority(
        item,
        fields,
        query,
        match.tier
      ),
    });
  }

  const bulletinCandidates = [];

  for (
    const page
    of sessionData.bulletin_pages
  ) {
    const references =
      Array.isArray(page.references)
        ? page.references
        : [];

    const fields = [
      page.page_label || "",
      page.content_label || "",
      references.join(" "),
    ];

    const match =
      getRecordMatch(
        fields,
        tokens
      );

    if (!match) {
      continue;
    }

    bulletinCandidates.push({
      type: "bulletin",
      uid: page.uid,
      page,
      title:
        page.page_label
        || `Bulletin p.${page.bulletin_page}`,
      detail:
        `${page.total_entries || 0} ligne(s) — ${
          page.content_label || "Bulletin"
        }`,
      scopeLabel: "Bulletin AIRAC",
      category: page.content_label,
      pageLabel:
        page.page_label
        || `Bulletin p.${page.bulletin_page}`,
      destination: "overview",
      destinationLabel:
        "Vue d’ensemble",
      tier: match.tier,
      matchedPrefix:
        match.matchedPrefix,
      priority: getBulletinPriority(
        page,
        query,
        match.tier
      ),
    });
  }

  const candidates = [
    ...itemCandidates,
    ...bulletinCandidates,
  ];

  if (!candidates.length) {
    return {
      results: [],
      totalItems: 0,
      totalBulletin: 0,
      tier: null,
      matchedPrefix: "",
    };
  }

  /*
   * N'affiche que le meilleur niveau trouvé :
   * 1. LFPG exact ;
   * 2. si aucun résultat, LFP ;
   * 3. si aucun résultat, LF.
   */
  const bestTier = Math.min(
    ...candidates.map(
      (result) => result.tier
    )
  );

  const results =
    candidates
      .filter(
        (result) =>
          result.tier === bestTier
      )
      .sort((a, b) => {
        if (
          b.priority !== a.priority
        ) {
          return b.priority - a.priority;
        }

        if (a.type !== b.type) {
          return a.type === "item"
            ? -1
            : 1;
        }

        return a.title.localeCompare(
          b.title,
          "fr",
          {
            sensitivity: "base",
          }
        );
      });

  return {
    results,

    totalItems:
      results.filter(
        (result) =>
          result.type === "item"
      ).length,

    totalBulletin:
      results.filter(
        (result) =>
          result.type === "bulletin"
      ).length,

    tier: bestTier,

    matchedPrefix:
      results[0]?.matchedPrefix || "",
  };
}


function getGlobalSection(result) {
  if (result.type === "bulletin") {
    return "Pages du bulletin AIRAC";
  }

  if (result.excluded) {
    return "Modifications écartées";
  }

  if (result.checked) {
    return "Modifications déjà relevées";
  }

  if (
    result.item?.scope === "military"
  ) {
    return "Modifications militaires (SO)";
  }

  return "Modifications actives";
}


function getMatchDescription(
  tier,
  matchedPrefix
) {
  if (tier === 1) {
    return (
      "Aucune correspondance exacte — "
      + `résultats proches (${matchedPrefix})`
    );
  }

  if (tier === 2) {
    return (
      "Aucune correspondance plus proche — "
      + `résultats élargis (${matchedPrefix})`
    );
  }

  return "Correspondances exactes";
}


function renderGlobalSearch() {
  if (!sessionData) {
    return;
  }

  const query =
    $("globalSearchInput")
      .value
      .trim();

  $("globalSearchClear")
    .classList.toggle(
      "hidden",
      !query
    );

  if (!query) {
    globalResults = [];
    globalActiveIndex = -1;

    $("globalSearchCount")
      .textContent = "0 résultat";

    $("globalSearchSubtitle")
      .textContent =
        "Modifications extraites et pages du bulletin";

    $("globalSearchResults")
      .innerHTML = `
        <div class="global-search-empty">
          Saisis une référence, un code OACI,
          une carte, une fréquence, un point
          ou un mot-clé.
        </div>
      `;

    return;
  }

  if (
    compactSearchText(query).length < 2
  ) {
    globalResults = [];
    globalActiveIndex = -1;

    $("globalSearchCount")
      .textContent = "0 résultat";

    $("globalSearchSubtitle")
      .textContent =
        "Saisis au moins deux caractères";

    $("globalSearchResults")
      .innerHTML = `
        <div class="global-search-empty">
          Saisis au moins deux caractères
          pour lancer la recherche.
        </div>
      `;

    return;
  }

  const search =
    buildGlobalResults(query);

  globalResults = search.results;

  globalActiveIndex =
    globalResults.length
      ? 0
      : -1;

  const displayed =
    globalResults.slice(0, 24);

  $("globalSearchCount")
    .textContent =
      globalResults.length > 24
        ? `24 affichés sur ${globalResults.length}`
        : `${globalResults.length} résultat${
            globalResults.length === 1
              ? ""
              : "s"
          }`;

  $("globalSearchSubtitle")
    .textContent =
      `${search.totalItems} modification(s) • `
      + `${search.totalBulletin} page(s) du bulletin • `
      + getMatchDescription(
          search.tier,
          search.matchedPrefix
        );

  if (!globalResults.length) {
    $("globalSearchResults")
      .innerHTML = `
        <div class="global-search-empty">
          Aucun résultat pour « ${esc(query)} ».
        </div>
      `;

    return;
  }

  const queryWords =
    search.tier > 0
      && search.matchedPrefix
      ? [
          search.matchedPrefix,
          ...getQueryTokens(query).filter(
            (token) =>
              !/^LF[A-Z]{2}$/i.test(
                compactSearchText(token)
              )
          ),
        ]
      : getQueryTokens(query);

  let previousSection = "";
  let html = "";

  displayed.forEach(
    (result, index) => {
      const section =
        getGlobalSection(result);

      if (section !== previousSection) {
        previousSection = section;

        html += `
          <div class="global-result-group">
            ${esc(section)}
          </div>
        `;
      }

      const badges = [];

      if (result.importance) {
        badges.push(
          badgeHtml(result.importance)
        );
      }

      if (result.checked) {
        badges.push(
          `<span class="badge global-badge-checked">Relevée</span>`
        );
      }

      if (result.excluded) {
        badges.push(
          `<span class="badge global-badge-excluded">Écartée</span>`
        );
      }

      if (result.type === "bulletin") {
        badges.push(
          `<span class="badge global-badge-bulletin">Bulletin</span>`
        );
      }

      html += `
        <button
          type="button"
          class="global-result-item ${
            index === globalActiveIndex
              ? "active"
              : ""
          }"
          role="option"
          aria-selected="${
            index === globalActiveIndex
          }"
          data-global-index="${index}"
        >
          <span class="global-result-main">
            <span class="global-result-topline">
              ${badges.join("")}

              <span class="global-result-title">
                ${highlightSearchMatches(
                  result.title,
                  queryWords
                )}
              </span>
            </span>

            <span class="global-result-detail">
              ${highlightSearchMatches(
                result.detail,
                queryWords
              )}
            </span>

            <span class="global-result-meta">
              <span>
                ${esc(result.scopeLabel)}
              </span>

              <span>•</span>

              <span>
                ${esc(result.pageLabel)}
              </span>
            </span>
          </span>

          <span class="global-result-destination">
            ${esc(result.destinationLabel)}
          </span>
        </button>
      `;
    }
  );

  $("globalSearchResults")
    .innerHTML = html;

  $("globalSearchResults")
    .querySelectorAll(
      "[data-global-index]"
    )
    .forEach((element) => {
      element.addEventListener(
        "pointerdown",
        (event) => {
          event.preventDefault();
        }
      );

      element.addEventListener(
        "click",
        () => {
          openGlobalResult(
            Number(
              element.dataset.globalIndex
            )
          );
        }
      );
    });

  focusActiveGlobalResult();
}


function focusActiveGlobalResult() {
  const activeElement =
    $("globalSearchResults")
      ?.querySelector(
        ".global-result-item.active"
      );

  activeElement?.scrollIntoView({
    block: "nearest",
    behavior: "auto",
  });
}


function handleGlobalSearchKeydown(event) {
  if (event.key === "Escape") {
    event.preventDefault();
    closeGlobalSearch();
    return;
  }

  if (!globalResults.length) {
    return;
  }

  if (event.key === "ArrowDown") {
    event.preventDefault();

    globalActiveIndex =
      (
        globalActiveIndex + 1
      ) % globalResults.length;

    renderGlobalSearch();
    return;
  }

  if (event.key === "ArrowUp") {
    event.preventDefault();

    globalActiveIndex =
      (
        globalActiveIndex - 1
        + globalResults.length
      ) % globalResults.length;

    renderGlobalSearch();
    return;
  }

  if (event.key === "Enter") {
    event.preventDefault();

    const index =
      globalActiveIndex >= 0
        ? globalActiveIndex
        : 0;

    openGlobalResult(index);
  }
}


function openGlobalResult(index) {
  const result =
    globalResults[index];

  if (!result) {
    return;
  }

  closeGlobalSearch();

  if (result.type === "bulletin") {
    switchTab("overview");

    $("bulletinSearchInput")
      .value = "";

    renderBulletinInventory();

    selectBulletinPage(
      result.page
    );

    return;
  }

  const item = result.item;
  const destination =
    result.destination;

  switchTab(destination);

  $("groupFilter").value = "";
  $("subFilter").value = "";
  $("impFilter").value = "";
  $("searchInput").value = "";

  if (
    [
      "enroute",
      "airports",
      "military",
    ].includes(destination)
  ) {
    $("hideCheckedCheck")
      .checked = false;
  }

  renderMainTable();

  const currentItem =
    sessionData.items.find(
      (candidate) =>
        candidate.uid === item.uid
    );

  if (currentItem) {
    selectMainRow(currentItem);
  }
}


/* ==========================================================================
   NAVIGATION AU CLAVIER
   ========================================================================== */

function handleKeyboardNavigation(event) {
  const focusedElement =
    document.activeElement;

  if (
    focusedElement ===
      $("splitResizer")
    || focusedElement ===
      $("bulletinResizer")
    || focusedElement ===
      $("globalSearchInput")
  ) {
    return;
  }

  if (
    [
      "INPUT",
      "SELECT",
      "TEXTAREA",
      "BUTTON",
    ].includes(
      focusedElement?.tagName
    )
  ) {
    return;
  }

  if (
    event.key !== "ArrowUp"
    && event.key !== "ArrowDown"
  ) {
    return;
  }

  const rows =
    activeTab === "overview"
      ? bulletinVisibleRows
      : visibleRows;

  const selectedId =
    activeTab === "overview"
      ? selectedBulletinUid
      : selectedUid;

  if (!rows.length) {
    return;
  }

  event.preventDefault();

  let index =
    rows.findIndex(
      (row) =>
        row.uid === selectedId
    );

  if (index < 0) {
    index = 0;
  } else if (
    event.key === "ArrowDown"
  ) {
    index = Math.min(
      rows.length - 1,
      index + 1
    );
  } else {
    index = Math.max(
      0,
      index - 1
    );
  }

  if (activeTab === "overview") {
    selectBulletinPage(
      rows[index]
    );
  } else {
    selectMainRow(
      rows[index]
    );
  }
}


/* ==========================================================================
   DÉMARRAGE
   ========================================================================== */

init().catch((error) => {
  console.error(
    "Erreur d’initialisation :",
    error
  );

  showError(
    `Erreur d’initialisation : ${error.message}`
  );
});