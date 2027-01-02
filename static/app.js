"use strict";


/* ==========================================================================
   ÉTAT GLOBAL
   ========================================================================== */

let sessionData = null;
let selectedFile = null;
let activeTab = "overview";
let pollTimer = null;

/* Menu d'accueil — catalogue des analyses sauvegardées */
let catalogData = { analyses: [] };
let selectedAnalysisId = null;

/* Volumes eAIP (France métropolitaine + outre-mer) */
let volumesData = [];
let defaultVolumeId = "france";
let selectedVolumeId = "france";
let baseVolumeId = "france";
let catalogVolumeFilter = "all";

/* Base de référence (cycle précédent) */
let baseStatus = null;
let baseStatusVolumeId = null;

/* Comparaison avant/après (vue côte à côte + plein écran) */
let compareState = null;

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
let searchLimit = 24;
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


/* --------------------------------------------------------------------------
   SÉLECTION DE TEXTE
   Le contenu des lignes et de l'aperçu doit pouvoir être sélectionné puis
   copié (coordonnées, fréquences, références…) sans que l'interface réagisse :
   sans ces garde-fous, le clic qui termine une sélection rechargerait
   l'aperçu, et les raccourcis d'une lettre (x, v, e…) agiraient pendant la
   copie.
   -------------------------------------------------------------------------- */

function hasActiveTextSelection() {
  const selection = window.getSelection?.();

  if (
    !selection ||
    selection.isCollapsed ||
    !selection.rangeCount
  ) {
    return false;
  }

  return String(selection).trim().length > 0;
}


