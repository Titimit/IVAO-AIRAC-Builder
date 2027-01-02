/* Sélection de texte : le clic de fin de sélection ne doit pas changer de
   ligne, et les raccourcis d'une lettre doivent rester inactifs tant qu'une
   sélection est en cours (copie de coordonnées vers Aurora).

   Prérequis : serveur de dev sur http://127.0.0.1:8000 avec une analyse
   enregistrée (comme smoke5.mjs). */

import { JSDOM } from 'jsdom';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';

const BASE = 'http://127.0.0.1:8000';
const ROOT = fileURLToPath(new URL('../../', import.meta.url));
const html = readFileSync(ROOT + 'static/index.html', 'utf8');
const js = readFileSync(ROOT + 'static/app.js', 'utf8');
const css = readFileSync(ROOT + 'static/style.css', 'utf8');

const dom = new JSDOM(html, { url: BASE + '/', pretendToBeVisual: true, runScripts: 'outside-only' });
const { window } = dom;
const { document } = window;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const $ = (id) => document.getElementById(id);

let PASS = 0;
let FAIL = 0;

function check(label, condition, detail = '') {
  if (condition) {
    PASS += 1;
    console.log('ok  ', label);
  } else {
    FAIL += 1;
    console.log('FAIL', label, detail);
  }
}

/* --- réseau : les écritures (écarter / cocher) sont simulées à partir de
   la session réelle, pour ne jamais modifier l'état de l'analyse ouverte. --- */
const excludeCalls = [];
const checkCalls = [];
const realFetch = (url, opts) =>
  global.fetch(String(url).startsWith('http') ? String(url) : BASE + String(url), opts);
const liveSession = await (await realFetch('/api/session')).json();
/* L'ouverture de l'espace de travail change l'analyse active côté serveur :
   on la restaure à la fin pour ne pas perturber les autres suites. */
const catalogBefore = await (await realFetch('/api/catalog')).json();
const activeBefore = catalogBefore.active_analysis_id;

function fakeItemPayload(uid, patch) {
  const source = liveSession.items.find((i) => i.uid === uid) || { uid };
  return {
    ok: true,
    item: { ...JSON.parse(JSON.stringify(source)), ...patch },
    kpis: liveSession.kpis,
    ad_summary: liveSession.ad_summary,
    enroute_summary: liveSession.enroute_summary,
  };
}

window.fetch = async (url, opts) => {
  const u = String(url);
  const uidMatch = u.match(/\/api\/item\/([^/]+)\/(exclude|check)/);
  if (uidMatch && uidMatch[2] === 'exclude') {
    excludeCalls.push(u);
    return { ok: true, status: 200, json: async () => fakeItemPayload(uidMatch[1], { excluded: true }) };
  }
  if (uidMatch && uidMatch[2] === 'check') {
    checkCalls.push(u);
    const checked = JSON.parse((opts && opts.body) || '{}').checked !== false;
    return { ok: true, status: 200, json: async () => fakeItemPayload(uidMatch[1], { checked }) };
  }
  return realFetch(u, opts);
};

window.HTMLElement.prototype.scrollIntoView = () => {};
window.eval(js + '\n;window.__t = { hasActiveTextSelection, selectionInsideElement };');

await sleep(1500);

/* --- ouverture d'une analyse puis de l'onglet En-Route --- */
$('analysisList').dispatchEvent(
  new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })
);
await sleep(2000);
check("espace de travail ouvert", !$('workspaceView').classList.contains('hidden'));

document
  .querySelector('.tab[data-tab="enroute"]')
  .dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
await sleep(600);

const tbody = $('splitTableBody');
const rows = tbody.querySelectorAll('tr[data-uid]');
check('lignes affichées', rows.length > 0, String(rows.length));

const firstRow = rows[0];

/* --- 1. règle CSS : cellules sélectionnables --- */
check(
  'CSS : .data-table td en user-select: text',
  /\.data-table th,\s*\n\.data-table td \{[^}]*-webkit-user-select: text;[^}]*user-select: text;/.test(css),
  'règle absente de style.css'
);

/* --- 2. aucune sélection : le clic ouvre bien la ligne --- */
const titleBefore = $('previewTitle').textContent;
firstRow.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
await sleep(300);
check(
  'clic simple : la ligne est sélectionnée (aperçu chargé)',
  $('previewTitle').textContent !== titleBefore &&
    $('previewTitle').textContent.includes('—'),
  $('previewTitle').textContent
);

/* --- 3. sélection en cours : le clic ne change pas de ligne --- */
const secondRow = rows[1];
const range = document.createRange();
range.selectNodeContents(secondRow.querySelectorAll('td')[3]);
const selection = window.getSelection();
selection.removeAllRanges();
selection.addRange(range);

check('sélection active détectée', window.__t.hasActiveTextSelection() === true);
check(
  'sélection localisée dans le tableau',
  window.__t.selectionInsideElement(tbody) === true
);

const titleAfterSelection = $('previewTitle').textContent;
secondRow.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
await sleep(300);
check(
  "clic de fin de sélection : la ligne active ne change pas",
  $('previewTitle').textContent === titleAfterSelection,
  `${titleAfterSelection} -> ${$('previewTitle').textContent}`
);
check(
  'la sélection est toujours là (copie possible)',
  String(window.getSelection()).trim().length > 0
);

/* --- 4. raccourci « x » neutralisé pendant une sélection --- */
const before = excludeCalls.length;
document.dispatchEvent(
  new window.KeyboardEvent('keydown', { key: 'x', bubbles: true, cancelable: true })
);
await sleep(300);
check(
  'raccourci x inactif pendant une sélection',
  excludeCalls.length === before,
  `${before} -> ${excludeCalls.length}`
);

/* --- 5. sans sélection, le raccourci fonctionne à nouveau --- */
selection.removeAllRanges();
check('sélection vidée', window.__t.hasActiveTextSelection() === false);
document.dispatchEvent(
  new window.KeyboardEvent('keydown', { key: 'x', bubbles: true, cancelable: true })
);
await sleep(300);
check(
  'raccourci x actif sans sélection',
  excludeCalls.length === before + 1,
  `${before} -> ${excludeCalls.length}`
);

/* --- 6. raccourci « v » (cocher) : même garde-fou --- */
const checksBefore = checkCalls.length;
const range2 = document.createRange();
range2.selectNodeContents(rows[1].querySelectorAll('td')[3]);
selection.removeAllRanges();
selection.addRange(range2);
document.dispatchEvent(
  new window.KeyboardEvent('keydown', { key: 'v', bubbles: true, cancelable: true })
);
await sleep(300);
check(
  'raccourci v inactif pendant une sélection',
  checkCalls.length === checksBefore,
  `${checksBefore} -> ${checkCalls.length}`
);

/* --- 7. mod+k reste actif pendant une sélection --- */
document.dispatchEvent(
  new window.KeyboardEvent('keydown', { key: 'k', metaKey: true, bubbles: true, cancelable: true })
);
await sleep(200);
check(
  'mod+k (recherche globale) reste actif pendant une sélection',
  !$('globalSearchPanel').classList.contains('hidden')
);

/* --- restauration de l'analyse active --- */
if (activeBefore && activeBefore !== (await (await realFetch('/api/catalog')).json()).active_analysis_id) {
  await realFetch(`/api/analyses/${activeBefore}/open`, { method: 'POST' });
  console.log('ok   analyse active restaurée');
}

console.log(`\n=== selection : ${PASS} ok, ${FAIL} échec(s) ===`);
process.exit(FAIL ? 1 : 0);