function selectionInsideElement(element) {
  if (!element || !hasActiveTextSelection()) {
    return false;
  }

  const anchor =
    window.getSelection().anchorNode;

  if (!anchor) {
    return false;
  }

  /* Ancre sur un nœud texte : on remonte à son élément porteur. */
  const anchorElement =
    anchor.nodeType === 1
      ? anchor
      : anchor.parentElement;

  return Boolean(
    anchorElement &&
    element.contains(anchorElement)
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


function scrollRowIntoView(
  selector,
  attributeName,
  uid
) {
  const rows = document.querySelectorAll(
    selector
  );

  rows.forEach((row) => {
    const isSelected =
      row.dataset[attributeName] === uid;

    row.classList.toggle(
      "selected",
      isSelected
    );

    if (isSelected) {
      row.scrollIntoView({
        block: "nearest",
        inline: "nearest",
        behavior: "auto",
      });
    }
  });
}


/* ==========================================================================
   NORMALISATION DE LA RECHERCHE
   ========================================================================== */

function isActionableTag(tag) {
  return (
    !!tag &&
    tag !== "Administratif / Éditorial" &&
    tag !== "À vérifier"
  );
}

function normalizeSearchText(value) {
  return String(value ?? "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[’']/g, " ")
    .replace(/[^a-z0-9.-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}


function compactSearchText(value) {
  return normalizeSearchText(value).replace(
    /[^a-z0-9.-]+/g,
    ""
  );
}


function highlightSearchMatches(
  value,
  queryWords
) {
  let output = esc(value);

  for (const word of queryWords) {
    if (!word || word.length < 2) {
      continue;
    }

    const escapedWord = word.replace(
      /[.*+?^${}()|[\]\\]/g,
      "\\$&"
    );

    const pattern = new RegExp(
      `(${escapedWord})`,
      "gi"
    );

    output = output.replace(
      pattern,
      '<span class="global-result-highlight">$1</span>'
    );
  }

  return output;
}


/* ==========================================================================
   SCORING DE PROXIMITÉ — OPTION 1
   ========================================================================== */

/**
 * Calcule un score de proximité entre la requête et une valeur.
 *
 * Niveaux :
 * 100 : correspondance exacte complète
 * 85  : requête contenue dans la valeur
 * 65  : valeur significative contenue dans la requête
 * 55  : préfixe proche (ex. LFP pour LFPG)
 * 25  : préfixe large (ex. LF pour LFPG)
 * 20  : correspondance courte (recherche courte comme LF)
 */
function getProximityScore(
  rawValue,
  query
) {
  const normalizedValue =
    normalizeSearchText(rawValue);

  const normalizedQuery =
    normalizeSearchText(query);

  const compactValue =
    compactSearchText(rawValue);

  const compactQuery =
    compactSearchText(query);

  if (
    !normalizedValue ||
    !normalizedQuery ||
    !compactValue ||
    !compactQuery
  ) {
    return 0;
  }

  if (
    normalizedValue === normalizedQuery ||
    compactValue === compactQuery
  ) {
    return 100;
  }

  if (compactValue.includes(compactQuery)) {
    return 85;
  }

  if (
    compactQuery.includes(compactValue) &&
    compactValue.length >= 3
  ) {
    return 65;
  }

  if (compactQuery.length >= 4) {
    const nearPrefix = compactQuery.slice(
      0,
      compactQuery.length - 1
    );

    if (
      nearPrefix.length >= 3 &&
      compactValue.includes(nearPrefix)
    ) {
      return 55;
    }
  }

  if (compactQuery.length >= 3) {
    const widePrefix = compactQuery.slice(
      0,
      2
    );

    if (
      widePrefix.length === 2 &&
      compactValue.includes(widePrefix)
    ) {
      return 25;
    }
  }

  if (
    compactQuery.length <= 3 &&
    compactValue.includes(compactQuery)
  ) {
    return 20;
  }

  return 0;
}


/**
 * Calcule le meilleur score parmi plusieurs champs.
 */
function getBestProximityScore(
  values,
  query
) {
  let bestScore = 0;

  for (const value of values || []) {
    bestScore = Math.max(
      bestScore,
      getProximityScore(value, query)
    );
  }

  return bestScore;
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
  cssVariable:
    "--bulletin-left-pane-width",
  storageKey:
    "ivao-airac-bulletin-split",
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
    const storedValue =
      window.localStorage.getItem(
        config.storageKey
      );

    const parsedValue =
      Number.parseFloat(storedValue);

    if (Number.isFinite(parsedValue)) {
      return clamp(
        parsedValue,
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
      "Impossible d’enregistrer la disposition.",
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
      Math.round(
        config.currentPercent
      )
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

  return clamp(
    (
      (
        clientX -
        rectangle.left
      ) /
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
      pointerId !== null &&
      typeof resizer.hasPointerCapture ===
        "function" &&
      resizer.hasPointerCapture(pointerId)
    ) {
      try {
        resizer.releasePointerCapture(
          pointerId
        );
      } catch (error) {
        /* Le pointeur peut déjà avoir été libéré. */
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
      config.pointerId =
        event.pointerId;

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
        /* La capture n’est pas obligatoire. */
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
        !config.dragging ||
        event.pointerId !==
          config.pointerId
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
        event.pointerId !==
        config.pointerId
      ) {
        return;
      }

      event.preventDefault();

      stopResize(
        config,
        event.pointerId
      );

      focusResizer(config);
    }
  );

  resizer.addEventListener(
    "pointercancel",
    (event) => {
      stopResize(
        config,
        event.pointerId
      );
    }
  );

  resizer.addEventListener(
    "lostpointercapture",
    () => {
      if (config.dragging) {
        stopResize(
          config,
          config.pointerId
        );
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
          targetPercent -=
            config.keyboardStep;
          break;

        case "ArrowRight":
          targetPercent +=
            config.keyboardStep;
          break;

        case "Home":
          targetPercent =
            config.minimumPercent;
          break;

        case "End":
          targetPercent =
            config.maximumPercent;
          break;

        case "Enter":
        case " ":
          targetPercent =
            config.defaultPercent;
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
  const safeLabel =
    String(label ?? "");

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

  if (
    safeLabel.includes("Ajout")
  ) {
    cssClass = "b-add";
  } else if (
    safeLabel.includes("Suppression")
  ) {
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

/* ------------------------------------------------------------------ */
/* Détection de nouvelle version (bannière, alimentée par /api/status) */
/* ------------------------------------------------------------------ */

function maybeShowUpdateBanner(status) {
  const update = status && status.update;
  if (!update || !update.update_available || !update.release_url) {
    return;
  }
  const banner = document.getElementById("updateBanner");
  if (!banner || banner.hidden === false) {
    return;
  }
  document.getElementById("updateBannerText").textContent =
    "Nouvelle version " + update.latest_version + " disponible.";
  document.getElementById("updateBannerLink").href = update.release_url;
  banner.hidden = false;
  const closeBtn = document.getElementById("updateBannerClose");
  if (closeBtn && !closeBtn.dataset.wired) {
    closeBtn.dataset.wired = "1";
    closeBtn.addEventListener("click", () => {
      banner.hidden = true;
    });
  }
}

function initSplashScreen() {
  /* Écran de lancement : fondu du logo (~1,5 s au total), clic pour
     passer immédiatement. Retiré du DOM après le fondu sortant. */
  const splash = document.getElementById("splashScreen");
  if (!splash) {
    return;
  }
  let dismissed = false;
  const dismissSplash = () => {
    if (dismissed) {
      return;
    }
    dismissed = true;
    splash.classList.add("is-hidden");
    window.setTimeout(() => splash.remove(), 480);
  };
  let reduceMotion = false;
  try {
    reduceMotion =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch (error) {
    reduceMotion = false;
  }
  window.setTimeout(dismissSplash, reduceMotion ? 250 : 1500);
  splash.addEventListener("click", dismissSplash);
}

async function checkForUpdate() {
  try {
    const response = await fetch("/api/status");
    if (!response.ok) {
      return;
    }
    const status = await response.json();
    maybeShowUpdateBanner(status);
    /* Le serveur vérifie GitHub en arrière-plan au premier appel :
       un second passage quelques secondes plus tard récupère le résultat. */
    if (
      status.update &&
      !status.update.update_available &&
      !checkForUpdate._retried
    ) {
      checkForUpdate._retried = true;
      setTimeout(checkForUpdate, 6000);
    }
  } catch (error) {
    /* Réseau indisponible : on ignore silencieusement. */
  }
}

async function init() {
  initSplashScreen();
  setupHomeEvents();
  setupBaseEvents();
  setupMergeEvents();
  setupAuroraEvents();
  setupSettingsPanel();
  setupShortcutsPanel();

  await loadSearchLimitPref();
  await loadShortcutPrefs();
  setupCompareEvents();
  setupWorkspaceEvents();
  setupBulletinEvents();
  setupGlobalSearch();
  setupTagEvents();

  setupResizableSplit(
    mainSplitConfig
  );

  setupResizableSplit(
    bulletinSplitConfig
  );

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

  try {
    /* Toujours démarrer sur le menu d'accueil :
       aucun chargement automatique de la dernière session. */
    await loadVolumes();
    await refreshCatalog();
    await refreshBaseStatus();
    showHomeView();

    const response = await fetch(
      "/api/status"
    );

    const status =
      await response.json();

    if (status.running) {
      startPolling();
    }

    checkForUpdate();
  } catch (error) {
    console.error(error);

    showError(
      "Impossible de contacter le serveur local."
    );
  }
}


/* ==========================================================================
   IMPORT DU PDF
   ========================================================================== */

function setupHomeEvents() {
  const dropZone = $("dropZone");
  const fileInput = $("fileInput");

  if (!dropZone || !fileInput) {
    console.error(
      "Zone d’import absente."
    );
    return;
  }

  dropZone.addEventListener(
    "click",
    () => fileInput.click()
  );

  dropZone.addEventListener(
    "dragover",
    (event) => {
      event.preventDefault();

      dropZone.classList.add(
        "dragover"
      );
    }
  );

  dropZone.addEventListener(
    "dragleave",
    () => {
      dropZone.classList.remove(
        "dragover"
      );
    }
  );

  dropZone.addEventListener(
    "drop",
    (event) => {
      event.preventDefault();

      dropZone.classList.remove(
        "dragover"
      );

      if (
        event.dataTransfer.files[0]
      ) {
        setSelectedFile(
          event.dataTransfer.files[0]
        );
      }
    }
  );

  fileInput.addEventListener(
    "change",
    () => {
      if (fileInput.files[0]) {
        setSelectedFile(
          fileInput.files[0]
        );
      }

      /* Permet de re-sélectionner un fichier
         sans relancer l'application. */
      fileInput.value = "";
    }
  );

  addListener(
    "removeFileBtn",
    "click",
    clearSelectedFile
  );

  addListener(
    "startBtn",
    "click",
    uploadAndAnalyze
  );

  addListener(
    "refreshCatalogBtn",
    "click",
    refreshCatalog
  );

  const volumeFilter = $("catalogVolumeFilter");

  if (volumeFilter) {
    volumeFilter.addEventListener(
      "change",
      () => {
        catalogVolumeFilter =
          volumeFilter.value || "all";
        renderCatalogList();
      }
    );
  }

  addListener(
    "openAnalysisBtn",
    "click",
    openSelectedAnalysis
  );

  addListener(
    "reanalyzeBtn",
    "click",
    reanalyzeSelectedAnalysis
  );

  addListener(
    "resetTrackingBtn",
    "click",
    resetSelectedTracking
  );

  addListener(
    "deleteAnalysisBtn",
    "click",
    deleteSelectedAnalysis
  );

  addListener(
    "homeBtn",
    "click",
    async () => {
      await refreshCatalog();
      showHomeView();
    }
  );

  addListener(
    "retryAiBtn",
    "click",
    retryFailedAi
  );
}


function setSelectedFile(file) {
  if (
    !file.name
      .toLowerCase()
      .endsWith(".pdf")
  ) {
    showError(
      "Merci de sélectionner un fichier PDF."
    );
    return;
  }

  hideError();

  selectedFile = file;

  const sizeMb = (
    file.size /
    (1024 * 1024)
  ).toFixed(1);

  $("dropLabel").innerHTML = `
    <strong>${esc(file.name)}</strong>
    <br />
    <span>
      ${sizeMb} Mo — prêt à analyser
    </span>
  `;

  $("removeFileBtn").classList.remove(
    "hidden"
  );

  $("startBtn").disabled = false;
}


function clearSelectedFile() {
  selectedFile = null;

  $("fileInput").value = "";

  $("dropLabel").innerHTML = `
    Glisse-dépose ton PDF ici

    <br />

    <span>
      ou clique pour parcourir ton Mac
    </span>
  `;

  $("removeFileBtn").classList.add(
    "hidden"
  );

  $("startBtn").disabled = true;

  hideError();
}


async function uploadAndAnalyze() {
  if (!selectedFile) {
    return;
  }

  hideError();

  closeGlobalSearch();

  $("startBtn").disabled = true;

  $("progressBox").classList.remove(
    "hidden"
  );

  $("progressFill").style.width =
    "3%";

  $("progressMsg").textContent =
    "Envoi du PDF vers le moteur local...";

  const formData = new FormData();

  formData.append(
    "file",
    selectedFile
  );

  formData.append(
    "use_ai",
    $("useAiCheckbox").checked
      ? "true"
      : "false"
  );

  formData.append("volume_id", selectedVolumeId);

  try {
    const response = await fetch(
      "/api/analyze",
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
          "Erreur pendant l’analyse."
      );
    }

    startPolling();
  } catch (error) {
    showError(error.message);

    $("startBtn").disabled = false;
  }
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
    $("retryAiBtn").disabled =
      false;
    return;
  }

  $("liveBanner").classList.remove(
    "hidden"
  );

  startPolling(true);
}


/* ==========================================================================
   SUIVI DU TRAITEMENT
   ========================================================================== */

function startPolling(
  inWorkspace = false,
  onDone = null,
  target = null
) {
  clearInterval(pollTimer);

  /* Échecs consécutifs tolérés : pendant un traitement lourd (import
     de base de plusieurs minutes), /api/status peut répondre
     lentement ou échouer par intermittence — le suivi ne doit pas
     s'arrêter (ni signaler d'erreur) au premier échec. */
  let pollFailures = 0;

  pollTimer = window.setInterval(
    async () => {
      try {
        const response = await fetch(
          "/api/status"
        );

        const status =
          await response.json();

        pollFailures = 0;

        if (inWorkspace) {
          $("liveBannerMsg").textContent =
            `${status.message} (${fmtPct(status.progress)}%)`;
        } else if (target === "settings") {
          setSettingsImportRunning(
            status.progress,
            status.message
          );
        } else {
          $("progressBox").classList.remove(
            "hidden"
          );

          $("progressFill").style.width =
            `${status.progress}%`;

          $("progressMsg").textContent =
            status.message;
        }

        if (!status.running) {
          clearInterval(pollTimer);

          if (target === "settings") {
            setSettingsImportDone(
              !status.error,
              status.error || status.message
            );
          }

          $("liveBanner").classList.add(
            "hidden"
          );

          $("retryAiBtn").disabled =
            false;

          if (status.error) {
            showError(status.error);

            $("startBtn").disabled =
              false;

            return;
          }

          if (onDone) {
            await onDone(status);
            return;
          }

          if (
            status.has_session
          ) {
            await loadSession();
            showWorkspaceView();
          }
        }
      } catch (error) {
        pollFailures += 1;

        if (pollFailures < 15) {
          return;
        }

        clearInterval(pollTimer);

        console.error(error);

        showError(
          `Erreur de chargement : ${error.message}`
        );
      }
    },
    800
  );
}


/* ==========================================================================
   PANNEAU PARAMÈTRES (menu de démarrage)
   ========================================================================== */

const SETTINGS_CLOSE_MS = 320;

const CONFIG_META = {
  militaires: {
    title: "Terrains militaires",
    summary: (count) =>
      `${count} aérodrome${count > 1 ? "s" : ""}`,
    count: (value) => {
      let total = 0;

      String(value || "")
        .split("\n")
        .forEach((line) => {
          const clean = line.split("#")[0].trim();

          if (clean) {
            total += (
              clean
                .toUpperCase()
                .match(/\b[A-Z]{4}\b/g) || []
            ).length;
          }
        });

      return total;
    },
  },
  chapitres: {
    title: "Chapitres exclus",
    summary: (count) =>
      `${count} règle${count > 1 ? "s" : ""}`,
    count: (value) =>
      String(value || "")
        .split("\n")
        .filter((line) => line.split("#")[0].trim())
        .length,
  },
  donnees: {
    title: "Motifs de données à exclure",
    summary: (count) =>
      `${count} règle${count > 1 ? "s" : ""}`,
    count: (value) =>
      String(value || "")
        .split("\n")
        .filter((line) => line.split("#")[0].trim())
        .length,
  },
  volumes: {
    title: "Volumes eAIP",
    summary: (count) =>
      `${count} volume${count > 1 ? "s" : ""}`,
    count: (value) => {
      try {
        const data = JSON.parse(value || "{}");
        return (data.volumes || []).length;
      } catch {
        return 0;
      }
    },
  },
};

let settingsCloseTimer = null;
let aiKeyState = null;


function openSettings() {
  clearTimeout(settingsCloseTimer);

  const panel = $("settingsPanel");
  const backdrop = $("settingsBackdrop");

  panel.classList.remove("hidden");
  backdrop.classList.remove("hidden");

  /* reflow : force la transition d'entrée par la droite */
  void panel.offsetWidth;

  panel.classList.add("open");
  backdrop.classList.add("open");

  refreshSettingsPanel();
}


function closeSettings() {
  const panel = $("settingsPanel");
  const backdrop = $("settingsBackdrop");

  if (panel.classList.contains("hidden")) {
    return;
  }

  /* Fermeture animée : le panneau glisse hors champ par la droite
     (miroir de l'ouverture), puis seulement il est masqué. */
  panel.classList.remove("open");
  backdrop.classList.remove("open");

  clearTimeout(settingsCloseTimer);

  settingsCloseTimer = window.setTimeout(() => {
    panel.classList.add("hidden");
    backdrop.classList.add("hidden");
  }, SETTINGS_CLOSE_MS);
}


function fmtPct(value) {
  const n = Number(value);

  if (!Number.isFinite(n)) {
    return "0";
  }

  const rounded = Math.round(n * 10) / 10;

  return Number.isInteger(rounded)
    ? String(rounded)
    : rounded.toFixed(1);
}


function setSettingsImportRunning(
  progress,
  message
) {
  $("settingsImportProgress").classList.remove(
    "hidden"
  );

  const icon = $("settingsImportIcon");

  icon.textContent = "⏳";
  icon.classList.remove(
    "is-done",
    "is-error"
  );
  icon.classList.add("is-running");

  $("settingsImportTitle").textContent =
    "Import de la base en cours…";

  const fill = $("settingsImportFill");

  fill.classList.remove(
    "is-done",
    "is-error"
  );
  fill.classList.add("is-running");
  fill.style.width = `${progress}%`;

  $("settingsImportPct").textContent =
    `${fmtPct(progress)} %`;

  $("settingsImportMsg").textContent =
    message || "";
}


function setSettingsImportPrep() {
  setSettingsImportRunning(
    0,
    "Envoi du PDF en cours…"
  );

  $("settingsImportTitle").textContent =
    "Préparation de l'import…";
}


function setSettingsImportDone(ok, message) {
  const icon = $("settingsImportIcon");

  icon.classList.remove("is-running");

  const fill = $("settingsImportFill");

  fill.classList.remove("is-running");

  if (ok) {
    icon.textContent = "✓";
    icon.classList.add("is-done");

    $("settingsImportTitle").textContent =
      "Import terminé";

    fill.classList.add("is-done");
    fill.style.width = "100%";

    $("settingsImportPct").textContent =
      "100 %";
  } else {
    icon.textContent = "✕";
    icon.classList.add("is-error");

    $("settingsImportTitle").textContent =
      "Import interrompu";

    fill.classList.add("is-error");
  }

  $("settingsImportMsg").textContent =
    message || "";

  /* Le bilan reste lisible quelques secondes, puis la zone se referme. */
  window.setTimeout(() => {
    $("settingsImportProgress").classList.add(
      "hidden"
    );

    fill.classList.remove(
      "is-done",
      "is-error"
    );
    fill.style.width = "0%";

    icon.classList.remove(
      "is-done",
      "is-error"
    );
    icon.textContent = "⏳";

    $("settingsImportTitle").textContent =
      "Préparation de l'import…";

    $("settingsImportPct").textContent = "0 %";

    $("settingsImportMsg").textContent = "";
  }, 8000);
}


async function refreshSettingsPanel() {
  for (const kind of Object.keys(CONFIG_META)) {
    try {
      const response = await fetch(
        `/api/settings/config/${kind}`
      );

      const data = await response
        .json()
        .catch(() => ({}));

      if (response.ok) {
        $(`${kind}Summary`).textContent =
          CONFIG_META[kind].summary(
            data.count || 0
          );
      }
    } catch (error) {
      console.error(error);
    }
  }

  await refreshAiKeyRow();
  await loadSearchLimitPref();
  refreshBaseStatus();
}


async function loadSearchLimitPref() {
  try {
    const response = await fetch("/api/settings");

    const prefs = await response
      .json()
      .catch(() => ({}));

    if (response.ok && prefs.search_limit) {
      searchLimit =
        Number(prefs.search_limit) || 24;

      $("searchLimitInput").value = searchLimit;
    }
  } catch (error) {
    console.error(error);
  }
}


async function openConfigEditor(kind) {
  const meta = CONFIG_META[kind];

  let data;

  try {
    const response = await fetch(
      `/api/settings/config/${kind}`
    );

    data = await response
      .json()
      .catch(() => ({}));

    if (!response.ok) {
      throw new Error(
        data.detail || `Erreur ${response.status}`
      );
    }
  } catch (error) {
    await showDialog({
      title: "Édition impossible",
      message:
        (error && error.message) ||
        "Erreur inattendue.",
    });

    return;
  }

  const updateDetail = (value) => {
    const detail = document.querySelector(
      "#dialogBackdrop .dialog-detail"
    );

    if (detail) {
      detail.textContent =
        `${meta.count(value)} entrée(s) détectée(s).`;
    }
  };

  const answer = await showDialog({
    title: `${meta.title} — ${data.filename}`,
    message: data.help || meta.title,
    textarea: {
      value: data.content || "",
      rows: 16,
      onInput: updateDetail,
    },
    detail: `${meta.summary(
      data.count || 0
    )} actuellement`,
    buttons: [
      {
        id: "ok",
        label: "Enregistrer",
        kind: "primary",
      },
      {
        id: "cancel",
        label: "Annuler",
        kind: "ghost-soft",
      },
    ],
  });

  if (answer.button !== "ok") {
    return;
  }

  try {
    const response = await fetch(
      `/api/settings/config/${kind}`,
      {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          content: answer.textarea || "",
        }),
      }
    );

    const result = await response
      .json()
      .catch(() => ({}));

    if (!response.ok) {
      throw new Error(
        result.detail || `Erreur ${response.status}`
      );
    }

    $(`${kind}Summary`).textContent =
      CONFIG_META[kind].summary(
        result.count || 0
      );

    if (kind === "volumes") {
      await loadVolumes();
      await refreshBaseStatus(baseVolumeId);
    }
  } catch (error) {
    await showDialog({
      title: "Enregistrement impossible",
      message:
        (error && error.message) ||
        "Erreur inattendue.",
    });
  }
}


async function refreshAiKeyRow() {
  try {
    const response = await fetch(
      "/api/settings/ai-key"
    );

    aiKeyState = await response
      .json()
      .catch(() => ({}));
  } catch (error) {
    console.error(error);
    aiKeyState = null;
  }

  const state = aiKeyState || {};

  const input = $("aiKeyInput");

  input.value = state.key || "";

  if (state.present) {
    input.classList.add("is-masked");

    $("aiKeyStatus").textContent =
      "● Clé configurée";

    $("aiKeyStatus").className =
      "settings-pill settings-pill-ok";
  } else {
    input.classList.remove("is-masked");

    $("aiKeyStatus").textContent = "○ absente";

    $("aiKeyStatus").className =
      "settings-pill settings-pill-warn";
  }

  $("aiKeyEditor").classList.add("hidden");

  $("aiKeyTestResult").classList.add("hidden");
}


function enterAiKeyEditMode() {
  const input = $("aiKeyInput");

  input.classList.remove("is-masked");

  $("aiKeyEditor").classList.remove("hidden");

  $("aiKeyTestResult").classList.add("hidden");
}


function exitAiKeyEditMode() {
  $("aiKeyEditor").classList.add("hidden");

  $("aiKeyTestResult").classList.add("hidden");

  const input = $("aiKeyInput");

  input.value =
    (aiKeyState && aiKeyState.key) || "";

  if (aiKeyState && aiKeyState.present) {
    input.classList.add("is-masked");
  }
}


function setupSettingsPanel() {
  $("settingsBtn").addEventListener(
    "click",
    openSettings
  );

  $("settingsCloseBtn").addEventListener(
    "click",
    closeSettings
  );

  $("settingsBackdrop").addEventListener(
    "click",
    closeSettings
  );

  document.addEventListener(
    "keydown",
    (event) => {
      if (
        event.key === "Escape" &&
        !$("settingsPanel").classList.contains(
          "hidden"
        )
      ) {
        closeSettings();
      }
    }
  );

  ["militaires", "chapitres", "donnees", "volumes"].forEach(
    (kind) => {
      const id =
        `edit${kind.charAt(0).toUpperCase()}` +
        `${kind.slice(1)}Btn`;

      $(id).addEventListener("click", () =>
        openConfigEditor(kind)
      );
    }
  );

  /* Une ligne floutée au repos ; un clic rend la clé lisible et
     modifiable directement (aucune étape « révéler »). */
  $("aiKeyInput").addEventListener(
    "focus",
    enterAiKeyEditMode
  );

  $("aiKeyInput").addEventListener(
    "keydown",
    (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        exitAiKeyEditMode();
        $("aiKeyInput").blur();
      }
    }
  );

  $("aiKeyCancelBtn").addEventListener(
    "click",
    () => {
      exitAiKeyEditMode();
      $("aiKeyInput").blur();
    }
  );

  $("aiKeyTestBtn").addEventListener(
    "click",
    async () => {
      const resultBox = $("aiKeyTestResult");

      resultBox.classList.remove("hidden");
      resultBox.textContent = "Test en cours…";
      resultBox.className = "settings-ai-result";

      try {
        const response = await fetch(
          "/api/settings/ai-key/test",
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              key: $("aiKeyInput").value.trim(),
            }),
          }
        );

        const result = await response
          .json()
          .catch(() => ({}));

        resultBox.textContent =
          result.detail ||
          (result.ok
            ? "Clé valide."
            : "Clé refusée.");

        resultBox.classList.add(
          result.ok
            ? "settings-ai-ok"
            : "settings-ai-ko"
        );

        if (result.ok) {
          $("aiKeyStatus").textContent =
            "● Clé vérifiée";

          $("aiKeyStatus").className =
            "settings-pill settings-pill-ok";
        } else {
          $("aiKeyStatus").textContent =
            "✕ Clé refusée";

          $("aiKeyStatus").className =
            "settings-pill settings-pill-warn";
        }
      } catch (error) {
        resultBox.textContent =
          `Test impossible : ${
            (error && error.message) ||
            "erreur réseau"
          }.`;

        resultBox.classList.add(
          "settings-ai-ko"
        );
      }
    }
  );

  $("aiKeySaveBtn").addEventListener(
    "click",
    async () => {
      try {
        const response = await fetch(
          "/api/settings/ai-key",
          {
            method: "PUT",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              key: $("aiKeyInput").value,
            }),
          }
        );

        const result = await response
          .json()
          .catch(() => ({}));

        if (!response.ok) {
          throw new Error(
            result.detail ||
              `Erreur ${response.status}`
          );
        }

        await refreshAiKeyRow();

        $("aiKeyInput").blur();
      } catch (error) {
        await showDialog({
          title: "Enregistrement impossible",
          message:
            (error && error.message) ||
            "Erreur inattendue.",
        });
      }
    }
  );

  $("searchLimitInput").addEventListener(
    "change",
    async () => {
      const value =
        Number($("searchLimitInput").value) || 24;

      try {
        const response = await fetch(
          "/api/settings",
          {
            method: "PUT",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              search_limit: value,
            }),
          }
        );

        const prefs = await response
          .json()
          .catch(() => ({}));

        if (!response.ok) {
          throw new Error(
            prefs.detail ||
              `Erreur ${response.status}`
          );
        }

        searchLimit =
          Number(prefs.search_limit) || value;

        $("searchLimitInput").value = searchLimit;

        if ($("globalSearchInput").value.trim()) {
          renderGlobalSearch();
        }
      } catch (error) {
        await showDialog({
          title: "Réglage impossible",
          message:
            (error && error.message) ||
            "Erreur inattendue.",
        });
      }
    }
  );
}


/* ==========================================================================
   AFFICHAGE DES VUES
   ========================================================================== */

function showHomeView() {
  closeGlobalSearch();

  $("homeView").classList.remove(
    "hidden"
  );

  $("workspaceView").classList.add(
    "hidden"
  );

  /* Menu d'accueil : la recherche globale reste
     disponible uniquement dans l'espace de travail. */
  $("globalSearchWrap").classList.add(
    "hidden"
  );

  document
    .querySelector(".topbar")
    .classList.add("no-search");

  $("cycleBadge").classList.add(
    "hidden"
  );

  $("volumeBadge").classList.add(
    "hidden"
  );

  $("retryAiBtn").classList.add(
    "hidden"
  );

  $("homeBtn").classList.add(
    "hidden"
  );

  $("settingsBtn").classList.remove(
    "hidden"
  );

  closeSettings();
}


function showWorkspaceView() {
  $("homeView").classList.add(
    "hidden"
  );

  $("workspaceView").classList.remove(
    "hidden"
  );

  $("globalSearchWrap").classList.remove(
    "hidden"
  );

  document
    .querySelector(".topbar")
    .classList.remove("no-search");

  $("homeBtn").classList.remove(
    "hidden"
  );

  $("settingsBtn").classList.add(
    "hidden"
  );

  $("progressBox").classList.add(
    "hidden"
  );

  updateVolumeLabels();

  applySplit(
    mainSplitConfig,
    mainSplitConfig.currentPercent
  );

  applySplit(
    bulletinSplitConfig,
    bulletinSplitConfig.currentPercent
  );
}


function showError(message) {
  $("errorBanner").textContent =
    message;

  $("errorBanner").classList.remove(
    "hidden"
  );
}


function hideError() {
  $("errorBanner").classList.add(
    "hidden"
  );
}


/* ==========================================================================
   CHARGEMENT DE LA SESSION
   ========================================================================== */

async function loadSession() {
  const response = await fetch(
    "/api/session"
  );

  if (!response.ok) {
    const body = await response.text();

    throw new Error(
      `Session inaccessible : ${body}`
    );
  }

  sessionData =
    await response.json();

  sessionData.items =
    sessionData.items || [];

  sessionData.bulletin_events =
    sessionData.bulletin_events ||
    [];

  sessionData.bulletin_pages =
    sessionData.bulletin_pages ||
    [];

  closeGlobalSearch();

  /* Le champ cycle reflète TOUJOURS l'analyse ouverte : on le vide pour
     ne jamais garder la valeur saisie sur une analyse précédente — le
     remplissage dans refreshMergeCard remet ensuite le cycle courant,
     et le placeholder « ex. 13/2026 » guide le format si on l'efface. */
  $("mergeCycleInput").value = "";

  updateVolumeLabels();
  refreshBaseStatus(getSessionVolumeId());

  refreshCounters();
  renderOverview();
  renderBulletinInventory();
  switchTab(activeTab);
  refreshMergeCard();
}


/* ==========================================================================
   VOLUMES eAIP — REGISTRE, SÉLECTEUR ET FILTRES
   ========================================================================== */

function getVolumeById(volumeId) {
  return (
    (volumesData || []).find(
      (volume) => volume.id === volumeId
    ) || null
  );
}

function getSessionVolumeId() {
  if (!sessionData) {
    return "france";
  }

  return (
    sessionData.volume_id ||
    (sessionData.meta || {}).volume_id ||
    "france"
  );
}

function getSessionVolume() {
  return (
    getVolumeById(getSessionVolumeId()) || {
      id: getSessionVolumeId(),
      label:
        sessionData?.volume_label ||
        (sessionData?.meta || {}).volume_label ||
        "France métropolitaine",
      short_label:
        sessionData?.volume_short_label ||
        (sessionData?.meta || {})
          .volume_short_label ||
        "France",
    }
  );
}

function getEntryVolumeId(entry) {
  return (entry && entry.volume_id) || "france";
}

function getEntryVolumeLabel(entry) {
  const volume = getVolumeById(getEntryVolumeId(entry));

  return (
    (entry && entry.volume_short_label) ||
    (volume && volume.short_label) ||
    (entry && entry.volume_label) ||
    (volume && volume.label) ||
    "France"
  );
}

async function loadVolumes() {
  try {
    const response = await fetch("/api/volumes");

    if (response.ok) {
      const data = await response.json();

      volumesData = data.volumes || [];
      defaultVolumeId =
        data.default_volume_id || "france";
    }
  } catch (error) {
    console.error(error);
  }

  if (!volumesData.length) {
    volumesData = [
      {
        id: "france",
        label: "France métropolitaine",
        short_label: "France",
        document_label: "FRANCE",
      },
    ];
  }

  if (!getVolumeById(selectedVolumeId)) {
    selectedVolumeId = defaultVolumeId;
  }

  if (!getVolumeById(baseVolumeId)) {
    baseVolumeId = defaultVolumeId;
  }

  renderVolumeSwitcher();
  renderCatalogVolumeFilter();
  renderBaseVolumeSelect();
}

function renderVolumeSwitcher() {
  const switcher = $("volumeSwitcher");

  if (!switcher) {
    return;
  }

  switcher.innerHTML = volumesData
    .map(
      (volume) => `
        <button
          type="button"
          class="volume-option ${
            volume.id === selectedVolumeId
              ? "selected"
              : ""
          }"
          data-volume-id="${esc(volume.id)}"
          role="radio"
          aria-checked="${
            volume.id === selectedVolumeId
          }"
        >
          ${esc(volume.short_label || volume.label)}
        </button>
      `
    )
    .join("");

  switcher
    .querySelectorAll(".volume-option")
    .forEach((button) => {
      button.addEventListener("click", () => {
        selectedVolumeId = button.dataset.volumeId;
        renderVolumeSwitcher();
      });
    });

  const selected = getVolumeById(selectedVolumeId);

  $("volumeSwitcherHint").textContent = selected
    ? `Nouvelle analyse dans le volume « ${selected.label} » : ` +
      "PDF, analyses sauvegardées, base de référence et cache IA " +
      "sont cloisonnés par volume."
    : "";
}

function renderCatalogVolumeFilter() {
  const select = $("catalogVolumeFilter");

  if (!select) {
    return;
  }

  if (
    catalogVolumeFilter !== "all" &&
    !getVolumeById(catalogVolumeFilter)
  ) {
    catalogVolumeFilter = "all";
  }

  select.innerHTML =
    `<option value="all">Tous les volumes</option>` +
    volumesData
      .map(
        (volume) =>
          `<option value="${esc(volume.id)}">` +
          `${esc(volume.label)}</option>`
      )
      .join("");

  select.value = catalogVolumeFilter;
}

function renderBaseVolumeSelect() {
  const select = $("baseVolumeSelect");

  if (!select) {
    return;
  }

  select.innerHTML = volumesData
    .map(
      (volume) =>
        `<option value="${esc(volume.id)}">` +
        `${esc(volume.label)}</option>`
    )
    .join("");

  select.value = baseVolumeId;
}

function filteredAnalyses() {
  const analyses = catalogData.analyses || [];

  if (catalogVolumeFilter === "all") {
    return analyses;
  }

  return analyses.filter(
    (entry) =>
      getEntryVolumeId(entry) ===
      catalogVolumeFilter
  );
}

function updateVolumeLabels() {
  const volume = getSessionVolume();
  const isFrance = getSessionVolumeId() === "france";
  const suffix = isFrance
    ? "(FRAO)"
    : `(${volume.short_label || volume.label})`;

  const tabLabel = $("enrouteTabLabel");
  const cardLabel = $("enrouteCardLabel");
  const badge = $("volumeBadge");

  if (tabLabel) {
    tabLabel.textContent = suffix;
  }

  if (cardLabel) {
    cardLabel.textContent =
      `En-Route & National ${suffix}`;
  }

  if (badge) {
    badge.textContent = volume.short_label || volume.label;
    if (sessionData) {
      badge.classList.remove("hidden");
    }
  }
}


/* ==========================================================================
   MENU D'ACCUEIL — CATALOGUE DES ANALYSES
   ========================================================================== */

async function refreshCatalog() {
  try {
    const response = await fetch(
      "/api/catalog"
    );

    if (!response.ok) {
      throw new Error(
        "Catalogue inaccessible."
      );
    }

    catalogData = await response.json();
  } catch (error) {
    console.error(error);

    catalogData = { analyses: [] };

    showError(
      "Impossible de charger les analyses sauvegardées."
    );
  }

  renderCatalogList();
}


function getSelectedAnalysis() {
  return (
    (catalogData.analyses || []).find(
      (entry) =>
        entry.analysis_id ===
        selectedAnalysisId
    ) || null
  );
}


function formatDateTime(isoValue) {
  if (!isoValue) {
    return "—";
  }

  const date = new Date(isoValue);

  if (Number.isNaN(date.getTime())) {
    return "—";
  }

  return date.toLocaleString("fr-FR", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}


function renderCatalogList() {
  const list = $("analysisList");

  const analyses = filteredAnalyses();

  if (!analyses.length) {
    selectedAnalysisId = null;

    const emptyMessage =
      catalogVolumeFilter !== "all" &&
      (catalogData.analyses || []).length
        ? "Aucune analyse dans ce volume pour le moment. " +
          "Choisis un autre volume ci-dessus ou dépose un PDF à droite."
        : "Aucune analyse sauvegardée pour le moment. " +
          "Dépose un PDF à droite pour en créer une.";

    list.innerHTML = `
      <div class="analysis-empty">
        ${esc(emptyMessage)}
      </div>
    `;

    $("analysisDetail").textContent =
      "Chaque analyse conserve son PDF source, ses résultats et ton suivi sur cet appareil.";

    updateAnalysisButtons();
    return;
  }

  if (
    !analyses.some(
      (entry) =>
        entry.analysis_id ===
        selectedAnalysisId
    )
  ) {
    selectedAnalysisId =
      analyses[0].analysis_id;
  }

  list.innerHTML = analyses
    .map(
      (entry) => `
        <div
          class="analysis-item ${
            entry.analysis_id ===
            selectedAnalysisId
              ? "selected"
              : ""
          }"
          data-analysis-id="${esc(
            entry.analysis_id
          )}"
          role="option"
          aria-selected="${
            entry.analysis_id ===
            selectedAnalysisId
          }"
        >
          <span class="analysis-item-title">
            AIRAC ${esc(
              entry.full_cycle || "—"
            )} — ${esc(entry.filename)}
          </span>

          <span class="analysis-volume-badge">
            ${esc(getEntryVolumeLabel(entry))}
          </span>

          <span class="analysis-item-date">
            ouverte le ${esc(
              formatDateTime(
                entry.last_opened_at
              )
            )}
          </span>
        </div>
      `
    )
    .join("");

  list
    .querySelectorAll(".analysis-item")
    .forEach((element) => {
      element.addEventListener(
        "click",
        () => {
          selectedAnalysisId =
            element.dataset.analysisId;

          renderCatalogList();

          /* Le focus reste sur la liste pour
             naviguer aussitôt avec les flèches. */
          $("analysisList").focus();
        }
      );

      element.addEventListener(
        "dblclick",
        () => {
          openSelectedAnalysis();
        }
      );
    });

  const entry = getSelectedAnalysis();

  $("analysisDetail").textContent = entry
    ? `Volume ${getEntryVolumeLabel(entry)} — AIRAC ${entry.full_cycle || "—"} — ${entry.filename} — ${entry.item_count || 0} modification(s), ${entry.checked_count || 0} relevée(s) — analyse et PDF sauvegardés localement.`
    : "";

  updateAnalysisButtons();
}


function updateAnalysisButtons() {
  const hasSelection = Boolean(
    getSelectedAnalysis()
  );

  [
    "openAnalysisBtn",
    "reanalyzeBtn",
    "resetTrackingBtn",
    "deleteAnalysisBtn",
  ].forEach((id) => {
    $(id).disabled = !hasSelection;
  });
}


function scrollSelectedAnalysisIntoView() {
  const selectedElement = $(
    "analysisList"
  ).querySelector(
    ".analysis-item.selected"
  );

  if (selectedElement) {
    selectedElement.scrollIntoView({
      block: "nearest",
      inline: "nearest",
      behavior: "auto",
    });
  }
}


function handleCatalogKeydown(event) {
  const analyses = filteredAnalyses();

  if (!analyses.length) {
    return;
  }

  /* Entrée : ouvre l'analyse sélectionnée. */
  if (event.key === "Enter") {
    event.preventDefault();
    openSelectedAnalysis();
    return;
  }

  if (
    event.key !== "ArrowUp" &&
    event.key !== "ArrowDown"
  ) {
    return;
  }

  event.preventDefault();

  let index = analyses.findIndex(
    (entry) =>
      entry.analysis_id ===
      selectedAnalysisId
  );

  if (index < 0) {
    index = 0;
  } else if (event.key === "ArrowDown") {
    index = Math.min(
      analyses.length - 1,
      index + 1
    );
  } else {
    index = Math.max(0, index - 1);
  }

  selectedAnalysisId =
    analyses[index].analysis_id;

  renderCatalogList();
  scrollSelectedAnalysisIntoView();
}


async function openSelectedAnalysis() {
  const entry = getSelectedAnalysis();

  if (!entry) {
    return;
  }

  hideError();

  try {
    const response = await fetch(
      `/api/analyses/${entry.analysis_id}/open`,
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
          "Impossible d’ouvrir cette analyse."
      );
    }

    await loadSession();
    showWorkspaceView();
  } catch (error) {
    showError(error.message);
  }
}


/* ==========================================================================
   BOÎTE DE DIALOGUE (CONFIRMATIONS)
   ========================================================================== */

function showDialog({
  title,
  message,
  detail,
  options,
  buttons,
  input,
  textarea,
}) {
  return new Promise((resolve) => {
    const backdrop = $("dialogBackdrop");

    $("dialogTitle").textContent =
      title || "";

    $("dialogMessage").textContent =
      message || "";

    const oldDetail =
      backdrop.querySelector(
        ".dialog-detail"
      );

    if (oldDetail) {
      oldDetail.remove();
    }

    const oldInput =
      backdrop.querySelector(
        ".dialog-input"
      );

    if (oldInput) {
      oldInput.remove();
    }

    const oldTextarea =
      backdrop.querySelector(
        ".dialog-textarea"
      );

    if (oldTextarea) {
      oldTextarea.remove();
    }

    backdrop
      .querySelector(".dialog-card")
      .classList.toggle(
        "dialog-card-wide",
        Boolean(textarea)
      );

    let inputElement = null;

    if (input) {
      inputElement =
        document.createElement("input");

      inputElement.type = "text";
      inputElement.className =
        "dialog-input";
      inputElement.value =
        input.value || "";
      inputElement.placeholder =
        input.placeholder || "";

      inputElement.addEventListener(
        "keydown",
        (event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            close("ok");
          }
        }
      );

      $("dialogMessage").after(
        inputElement
      );
    }

    let textareaElement = null;

    if (textarea) {
      textareaElement =
        document.createElement("textarea");

      textareaElement.className =
        "dialog-textarea";

      textareaElement.value =
        textarea.value || "";

      textareaElement.rows =
        textarea.rows || 12;

      textareaElement.placeholder =
        textarea.placeholder || "";

      textareaElement.spellcheck = false;

      if (textarea.onInput) {
        textareaElement.addEventListener(
          "input",
          () =>
            textarea.onInput(
              textareaElement.value
            )
        );
      }

      $("dialogMessage").after(
        textareaElement
      );
    }

    if (detail) {
      const detailElement =
        document.createElement("p");

      detailElement.className =
        "dialog-detail";

      detailElement.textContent = detail;

      $("dialogMessage").after(
        detailElement
      );
    }

    const optionsRoot = $("dialogOptions");
    const resolvedOptions = {};

    optionsRoot.innerHTML = "";

    (options || []).forEach((option) => {
      const label =
        document.createElement("label");

      label.className = "dialog-option";

      const input =
        document.createElement("input");

      input.type = "checkbox";
      input.checked = Boolean(
        option.checked
      );

      resolvedOptions[option.id] =
        Boolean(option.checked);

      input.addEventListener(
        "change",
        () => {
          resolvedOptions[option.id] =
            input.checked;
        }
      );

      label.appendChild(input);
      label.appendChild(
        document.createTextNode(
          option.label
        )
      );

      optionsRoot.appendChild(label);
    });

    const buttonsRoot = $("dialogButtons");

    buttonsRoot.innerHTML = "";

    const close = (buttonId) => {
      backdrop.classList.add("hidden");

      document.removeEventListener(
        "keydown",
        onKeyDown
      );

      resolve({
        button: buttonId,
        options: resolvedOptions,
        input: inputElement
          ? inputElement.value
          : undefined,
        textarea: textareaElement
          ? textareaElement.value
          : undefined,
      });
    };

    (
      buttons || [
        {
          id: "ok",
          label: "OK",
          kind: "primary",
        },
      ]
    ).forEach((button) => {
      const element =
        document.createElement("button");

      element.type = "button";
      element.className = `btn btn-${
        button.kind || "ghost-soft"
      }`;
      element.textContent = button.label;

      element.addEventListener(
        "click",
        () => close(button.id)
      );

      buttonsRoot.appendChild(element);
    });

    const onKeyDown = (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        close("cancel");
      }
    };

    document.addEventListener(
      "keydown",
      onKeyDown
    );

    backdrop.classList.remove("hidden");
  });
}


/* ==========================================================================
   TROIS ACTIONS : RÉANALYSER, RÉINITIALISER, SUPPRIMER
   ========================================================================== */

async function reanalyzeSelectedAnalysis() {
  const entry = getSelectedAnalysis();

  if (!entry) {
    return;
  }

  const result = await showDialog({
    title: "Réanalyser le PDF",
    message: `L’extraction sera relancée avec les paramètres actuellement configurés (chapitres exclus, terrains militaires, données administratives).`,
    detail: `Sans la conservation des décisions manuelles, toutes les coches ✓ et exclusions manuelles de l’analyse AIRAC ${entry.full_cycle || "—"} seront effacées.`,
    options: [
      {
        id: "keep_manual",
        label:
          "Conserver les décisions manuelles (coches ✓ et exclusions manuelles)",
        checked: false,
      },
      {
        id: "use_ai",
        label:
          "Relancer aussi les synthèses IA (Gemini) après l’extraction",
        checked: true,
      },
    ],
    buttons: [
      {
        id: "cancel",
        label: "Annuler",
        kind: "ghost-soft",
      },
      {
        id: "confirm",
        label: "Réanalyser le PDF",
        kind: "warn-soft",
      },
    ],
  });

  if (result.button !== "confirm") {
    return;
  }

  hideError();

  try {
    const response = await fetch(
      `/api/analyses/${entry.analysis_id}/reanalyze`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          keep_manual: Boolean(
            result.options.keep_manual
          ),
          use_ai: Boolean(
            result.options.use_ai
          ),
        }),
      }
    );

    if (!response.ok) {
      const body = await response
        .json()
        .catch(() => ({}));

      throw new Error(
        body.detail ||
          "Impossible de relancer l’analyse."
      );
    }

    $("progressBox").classList.remove(
      "hidden"
    );

    $("progressFill").style.width = "3%";

    $("progressMsg").textContent =
      "Préparation de la réanalyse...";

    startPolling();
  } catch (error) {
    showError(error.message);
  }
}


async function resetSelectedTracking() {
  const entry = getSelectedAnalysis();

  if (!entry) {
    return;
  }

  const result = await showDialog({
    title: "Réinitialiser le suivi",
    message: `Toutes les modifications seront décochées et les éléments écartés manuellement seront restaurés.`,
    detail: `Les exclusions automatiques configurées sont conservées et les synthèses IA seront effacées (relançables avec « Relancer l’IA »). Le PDF et les résultats d’extraction de l’analyse AIRAC ${entry.full_cycle || "—"} sont conservés.`,
    buttons: [
      {
        id: "cancel",
        label: "Annuler",
        kind: "ghost-soft",
      },
      {
        id: "confirm",
        label: "Réinitialiser le suivi",
        kind: "warn-soft",
      },
    ],
  });

  if (result.button !== "confirm") {
    return;
  }

  hideError();

  try {
    const response = await fetch(
      `/api/analyses/${entry.analysis_id}/reset-tracking`,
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
          "Impossible de réinitialiser le suivi."
      );
    }

    await refreshCatalog();

    if (
      sessionData &&
      sessionData.analysis_id ===
        entry.analysis_id
    ) {
      await loadSession();
    }
  } catch (error) {
    showError(error.message);
  }
}


async function deleteSelectedAnalysis() {
  const entry = getSelectedAnalysis();

  if (!entry) {
    return;
  }

  const result = await showDialog({
    title: "Supprimer l’analyse",
    message: `Supprimer définitivement l’analyse AIRAC ${entry.full_cycle || "—"} (${entry.filename}) ?`,
    detail:
      "L’état sauvegardé ET le PDF source seront effacés de cet appareil pour libérer de l’espace disque. Cette action est irréversible.",
    buttons: [
      {
        id: "cancel",
        label: "Annuler",
        kind: "ghost-soft",
      },
      {
        id: "confirm",
        label: "Supprimer l’analyse",
        kind: "danger-soft",
      },
    ],
  });

  if (result.button !== "confirm") {
    return;
  }

  hideError();

  try {
    const response = await fetch(
      `/api/analyses/${entry.analysis_id}`,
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

    if (
      sessionData &&
      sessionData.analysis_id ===
        entry.analysis_id
    ) {
      sessionData = null;
    }

    selectedAnalysisId = null;

    await refreshCatalog();
  } catch (error) {
    showError(error.message);
  }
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
      sessionData.bulletin_pages
        .length;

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
    sessionData.enroute_summary ||
    [];

  const totalActive =
    (kpis.enroute_total || 0) +
    (kpis.airports_total || 0) +
    (kpis.military_total || 0);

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
        kpis.enroute_actionable || 0
      } modif(s) à traiter`,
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
        kpis.military_airports_count ||
        0
      } base(s)`,
    ],
    [
      "Relevées ✓",
      kpis.checked_total || 0,
      `sur ${totalActive} active(s)`,
    ],
  ];

  $("kpiGrid").innerHTML =
    indicators
      .map(
        ([
          label,
          value,
          subtitle,
        ]) => `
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

                <td>
                  ${esc(airport.name)}
                </td>

                <td>${airport.new}</td>
                <td>${airport.mod}</td>
                <td>${airport.del}</td>
                <td>${airport.data}</td>
                <td>${airport.txt}</td>

                <td>
                  ${esc(airport.diag)}
                </td>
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
                    ${esc(
                      category.category
                    )}
                  </span>
                </td>

                <td>
                  ${category.total}
                </td>

                <td>
                  ${category.actionable}
                </td>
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
      "[data-oaci]"
    )
    .forEach((element) => {
      element.addEventListener(
        "click",
        () => {
          switchTab("airports");

          $("groupFilter").value =
            element.dataset.oaci;

          renderMainTable();
        }
      );
    });

  document
    .querySelectorAll(
      "[data-category]"
    )
    .forEach((element) => {
      element.addEventListener(
        "click",
        () => {
          switchTab("enroute");

          $("groupFilter").value =
            element.dataset.category;

          renderMainTable();
        }
      );
    });
}


/* ==========================================================================
   PAGES DU BULLETIN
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
            Aucune page du bulletin ne
            correspond à la recherche.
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
              data-bulletin-uid="${
                page.uid
              }"
              class="${
                page.uid ===
                selectedBulletinUid
                  ? "selected"
                  : ""
              }"
            >
              <td class="page-cell">
                <strong>
                  ${esc(page.page_label)}
                </strong>
              </td>

              <td>
                ${page.total_entries}
              </td>

              <td>
                ${page.replacements}
              </td>

              <td>
                ${page.new_pages}
              </td>

              <td>
                ${page.deletions}
              </td>

              <td>
                ${esc(page.content_label)}
              </td>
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
                tableRow.dataset
                  .bulletinUid
            );

          if (page) {
            selectBulletinPage(
              page
            );
          }
        }
      );
    });
}


function selectBulletinPage(page) {
  selectedBulletinUid =
    page.uid;

  currentBulletinPage =
    page;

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
    centerBulletinPreview(
      page
    );
  };

  /*
   * Le bulletin est affiché sans cadre ni fond mauve.
   * La bbox sert uniquement au centrage.
   */
  image.src =
    `/api/page/${
      sessionData.session_id
    }/${
      page.pdf_page_num
    }`;

  image.style.width =
    `${bulletinZoomPct}%`;

  image.classList.remove(
    "hidden"
  );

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
  bulletinZoomPct =
    percentage;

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
  const input = $("globalSearchInput");
  const clearButton = $("globalSearchClear");

  if (!input || !clearButton) {
    console.error(
      "Barre de recherche globale absente."
    );
    return;
  }

  input.addEventListener(
    "focus",
    () => {
      openGlobalSearchPanel();
    }
  );

  /* Recliquer la barre rouvre le panneau même si elle gardait le focus
     (ex. après Échap) : sinon aucun événement focus ne se déclenche. */
  input.addEventListener(
    "click",
    () => {
      openGlobalSearchPanel();
    }
  );

  input.addEventListener(
    "input",
    () => {
      renderGlobalSearch();
    }
  );

  input.addEventListener(
    "keydown",
    handleGlobalSearchKeydown
  );

  clearButton.addEventListener(
    "click",
    () => {
      input.value = "";
      closeGlobalSearch();
      input.focus();
    }
  );

  document.addEventListener(
    "pointerdown",
    (event) => {
      const panel = $("globalSearchPanel");
      const wrap = $("globalSearchWrap");

      if (
        panel &&
        wrap &&
        !panel.contains(event.target) &&
        !wrap.contains(event.target)
      ) {
        closeGlobalSearch();
      }
    }
  );
}


function openGlobalSearchPanel() {
  $("globalSearchBackdrop")
    .classList.remove("hidden");

  $("globalSearchPanel")
    .classList.remove("hidden");

  $("globalSearchHint")
    .classList.remove("hidden");

  renderGlobalSearch();
}


function closeGlobalSearch() {
  const panel = $("globalSearchPanel");
  const backdrop = $("globalSearchBackdrop");

  if (panel) {
    panel.classList.add("hidden");
  }

  if (backdrop) {
    backdrop.classList.add("hidden");
  }

  $("globalSearchHint")
    .classList.add("hidden");

  globalResults = [];
  globalActiveIndex = -1;
}


function getQueryTokens(query) {
  return normalizeSearchText(query)
    .split(" ")
    .filter(Boolean);
}


function buildItemSearchableText(item) {
  const values = [
    item.oaci,
    item.ad_name,
    item.category,
    item.chapitre,
    item.ref_aip,
    item.page_label,
    item.action,
    item.nature,
    item.tag,
    item.summary,
    item.extrait_brut,
    item.exclude_reason,
  ];

  return normalizeSearchText(
    values.join(" ")
  );
}


function getItemDestination(item) {
  if (item.scope === "enroute") {
    return "enroute";
  }

  if (item.scope === "airport") {
    return "airports";
  }

  if (item.scope === "military") {
    return "military";
  }

  if (item.excluded) {
    return "excluded";
  }

  return "enroute";
}


function getDestinationLabel(
  destination
) {
  const labels = {
    enroute: "En-Route",
    airports: "Aéroports",
    military: "Militaire",
    excluded: "Écartés",
    overview: "Bulletin",
  };

  return labels[destination] || "Cycle";
}


function getScopeLabel(item) {
  if (item.scope === "airport") {
    return (
      `Aéroport civil ${item.oaci || ""}`
        .trim()
    );
  }

  if (item.scope === "military") {
    return (
      `Militaire ${item.oaci || ""}`
        .trim()
    );
  }

  if (item.scope === "enroute") {
    return (
      `En-Route ${item.category || ""}`
        .trim()
    );
  }

  return "Modification";
}


function getItemPriority(
  item,
  query
) {
  const oaciScore =
    getProximityScore(
      item.oaci || "",
      query
    );

  const referenceScore =
    getProximityScore(
      item.ref_aip || "",
      query
    );

  const summaryScore =
    getProximityScore(
      item.summary || "",
      query
    );

  const rawScore =
    getProximityScore(
      item.extrait_brut || "",
      query
    );

  const nameScore =
    getProximityScore(
      item.ad_name || "",
      query
    );

  const categoryScore =
    getProximityScore(
      item.category || "",
      query
    );

  let priority = Math.max(
    oaciScore,
    referenceScore * 0.95,
    summaryScore * 0.85,
    nameScore * 0.7,
    rawScore * 0.65,
    categoryScore * 0.4
  );

  if (
    normalizeSearchText(item.oaci || "") ===
    normalizeSearchText(query)
  ) {
    priority += 40;
  }

  if (
    normalizeSearchText(
      item.ref_aip || ""
    ) === normalizeSearchText(query)
  ) {
    priority += 30;
  }

  if (
    isActionableTag(item.tag) &&
    !item.excluded
  ) {
    priority += 5;
  }

  if (item.checked) {
    priority += 4;
  }

  if (item.excluded) {
    priority -= 12;
  }

  if (item.scope === "military") {
    priority -= 6;
  }

  return priority;
}


function buildGlobalResults(query) {
  const tokens = getQueryTokens(query);

  if (!tokens.length) {
    return {
      results: [],
      totalItems: 0,
      totalBulletin: 0,
    };
  }

  const queryCompact =
    compactSearchText(query);

  const itemResults = sessionData.items
    .map((item) => {
      const searchable =
        buildItemSearchableText(item);

      const searchableCompact =
        searchable.replace(
          /[^a-z0-9.-]+/g,
          ""
        );

      const matches = tokens.every(
        (token) =>
          searchable.includes(token) ||
          (
            token.length >= 2 &&
            searchableCompact.includes(
              token
            )
          )
      );

      if (!matches) {
        return null;
      }

      const destination =
        getItemDestination(item);

      return {
        type: "item",
        uid: item.uid,
        item,
        title:
          item.ref_aip ||
          item.category ||
          "Modification",
        detail:
          item.summary ||
          item.extrait_brut ||
          "",
        scopeLabel: getScopeLabel(item),
        category: item.category,
        tag: item.tag,
        checked: item.checked,
        excluded: item.excluded,
        pageLabel: item.page_label,
        destination,
        destinationLabel:
          getDestinationLabel(destination),
        priority: getItemPriority(
          item,
          query
        ),
      };
    })
    .filter(Boolean);

  const bulletinResults =
    sessionData.bulletin_pages
      .map((page) => {
        const references =
          Array.isArray(page.references)
            ? page.references
            : [];

        const searchableReferences =
          references.join(" ");

        const searchable =
          normalizeSearchText(
            `
              ${page.page_label}
              ${page.content_label}
              ${searchableReferences}
            `
          );

        const searchableCompact =
          searchable.replace(
            /[^a-z0-9.-]+/g,
            ""
          );

        const matches = tokens.every(
          (token) =>
            searchable.includes(token) ||
            (
              token.length >= 2 &&
              searchableCompact.includes(
                token
              )
            )
        );

        if (!matches) {
          return null;
        }

        const strongQuery =
          queryCompact.length >= 4 ||
          /^LF[A-Z0-9]{2,}$/i.test(query) ||
          /^(?:GEN|ENR|AD)\b/i.test(query);

        if (!strongQuery) {
          return null;
        }

        const bulletinPriority =
          getBestProximityScore(
            [
              page.page_label,
              page.content_label,
              ...references,
            ],
            query
          );

        return {
          type: "bulletin",
          uid: page.uid,
          page,
          title: page.page_label,
          detail:
            `${
              page.total_entries
            } ligne(s) — ${
              page.content_label ||
              "Bulletin"
            }`,
          scopeLabel: "Bulletin AIRAC",
          category: page.content_label,
          pageLabel: page.page_label,
          destination: "overview",
          destinationLabel:
            "Vue d’ensemble",
          priority:
            Math.min(
              28,
              bulletinPriority * 0.35
            ),
        };
      })
      .filter(Boolean);

  const results = [
    ...itemResults,
    ...bulletinResults,
  ];

  results.sort((a, b) => {
    if (b.priority !== a.priority) {
      return b.priority - a.priority;
    }

    if (a.type !== b.type) {
      if (a.type === "item") {
        return -1;
      }

      if (b.type === "item") {
        return 1;
      }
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
    totalItems: itemResults.length,
    totalBulletin:
      bulletinResults.length,
  };
}


function renderGlobalSearch() {
  if (!sessionData) {
    return;
  }

  const query =
    $("globalSearchInput")
      .value
      .trim();

  const clearButton =
    $("globalSearchClear");

  clearButton.classList.toggle(
    "hidden",
    !query
  );

  if (!query) {
    globalResults = [];
    globalActiveIndex = -1;

    $("globalSearchCount")
      .textContent =
        "0 résultat";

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

  const {
    results,
    totalItems,
    totalBulletin,
  } = buildGlobalResults(query);

  globalResults = results;
  globalActiveIndex =
    results.length ? 0 : -1;

  const displayedResults =
    globalResults.slice(0, searchLimit);

  $("globalSearchCount")
    .textContent =
      globalResults.length > searchLimit
        ? `${searchLimit} affichés sur ${globalResults.length}`
        : `${globalResults.length} résultat${
            globalResults.length > 1
              ? "s"
              : ""
          }`;

  $("globalSearchSubtitle")
    .textContent =
      `${totalItems} modification(s) • ${totalBulletin} page(s) du bulletin`;

  if (!globalResults.length) {
    $("globalSearchResults")
      .innerHTML = `
        <div class="global-search-empty">
          Aucun résultat pour
          « ${esc(query)} ».
        </div>
      `;

    return;
  }

  const queryWords =
    getQueryTokens(query);

  let currentSection = "";
  let html = "";

  displayedResults.forEach(
    (result, index) => {
      let section;

      if (result.type === "bulletin") {
        section = "Pages du bulletin AIRAC";
      } else if (result.excluded) {
        section = "Modifications écartées";
      } else if (result.checked) {
        section = "Modifications déjà relevées";
      } else {
        section = "Modifications extraites";
      }

      if (section !== currentSection) {
        currentSection = section;

        html += `
          <div class="global-result-group">
            ${esc(section)}
          </div>
        `;
      }

      const badges = [];

      if (result.tag) {
        badges.push(tagBadgeHtml(result.tag));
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

      if (
        result.type === "bulletin"
      ) {
        badges.push(
          `<span class="badge global-badge-bulletin">Bulletin</span>`
        );
      }

      html += `
        <div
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
          <div class="global-result-main">
            <div class="global-result-topline">
              ${badges.join("")}

              <span class="global-result-title">
                ${highlightSearchMatches(
                  result.title,
                  queryWords
                )}
              </span>
            </div>

            <div class="global-result-detail">
              ${highlightSearchMatches(
                result.detail,
                queryWords
              )}
            </div>

            <div class="global-result-meta">
              <span>
                ${esc(result.scopeLabel)}
              </span>

              <span>•</span>

              <span>
                ${esc(result.pageLabel)}
              </span>
            </div>
          </div>

          <div class="global-result-destination">
            ${esc(
              result.destinationLabel
            )}
          </div>
        </div>
      `;
    }
  );

  $("globalSearchResults")
    .innerHTML = html;

  $("globalSearchResults")
    .querySelectorAll(
      ".global-result-item"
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
}


function handleGlobalSearchKeydown(event) {
  if (event.key === "Escape") {
    event.preventDefault();
    closeGlobalSearch();
    return;
  }

  if (
    !globalResults.length &&
    event.key !== "Enter"
  ) {
    return;
  }

  if (event.key === "ArrowDown") {
    event.preventDefault();

    globalActiveIndex =
      globalResults.length
        ? (
            globalActiveIndex + 1
          ) % globalResults.length
        : -1;

    renderGlobalSearch();
    focusActiveGlobalResult();

    return;
  }

  if (event.key === "ArrowUp") {
    event.preventDefault();

    globalActiveIndex =
      globalResults.length
        ? (
            globalActiveIndex - 1 +
            globalResults.length
          ) % globalResults.length
        : -1;

    renderGlobalSearch();
    focusActiveGlobalResult();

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


function focusActiveGlobalResult() {
  const activeElement =
    $("globalSearchResults")
      .querySelector(
        ".global-result-item.active"
      );

  if (activeElement) {
    activeElement.scrollIntoView({
      block: "nearest",
      behavior: "auto",
    });
  }
}


function openGlobalResult(index) {
  const result =
    globalResults[index];

  if (!result) {
    return;
  }

  closeGlobalSearch();

  /* La barre perd le focus : la recliquer ensuite rouvre le panneau
     via l'événement focus (voir setupGlobalSearch). */
  const searchInput = $("globalSearchInput");
  if (searchInput) {
    searchInput.blur();
  }

  if (result.type === "bulletin") {
    switchTab("overview");

    $("bulletinSearchInput")
      .value = "";

    renderBulletinInventory();
    selectBulletinPage(result.page);

    return;
  }

  const item = result.item;
  const destination =
    result.destination;

  switchTab(destination);

  $("groupFilter").value = "";
  $("subFilter").value = "";
  $("tagFilter").value = "";
  $("searchInput").value = "";

  if (
    destination === "enroute" ||
    destination === "airports" ||
    destination === "military"
  ) {
    $("hideCheckedCheck")
      .checked = false;
  }

  renderMainTable();

  const refreshedItem =
    sessionData.items.find(
      (candidate) =>
        candidate.uid === item.uid
    );

  if (refreshedItem) {
    selectMainRow(refreshedItem);
  }
}


/* ==========================================================================
   ONGLETS MÉTIER
   ========================================================================== */

function setupWorkspaceEvents() {
  document
    .querySelectorAll(".tab")
    .forEach((button) => {
      button.addEventListener(
        "click",
        () => {
          closeGlobalSearch();

          switchTab(
            button.dataset.tab
          );
        }
      );
    });

  [
    "searchInput",
    "groupFilter",
    "subFilter",
    "tagFilter",
    "hideCheckedCheck",
  ].forEach((id) => {
    addListener(
      id,
      "input",
      renderMainTable
    );

    addListener(
      id,
      "change",
      renderMainTable
    );
  });

  addListener(
    "zoomInBtn",
    "click",
    () => {
      applyZoom(
        Math.min(
          240,
          zoomPct + 20
        ),
        false
      );
    }
  );

  addListener(
    "zoomOutBtn",
    "click",
    () => {
      applyZoom(
        Math.max(
          50,
          zoomPct - 20
        ),
        false
      );
    }
  );

  addListener(
    "zoomFitBtn",
    "click",
    () => {
      applyZoom(
        100,
        true
      );
    }
  );

  document.addEventListener(
    "keydown",
    handleKeyboardNavigation
  );
}


function switchTab(tab) {
  closeGlobalSearch();

  activeTab = tab;

  document
    .querySelectorAll(".tab")
    .forEach((button) => {
      button.classList.toggle(
        "active",
        button.dataset.tab === tab
      );
    });

  $("panel-overview")
    .classList.toggle(
      "hidden",
      tab !== "overview"
    );

  $("panel-split")
    .classList.toggle(
      "hidden",
      tab === "overview"
    );

  $("auroraPanel")
    .classList.toggle(
      "hidden",
      tab !== "checked"
    );

  if (tab === "checked") {
    refreshAuroraPanel();
  }

  if (
    tab === "overview" ||
    !sessionData
  ) {
    applySplit(
      bulletinSplitConfig,
      bulletinSplitConfig
        .currentPercent
    );

    return;
  }

  $("searchInput").value = "";
  $("subFilter").value = "";
  $("tagFilter").value = "";

  $("hideCheckedCheck")
    .checked = false;

  const workTab = [
    "enroute",
    "airports",
    "military",
  ].includes(tab);

  $("hideCheckedLabel")
    .classList.toggle(
      "hidden",
      !workTab
    );

  const excelFilterEl = $("excelFilter");
  if (excelFilterEl) {
    excelFilterEl.classList.toggle(
      "hidden",
      tab !== "checked"
    );
  }

  if (tab === "enroute") {
    const categories = [
      ...new Set(
        sessionData.items
          .filter(
            (item) =>
              !item.excluded &&
              item.scope ===
                "enroute"
          )
          .map(
            (item) =>
              item.category
          )
      ),
    ];

    $("groupFilter").innerHTML =
      `
        <option value="">
          Toutes catégories
        </option>
      ` +
      categories
        .map(
          (category) => `
            <option value="${
              esc(category)
            }">
              ${esc(category)}
            </option>
          `
        )
        .join("");

    $("subFilter")
      .classList.add("hidden");

    $("tagFilter")
      .classList.remove("hidden");

  } else if (
    tab === "airports" ||
    tab === "military"
  ) {
    const scope =
      tab === "military"
        ? "military"
        : "airport";

    const oacis = [
      ...new Set(
        sessionData.items
          .filter(
            (item) =>
              !item.excluded &&
              item.scope === scope
          )
          .map(
            (item) => item.oaci
          )
          .filter(Boolean)
      ),
    ].sort();

    $("groupFilter").innerHTML =
      `
        <option value="">
          Tous les aérodromes
        </option>
      ` +
      oacis
        .map(
          (oaci) => `
            <option value="${
              esc(oaci)
            }">
              ${esc(oaci)}
            </option>
          `
        )
        .join("");

    $("subFilter").innerHTML = `
      <option value="">
        Tous les types
      </option>

      <option value="Carte">
        Cartes
      </option>

      <option value="Tableau DATA">
        Tableaux DATA
      </option>

      <option value="Texte AD 2">
        Textes AD 2
      </option>
    `;

    $("subFilter")
      .classList.remove("hidden");

    $("tagFilter")
      .classList.remove("hidden");

  } else if (
    tab === "checked"
  ) {
    $("groupFilter").innerHTML = `
      <option value="">
        Toutes les sections
      </option>

      <option value="enroute">
        En-Route
      </option>

      <option value="airport">
        Aéroports civils
      </option>

      <option value="military">
        Militaire
      </option>
    `;

    $("subFilter")
      .classList.add("hidden");

    $("tagFilter")
      .classList.remove("hidden");

  } else {
    $("groupFilter").innerHTML = `
      <option value="">
        Tous les écartés
      </option>

      <option value="auto">
        Automatiques
      </option>

      <option value="manual">
        Manuels
      </option>
    `;

    $("subFilter")
      .classList.add("hidden");

    $("tagFilter")
      .classList.add("hidden");
  }

  selectedUid = null;
  currentSelectedRow = null;

  resetPreview();
  renderMainTable();

  applySplit(
    mainSplitConfig,
    mainSplitConfig.currentPercent
  );
}


/* ==========================================================================
   VÉRIFICATION AURORA (onglet Relevées)
   ========================================================================== */

let auroraSnapshots = [];
let auroraSelectedId = null;
let auroraResults = [];
let auroraTreatedUids = new Set();
let auroraHideTreated = false;
let auroraPanelCollapsed =
  localStorage.getItem("aurora_panel_collapsed") === "1";

const AURORA_VERDICT_LABELS = {
  ok: "OK",
  a_corriger: "À corriger",
  manquant: "Manquant",
  a_supprimer: "À supprimer",
  ambigu: "Ambigu",
  hors_perimetre: "Hors périmètre",
};


function auroraCheckedUids() {
  if (!sessionData) {
    return [];
  }
  return sessionData.items
    .filter((item) => item.checked && !item.excluded && !item.is_pagination)
    .map((item) => item.uid);
}


function auroraFoundText(found) {
  if (!found || typeof found !== "object") {
    return "";
  }
  if (found.freq) {
    return `${found.freq} MHz`;
  }
  if (found.lat && found.lon) {
    return `${found.lat} / ${found.lon}`;
  }
  if (found.bearings) {
    return `QFU ${found.bearings.join(" / ")}`;
  }
  if (found.elevation_ft !== undefined && found.elevation_ft !== "") {
    return `${found.elevation_ft} ft`;
  }
  return "";
}


function auroraExpectedText(expected) {
  if (!expected || typeof expected !== "object") {
    return "";
  }
  const parts = [];
  if (expected.designators && expected.designators.length) {
    if (Array.isArray(expected.designators[0])) {
      parts.push(
        `Pistes ${expected.designators
          .map((pair) => pair.join("/"))
          .join(" · ")}`
      );
    } else {
      parts.push(`Piste ${expected.designators.join("/")}`);
    }
  }
  if (expected.freq) {
    parts.push(`${expected.freq} MHz`);
  }
  if (expected.bearings && expected.bearings.length) {
    parts.push(`QFU ${expected.bearings.join(" / ")}`);
  }
  if (expected.coords && expected.coords.length) {
    parts.push(
      expected.coords
        .map((pair) => `${pair[0]} / ${pair[1]}`)
        .join(" ; ")
    );
  }
  if (expected.elevations_ft && expected.elevations_ft.length) {
    parts.push(`${expected.elevations_ft.join(" / ")} ft`);
  }
  return parts.join(" · ");
}


function renderAuroraPanel() {
  const panel = $("auroraPanel");
  if (!panel) {
    return;
  }

  const selected = auroraSnapshots.find(
    (snapshot) => snapshot.snapshot_id === auroraSelectedId
  );

  const badge = $("auroraStateBadge");
  if (badge) {
    badge.textContent = selected
      ? `Snapshot : ${selected.zip_name || selected.snapshot_id}`
      : "Aucun snapshot";
  }

  const line = $("auroraSnapshotLine");
  if (line) {
    if (!auroraSnapshots.length) {
      line.textContent =
        "Aucun snapshot importé. Importez le zip de la branche Aurora " +
        "après vos modifications poussées.";
    } else {
      line.innerHTML = auroraSnapshots
        .map((snapshot) => {
          const isSelected = snapshot.snapshot_id === auroraSelectedId;
          const counts = snapshot.counts || {};
          const details = [
            snapshot.imported_at ? `importé le ${snapshot.imported_at}` : "",
            `${snapshot.sector_file_count || 0} fichiers SectorFiles`,
            counts[".fix"] ? `${counts[".fix"]} .fix` : "",
            counts[".rwy"] ? `${counts[".rwy"]} .rwy` : "",
            counts[".atc"] ? `${counts[".atc"]} .atc` : "",
          ]
            .filter(Boolean)
            .join(" · ");
          return (
            `<div class="aurora-snapshot-row${isSelected ? " selected" : ""}">` +
            `<span class="aurora-snapshot-main">` +
            `<strong>${esc(snapshot.zip_name || snapshot.snapshot_id)}</strong>` +
            `<small>${esc(details)}</small>` +
            `</span>` +
            (isSelected
              ? `<span class="aurora-badge">sélectionné</span>`
              : `<button type="button" class="btn-restore" data-aurora-select="${esc(snapshot.snapshot_id)}">Sélectionner</button>`) +
            `<button type="button" class="btn-restore" data-aurora-delete="${esc(snapshot.snapshot_id)}">Supprimer</button>` +
            `</div>`
          );
        })
        .join("");
    }
  }

  const warning = $("auroraCycleWarning");
  if (warning) {
    if (selected && !selected.cycle_compatible) {
      warning.textContent =
        `Attention : ce snapshot semble d'un autre cycle ` +
        `(${selected.guessed_cycle || "cycle inconnu"}) que l'analyse ` +
        `ouverte. Vérifiez avant de vous fier aux écarts.`;
      warning.classList.remove("hidden");
    } else {
      warning.classList.add("hidden");
      warning.textContent = "";
    }
  }

  const analyzeBtn = $("auroraAnalyzeBtn");
  if (analyzeBtn) {
    analyzeBtn.disabled = !(selected && auroraCheckedUids().length);
  }

  const body = $("auroraPanelBody");
  if (body) {
    body.classList.toggle("hidden", auroraPanelCollapsed);
  }
  const collapseBtn = $("auroraCollapseBtn");
  if (collapseBtn) {
    collapseBtn.textContent = auroraPanelCollapsed ? "▸" : "▾";
  }

  renderAuroraPanelSummary();
}


function auroraCountsText() {
  const counts = {};
  for (const result of auroraResults) {
    counts[result.verdict] = (counts[result.verdict] || 0) + 1;
  }
  return (
    `${auroraResults.length} relevée(s) vérifiée(s) — ` +
    Object.entries(counts)
      .map(
        ([verdict, count]) =>
          `${AURORA_VERDICT_LABELS[verdict] || verdict} : ${count}`
      )
      .join(" · ")
  );
}


function renderAuroraPanelSummary() {
  const line = $("auroraSummaryLine");
  const text = $("auroraSummaryText");
  if (!line || !text) {
    return;
  }
  if (!auroraResults.length) {
    line.classList.add("hidden");
    text.textContent = "";
    return;
  }
  text.textContent = auroraCountsText();
  line.classList.remove("hidden");
}


function loadAuroraTreated() {
  auroraTreatedUids = new Set();
  if (!auroraSelectedId) {
    return;
  }
  try {
    const raw = localStorage.getItem(
      `aurora_treated_${auroraSelectedId}`
    );
    if (raw) {
      auroraTreatedUids = new Set(JSON.parse(raw));
    }
  } catch (error) {
    console.error(error);
  }
}


function saveAuroraTreated() {
  if (!auroraSelectedId) {
    return;
  }
  try {
    localStorage.setItem(
      `aurora_treated_${auroraSelectedId}`,
      JSON.stringify([...auroraTreatedUids])
    );
  } catch (error) {
    console.error(error);
  }
}


function auroraOccButton(occ) {
  const found = auroraFoundText(occ.found);
  const path = `SectorFiles/${occ.file}:${occ.line}`;
  return (
    `<button type="button" class="aurora-occ" ` +
    `data-aurora-path="${esc(path)}" ` +
    `title="Copier le chemin">` +
    `${esc(path)}${found ? ` — ${esc(found)}` : ""}` +
    `${occ.active ? "" : " (commentée)"}` +
    `</button>`
  );
}


function renderAuroraResults() {
  renderAuroraPanelSummary();

  const container = $("auroraModalResults");
  const summary = $("auroraModalSummary");
  if (!container) {
    return;
  }

  if (summary) {
    summary.textContent = auroraResults.length
      ? auroraCountsText()
      : "";
  }

  container.innerHTML = auroraResults
    .map((result) => {
      const expected = auroraExpectedText(result.expected);
      const occs = result.occurrences || [];
      const candidates = occs.filter((occ) => occ.candidate);
      const regular = occs.filter((occ) => !occ.candidate);
      let occsHtml = "";
      if (candidates.length) {
        occsHtml +=
          `<div class="aurora-occ-label">Fichier(s) candidat(s) à vérifier :</div>` +
          candidates.map(auroraOccButton).join("");
      }
      if (regular.length) {
        occsHtml += regular.map(auroraOccButton).join("");
      }
      const notes = (result.notes || []).filter(Boolean).join(" ");
      const treated = auroraTreatedUids.has(result.uid);
      const hiddenCard = treated && auroraHideTreated;
      return (
        `<div class="aurora-result verdict-${esc(result.verdict)}` +
        `${treated ? " treated" : ""}` +
        `${hiddenCard ? " aurora-card-hidden" : ""}"` +
        ` data-aurora-uid="${esc(result.uid || "")}">` +
        `<div class="aurora-result-head">` +
        `<span><strong>${esc(AURORA_VERDICT_LABELS[result.verdict] || result.verdict)}</strong> ` +
        `<span>${esc(result.entity || "")} — ${esc(result.ref_aip || "")}</span></span>` +
        `<label class="aurora-treated-toggle">` +
        `<input type="checkbox" data-aurora-treated="${esc(result.uid || "")}"` +
        `${treated ? " checked" : ""} /> Traitée</label>` +
        `</div>` +
        `${result.summary ? `<div class="aurora-result-summary">${esc(result.summary)}</div>` : ""}` +
        `${expected ? `<div>Attendu : ${esc(expected)}</div>` : ""}` +
        `${occsHtml ? `<div class="aurora-occs">${occsHtml}</div>` : ""}` +
        `${notes ? `<div class="aurora-note">${esc(notes)}</div>` : ""}` +
        `</div>`
      );
    })
    .join("");
}


function auroraModalKeyDown(event) {
  if (event.key === "Escape") {
    event.preventDefault();
    closeAuroraModal();
  }
}


function openAuroraModal() {
  const backdrop = $("auroraModalBackdrop");
  if (!backdrop) {
    return;
  }
  loadAuroraTreated();
  renderAuroraResults();
  backdrop.classList.remove("hidden");
  document.addEventListener("keydown", auroraModalKeyDown);
  $("auroraModalClose")?.focus();
}


function closeAuroraModal() {
  const backdrop = $("auroraModalBackdrop");
  if (!backdrop) {
    return;
  }
  backdrop.classList.add("hidden");
  document.removeEventListener("keydown", auroraModalKeyDown);
}


async function refreshAuroraPanel() {
  try {
    const response = await fetch("/api/aurora/snapshots");
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.detail || "Erreur serveur");
    }
    auroraSnapshots = data.snapshots || [];
    auroraSelectedId = data.selected_id || null;
  } catch (error) {
    console.error(error);
    auroraSnapshots = [];
    auroraSelectedId = null;
  }
  renderAuroraPanel();
}


async function auroraImportFile(file) {
  if (!file) {
    return;
  }
  const analyzeBtn = $("auroraAnalyzeBtn");
  if (analyzeBtn) {
    analyzeBtn.disabled = true;
  }
  try {
    const form = new FormData();
    form.append("file", file);
    const response = await fetch("/api/aurora/import", {
      method: "POST",
      body: form,
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.detail || "Import impossible");
    }
    auroraResults = [];
    closeAuroraModal();
    renderAuroraResults();
    await refreshAuroraPanel();
    showDialog({
      title: "Snapshot Aurora importé",
      message: data.duplicate
        ? "Ce zip a déjà été importé : aucun doublon créé."
        : "Le dossier SectorFiles a été extrait localement.",
      detail: `${data.snapshot.zip_name}\n${data.snapshot.sector_file_count} fichiers SectorFiles`,
    });
  } catch (error) {
    showDialog({
      title: "Import Aurora impossible",
      message: error.message || "Import impossible",
    });
    await refreshAuroraPanel();
  }
}


async function auroraAnalyze() {
  const uids = auroraCheckedUids();
  if (!auroraSelectedId || !uids.length) {
    return;
  }
  const analyzeBtn = $("auroraAnalyzeBtn");
  if (analyzeBtn) {
    analyzeBtn.disabled = true;
  }
  try {
    const response = await fetch("/api/aurora/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        uids,
        use_ai: Boolean($("auroraUseAiCheck")?.checked),
      }),
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.detail || "Analyse impossible");
    }
    auroraResults = data.result?.results || [];
    loadAuroraTreated();
    renderAuroraResults();
    openAuroraModal();
  } catch (error) {
    showDialog({
      title: "Analyse Aurora impossible",
      message: error.message || "Analyse impossible",
    });
  } finally {
    renderAuroraPanel();
  }
}


function setupAuroraEvents() {
  const panel = $("auroraPanel");
  if (!panel) {
    return;
  }

  addListener("auroraImportBtn", "click", () => {
    $("auroraFileInput")?.click();
  });

  addListener("auroraFileInput", "change", async (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    await auroraImportFile(file);
  });

  addListener("auroraAnalyzeBtn", "click", auroraAnalyze);

  panel.addEventListener("dragover", (event) => {
    event.preventDefault();
    panel.classList.add("aurora-drag");
  });

  panel.addEventListener("dragleave", () => {
    panel.classList.remove("aurora-drag");
  });

  panel.addEventListener("drop", async (event) => {
    event.preventDefault();
    panel.classList.remove("aurora-drag");
    const file = event.dataTransfer?.files?.[0];
    await auroraImportFile(file);
  });

  panel.addEventListener("click", async (event) => {
    const selectBtn = event.target.closest("[data-aurora-select]");
    const deleteBtn = event.target.closest("[data-aurora-delete]");
    const occBtn = event.target.closest("[data-aurora-path]");

    if (occBtn) {
      const path = occBtn.dataset.auroraPath;
      try {
        await navigator.clipboard.writeText(path);
      } catch (error) {
        console.error(error);
      }
      return;
    }

    if (selectBtn) {
      const response = await fetch("/api/aurora/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ snapshot_id: selectBtn.dataset.auroraSelect }),
      });
      const data = await response.json();
      if (!response.ok) {
        showDialog({
          title: "Sélection impossible",
          message: data.detail || "Sélection impossible",
        });
        return;
      }
      auroraResults = [];
      renderAuroraResults();
      auroraSelectedId = selectBtn.dataset.auroraSelect;
      renderAuroraPanel();
      return;
    }

    if (deleteBtn) {
      const snapshotId = deleteBtn.dataset.auroraDelete;
      const answer = await showDialog({
        title: "Supprimer ce snapshot ?",
        message:
          "Le snapshot Aurora importé sera supprimé définitivement " +
          "de cet ordinateur.",
        buttons: [
          {
            id: "cancel",
            label: "Annuler",
            kind: "ghost-soft",
          },
          {
            id: "ok",
            label: "Supprimer",
            kind: "danger",
          },
        ],
      });
      if (answer.button !== "ok") {
        return;
      }
      const response = await fetch("/api/aurora/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ snapshot_id: snapshotId }),
      });
      const data = await response.json();
      if (!response.ok) {
        showDialog({
          title: "Suppression impossible",
          message: data.detail || "Suppression impossible",
        });
        return;
      }
      auroraResults = [];
      closeAuroraModal();
      renderAuroraResults();
      await refreshAuroraPanel();
    }
  });

  addListener("auroraCollapseBtn", "click", () => {
    auroraPanelCollapsed = !auroraPanelCollapsed;
    try {
      localStorage.setItem(
        "aurora_panel_collapsed",
        auroraPanelCollapsed ? "1" : "0"
      );
    } catch (error) {
      console.error(error);
    }
    renderAuroraPanel();
  });

  addListener("auroraViewResultsBtn", "click", () => {
    if (auroraResults.length) {
      openAuroraModal();
    }
  });

  addListener("auroraModalClose", "click", closeAuroraModal);

  const backdrop = $("auroraModalBackdrop");
  if (backdrop) {
    backdrop.addEventListener("click", (event) => {
      if (event.target === backdrop) {
        closeAuroraModal();
      }
    });
  }

  addListener("auroraHideTreatedCheck", "change", (event) => {
    auroraHideTreated = Boolean(event.target.checked);
    renderAuroraResults();
  });

  const modalResults = $("auroraModalResults");
  if (modalResults) {
    modalResults.addEventListener("change", (event) => {
      const toggle = event.target.closest("[data-aurora-treated]");
      if (!toggle) {
        return;
      }
      const uid = toggle.dataset.auroraTreated;
      if (toggle.checked) {
        auroraTreatedUids.add(uid);
      } else {
        auroraTreatedUids.delete(uid);
      }
      saveAuroraTreated();
      renderAuroraResults();
    });

    modalResults.addEventListener("click", async (event) => {
      const occBtn = event.target.closest("[data-aurora-path]");
      if (!occBtn) {
        return;
      }
      try {
        await navigator.clipboard.writeText(occBtn.dataset.auroraPath);
      } catch (error) {
        console.error(error);
      }
    });
  }
}


/* ==========================================================================
   TABLEAU PRINCIPAL
   ========================================================================== */

function rowClasses(row) {
  const classes = [];

  if (
    row.checked &&
    activeTab !== "excluded"
  ) {
    classes.push("checked");
  }

  if (
    row.uid === selectedUid
  ) {
    classes.push("selected");
  }

  return classes.join(" ");
}


/* ==========================================================================
   RELANCE IA SUR UNE LIGNE (BOUTON ↻)
   ========================================================================== */

function isRegenEligible(row) {
  return (
    row.scope !== "military" &&
    row.category !== "Carte" &&
    !row.is_pagination
  );
}


function regenButtonHtml(row) {
  if (!isRegenEligible(row)) {
    return "";
  }

  return `
    <button
      class="regen-btn"
      data-regen="${row.uid}"
      title="Relancer l'IA sur cette ligne (résumé plus précis)"
    >↻</button>
  `;
}


async function regenerateItem(uid) {
  const buttons = Array.from(
    document.querySelectorAll(
      `[data-regen="${uid}"]`
    )
  );

  buttons.forEach((button) => {
    button.disabled = true;
    button.classList.add("is-loading");
  });

  try {
    const response = await fetch(
      `/api/item/${uid}/regenerate`,
      {
        method: "POST",
      }
    );

    const result = await response
      .json()
      .catch(() => ({}));

    if (!response.ok) {
      throw new Error(
        result.detail ||
          `Erreur ${response.status}`
      );
    }

    const index = sessionData.items.findIndex(
      (item) => item.uid === uid
    );

    if (index >= 0) {
      sessionData.items[index] = result.item;
    }

    sessionData.kpis = result.kpis;
    sessionData.ad_summary = result.ad_summary;
    sessionData.enroute_summary =
      result.enroute_summary;

    refreshCounters();
    renderOverview();
    renderMainTable();
  } catch (error) {
    buttons.forEach((button) => {
      button.disabled = false;
      button.classList.remove("is-loading");
    });

    await showDialog({
      title: "Relance IA impossible",
      message:
        (error && error.message) ||
        "Erreur inattendue lors de la relance.",
      detail:
        "L'ancien résumé de cette ligne n'a pas été modifié.",
    });
  }
}


/* ==========================================================================
   COMPARAISON AVEC LA BASE DE RÉFÉRENCE (BOUTON ⇄)
   ========================================================================== */

function isCompareEligible(row) {
  return Boolean(
    baseStatus &&
      baseStatus.loaded &&
      (!sessionData ||
        !baseStatusVolumeId ||
        baseStatusVolumeId ===
          getSessionVolumeId()) &&
      !row.is_pagination
  );
}


/* Comparaisons en cours (par ligne) : un nouveau rendu de la table
   pendant l'attente ne doit pas réactiver le bouton d'une ligne
   dont la comparaison tourne déjà. */
const compareInFlightUids = new Set();


function compareButtonHtml(row) {
  if (!isCompareEligible(row)) {
    return "";
  }

  const inFlight = compareInFlightUids.has(row.uid);

  return `
    <button
      class="btn-cmp${inFlight ? " is-loading" : ""}"
      data-compare="${row.uid}"
      title="Comparer au cycle de base (ancien → nouveau)"
      ${inFlight ? "disabled" : ""}
    >⇄</button>
  `;
}


function showBasePreview(
  title,
  html
) {
  const root = $("basePreview");

  root.classList.remove("hidden");

  $("basePreviewTitle").textContent =
    title || "";

  $("basePreviewText").innerHTML =
    html || "";
}


function hideCompareView() {
  $("compareView").classList.add("hidden");

  $("previewCanvas").classList.remove(
    "hidden"
  );

  $("compareImgBase").removeAttribute("src");
  $("compareImgNew").removeAttribute("src");

  compareState = null;

  closeCompareFs();
}


function hideBasePreview() {
  $("basePreview").classList.add("hidden");

  hideCompareView();
}


/* Vue côte à côte : base à gauche, amendement à droite, même
   échelle et défilement synchronisé pour garder les lignes alignées. */
function showCompareView(
  baseUrl,
  newUrl,
  baseInfo,
  item
) {
  compareState = {
    baseUrl,
    newUrl,
    baseLabel:
      `${baseInfo.ref}` +
      (baseInfo.date
        ? ` (${baseInfo.date})`
        : ""),
    newLabel:
      `${item.ref_aip} — ${item.page_label}`,
    blink: false,
  };

  $("compareLabelBase").textContent =
    `Base — ${compareState.baseLabel}`;

  $("compareLabelNew").textContent =
    `Amendement — ${compareState.newLabel}`;

  $("compareImgBase").src = baseUrl;
  $("compareImgNew").src = newUrl;

  $("previewCanvas").classList.add(
    "hidden"
  );

  $("compareView").classList.remove(
    "hidden"
  );

  applyZoom(zoomPct, false);
}


/* Défilement synchronisé (position absolue, bornée) : les deux
   pages A4 à la même largeur gardent leurs lignes alignées. */
function linkScroll(source, target) {
  let locked = false;

  const sync = (from, to) => {
    if (locked) {
      return;
    }

    locked = true;

    const max =
      to.scrollHeight - to.clientHeight;

    to.scrollTop =
      max > 0
        ? Math.min(from.scrollTop, max)
        : 0;

    window.requestAnimationFrame(() => {
      locked = false;
    });
  };

  source.addEventListener(
    "scroll",
    () => sync(source, target)
  );

  target.addEventListener(
    "scroll",
    () => sync(target, source)
  );
}


function setupCompareEvents() {
  linkScroll(
    $("compareColBase"),
    $("compareColNew")
  );

  linkScroll(
    $("fsScrollBase"),
    $("fsScrollNew")
  );

  $("compareFsBtn").addEventListener(
    "click",
    openCompareFs
  );

  $("fsCloseBtn").addEventListener(
    "click",
    closeCompareFs
  );

  $("fsBlinkBtn").addEventListener(
    "click",
    () => {
      if (compareState && compareState.blink) {
        swapFsVersion();
      } else {
        toggleFsBlink();
      }
    }
  );

  $("fsImgBase").addEventListener(
    "click",
    () => {
      if (compareState && compareState.blink) {
        swapFsVersion();
      }
    }
  );

  $("fsZoomInBtn").addEventListener(
    "click",
    () =>
      applyZoom(
        Math.min(400, zoomPct + 20),
        false
      )
  );

  $("fsZoomOutBtn").addEventListener(
    "click",
    () =>
      applyZoom(
        Math.max(40, zoomPct - 20),
        false
      )
  );

  $("fsZoomFitBtn").addEventListener(
    "click",
    () => applyZoom(100, false)
  );
}


function onFsKeydown(event) {
  if (event.key === "Escape") {
    event.preventDefault();
    closeCompareFs();
    return;
  }

  if (
    event.key === " " &&
    compareState &&
    compareState.blink
  ) {
    event.preventDefault();
    swapFsVersion();
  }
}


function openCompareFs() {
  if (!compareState) {
    return;
  }

  $("compareFsTitle").textContent =
    `Comparaison — Base ${compareState.baseLabel}` +
    ` vs Amendement ${compareState.newLabel}`;

  $("fsHeadBase").textContent =
    `Base — ${compareState.baseLabel}`;

  $("fsImgBase").src = compareState.baseUrl;
  $("fsImgBase").dataset.version = "base";
  $("fsImgNew").src = compareState.newUrl;

  $("compareFsCols").classList.remove(
    "blink"
  );

  $("fsBlinkBtn").classList.remove("is-on");
  $("fsBlinkBtn").textContent =
    "◉ Avant/après";

  compareState.blink = false;

  $("compareFs").classList.remove("hidden");

  applyZoom(zoomPct, false);

  document.addEventListener(
    "keydown",
    onFsKeydown
  );
}


function closeCompareFs() {
  const root = $("compareFs");

  if (root.classList.contains("hidden")) {
    return;
  }

  root.classList.add("hidden");

  document.removeEventListener(
    "keydown",
    onFsKeydown
  );
}


/* Bascule avant/après : un seul cadre, la position de défilement est
   conservée — idéal pour repérer un changement par clignement. */
function toggleFsBlink() {
  if (!compareState) {
    return;
  }

  compareState.blink = true;

  $("compareFsCols").classList.add("blink");

  $("fsBlinkBtn").classList.add("is-on");

  const img = $("fsImgBase");
  img.src = compareState.baseUrl;
  img.dataset.version = "base";

  $("fsHeadBase").textContent =
    `Base — ${compareState.baseLabel}` +
    " (Espace ou clic : basculer)";
}


function swapFsVersion() {
  if (
    !compareState ||
    !compareState.blink
  ) {
    return;
  }

  const img = $("fsImgBase");
  const showingBase =
    img.dataset.version !== "new";

  if (showingBase) {
    img.src = compareState.newUrl;
    img.dataset.version = "new";

    $("fsHeadBase").textContent =
      `Amendement — ${compareState.newLabel}` +
      " (Espace ou clic : basculer)";
  } else {
    img.src = compareState.baseUrl;
    img.dataset.version = "base";

    $("fsHeadBase").textContent =
      `Base — ${compareState.baseLabel}` +
      " (Espace ou clic : basculer)";
  }
}


async function compareItem(uid) {
  if (compareInFlightUids.has(uid)) {
    return;
  }

  compareInFlightUids.add(uid);

  const buttons = Array.from(
    document.querySelectorAll(
      `[data-compare="${uid}"]`
    )
  );

  buttons.forEach((button) => {
    button.disabled = true;
    button.classList.add("is-loading");
  });

  try {
    const response = await fetch(
      `/api/item/${uid}/compare`,
      {
        method: "POST",
      }
    );

    const result = await response
      .json()
      .catch(() => ({}));

    if (!response.ok) {
      throw new Error(
        result.detail ||
          `Erreur ${response.status}`
      );
    }

    const warningHtml = result.warning
      ? `<div class="base-warning">⚠ ${esc(
          result.warning
        )}</div>`
      : "";

    if (result.status === "ok") {
      const index =
        sessionData.items.findIndex(
          (item) => item.uid === uid
        );

      if (index >= 0) {
        sessionData.items[index] =
          result.item;
      }

      sessionData.kpis = result.kpis;
      sessionData.ad_summary =
        result.ad_summary;
      sessionData.enroute_summary =
        result.enroute_summary;

      /* Libérée avant le rendu pour que le nouveau bouton soit actif. */
      compareInFlightUids.delete(uid);

      refreshCounters();
      renderOverview();
      renderMainTable();

      const baseLabel =
        `${result.base.ref}` +
        (result.base.date
          ? ` (${result.base.date})`
          : "");

      showBasePreview(
        `Comparaison au cycle de base — ${baseLabel}`,
        `${warningHtml}<strong>« ancien → nouveau » :</strong><br/>${esc(
          result.item.summary || ""
        )}`
      );

      const boxParameter = result.item.bbox
        ? `?box=${result.item.bbox.join(",")}`
        : "";

      showCompareView(
        `/api/base/image?ref=${encodeURIComponent(
          result.base.ref
        )}&volume_id=${encodeURIComponent(
          getSessionVolumeId()
        )}`,
        `/api/page/${sessionData.session_id}/${
          result.item.pdf_page_num
        }${boxParameter}`,
        result.base,
        result.item
      );
    } else {
      hideCompareView();

      showBasePreview(
        "Comparaison au cycle de base",
        `${warningHtml}${esc(
          result.message || ""
        )}`
      );
    }
  } catch (error) {
    compareInFlightUids.delete(uid);

    /* Les boutons ont pu être recréés par un rendu pendant l'attente :
       on réactive ceux qui existent dans le DOM actuel. */
    document
      .querySelectorAll(`[data-compare="${uid}"]`)
      .forEach((button) => {
        button.disabled = false;
        button.classList.remove("is-loading");
      });

    if (
      ((error && error.message) || "").includes("déjà en cours")
    ) {
      await showDialog({
        title: "Comparaison déjà en cours",
        message:
          "Une comparaison tourne déjà pour cette ligne : " +
          "laisse-la se terminer, la synthèse sera mise à jour " +
          "automatiquement.",
        detail:
          "Si tu viens de recharger la page, rouvre l'analyse " +
          "pour voir le résultat.",
      });
    } else {
      await showDialog({
        title: "Comparaison impossible",
        message:
          (error && error.message) ||
          "Erreur inattendue lors de la comparaison.",
        detail:
          "La synthèse de cette ligne n'a pas été modifiée.",
      });
    }

    return;
  }

  compareInFlightUids.delete(uid);

  document
    .querySelectorAll(`[data-compare="${uid}"]`)
    .forEach((button) => {
      button.disabled = false;
      button.classList.remove("is-loading");
    });
}


/* ==========================================================================
   BASE DE RÉFÉRENCE (MENU D'ACCUEIL)
   ========================================================================== */

async function refreshBaseStatus(
  volumeId = baseVolumeId
) {
  baseStatusVolumeId = volumeId;

  try {
    const response = await fetch(
      `/api/base/status?volume_id=${encodeURIComponent(
        volumeId
      )}`
    );

    baseStatus = await response.json();
  } catch (error) {
    console.error(error);
    baseStatus = null;
  }

  renderBasePanel();
}


function renderBasePanel() {
  const line = $("baseStatusLine");
  const banner = $("baseStaleBanner");
  const deleteButton = $("deleteBaseBtn");

  if (baseStatus && baseStatus.loaded) {
    const lastOp = baseStatus.last_op || {};

    const lastLabel =
      lastOp.type === "transfer"
        ? `dernier transfert : cycle ${lastOp.cycle || "?"}`
        : lastOp.type === "import"
        ? `import initial : cycle ${lastOp.cycle || "?"}`
        : "";

    line.textContent =
      `Base ${baseStatus.volume_label || ""} — ` +
      `Cycle ${baseStatus.cycle || "?"} — ` +
      `${baseStatus.page_count} page(s) — ` +
      `${lastLabel}`;

    deleteButton.classList.remove("hidden");
  } else {
    const volume = getVolumeById(baseStatusVolumeId);

    line.textContent =
      `Aucune base de référence chargée` +
      (volume ? ` pour ${volume.label}` : "") +
      ".";

    deleteButton.classList.add("hidden");
  }

  if (baseStatus && baseStatus.stale) {
    banner.classList.remove("hidden");

    banner.textContent =
      `📦 La base ${baseStatus.volume_label || ""} ` +
      `est au cycle ${baseStatus.cycle} ` +
      `(${baseStatus.page_count} pages) : aucun transfert ` +
      `pour le cycle ${
        baseStatus.current_cycle ||
        baseStatus.current_month
      } en cours. ` +
      `Pense à la mettre à jour depuis une analyse.`;
  } else {
    banner.classList.add("hidden");
    banner.textContent = "";
  }

  /* Les boutons ⇄ des tableaux suivent la présence de la base. */
  if (sessionData) {
    renderMainTable();
  }
}


function promptCycleDialog({
  title,
  message,
  detail,
  confirmLabel,
}) {
  const now = new Date();

  const currentCycle =
    (baseStatus && baseStatus.current_cycle) ||
    `${now.getMonth() + 1}/${now.getFullYear()}`;

  return showDialog({
    title,
    message,
    detail,
    input: {
      value: String(currentCycle),
      placeholder: "12/2026",
    },
    buttons: [
      {
        id: "cancel",
        label: "Annuler",
        kind: "ghost-soft",
      },
      {
        id: "ok",
        label: confirmLabel,
        kind: "primary",
      },
    ],
  });
}


/* ==========================================================================
   MERGE VERS LA BASE DE RÉFÉRENCE (VUE D'ENSEMBLE)
   ========================================================================== */

function mergeOpLabel(type) {
  if (type === "import") {
    return "Import initial";
  }

  if (type === "transfer") {
    return "Transfert";
  }

  return "Merge";
}


function mergeOpCounts(op) {
  if (op.type === "import") {
    return {
      added: op.pages ?? 0,
      updated: "—",
      skipped: "—",
    };
  }

  return {
    added: op.pages_added ?? 0,
    updated: op.pages_updated ?? 0,
    skipped: op.pages_skipped ?? 0,
  };
}


function analysisCycleLabel() {
  const raw = String(
    (sessionData &&
      sessionData.meta &&
      sessionData.meta.full_cycle) ||
    ""
  ).trim();

  const match = raw.match(
    /^(\d{1,2})(?:\s*\/\s*(\d{4}))?$/
  );

  if (!match) {
    return "";
  }

  return (
    `${match[1].padStart(2, "0")}/` +
    `${match[2] || new Date().getFullYear()}`
  );
}


function renderMergeState(history) {
  const card = $("mergeCard");
  const badge = $("mergeStateBadge");
  const button = $("mergePreviewBtn");

  card.classList.remove(
    "state-todo",
    "state-done"
  );

  badge.classList.remove(
    "is-todo",
    "is-done"
  );

  const analysisLabel =
    analysisCycleLabel();

  if (!analysisLabel) {
    badge.classList.add("hidden");
    button.dataset.idleLabel =
      "Préanalyser le merge";
    return;
  }

  const baseYear = Number(
    String(
      (history && history.cycle) || ""
    ).split("/")[1]
  ) || 0;

  const baseNum =
    (history && history.loaded &&
      Number(history.cycle_num)) ||
    0;

  const analysisYear = Number(
    analysisLabel.split("/")[1]
  );

  const analysisNum = Number(
    analysisLabel.split("/")[0]
  );

  /* La base couvre-t-elle déjà ce cycle (ou au-delà) ? */
  const isDone = Boolean(
    baseNum &&
      (baseYear > analysisYear ||
        (baseYear === analysisYear &&
          baseNum >= analysisNum))
  );

  if (!baseNum) {
    badge.textContent =
      `⬤ Base absente — merger le cycle ` +
      `${analysisLabel}`;
    badge.classList.add("is-todo");
  } else if (!isDone) {
    badge.textContent =
      `⬤ Cycle ${analysisLabel} à merger`;
    badge.classList.add("is-todo");
  } else {
    const op = ((history && history.ops) || []).find(
      (candidate) =>
        candidate.cycle === analysisLabel
    );

    let when = "";

    const atMatch = String(
      (op && op.at) || ""
    ).match(
      /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/
    );

    if (atMatch) {
      when =
        ` — mergé le ${atMatch[3]}/${atMatch[2]}` +
        ` à ${atMatch[4]}:${atMatch[5]}`;
    }

    badge.textContent =
      `✓ Cycle ${analysisLabel} dans la base` +
      when;
    badge.classList.add("is-done");
  }

  badge.classList.remove("hidden");

  card.classList.add(
    isDone ? "state-done" : "state-todo"
  );

  button.dataset.idleLabel = isDone
    ? "Re-merger ce cycle"
    : "Préanalyser le merge";

  if (!button.disabled) {
    button.textContent =
      button.dataset.idleLabel;
  }
}


function setPreviewRunning(running) {
  const button = $("mergePreviewBtn");

  if (running) {
    button.disabled = true;
    $("mergeCycleInput").disabled = true;
    button.innerHTML =
      `<span class="spinner"></span> ` +
      "Aperçu en cours…";
  } else {
    button.disabled = false;
    $("mergeCycleInput").disabled = false;
    setMergeRunning(false);
  }
}


async function refreshMergeCard() {
  if (!sessionData) {
    return;
  }

  const cycleInput = $("mergeCycleInput");

  const detected =
    (sessionData.meta &&
      sessionData.meta.full_cycle) ||
    "";

  if (!cycleInput.value && detected) {
    cycleInput.value = detected;
  }

  try {
    const response = await fetch(
      `/api/base/history?volume_id=${encodeURIComponent(
        getSessionVolumeId()
      )}`
    );

    const history = await response
      .json()
      .catch(() => ({}));

    const ops = history.ops || [];

    $("mergeHistoryBody").innerHTML = ops.length
      ? ops
          .map((op) => {
            const counts = mergeOpCounts(op);

            return `
              <tr>
                <td>${esc(op.cycle || "—")}</td>
                <td>${esc(
                  String(op.at || "")
                    .replace("T", " ")
                    .slice(0, 16)
                )}</td>
                <td>${esc(
                  mergeOpLabel(op.type)
                )}</td>
                <td>${esc(op.source || "—")}</td>
                <td>${esc(String(counts.added))}</td>
                <td>${esc(
                  String(counts.updated)
                )}</td>
                <td>${esc(
                  String(counts.skipped)
                )}</td>
              </tr>
            `;
          })
          .join("")
      : `
          <tr>
            <td
              colspan="7"
              class="empty-table-message"
            >
              Aucune opération pour l’instant.
            </td>
          </tr>
        `;

    const summary = $("mergeSummaryLine");

    if (history.loaded) {
      summary.textContent =
        `Base : cycle ${history.cycle || "—"}` +
        ` — ${history.page_count || 0} page(s).` +
        (ops.length
          ? ` Dernière opération : ${
              mergeOpLabel(ops[0].type)
            } (${ops[0].cycle || "—"}).`
          : "");

      summary.classList.remove("hidden");
    } else {
      summary.classList.add("hidden");
    }

    renderMergeState(history);
  } catch (error) {
    console.error(error);
  }
}


function setMergeRunning(running) {
  const button = $("mergePreviewBtn");

  if (running) {
    button.disabled = true;
    button.dataset.idleLabel =
      button.dataset.idleLabel ||
      button.textContent;
    button.textContent = "⏳ Merge en cours…";
  } else {
    button.disabled = false;
    button.textContent =
      button.dataset.idleLabel ||
      "Préanalyser le merge";
  }
}


function updateMergeProgress(status) {
  const pct = Math.max(
    0,
    Math.min(100, Number(status.progress) || 0)
  );

  $("mergeProgressFill").style.width =
    `${pct}%`;

  $("mergeProgressPct").textContent =
    `${Math.round(pct)} %`;

  $("mergeProgressMsg").textContent =
    status.message || "Merge en cours…";
}


function flashMergeCard(kind) {
  const card = $("mergeCard");

  card.classList.remove(
    "flash-ok",
    "flash-error"
  );

  /* Reflow : rejoue l'animation même si elle vient de se terminer. */
  void card.offsetWidth;

  card.classList.add(
    kind === "error" ? "flash-error" : "flash-ok"
  );

  window.setTimeout(() => {
    card.classList.remove(
      "flash-ok",
      "flash-error"
    );
  }, 1600);
}


function finishMergeRun(status) {
  $("mergeProgressBox").classList.add(
    "hidden"
  );

  setMergeRunning(false);

  if (status && status.error) {
    flashMergeCard("error");

    showDialog({
      title: "Merge impossible",
      message: status.error,
      detail:
        "La Base n'a pas été laissée dans un " +
        "état incohérent (une opération " +
        "interrompue est reprise automatiquement).",
    });

    return;
  }

  flashMergeCard("ok");

  refreshBaseStatus();

  refreshMergeCard().then(() => {
    const summary = $("mergeSummaryLine");

    summary.classList.remove("slide-in");
    void summary.offsetWidth;
    summary.classList.add("slide-in");

    const firstRow = $(
      "mergeHistoryBody"
    ).querySelector("tr");

    if (firstRow) {
      firstRow.classList.add("row-new");
    }
  });
}


function pollMergeRun() {
  /* Même tolérance que le polling principal : un échec transitoire
     de /api/status ne doit pas faire échouer un merge en cours. */
  let pollFailures = 0;

  const timer = window.setInterval(
    async () => {
      try {
        const response = await fetch(
          "/api/status"
        );

        const status = await response.json();

        pollFailures = 0;

        updateMergeProgress(status);

        if (!status.running) {
          window.clearInterval(timer);
          finishMergeRun(status);
        }
      } catch (error) {
        pollFailures += 1;

        if (pollFailures < 15) {
          return;
        }

        window.clearInterval(timer);

        finishMergeRun({
          error:
            (error && error.message) ||
            "Erreur de suivi du merge.",
        });
      }
    },
    600
  );
}


function setupMergeEvents() {
  $("mergePreviewBtn").addEventListener(
    "click",
    async () => {
      if (!sessionData) {
        return;
      }

      const cycle = $("mergeCycleInput")
        .value.trim();

      if (!cycle) {
        await showDialog({
          title: "Cycle requis",
          message:
            "Précisez le numéro de cycle AIRAC " +
            "en cours de fusion (ex. « 13/2026 ») " +
            "avant de lancer le merge.",
          detail:
            "Ce cycle identifie les données " +
            "ajoutées dans la Base et alimente " +
            "le rappel de mise à jour.",
        });

        return;
      }

      let preview;

      setPreviewRunning(true);

      try {
        const response = await fetch(
          "/api/base/merge/preview",
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              analysis_id: sessionData.session_id,
              cycle,
            }),
          }
        );

        preview = await response
          .json()
          .catch(() => ({}));

        if (!response.ok) {
          throw new Error(
            preview.detail ||
              `Erreur ${response.status}`
          );
        }
      } catch (error) {
        setPreviewRunning(false);

        await showDialog({
          title: "Aperçu du merge impossible",
          message:
            (error && error.message) ||
            "Erreur inattendue.",
        });

        return;
      }

      setPreviewRunning(false);

      const answer = await showDialog({
        title: "Confirmer le merge",
        message:
          `Cycle ${preview.cycle} — ` +
          `${preview.to_update} page(s) seront ` +
          "mises à jour (écrasées), " +
          `${preview.to_add} page(s) ajoutée(s), ` +
          `${preview.ignored_no_ref} page(s) sans ` +
          "référence ignorée(s), " +
          `${preview.ignored_older_amdt} page(s) en ` +
          "regard non fusionnée(s)." +
          (preview.base_exists
            ? ""
            : " La base sera créée."),
        detail:
          (preview.warning
            ? `⚠ ${preview.warning}`
            : "") ||
          "Cette opération remplace les pages " +
            "existantes de la base et est exécutée " +
            "en un seul bloc, toutes les pages " +
            "d'un coup.",
        buttons: [
          {
            id: "cancel",
            label: "Annuler",
          },
          {
            id: "ok",
            label: "Confirmer le merge",
            kind: "primary",
          },
        ],
      });

      if (answer.button !== "ok") {
        return;
      }

      try {
        const response = await fetch(
          "/api/base/merge",
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              analysis_id: sessionData.session_id,
              cycle,
            }),
          }
        );

        const result = await response
          .json()
          .catch(() => ({}));

        if (!response.ok) {
          throw new Error(
            result.detail ||
              `Erreur ${response.status}`
          );
        }

        $("mergeProgressFill").style.width =
          "0%";

        $("mergeProgressPct").textContent =
          "0 %";

        $("mergeProgressMsg").textContent =
          "Préparation du merge…";

        $("mergeProgressBox").classList.remove(
          "hidden"
        );

        setMergeRunning(true);
        pollMergeRun();
      } catch (error) {
        await showDialog({
          title: "Merge impossible",
          message:
            (error && error.message) ||
            "Erreur inattendue.",
        });
      }
    }
  );
}


function setupBaseEvents() {
  const fileInput = $("baseFileInput");
  const volumeSelect = $("baseVolumeSelect");

  if (volumeSelect) {
    volumeSelect.addEventListener(
      "change",
      () => {
        baseVolumeId =
          volumeSelect.value ||
          defaultVolumeId;
        refreshBaseStatus(baseVolumeId);
      }
    );
  }

  $("baseImportBtn").addEventListener(
    "click",
    () => fileInput.click()
  );

  fileInput.addEventListener(
    "change",
    async () => {
      const file = fileInput.files[0];
      fileInput.value = "";

      if (!file) {
        return;
      }

      const answer = await promptCycleDialog({
        title: "Importer le PDF de base",
        message:
          "Quel numéro de cycle AIRAC ce PDF représente-t-il ?",
        detail:
          "Ex. « 12 » ou « 12/2026 ». La base existante sera remplacée.",
        confirmLabel: "Importer",
      });

      if (answer.button !== "ok") {
        return;
      }

      const body = new FormData();
      body.append("file", file);
      body.append(
        "cycle",
        (answer.input || "").trim()
      );
      body.append("volume_id", baseVolumeId);

      setSettingsImportPrep();

      try {
        const response = await fetch(
          "/api/base/import",
          {
            method: "POST",
            body,
          }
        );

        const result = await response
          .json()
          .catch(() => ({}));

        if (!response.ok) {
          throw new Error(
            result.detail ||
              `Erreur ${response.status}`
          );
        }

        startPolling(
          false,
          async () => {
            await refreshBaseStatus();
          },
          "settings"
        );
      } catch (error) {
        setSettingsImportDone(
          false,
          (error && error.message) ||
            "Erreur inattendue."
        );

        await showDialog({
          title: "Import impossible",
          message:
            (error && error.message) ||
            "Erreur inattendue.",
        });
      }
    }
  );

  $("deleteBaseBtn").addEventListener(
    "click",
    async () => {
      const answer = await showDialog({
        title:
          "Supprimer la base de référence",
        message:
          "Supprimer définitivement la base " +
          `du volume ${getVolumeById(baseVolumeId)?.label || baseVolumeId} ` +
          (baseStatus
            ? `(${baseStatus.page_count} pages, ` +
              `cycle ${baseStatus.cycle})`
            : "") +
          " ?",
        detail:
          "Les pages stockées (images + textes) " +
          "seront effacées. Tu pourras importer " +
          "une nouvelle base ensuite.",
        buttons: [
          {
            id: "cancel",
            label: "Annuler",
            kind: "ghost-soft",
          },
          {
            id: "ok",
            label: "Supprimer",
            kind: "danger",
          },
        ],
      });

      if (answer.button !== "ok") {
        return;
      }

      try {
        const response = await fetch(
          `/api/base?volume_id=${encodeURIComponent(
            baseVolumeId
          )}`,
          {
            method: "DELETE",
          }
        );

        const result = await response
          .json()
          .catch(() => ({}));

        if (!response.ok) {
          throw new Error(
            result.detail ||
              `Erreur ${response.status}`
          );
        }

        await refreshBaseStatus();
      } catch (error) {
        await showDialog({
          title: "Suppression impossible",
          message:
            (error && error.message) ||
            "Erreur inattendue.",
        });
      }
    }
  );
}


function actionButtons(row) {
  return `
    <div class="row-actions">
      <button
        class="btn-check ${
          row.checked
            ? "is-checked"
            : ""
        }"
        data-check="${row.uid}"
        title="${
          row.checked
            ? "Retirer des relevées"
            : "Marquer comme relevée"
        }"
      >
        ✓
      </button>

      ${regenButtonHtml(row)}

      ${compareButtonHtml(row)}

      <button
        class="btn-del"
        data-delete="${row.uid}"
        title="Écarter ce changement"
      >
        ✕
      </button>
    </div>
  `;
}


function matchesMainFilters(
  row,
  query,
  group,
  subtype,
  tagFilter,
  hideChecked
) {
  if (
    hideChecked &&
    row.checked
  ) {
    return false;
  }

  if (
    tagFilter &&
    row.tag !== tagFilter
  ) {
    return false;
  }

  if (
    subtype &&
    row.category !== subtype
  ) {
    return false;
  }

  if (group) {
    if (
      activeTab === "enroute" &&
      row.category !== group
    ) {
      return false;
    }

    if (
      [
        "airports",
        "military",
      ].includes(activeTab) &&
      row.oaci !== group
    ) {
      return false;
    }

    if (
      activeTab === "checked" &&
      row.scope !== group
    ) {
      return false;
    }

    if (
      activeTab === "excluded" &&
      row.exclude_source !== group
    ) {
      return false;
    }
  }

  if (!query) {
    return true;
  }

  return `
    ${row.oaci}
    ${row.ad_name}
    ${row.category}
    ${row.ref_aip}
    ${row.action}
    ${row.tag}
    ${row.summary}
    ${row.extrait_brut}
    ${row.exclude_reason}
  `
    .toLowerCase()
    .includes(query);
}


function renderMainTable() {
  if (typeof renderAuroraPanel === "function") {
    renderAuroraPanel();
  }
  if (
    !sessionData ||
    activeTab === "overview"
  ) {
    return;
  }

  const query =
    $("searchInput")
      .value
      .trim()
      .toLowerCase();

  const group =
    $("groupFilter").value;

  const subtype =
    $("subFilter").value;

  const tagFilter =
    $("tagFilter").value;

  const hideChecked =
    $("hideCheckedCheck")
      .checked;

  if (activeTab === "enroute") {
    renderEnrouteTable(
      query,
      group,
      tagFilter,
      hideChecked
    );

  } else if (
    [
      "airports",
      "military",
    ].includes(activeTab)
  ) {
    renderAirportTable(
      query,
      group,
      subtype,
      tagFilter,
      hideChecked
    );

  } else if (
    activeTab === "checked"
  ) {
    renderCheckedTable(
      query,
      group,
      tagFilter
    );

  } else {
    renderExcludedTable(
      query,
      group
    );
  }

  $("visibleCount").textContent =
    `${visibleRows.length} élément(s)`;

  attachMainTableEvents();
}


function renderEnrouteTable(
  query,
  group,
  tagFilter,
  hideChecked
) {
  visibleRows =
    sessionData.items.filter(
      (row) =>
        !row.excluded &&
        row.scope === "enroute" &&
        matchesMainFilters(
          row,
          query,
          group,
          "",
          tagFilter,
          hideChecked
        )
    );

  $("splitTableHead").innerHTML = `
    <tr>
      <th>Catégorie</th>
      <th>Référence</th>
      <th>Page</th>
      <th>Action</th>
      <th>Tag</th>
      <th>Synthèse</th>
      <th></th>
    </tr>
  `;

  $("splitTableBody").innerHTML =
    visibleRows
      .map(
        (row) => `
          <tr
            data-uid="${row.uid}"
            class="${rowClasses(row)}"
          >
            <td>
              ${badgeHtml(row.category)}
            </td>

            <td>
              <strong>
                ${esc(row.ref_aip)}
              </strong>
            </td>

            <td>
              ${esc(row.page_label)}
            </td>

            <td>
              ${badgeHtml(row.action)}
            </td>

            <td>
              ${tagPillHtml(row)}
            </td>

            <td>
              ${esc(
                row.summary ||
                row.extrait_brut
                  .slice(0, 150)
              )}
            </td>

            <td>
              ${actionButtons(row)}
            </td>
          </tr>
        `
      )
      .join("");
}


function renderAirportTable(
  query,
  group,
  subtype,
  tagFilter,
  hideChecked
) {
  const scope =
    activeTab === "military"
      ? "military"
      : "airport";

  visibleRows =
    sessionData.items.filter(
      (row) =>
        !row.excluded &&
        row.scope === scope &&
        matchesMainFilters(
          row,
          query,
          group,
          subtype,
          tagFilter,
          hideChecked
        )
    );

  $("splitTableHead").innerHTML = `
    <tr>
      <th>OACI</th>
      <th>Type</th>
      <th>Carte / Page</th>
      <th>Page</th>
      <th>Action</th>
      <th>Tag</th>
      <th>Détail</th>
      <th></th>
    </tr>
  `;

  $("splitTableBody").innerHTML =
    visibleRows
      .map(
        (row) => `
          <tr
            data-uid="${row.uid}"
            class="${rowClasses(row)}"
          >
            <td>
              <strong>
                ${esc(row.oaci)}
              </strong>

              <br />

              <small>
                ${esc(row.ad_name)}
              </small>
            </td>

            <td>
              ${badgeHtml(row.category)}
            </td>

            <td>
              <strong>
                ${esc(row.ref_aip)}
              </strong>
            </td>

            <td>
              ${esc(row.page_label)}
            </td>

            <td>
              ${badgeHtml(row.action)}
            </td>

            <td>
              ${tagPillHtml(row)}
            </td>

            <td>
              ${esc(
                row.summary ||
                row.extrait_brut
                  .slice(0, 150)
              )}
            </td>

            <td>
              ${actionButtons(row)}
            </td>
          </tr>
        `
      )
      .join("");
}


function renderCheckedTable(
  query,
  group,
  tagFilter
) {
  const excelFilterEl = $("excelFilter");
  const excelMode = excelFilterEl ? excelFilterEl.value : "";

  visibleRows =
    sessionData.items.filter(
      (row) =>
        !row.excluded &&
        row.checked &&
        (excelMode === "logged"
          ? Boolean(row.excel_logged)
          : excelMode === "pending"
            ? !row.excel_logged
            : true) &&
        matchesMainFilters(
          row,
          query,
          group,
          "",
          tagFilter,
          false
        )
    );

  $("splitTableHead").innerHTML = `
    <tr>
      <th>Section</th>
      <th>Référence</th>
      <th>Page</th>
      <th>Action</th>
      <th>Tag</th>
      <th>Détail</th>
      <th></th>
    </tr>
  `;

  $("splitTableBody").innerHTML =
    visibleRows.length
      ? visibleRows
          .map(
            (row) => `
              <tr
                data-uid="${row.uid}"
                class="${rowClasses(row)}${
                  row.excel_logged ? " is-excel-logged" : ""
                }"
              >
                <td>
                  ${
                    row.scope ===
                    "enroute"
                      ? badgeHtml(
                          row.category
                        )
                      : esc(row.oaci)
                  }
                </td>

                <td>
                  ${esc(row.ref_aip)}
                </td>

                <td>
                  ${esc(row.page_label)}
                </td>

                <td>
                  ${badgeHtml(row.action)}
                </td>

                <td>
                  ${tagPillHtml(row)}
                </td>

                <td>
                  ${esc(
                    row.summary ||
                    row.extrait_brut
                      .slice(0, 150)
                  )}
                </td>

                <td>
                  ${regenButtonHtml(row)}
                  ${compareButtonHtml(row)}
                  <button
                    class="btn-excel${
                      row.excel_logged ? " is-logged" : ""
                    }"
                    data-excel-toggle="${
                      row.uid
                    }"
                    data-excel-value="${
                      row.excel_logged ? "0" : "1"
                    }"
                    title="${
                      row.excel_logged
                        ? "Marquée comme saisie dans Excel (cliquer pour retirer)"
                        : "Marquer comme saisie dans le fichier Excel de relevé"
                    }"
                  >
                    Excel
                  </button>
                  <button
                    class="btn-restore"
                    data-uncheck="${
                      row.uid
                    }"
                  >
                    ↩ Retirer
                  </button>
                </td>
              </tr>
            `
          )
          .join("")
      : `
          <tr>
            <td
              colspan="7"
              class="empty-table-message"
            >
              Aucune modification relevée ou cochée.
            </td>
          </tr>
        `;
}


function renderExcludedTable(
  query,
  group
) {
  visibleRows =
    sessionData.items.filter(
      (row) =>
        row.excluded &&
        matchesMainFilters(
          row,
          query,
          group,
          "",
          "",
          false
        )
    );

  $("splitTableHead").innerHTML = `
    <tr>
      <th>Origine</th>
      <th>Raison</th>
      <th>Référence</th>
      <th>Page</th>
      <th>Détail</th>
      <th></th>
    </tr>
  `;

  $("splitTableBody").innerHTML =
    visibleRows
      .map(
        (row) => `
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
                row.exclude_source ===
                "manual"
                  ? "Manuel"
                  : "Auto"
              )}
            </td>

            <td>
              ${esc(
                row.exclude_reason
              )}
            </td>

            <td>
              ${esc(row.ref_aip)}
            </td>

            <td>
              ${esc(row.page_label)}
            </td>

            <td>
              ${esc(
                row.summary ||
                row.extrait_brut
                  .slice(0, 150)
              )}
            </td>

            <td>
              ${regenButtonHtml(row)}
              ${compareButtonHtml(row)}
              <button
                class="btn-restore"
                data-restore="${row.uid}"
              >
                ↩ Restaurer
              </button>
            </td>
          </tr>
        `
      )
      .join("");
}


/* ==========================================================================
   ÉVÉNEMENTS DU TABLEAU PRINCIPAL
   ========================================================================== */

function attachMainTableEvents() {
  document
    .querySelectorAll(
      "#splitTableBody tr[data-uid]"
    )
    .forEach((rowElement) => {
      rowElement.addEventListener(
        "click",
        (event) => {
          if (
            event.target.closest(
              "button"
            )
          ) {
            return;
          }

          /* Fin d'un glissé de sélection : ne pas changer de ligne, sinon
             l'aperçu se recharge et la sélection copiée est perdue. */
          if (
            selectionInsideElement(
              rowElement.closest("table") ||
                rowElement
            )
          ) {
            return;
          }

          const row =
            visibleRows.find(
              (candidate) =>
                candidate.uid ===
                rowElement.dataset.uid
            );

          if (row) {
            selectMainRow(row);
          }
        }
      );
    });

  document
    .querySelectorAll(
      "[data-check]"
    )
    .forEach((button) => {
      button.addEventListener(
        "click",
        (event) => {
          event.stopPropagation();

          const row =
            sessionData.items.find(
              (candidate) =>
                candidate.uid ===
                button.dataset.check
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

  document
    .querySelectorAll(
      "[data-delete]"
    )
    .forEach((button) => {
      button.addEventListener(
        "click",
        (event) => {
          event.stopPropagation();

          toggleExclude(
            button.dataset.delete,
            true
          );
        }
      );
    });

  document
    .querySelectorAll(
      "[data-restore]"
    )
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

  document
    .querySelectorAll(
      "[data-uncheck]"
    )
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

  document
    .querySelectorAll(
      "[data-excel-toggle]"
    )
    .forEach((button) => {
      button.addEventListener(
        "click",
        (event) => {
          event.stopPropagation();

          toggleExcelLogged(
            button.dataset.excelToggle,
            button.dataset.excelValue === "1"
          );
        }
      );
    });

  document
    .querySelectorAll(
      "[data-regen]"
    )
    .forEach((button) => {
      button.addEventListener(
        "click",
        (event) => {
          event.stopPropagation();

          regenerateItem(
            button.dataset.regen
          );
        }
      );
    });

  document
    .querySelectorAll(
      "[data-compare]"
    )
    .forEach((button) => {
      button.addEventListener(
        "click",
        (event) => {
          event.stopPropagation();

          compareItem(
            button.dataset.compare
          );
        }
      );
    });
}


/* ==========================================================================
   COCHER / ÉCARTER
   ========================================================================== */

let AVAILABLE_TAGS = [];
let TAG_COLORS = {};
let TAG_DEFAULT_COLORS = {};
let tagMenuEl = null;


function parseHexColor(hex) {
  const match = /^#?([0-9a-f]{6})$/i.exec(hex || "");
  if (!match) {
    return null;
  }
  const v = match[1];
  return [
    parseInt(v.slice(0, 2), 16),
    parseInt(v.slice(2, 4), 16),
    parseInt(v.slice(4, 6), 16),
  ];
}


function mixHexColor(hex, target, ratio) {
  const rgb = parseHexColor(hex) || [100, 116, 139];
  const out = rgb.map((c, i) =>
    Math.round(c + (target[i] - c) * ratio)
  );
  return (
    "#" +
    out
      .map((c) => c.toString(16).padStart(2, "0"))
      .join("")
  );
}


function tagStyleAttr(tag) {
  const color = TAG_COLORS[tag] || "#64748b";
  const background = mixHexColor(color, [255, 255, 255], 0.82);
  const text = mixHexColor(color, [0, 0, 0], 0.38);
  return (
    `background:${background};` +
    `border-color:${color};` +
    `color:${text};`
  );
}


function closeTagMenu() {
  if (tagMenuEl) {
    tagMenuEl.remove();
    tagMenuEl = null;
  }
}


function tagPillHtml(row) {
  const manual = !!row.tag_manuel;
  return `
    <button
      type="button"
      class="tag-pill${manual ? " tag-pill-manual" : ""}"
      data-tag-edit="${esc(row.uid)}"
      style="${tagStyleAttr(row.tag)}"
      title="Changer le tag (nature de la modif)"
    >
      ${esc(row.tag || "—")}${manual ? " ✎" : ""}
    </button>
  `;
}


function tagBadgeHtml(tag) {
  if (!tag) {
    return "";
  }
  return `
    <span
      class="badge tag-badge"
      style="${tagStyleAttr(tag)}"
    >
      ${esc(tag)}
    </span>
  `;
}


async function loadAvailableTags() {
  try {
    const response = await fetch("/api/tags");
    if (response.ok) {
      const result = await response.json();
      AVAILABLE_TAGS = result.tags || [];
      TAG_COLORS = result.colors || {};
      TAG_DEFAULT_COLORS = result.defaults || TAG_COLORS;
    }
  } catch (error) {
    AVAILABLE_TAGS = [];
    TAG_COLORS = {};
    TAG_DEFAULT_COLORS = {};
  }

  const select = $("tagFilter");
  if (select && AVAILABLE_TAGS.length) {
    const current = select.value;
    select.innerHTML =
      `<option value="">Tous les tags</option>` +
      AVAILABLE_TAGS.map(
        (tag) => `<option value="${esc(tag)}">${esc(tag)}</option>`
      ).join("");
    select.value = current;
  }

  renderTagColorsList();
}


function openTagMenu(anchor, uid) {
  closeTagMenu();

  const menu = document.createElement("div");
  menu.className = "tag-menu";
  menu.innerHTML = `
    <div class="tag-menu-title">Tag — nature de la modif</div>
    ${AVAILABLE_TAGS.map(
      (tag) => `
        <button
          type="button"
          class="tag-menu-item"
          data-tag-value="${esc(tag)}"
        >
          <span
            class="tag-menu-swatch"
            style="${tagStyleAttr(tag)}"
          ></span>
          ${esc(tag)}
        </button>
      `
    ).join("")}
    <button
      type="button"
      class="tag-menu-item tag-menu-auto"
      data-tag-value=""
    >
      ↺ Tag automatique
    </button>
  `;

  document.body.appendChild(menu);
  const rect = anchor.getBoundingClientRect();

  /* Borné dans la fenêtre : la largeur réelle du menu (250–340 px)
     est mesurée, jamais dépassée à droite ni en bas. */
  const menuWidth = menu.offsetWidth || 260;
  const menuHeight = menu.offsetHeight || 0;
  menu.style.left = `${Math.max(
    8,
    Math.min(rect.left, window.innerWidth - menuWidth - 8)
  )}px`;
  menu.style.top = `${Math.max(
    8,
    Math.min(
      rect.bottom + 6,
      window.innerHeight - menuHeight - 8
    )
  )}px`;
  tagMenuEl = menu;

  menu.addEventListener("click", async (event) => {
    const button = event.target.closest(
      "[data-tag-value]"
    );
    if (!button) {
      return;
    }
    event.stopPropagation();
    const tag = button.dataset.tagValue || "";
    closeTagMenu();
    await setItemTag(uid, tag);
  });
}


async function setItemTag(uid, tag) {
  const response = await fetch(
    `/api/item/${uid}/tag`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ tag }),
    }
  );

  if (!response.ok) {
    return;
  }

  const result = await response.json();

  const index = sessionData.items.findIndex(
    (item) => item.uid === uid
  );

  if (index >= 0) {
    sessionData.items[index] = result.item;
  }

  sessionData.kpis = result.kpis;

  refreshCounters();
  renderOverview();
  renderMainTable();
}


function renderTagColorsList() {
  const host = $("tagColorsList");
  if (!host || !AVAILABLE_TAGS.length) {
    return;
  }

  host.innerHTML = AVAILABLE_TAGS.map(
    (tag) => `
      <div class="tag-color-row">
        <span
          class="tag-pill tag-pill-static"
          style="${tagStyleAttr(tag)}"
        >
          ${esc(tag)}
        </span>
        <input
          type="color"
          class="tag-color-input"
          data-tag-color="${esc(tag)}"
          value="${esc(TAG_COLORS[tag] || "#64748b")}"
          title="Couleur de « ${esc(tag)} »"
        />
      </div>
    `
  ).join("");

  host
    .querySelectorAll("[data-tag-color]")
    .forEach((input) => {
      input.addEventListener("change", async () => {
        TAG_COLORS[input.dataset.tagColor] = (
          input.value || ""
        ).toLowerCase();
        renderTagColorsList();
        await saveTagColors();
        renderMainTable();
      });
    });
}


/* ==========================================================================
   RACCOURCIS CLAVIER PERSONNALISABLES (Paramètres > Raccourcis clavier)
   ========================================================================== */

const SHORTCUT_ACTIONS = [
  { id: "check", label: "Cocher / décocher la modification", default: "v" },
  { id: "excel", label: "Marquer / démarquer comme saisie dans Excel", default: "e" },
  { id: "exclude", label: "Écarter la modification", default: "x" },
  { id: "undo", label: "Annuler (restaurer / décocher)", default: "u" },
  { id: "nextRow", label: "Modification suivante", default: "j" },
  { id: "prevRow", label: "Modification précédente", default: "k" },
  { id: "globalSearch", label: "Aller à la recherche globale", default: "mod+k" },
  { id: "settings", label: "Ouvrir / fermer les Paramètres", default: "mod+," },
  { id: "help", label: "Afficher les raccourcis (Paramètres)", default: "?" },
];

let shortcutBindings = {};
for (const action of SHORTCUT_ACTIONS) {
  shortcutBindings[action.id] = action.default;
}
let capturingShortcutAction = null;

function shortcutTokenFromEvent(event) {
  if (!event || !event.key) {
    return null;
  }
  if (["Control", "Meta", "Shift", "Alt", "AltGraph", "CapsLock"].includes(event.key)) {
    return null;
  }
  let key = event.key === " " ? "espace" : event.key.toLowerCase();
  const parts = [];
  if (event.metaKey || event.ctrlKey) {
    parts.push("mod");
  }
  /* Shift n'est significatif que pour les touches alphanumériques ou
     nommées : pour un signe (« ? », « , »), le caractère produit
     encode déjà l'état de Shift selon le clavier (AZERTY/QWERTY). */
  if (event.shiftKey && (/^[a-z0-9]$/.test(key) || key.length > 1)) {
    parts.push("shift");
  }
  if (event.altKey) {
    parts.push("alt");
  }
  parts.push(key);
  return parts.join("+");
}

function formatShortcut(token) {
  if (!token) {
    return "Aucun";
  }
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform || "");
  if (token === "+") {
    return "+";
  }
  const keyLabels = {
    espace: "Espace",
    enter: "Entrée",
    escape: "Échap",
    arrowup: "↑",
    arrowdown: "↓",
    arrowleft: "←",
    arrowright: "→",
    backspace: "⌫",
    delete: "Suppr",
    tab: "Tab",
    home: "Home",
    end: "Fin",
    pageup: "Pg.↑",
    pagedown: "Pg.↓",
  };
  const formatted = token.split("+").map((part) => {
    if (part === "mod") return isMac ? "⌘" : "Ctrl";
    if (part === "shift") return isMac ? "⇧" : "Shift";
    if (part === "alt") return isMac ? "⌥" : "Alt";
    if (keyLabels[part]) return keyLabels[part];
    return part.toUpperCase();
  });
  return formatted.join(isMac ? "" : "+");
}

async function loadShortcutPrefs() {
  try {
    const response = await fetch("/api/settings");
    const prefs = await response.json().catch(() => ({}));
    if (
      response.ok &&
      prefs &&
      typeof prefs.shortcuts === "object" &&
      prefs.shortcuts
    ) {
      for (const action of SHORTCUT_ACTIONS) {
        const saved = prefs.shortcuts[action.id];
        if (typeof saved === "string" && saved.trim()) {
          shortcutBindings[action.id] = saved.trim().toLowerCase();
        }
      }
    }
  } catch (error) {
    console.error(error);
  }
  renderShortcutsList();
}

async function saveShortcutPrefs() {
  try {
    const response = await fetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        search_limit: searchLimit,
        shortcuts: { ...shortcutBindings },
      }),
    });
    return response.ok;
  } catch (error) {
    console.error(error);
    return false;
  }
}

function showShortcutsMsg(text) {
  const el = $("shortcutsMsg");
  if (!el) return;
  el.textContent = text;
  el.classList.remove("hidden");
}

function hideShortcutsMsg() {
  const el = $("shortcutsMsg");
  if (el) el.classList.add("hidden");
}

function renderShortcutsList() {
  const list = $("shortcutsList");
  if (!list) return;
  list.innerHTML = SHORTCUT_ACTIONS.map((action) => {
    const capturing = capturingShortcutAction === action.id;
    const label = capturing
      ? "Appuyez sur une touche…"
      : formatShortcut(shortcutBindings[action.id]);
    return `
      <div class="shortcut-row">
        <span class="shortcut-label">${esc(action.label)}</span>
        <span class="shortcut-actions">
          <button type="button" class="shortcut-zone${capturing ? " is-capturing" : ""}" data-shortcut-action="${action.id}">${esc(label)}</button>
          <button type="button" class="shortcut-reset" data-shortcut-reset="${action.id}" title="Revenir à la touche par défaut (${esc(formatShortcut(action.default))})" aria-label="Réinitialiser : ${esc(action.label)}">↺</button>
        </span>
      </div>`;
  }).join("");
}

function startShortcutCapture(actionId) {
  capturingShortcutAction = actionId;
  hideShortcutsMsg();
  renderShortcutsList();
  const zone = document.querySelector(
    `[data-shortcut-action="${actionId}"]`
  );
  if (zone) {
    zone.focus({ preventScroll: true });
  }
}

function cancelShortcutCapture() {
  if (!capturingShortcutAction) return;
  capturingShortcutAction = null;
  renderShortcutsList();
}

function isTypingElement(el) {
  return Boolean(
    el &&
      (el.isContentEditable === true ||
        ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName || ""))
  );
}

function isElementVisible(id) {
  const el = $(id);
  return Boolean(el && !el.classList.contains("hidden"));
}

function setupShortcutsPanel() {
  const list = $("shortcutsList");
  if (list) {
    list.addEventListener("click", async (event) => {
      const resetButton = event.target.closest("[data-shortcut-reset]");
      if (resetButton) {
        const action = SHORTCUT_ACTIONS.find(
          (a) => a.id === resetButton.dataset.shortcutReset
        );
        if (action) {
          capturingShortcutAction = null;
          shortcutBindings[action.id] = action.default;
          hideShortcutsMsg();
          renderShortcutsList();
          await saveShortcutPrefs();
        }
        return;
      }
      const zone = event.target.closest("[data-shortcut-action]");
      if (zone) {
        startShortcutCapture(zone.dataset.shortcutAction);
      }
    });
  }

  const resetAll = $("shortcutsResetBtn");
  if (resetAll) {
    resetAll.addEventListener("click", async () => {
      capturingShortcutAction = null;
      for (const action of SHORTCUT_ACTIONS) {
        shortcutBindings[action.id] = action.default;
      }
      hideShortcutsMsg();
      renderShortcutsList();
      await saveShortcutPrefs();
    });
  }

  document.addEventListener("pointerdown", (event) => {
    if (
      capturingShortcutAction &&
      !event.target.closest("#shortcutsList")
    ) {
      cancelShortcutCapture();
    }
  });

  document.addEventListener("keydown", handleShortcutKeys, true);
  renderShortcutsList();
}

function handleShortcutKeys(event) {
  if (capturingShortcutAction) {
    if (!isElementVisible("settingsPanel")) {
      capturingShortcutAction = null;
      renderShortcutsList();
    } else {
      if (
        event.key === "Escape" &&
        !event.metaKey &&
        !event.ctrlKey &&
        !event.altKey
      ) {
        event.preventDefault();
        event.stopPropagation();
        cancelShortcutCapture();
        return;
      }
      const captureToken = shortcutTokenFromEvent(event);
      if (!captureToken) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      const actionId = capturingShortcutAction;
      const conflict = SHORTCUT_ACTIONS.find(
        (a) =>
          a.id !== actionId && shortcutBindings[a.id] === captureToken
      );
      capturingShortcutAction = null;
      if (conflict) {
        showShortcutsMsg(
          `« ${formatShortcut(captureToken)} » est déjà utilisée pour « ${conflict.label} ».`
        );
        renderShortcutsList();
        return;
      }
      shortcutBindings[actionId] = captureToken;
      hideShortcutsMsg();
      renderShortcutsList();
      void saveShortcutPrefs();
      return;
    }
  }

  const token = shortcutTokenFromEvent(event);
  if (!token) {
    return;
  }
  const action = SHORTCUT_ACTIONS.find(
    (a) => shortcutBindings[a.id] === token
  );
  if (!action) {
    return;
  }

  /* Dialogue modal ouvert : aucun raccourci (Échap reste aux dialogues). */
  if (
    isElementVisible("dialogBackdrop") ||
    isElementVisible("auroraModalBackdrop")
  ) {
    return;
  }

  const settingsOpen = isElementVisible("settingsPanel");
  if (
    settingsOpen &&
    !["settings", "help"].includes(action.id)
  ) {
    return;
  }

  /* Touches simples inactives pendant la saisie ; les combinaisons
     avec modificateur restent actives. Un bouton qui a le focus
     (après un clic souris) ne bloque pas les touches simples. */
  if (!token.includes("+")) {
    if (
      isTypingElement(document.activeElement) ||
      isTypingElement(event.target)
    ) {
      return;
    }

    /* Une sélection de texte en cours (copie de coordonnées) neutralise
       aussi les touches simples : sinon « x » écarterait la ligne qu'on
       est en train de copier. Les combinaisons mod+… restent actives. */
    if (hasActiveTextSelection()) {
      return;
    }
  }

  /* Touche maintenue : pas de bascule en boucle (la navigation J/K,
     comme les flèches, peut se répéter). */
  if (
    event.repeat &&
    !["nextRow", "prevRow"].includes(action.id)
  ) {
    return;
  }

  event.preventDefault();
  runShortcutAction(action.id);
}

function getSelectedShortcutItem() {
  if (!sessionData || !selectedUid) {
    return null;
  }
  return (
    (sessionData.items || []).find(
      (item) => item.uid === selectedUid
    ) || null
  );
}

function runShortcutAction(actionId) {
  if (actionId === "globalSearch") {
    const input = $("globalSearchInput");
    if (input) {
      input.focus();
      openGlobalSearchPanel();
    }
    return;
  }

  if (actionId === "settings") {
    const panel = $("settingsPanel");
    if (panel && panel.classList.contains("hidden")) {
      openSettings();
    } else {
      closeSettings();
    }
    return;
  }

  if (actionId === "help") {
    openSettings();
    const list = $("shortcutsList");
    if (list) {
      list.scrollIntoView?.({ block: "center" });
    }
    return;
  }

  /* Actions sur la modification sélectionnée : espace de travail seul. */
  if ($("workspaceView").classList.contains("hidden")) {
    return;
  }

  if (actionId === "check") {
    const item = getSelectedShortcutItem();
    if (item) void toggleCheck(item.uid, !item.checked);
    return;
  }

  if (actionId === "excel") {
    const item = getSelectedShortcutItem();
    if (item) void toggleExcelLogged(item.uid, !item.excel_logged);
    return;
  }

  if (actionId === "exclude") {
    const item = getSelectedShortcutItem();
    if (item) void toggleExclude(item.uid, true);
    return;
  }

  if (actionId === "undo") {
    const item = getSelectedShortcutItem();
    if (!item) return;
    if (item.excluded) {
      void toggleExclude(item.uid, false);
    } else if (item.checked) {
      void toggleCheck(item.uid, false);
    }
    return;
  }

  if (actionId === "nextRow") {
    moveSelection(1);
    return;
  }

  if (actionId === "prevRow") {
    moveSelection(-1);
  }
}

async function saveTagColors() {
  const overrides = {};
  for (const tag of AVAILABLE_TAGS) {
    const color = (TAG_COLORS[tag] || "").toLowerCase();
    const base = (TAG_DEFAULT_COLORS[tag] || "").toLowerCase();
    if (color && color !== base) {
      overrides[tag] = color;
    }
  }

  try {
    const response = await fetch("/api/settings", {
      method: "PUT",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        search_limit: searchLimit,
        tag_colors: overrides,
      }),
    });
    return response.ok;
  } catch (error) {
    console.error(error);
    return false;
  }
}


function setupTagEvents() {
  loadAvailableTags();

  const resetButton = $("tagColorsResetBtn");
  if (resetButton) {
    resetButton.addEventListener("click", async () => {
      TAG_COLORS = { ...TAG_DEFAULT_COLORS };
      renderTagColorsList();
      await saveTagColors();
      renderMainTable();
    });
  }

  document.addEventListener("click", (event) => {
    const pill = event.target.closest(
      "[data-tag-edit]"
    );

    if (pill) {
      event.preventDefault();
      event.stopPropagation();
      openTagMenu(pill, pill.dataset.tagEdit);
      return;
    }

    if (
      tagMenuEl &&
      !event.target.closest(".tag-menu")
    ) {
      closeTagMenu();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeTagMenu();
    }
  });
}


async function toggleExcelLogged(uid, excelLogged) {
  const response = await fetch(`/api/item/${uid}/excel`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ excel_logged: excelLogged }),
  });

  if (!response.ok) {
    return;
  }

  const result = await response.json();
  const index = sessionData.items.findIndex((item) => item.uid === uid);
  if (index >= 0) {
    sessionData.items[index] = result.item;
  }

  renderMainTable();
}

document.addEventListener("DOMContentLoaded", () => {
  const excelFilterEl = $("excelFilter");
  if (excelFilterEl) {
    excelFilterEl.addEventListener("change", () => {
      renderMainTable();
    });
  }
});


async function toggleCheck(
  uid,
  checked
) {
  const response = await fetch(
    `/api/item/${uid}/check`,
    {
      method: "POST",
      headers: {
        "Content-Type":
          "application/json",
      },
      body: JSON.stringify({
        checked,
      }),
    }
  );

  if (!response.ok) {
    return;
  }

  const result =
    await response.json();

  const index =
    sessionData.items.findIndex(
      (item) =>
        item.uid === uid
    );

  if (index >= 0) {
    sessionData.items[index] =
      result.item;
  }

  sessionData.kpis =
    result.kpis;

  refreshCounters();
  renderOverview();
  renderMainTable();
}


async function toggleExclude(
  uid,
  excluded
) {
  const response = await fetch(
    `/api/item/${uid}/exclude`,
    {
      method: "POST",
      headers: {
        "Content-Type":
          "application/json",
      },
      body: JSON.stringify({
        excluded,
      }),
    }
  );

  if (!response.ok) {
    return;
  }

  const result =
    await response.json();

  const index =
    sessionData.items.findIndex(
      (item) =>
        item.uid === uid
    );

  if (index >= 0) {
    sessionData.items[index] =
      result.item;
  }

  sessionData.kpis =
    result.kpis;

  sessionData.ad_summary =
    result.ad_summary;

  sessionData.enroute_summary =
    result.enroute_summary;

  refreshCounters();
  renderOverview();

  if (selectedUid === uid) {
    selectedUid = null;
    currentSelectedRow = null;
    resetPreview();
  }

  renderMainTable();
}


/* ==========================================================================
   APERÇU PDF PRINCIPAL
   ========================================================================== */

function selectMainRow(row) {
  selectedUid = row.uid;
  currentSelectedRow = row;

  hideBasePreview();

  scrollRowIntoView(
    "#splitTableBody tr[data-uid]",
    "uid",
    row.uid
  );

  $("previewTitle").textContent =
    `${row.ref_aip} — ${
      row.page_label
    }`;

  $("previewDetail").classList.remove(
    "hidden"
  );

  $("previewDetail").innerHTML = `
    <strong>Synthèse :</strong>
    ${esc(
      row.summary ||
      "(Pas encore résumée)"
    )}
  `;

  const boxParameter =
    row.bbox
      ? `?box=${row.bbox.join(",")}`
      : "";

  const image =
    $("previewImg");

  image.onload = () => {
    centerMainPreview(row);
  };

  image.src =
    `/api/page/${
      sessionData.session_id
    }/${
      row.pdf_page_num
    }${boxParameter}`;

  image.style.width =
    `${zoomPct}%`;

  image.classList.remove(
    "hidden"
  );

  $("previewPlaceholder")
    .classList.add("hidden");
}


function centerMainPreview(row) {
  const canvas =
    $("previewCanvas");

  const image =
    $("previewImg");

  if (
    !row?.bbox ||
    !image.offsetHeight
  ) {
    canvas.scrollTo({
      top: 0,
      behavior: "auto",
    });

    return;
  }

  const middleY =
    (
      row.bbox[1] +
      row.bbox[3]
    ) / 2;

  const ratio =
    clamp(
      middleY /
        (row.page_h || 842),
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


function applyZoom(
  percentage,
  recenter
) {
  zoomPct = percentage;

  $("previewImg").style.width =
    `${percentage}%`;

  /* Zoom partagé : les vues de comparaison restent à la même échelle. */
  [
    "compareImgBase",
    "compareImgNew",
    "fsImgBase",
    "fsImgNew",
  ].forEach((id) => {
    $(id).style.width = `${percentage}%`;
  });

  if (
    recenter &&
    currentSelectedRow
  ) {
    window.requestAnimationFrame(
      () => {
        centerMainPreview(
          currentSelectedRow
        );
      }
    );
  }
}


function resetPreview() {
  $("previewTitle").textContent =
    "Sélectionne une ligne pour afficher la page PDF";

  $("previewDetail").classList.add(
    "hidden"
  );

  $("previewImg").classList.add(
    "hidden"
  );

  $("previewPlaceholder")
    .classList.remove("hidden");

  hideBasePreview();
}


/* ==========================================================================
   NAVIGATION AU CLAVIER
   ========================================================================== */

function handleKeyboardNavigation(
  event
) {
  const activeElement =
    document.activeElement;

  if (
    activeElement ===
      $("splitResizer") ||
    activeElement ===
      $("bulletinResizer")
  ) {
    return;
  }

  if (
    activeElement ===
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
      activeElement?.tagName
    )
  ) {
    return;
  }

  /* Menu d'accueil : les flèches parcourent
     la liste des analyses sauvegardées. */
  if (
    $("workspaceView").classList.contains(
      "hidden"
    )
  ) {
    handleCatalogKeydown(event);
    return;
  }

  if (
    event.key !== "ArrowUp" &&
    event.key !== "ArrowDown"
  ) {
    return;
  }

  if (
    moveSelection(
      event.key === "ArrowDown" ? 1 : -1
    )
  ) {
    event.preventDefault();
  }
}


/* Déplace la sélection d'une ligne (flèches et raccourcis J/K).
   Retourne true si une ligne a été sélectionnée. */
function moveSelection(delta) {
  const rows =
    activeTab === "overview"
      ? bulletinVisibleRows
      : visibleRows;

  const selectedId =
    activeTab === "overview"
      ? selectedBulletinUid
      : selectedUid;

  if (!rows.length) {
    return false;
  }

  let index =
    rows.findIndex(
      (row) =>
        row.uid === selectedId
    );

  if (index < 0) {
    index = 0;
  } else {
    index = Math.min(
      rows.length - 1,
      Math.max(0, index + delta)
    );
  }

  if (
    activeTab === "overview"
  ) {
    selectBulletinPage(
      rows[index]
    );
  } else {
    selectMainRow(
      rows[index]
    );
  }

  return true;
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
/* ==========================================================================
   EXPLORATEUR DE LA BASE DE RÉFÉRENCE (LECTURE SEULE)
   ========================================================================== */
(() => {
  const byId = (id) => document.getElementById(id);

  const explorerState = {
    volumeId: "",
    path: "",
    parent: null,
    history: [],
    entries: [],
    volumes: [],
    meta: null,
    exists: false,
    filter: "",
    tabs: [], // { id, volumeId, volumeLabel, path, name, ext, kind, content, url }
    activeTabId: "browser",
  };

  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined) return "";
    if (bytes < 1024) return `${bytes} o`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} Ko`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} Mo`;
  }

  function formatDate(iso) {
    if (!iso) return "";
    return iso.replace("T", " ").replace(/\+00:00|Z$/, "");
  }

  function fileIcon(entry) {
    if (entry.type === "dir") return "📁";
    if (["jpg", "jpeg", "png", "webp"].includes(entry.ext)) return "🖼️";
    if (entry.ext === "json") return "🧩";
    if (entry.ext === "txt") return "📄";
    return "📦";
  }

  function fileTypeLabel(entry) {
    if (entry.type === "dir") return "Dossier";
    if (!entry.ext) return "Fichier";
    return entry.ext.toUpperCase();
  }

  function renderTabs() {
    const bar = byId("baseExplorerTabs");
    if (!bar) return;
    bar.innerHTML = "";

    const browserTab = document.createElement("button");
    browserTab.type = "button";
    browserTab.className = `base-explorer-tab${explorerState.activeTabId === "browser" ? " is-active" : ""}`;
    browserTab.textContent = "📂 Explorateur";
    browserTab.addEventListener("click", () => {
      explorerState.activeTabId = "browser";
      renderActivePane();
      renderTabs();
    });
    bar.appendChild(browserTab);

    for (const tab of explorerState.tabs) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `base-explorer-tab${explorerState.activeTabId === tab.id ? " is-active" : ""}`;
      btn.title = `${tab.volumeLabel} : ${tab.path}`;

      const label = document.createElement("span");
      label.textContent = tab.name;
      btn.appendChild(label);

      const close = document.createElement("span");
      close.className = "base-explorer-tab-close";
      close.textContent = "×";
      close.title = "Fermer cet onglet";
      close.addEventListener("click", (ev) => {
        ev.stopPropagation();
        closeTab(tab.id);
      });
      btn.appendChild(close);

      btn.addEventListener("click", () => {
        explorerState.activeTabId = tab.id;
        renderActivePane();
        renderTabs();
      });
      bar.appendChild(btn);
    }
  }

  function closeTab(tabId) {
    const idx = explorerState.tabs.findIndex((t) => t.id === tabId);
    if (idx === -1) return;
    explorerState.tabs.splice(idx, 1);
    if (explorerState.activeTabId === tabId) {
      explorerState.activeTabId =
        explorerState.tabs.length > 0
          ? explorerState.tabs[Math.max(0, idx - 1)].id
          : "browser";
    }
    renderTabs();
    renderActivePane();
  }

  function renderActivePane() {
    const browserPane = byId("baseExplorerBrowserPane");
    const viewerPane = byId("baseExplorerViewerPane");
    if (!browserPane || !viewerPane) return;

    if (explorerState.activeTabId === "browser") {
      browserPane.classList.remove("hidden");
      viewerPane.classList.add("hidden");
      return;
    }

    const tab = explorerState.tabs.find((t) => t.id === explorerState.activeTabId);
    if (!tab) {
      explorerState.activeTabId = "browser";
      browserPane.classList.remove("hidden");
      viewerPane.classList.add("hidden");
      return;
    }

    browserPane.classList.add("hidden");
    viewerPane.classList.remove("hidden");
    viewerPane.innerHTML = "";

    const head = document.createElement("div");
    head.className = "base-explorer-viewer-head";
    const info = document.createElement("span");
    info.textContent = `${tab.volumeLabel} / ${tab.path}`;
    head.appendChild(info);

    const openRaw = document.createElement("a");
    openRaw.href = tab.url;
    openRaw.target = "_blank";
    openRaw.rel = "noopener";
    openRaw.textContent = "Ouvrir brut ↗";
    openRaw.className = "btn btn-ghost-soft";
    head.appendChild(openRaw);
    viewerPane.appendChild(head);

    if (tab.kind === "image") {
      const img = document.createElement("img");
      img.src = tab.url;
      img.alt = tab.name;
      viewerPane.appendChild(img);
    } else if (tab.kind === "loading") {
      const p = document.createElement("div");
      p.className = "base-explorer-empty";
      p.textContent = "Chargement du fichier…";
      viewerPane.appendChild(p);
    } else if (tab.kind === "error") {
      const p = document.createElement("div");
      p.className = "base-explorer-empty";
      p.textContent = tab.content || "Impossible de lire ce fichier.";
      viewerPane.appendChild(p);
    } else {
      const pre = document.createElement("pre");
      pre.textContent = tab.content || "";
      viewerPane.appendChild(pre);
    }
  }

  function renderVolumes() {
    const host = byId("baseExplorerVolumes");
    if (!host) return;
    host.innerHTML = "";
    for (const v of explorerState.volumes) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `base-explorer-vol-btn${v.id === explorerState.volumeId ? " is-active" : ""}`;
      const name = document.createElement("span");
      name.textContent = v.label;
      btn.appendChild(name);
      const badge = document.createElement("span");
      badge.textContent = v.has_base ? "●" : "○";
      badge.style.opacity = v.has_base ? "0.9" : "0.35";
      badge.title = v.has_base ? "Base présente" : "Aucune base";
      btn.appendChild(badge);
      btn.addEventListener("click", () => {
        if (v.id === explorerState.volumeId) return;
        explorerState.history = [];
        browseTo(v.id, "", false);
      });
      host.appendChild(btn);
    }
  }

  function renderBreadcrumb() {
    const host = byId("baseExplorerBreadcrumb");
    if (!host) return;
    host.innerHTML = "";

    const rootBtn = document.createElement("button");
    rootBtn.type = "button";
    rootBtn.className = "base-explorer-crumb";
    const volObj = explorerState.volumes.find((v) => v.id === explorerState.volumeId);
    rootBtn.textContent = volObj ? volObj.label : "Base";
    rootBtn.addEventListener("click", () => browseTo(explorerState.volumeId, "", true));
    host.appendChild(rootBtn);

    if (!explorerState.path) return;
    const parts = explorerState.path.split("/");
    let acc = "";
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part;
      const sep = document.createElement("span");
      sep.className = "base-explorer-crumb-sep";
      sep.textContent = "›";
      host.appendChild(sep);

      const target = acc;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "base-explorer-crumb";
      btn.textContent = part;
      btn.addEventListener("click", () => browseTo(explorerState.volumeId, target, true));
      host.appendChild(btn);
    }
  }

  function renderEntries() {
    const tbody = byId("baseExplorerList");
    const empty = byId("baseExplorerEmpty");
    if (!tbody || !empty) return;
    tbody.innerHTML = "";

    if (!explorerState.exists) {
      empty.textContent = "Aucune base de référence chargée pour ce volume.";
      empty.classList.remove("hidden");
      return;
    }

    const q = explorerState.filter.trim().toLowerCase();
    const visible = q
      ? explorerState.entries.filter((e) => e.name.toLowerCase().includes(q))
      : explorerState.entries;

    if (!visible.length) {
      empty.textContent = q
        ? `Aucun élément ne correspond à « ${explorerState.filter} ».`
        : "Dossier vide.";
      empty.classList.remove("hidden");
      return;
    }

    empty.classList.add("hidden");
    for (const entry of visible) {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      const wrap = document.createElement("div");
      wrap.className = "base-explorer-name";
      const icon = document.createElement("span");
      icon.textContent = fileIcon(entry);
      const label = document.createElement("span");
      label.textContent = entry.name;
      wrap.appendChild(icon);
      wrap.appendChild(label);
      tdName.appendChild(wrap);
      tr.appendChild(tdName);

      const tdType = document.createElement("td");
      tdType.className = "col-type";
      tdType.textContent = fileTypeLabel(entry);
      tr.appendChild(tdType);

      const tdSize = document.createElement("td");
      tdSize.className = "col-size";
      tdSize.textContent = formatBytes(entry.size);
      tr.appendChild(tdSize);

      const tdDate = document.createElement("td");
      tdDate.className = "col-date";
      tdDate.textContent = formatDate(entry.modified);
      tr.appendChild(tdDate);

      tr.addEventListener("click", () => {
        if (entry.type === "dir") {
          browseTo(explorerState.volumeId, entry.path, true);
        } else {
          openFileTab(entry);
        }
      });

      tbody.appendChild(tr);
    }
  }

  async function browseTo(volumeId, path, pushHistory) {
    if (pushHistory && explorerState.volumeId === volumeId && explorerState.path !== path) {
      explorerState.history.push(explorerState.path);
    }
    const qs = new URLSearchParams({ volume_id: volumeId || "", path: path || "" });
    try {
      const res = await fetch(`/api/base/browse?${qs.toString()}`);
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `Erreur HTTP ${res.status}`);
      }
      const data = await res.json();
      explorerState.volumeId = data.volume_id;
      explorerState.volumes = data.volumes || [];
      explorerState.exists = Boolean(data.exists);
      explorerState.meta = data.meta || null;
      explorerState.path = data.path || "";
      explorerState.parent = data.parent;
      explorerState.entries = data.entries || [];

      const metaEl = byId("baseExplorerMeta");
      if (metaEl) {
        if (explorerState.meta) {
          metaEl.textContent = `Cycle ${explorerState.meta.cycle || "?"} — ${explorerState.meta.page_count ?? "?"} pages`;
        } else {
          metaEl.textContent = explorerState.exists ? "Métadonnées indisponibles" : "Aucune base";
        }
      }

      const backBtn = byId("baseExplorerBackBtn");
      const upBtn = byId("baseExplorerUpBtn");
      if (backBtn) backBtn.disabled = explorerState.history.length === 0;
      if (upBtn) upBtn.disabled = explorerState.parent === null || explorerState.parent === undefined;

      renderVolumes();
      renderBreadcrumb();
      renderEntries();
      renderTabs();
      renderActivePane();
    } catch (err) {
      const empty = byId("baseExplorerEmpty");
      if (empty) {
        empty.textContent = err.message || "Erreur lors de la lecture de la base.";
        empty.classList.remove("hidden");
      }
    }
  }

  async function openFileTab(entry) {
    const tabId = `${explorerState.volumeId}::${entry.path}`;
    const existing = explorerState.tabs.find((t) => t.id === tabId);
    if (existing) {
      explorerState.activeTabId = tabId;
      renderTabs();
      renderActivePane();
      return;
    }

    const volObj = explorerState.volumes.find((v) => v.id === explorerState.volumeId);
    const qs = new URLSearchParams({ volume_id: explorerState.volumeId, path: entry.path });
    const url = `/api/base/file?${qs.toString()}`;
    const isImage = ["jpg", "jpeg", "png", "webp"].includes(entry.ext);

    const tab = {
      id: tabId,
      volumeId: explorerState.volumeId,
      volumeLabel: volObj ? volObj.label : explorerState.volumeId,
      path: entry.path,
      name: entry.name,
      ext: entry.ext,
      kind: isImage ? "image" : "loading",
      content: "",
      url,
    };

    explorerState.tabs.push(tab);
    explorerState.activeTabId = tabId;
    renderTabs();
    renderActivePane();

    if (isImage) return;

    try {
      const res = await fetch(url);
      if (!res.ok) throw new Error(`Erreur HTTP ${res.status}`);
      let text = await res.text();
      if (entry.ext === "json") {
        try {
          text = JSON.stringify(JSON.parse(text), null, 2);
        } catch {
          // conserve le texte brut si JSON invalide
        }
      }
      tab.kind = "text";
      tab.content = text;
    } catch (err) {
      tab.kind = "error";
      tab.content = err.message || "Impossible de lire ce fichier.";
    }
    if (explorerState.activeTabId === tabId) renderActivePane();
  }

  function openExplorer() {
    const backdrop = byId("baseExplorerBackdrop");
    if (!backdrop) return;
    const sel = byId("baseVolumeSelect");
    const volumeId = sel && sel.value ? sel.value : explorerState.volumeId;
    explorerState.history = [];
    explorerState.filter = "";
    const filterEl = byId("baseExplorerFilter");
    if (filterEl) filterEl.value = "";
    explorerState.activeTabId = "browser";
    backdrop.classList.remove("hidden");
    browseTo(volumeId, "", false);
  }

  function closeExplorer() {
    const backdrop = byId("baseExplorerBackdrop");
    if (backdrop) backdrop.classList.add("hidden");
  }

  document.addEventListener("DOMContentLoaded", () => {
    const openBtn = byId("baseExplorerOpenBtn");
    const closeBtn = byId("baseExplorerCloseBtn");
    const backdrop = byId("baseExplorerBackdrop");
    const backBtn = byId("baseExplorerBackBtn");
    const upBtn = byId("baseExplorerUpBtn");
    const refreshBtn = byId("baseExplorerRefreshBtn");
    const filterEl = byId("baseExplorerFilter");

    if (openBtn) openBtn.addEventListener("click", openExplorer);
    if (closeBtn) closeBtn.addEventListener("click", closeExplorer);
    if (backdrop) {
      backdrop.addEventListener("click", (ev) => {
        if (ev.target === backdrop) closeExplorer();
      });
    }
    if (backBtn) {
      backBtn.addEventListener("click", () => {
        if (!explorerState.history.length) return;
        const prev = explorerState.history.pop();
        browseTo(explorerState.volumeId, prev, false);
      });
    }
    if (upBtn) {
      upBtn.addEventListener("click", () => {
        if (explorerState.parent === null || explorerState.parent === undefined) return;
        browseTo(explorerState.volumeId, explorerState.parent, true);
      });
    }
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => {
        browseTo(explorerState.volumeId, explorerState.path, false);
      });
    }
    if (filterEl) {
      filterEl.addEventListener("input", () => {
        explorerState.filter = filterEl.value || "";
        renderEntries();
      });
    }
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && backdrop && !backdrop.classList.contains("hidden")) {
        closeExplorer();
      }
    });
  });
})();
