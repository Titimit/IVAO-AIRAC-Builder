import { JSDOM } from 'jsdom';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';

const BASE = 'http://127.0.0.1:8000';
const ROOT = fileURLToPath(new URL('../../', import.meta.url));
const html = readFileSync(ROOT + 'static/index.html', 'utf8');
const js = readFileSync(ROOT + 'static/app.js', 'utf8');

const dom = new JSDOM(html, { url: BASE + '/', pretendToBeVisual: true, runScripts: 'outside-only' });
const { window } = dom;
const { document } = window;

// --- fetch : live sauf routes de la base (mockées) ---
let baseStatusMock = { loaded: false, cycle: '', cycle_num: 0, page_count: 0, current_month: 12, stale: false, last_op: {} };
let compareMockFactory = null;
let mergePreviewBody = null;
let mergeBody = null;
let historyMock = { loaded: true, cycle: '11/2026', cycle_num: 11, page_count: 5945, created_at: '2026-11-01T09:00:00', ops: [{ type: 'merge', cycle: '11/2026', at: '2026-12-01T10:00:00', source: 'airac.pdf', pages_added: 436, pages_updated: 4, pages_skipped: 64 }, { type: 'import', cycle: '11/2026', at: '2026-11-01T09:00:00', source: 'airac.pdf', pages: 508 }] };
let jobStatusMock = () => ({ running: false, progress: 100, message: 'Merge terminé', error: null, has_session: false });
let settingsConfigsMock = {
  militaires: { kind: 'militaires', filename: 'aerodromes_militaires.txt', title: 'Terrains militaires', help: 'Un code OACI par ligne.', content: '# militaires\nLFBY\nLFQE\n', count: 38 },
  chapitres: { kind: 'chapitres', filename: 'chapitres_exclus.txt', title: 'Chapitres exclus', help: 'Une règle par ligne.', content: '# chapitres\nAD 2.E | Hors département\n', count: 2 },
  donnees: { kind: 'donnees', filename: 'donnees_exclues.txt', title: 'Motifs de données à exclure', help: 'Une règle par ligne.', content: 'COORD | Coordonnées\n', count: 3 },
};
const configPutBodies = {};
let aiKeyMock = { present: true, key: 'AIzaFakeKey2026', masked: 'AIza…026' };
let aiKeyPutBody = null;
let aiKeyTestBody = null;
let prefsMock = { search_limit: 24 };
let prefsPutBody = null;
const realFetch = (url, opts) => global.fetch(String(url).startsWith('http') ? String(url) : BASE + url, opts);
window.fetch = async (url, opts) => {
  const u = String(url);
  if (u.includes('/api/settings/config/') && opts && opts.method === 'PUT') {
    const kind = u.split('/').pop();
    const body = JSON.parse(opts.body);
    configPutBodies[kind] = body.content;
    const count = String(body.content || '').split('\n').filter((l) => l.split('#')[0].trim()).length;
    return { ok: true, status: 200, json: async () => ({ ok: true, count: kind === 'militaires' ? (String(body.content).toUpperCase().match(/\bLF[A-Z]{2}\b/g) || []).length : count }) };
  }
  if (u.includes('/api/settings/config/')) {
    const kind = u.split('/').pop();
    return { ok: true, status: 200, json: async () => ({ ...settingsConfigsMock[kind] }) };
  }
  if (u.includes('/api/settings/ai-key/test')) {
    aiKeyTestBody = opts && opts.body ? JSON.parse(opts.body) : {};
    return { ok: true, status: 200, json: async () => ({ ok: true, detail: 'Clé acceptée par Google (test en direct).' }) };
  }
  if (u.includes('/api/settings/ai-key') && opts && opts.method === 'PUT') {
    aiKeyPutBody = JSON.parse(opts.body).key;
    return { ok: true, status: 200, json: async () => ({ ok: true, masked: 'AIza…026' }) };
  }
  if (u.includes('/api/settings/ai-key')) {
    return { ok: true, status: 200, json: async () => ({ ...aiKeyMock }) };
  }
  if (u.includes('/api/settings') && opts && opts.method === 'PUT') {
    prefsPutBody = JSON.parse(opts.body).search_limit;
    prefsMock = { search_limit: prefsPutBody };
    return { ok: true, status: 200, json: async () => ({ ...prefsMock }) };
  }
  if (u.includes('/api/settings')) {
    return { ok: true, status: 200, json: async () => ({ ...prefsMock }) };
  }
  if (u.includes('/api/base/import')) {
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  }
  if (u.includes('/api/base/status')) {
    return { ok: true, status: 200, json: async () => ({ ...baseStatusMock }) };
  }
  if (u.includes('/api/base/image')) {
    return { ok: true, status: 200, json: async () => ({}) };
  }
  if (u.includes('/compare')) {
    const m = u.match(/\/api\/item\/([^/]+)\/compare/);
    return compareMockFactory ? compareMockFactory(m ? m[1] : '') : { ok: true, status: 200, json: async () => ({}) };
  }
  if (u.includes('/api/base/history')) {
    return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(historyMock)) };
  }
  if (u.includes('/api/base/merge/preview')) {
    mergePreviewBody = opts && opts.body ? JSON.parse(opts.body) : {};
    return { ok: true, status: 200, json: async () => { await new Promise((r) => setTimeout(r, 550)); return { total: 508, to_add: 12, to_update: 380, ignored_no_ref: 64, ignored_older_amdt: 3, cycle: mergePreviewBody.cycle || '13/2026', cycle_num: 13, base_exists: true, base_cycle: '11/2026', source_name: 'airac2.pdf', warning: '' }; } };
  }
  if (u.includes('/api/base/merge') && !u.includes('preview')) {
    mergeBody = opts && opts.body ? JSON.parse(opts.body) : {};
    return { ok: true, status: 200, json: async () => ({ ok: true, cycle: mergeBody.cycle }) };
  }
  if (u === '/api/status') {
    return { ok: true, status: 200, json: async () => jobStatusMock() };
  }
  if (u.includes('/api/item/') && u.includes('/check')) {
    const uid = u.match(/\/api\/item\/([^/]+)\/check/)[1];
    const body = opts && opts.body ? JSON.parse(opts.body) : {};
    return { ok: true, status: 200, json: async () => ({ item: { ...apiItem(uid), checked: Boolean(body.checked) }, kpis: apiSession.kpis }) };
  }
  if (u.includes('/api/item/') && u.includes('/exclude')) {
    const uid = u.match(/\/api\/item\/([^/]+)\/exclude/)[1];
    const body = opts && opts.body ? JSON.parse(opts.body) : {};
    return { ok: true, status: 200, json: async () => ({ item: { ...apiItem(uid), excluded: Boolean(body.excluded), exclude_source: 'manual', exclude_reason: 'SMOKE test' }, kpis: apiSession.kpis, ad_summary: apiSession.ad_summary, enroute_summary: apiSession.enroute_summary }) };
  }
  return realFetch(u, opts);
};

window.Element.prototype.scrollIntoView = function () {};
window.Element.prototype.scrollTo = function () {};
window.HTMLElement.prototype.focus = window.HTMLElement.prototype.focus || function () {};
if (!window.requestAnimationFrame) window.requestAnimationFrame = (cb) => setTimeout(() => cb(Date.now()), 16);

const errors = [];
window.addEventListener('error', (e) => errors.push(String(e.error || e.message)));
window.eval(js + '\n;window.__t = { refreshBaseStatus, refreshMergeCard, loadSession, showDialog };');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const $ = (id) => document.getElementById(id);
let failures = 0;
const check = (label, ok, extra = '') => {
  console.log((ok ? '✓' : '✗') + ' ' + label + (extra ? ' — ' + ' ' + extra : ''));
  if (!ok) failures += 1;
};

await sleep(1200);

// — 1. Panneau base : sans base —
check('panneau base : texte « aucune base »', $('baseStatusLine').textContent.includes('Aucune base'));
check('panneau base : bouton supprimer masqué', $('deleteBaseBtn').classList.contains('hidden'));
check('rappel de cycle masqué sans base', $('baseStaleBanner').classList.contains('hidden'));

// — 2. Rappel de cycle (base stale) —
baseStatusMock = { loaded: true, cycle: '11', cycle_num: 11, page_count: 5945, current_month: 12, stale: true, last_op: { type: 'merge', cycle: '11' } };
await window.__t.refreshBaseStatus();
check('base chargée : état affiché', $('baseStatusLine').textContent.includes('Cycle 11') && $('baseStatusLine').textContent.includes('5945'), $('baseStatusLine').textContent);
check('base chargée : bouton supprimer visible', !$('deleteBaseBtn').classList.contains('hidden'));
check('rappel de cycle visible si stale', !$('baseStaleBanner').classList.contains('hidden'));
check('rappel cite les deux cycles', $('baseStaleBanner').textContent.includes('11') && $('baseStaleBanner').textContent.includes('12'), $('baseStaleBanner').textContent);

// — 3. Bouton ⇄ absent sans base —
$('analysisList').dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
await sleep(1500);
check('espace de travail ouvert', !$('workspaceView').classList.contains('hidden'));

// La session n'existe côté serveur qu'une fois l'analyse ouverte (404 sinon)
const apiSession = await (await fetch(BASE + '/api/session')).json();
const apiItem = (uid) => JSON.parse(JSON.stringify(apiSession.items.find((i) => i.uid === uid)));

// — 3b. Carte merge (vue d'ensemble) —
await sleep(350);
check('carte merge visible', !$('mergeCard').classList.contains('hidden'));
const apiMeta = apiSession.meta || {};
check('cycle pré-rempli depuis l’analyse', apiMeta.full_cycle ? $('mergeCycleInput').value === apiMeta.full_cycle : $('mergeCycleInput').value !== '', $('mergeCycleInput').value);
check('placeholder du format présent', $('mergeCycleInput').placeholder === 'ex. 13/2026', $('mergeCycleInput').placeholder);
$('mergeCycleInput').value = '99/2026';
await window.__t.loadSession();
check('champ cycle réinitialisé à l’ouverture', apiMeta.full_cycle ? $('mergeCycleInput').value === apiMeta.full_cycle : $('mergeCycleInput').value === '', $('mergeCycleInput').value);
check('historique des merges affiché', $('mergeHistoryBody').textContent.includes('11/2026') && $('mergeHistoryBody').textContent.includes('airac.pdf'), $('mergeHistoryBody').textContent.trim().slice(0, 60));
check('résumé de la base affiché', $('mergeSummaryLine').textContent.includes('5945'), $('mergeSummaryLine').textContent);
check('état « à merger » (violet)', $('mergeCard').classList.contains('state-todo') && $('mergeStateBadge').textContent.includes('à merger'), $('mergeStateBadge').textContent);
check('bouton principal violet (prêt)', $('mergePreviewBtn').textContent.includes('Préanalyser'));

$('mergeCycleInput').value = '';
$('mergePreviewBtn').click();
await sleep(180);
check('cycle requis -> dialogue', $('dialogTitle').textContent === 'Cycle requis', $('dialogTitle').textContent);
$('dialogButtons').querySelector('button').click();
await sleep(120);

$('mergeCycleInput').value = '13/2026';
$('mergePreviewBtn').click();
await sleep(250);
check('aperçu : spinner + verrouillage', $('mergePreviewBtn').disabled && $('mergePreviewBtn').textContent.includes('Aperçu en cours') && $('mergePreviewBtn').innerHTML.includes('spinner') && $('mergeCycleInput').disabled, $('mergePreviewBtn').textContent);
await sleep(700);
check('aperçu : bouton restauré avant le dialogue', !$('mergePreviewBtn').disabled && $('mergePreviewBtn').textContent.includes('Préanalyser'), $('mergePreviewBtn').textContent);
check('preview appelé avec le cycle', Boolean(mergePreviewBody) && mergePreviewBody.cycle === '13/2026' && Boolean(mergePreviewBody.analysis_id), JSON.stringify(mergePreviewBody));
check('dialogue de confirmation du merge', $('dialogTitle').textContent === 'Confirmer le merge', $('dialogTitle').textContent);
check('compteurs rappelés (maj/ajout/ignorées)', $('dialogMessage').textContent.includes('380') && $('dialogMessage').textContent.includes('12') && $('dialogMessage').textContent.includes('64'), $('dialogMessage').textContent);
const mergeOkBtn = [...$('dialogButtons').querySelectorAll('button')].find((b) => b.textContent.includes('Confirmer le merge'));
check('bouton « Confirmer le merge »', Boolean(mergeOkBtn));
let jobTicks = 0;
jobStatusMock = () => {
  jobTicks += 1;
  return jobTicks < 2
    ? { running: true, progress: 55, message: 'Merge vers la base : page 300 / 776', error: null }
    : { running: false, progress: 100, message: 'Merge terminé', error: null, has_session: false };
};
if (mergeOkBtn) mergeOkBtn.click();
await sleep(150);
check('merge exécuté en un seul appel', Boolean(mergeBody) && mergeBody.cycle === '13/2026', JSON.stringify(mergeBody));
check('barre de progression affichée', !$('mergeProgressBox').classList.contains('hidden'));
check('bouton en état « merge en cours »', $('mergePreviewBtn').disabled && $('mergePreviewBtn').textContent.includes('en cours'), $('mergePreviewBtn').textContent);
await sleep(800);
check('progression vivante (message)', $('mergeProgressMsg').textContent.includes('300 / 776'), $('mergeProgressMsg').textContent);
check('progression vivante (barre 55%)', $('mergeProgressFill').style.width === '55%', $('mergeProgressFill').style.width);
await sleep(1100);
check('progression masquée en fin de course', $('mergeProgressBox').classList.contains('hidden'));
check('bouton restauré après merge', !$('mergePreviewBtn').disabled && $('mergePreviewBtn').textContent.includes('Préanalyser'), $('mergePreviewBtn').textContent);
check('après merge : ligne en surbrillance', Boolean($('mergeHistoryBody').querySelector('tr.row-new')));
historyMock = { loaded: true, cycle: '13/2026', cycle_num: 13, page_count: 4300, created_at: '2026-12-19T23:30:00', ops: [{ type: 'merge', cycle: '13/2026', at: '2026-12-20T12:40:00', source: 'airac.pdf', pages_added: 2, pages_updated: 178, pages_skipped: 68 }, { type: 'merge', cycle: '12/2026', at: '2026-12-20T12:35:00', source: 'airac2.pdf', pages_added: 2, pages_updated: 178, pages_skipped: 68 }, ...historyMock.ops] };
await window.__t.refreshMergeCard();
await sleep(150);
check('après merge : historique rafraîchi', $('mergeSummaryLine').textContent.includes('Base : cycle 13/2026'), $('mergeSummaryLine').textContent);
check('après merge : état « mergé » (vert)', $('mergeCard').classList.contains('state-done') && $('mergeStateBadge').textContent.includes('dans la base'), $('mergeStateBadge').textContent);
check('après merge : badge daté', $('mergeStateBadge').textContent.includes('mergé le 20/12 à 12:40'), $('mergeStateBadge').textContent);
check('après merge : bouton « Re-merger »', $('mergePreviewBtn').textContent.includes('Re-merger'), $('mergePreviewBtn').textContent);

baseStatusMock = { loaded: false, cycle: '', cycle_num: 0, page_count: 0, current_month: 12, stale: false, last_op: {} };
await window.__t.refreshBaseStatus();
await sleep(400);
document.querySelector('[data-tab="enroute"]').click();
await sleep(500);
let rows = [...document.querySelectorAll('#splitTableBody tr[data-uid]')];
check('lignes rendues (En-Route)', rows.length > 0, rows.length + ' lignes');
check('sans base : aucun bouton ⇄', document.querySelectorAll('#splitTableBody .btn-cmp').length === 0);

// — 4. Bouton ⇄ avec base : présent sauf pagination —
baseStatusMock = { loaded: true, cycle: '12', cycle_num: 12, page_count: 5945, current_month: 12, stale: false, last_op: { type: 'merge', cycle: '12' } };
await window.__t.refreshBaseStatus();
await sleep(400);
rows = [...document.querySelectorAll('#splitTableBody tr[data-uid]')];
const cmpBtns = [...document.querySelectorAll('#splitTableBody .btn-cmp')];
check('avec base : boutons ⇄ présents', cmpBtns.length > 0, cmpBtns.length + ' boutons');
const paginationWithBtn = rows.filter((tr) => {
  const row = apiItem(tr.dataset.uid);
  return row && row.is_pagination && tr.querySelector('.btn-cmp');
});
check('aucun ⇄ sur les lignes de pagination', paginationWithBtn.length === 0, paginationWithBtn.length + ' en trop');
const eligibleMissing = rows.filter((tr) => {
  const row = apiItem(tr.dataset.uid);
  return row && !row.is_pagination && !tr.querySelector('.btn-cmp');
});
check('aucune ligne non-pagination oubliée', eligibleMissing.length === 0, eligibleMissing.length + ' manquants');

// — Étiquettes de tag colorées + menu de choix —
const tagPill = document.querySelector('#splitTableBody .tag-pill');
check('étiquette tag présente', !!tagPill);
check('étiquette : style coloré inline', !!tagPill && tagPill.getAttribute('style').includes('background:') && tagPill.getAttribute('style').includes('border-color:'), tagPill ? tagPill.getAttribute('style') : 'absent');
if (tagPill) { tagPill.click(); }
await sleep(150);
check('menu de tags ouvert', !!document.querySelector('.tag-menu'));
check('menu : 12 tags + retour auto', document.querySelectorAll('.tag-menu-item').length === 13, document.querySelectorAll('.tag-menu-item').length + ' entrées');
check('menu : pastilles de couleur', document.querySelectorAll('.tag-menu-swatch').length === 12);
document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
await sleep(120);
check('menu fermé par Échap', !document.querySelector('.tag-menu'));

// — 4b. Bouton ↻ : dans le groupe d'actions, entre ✓ et ⇄ —
const fullRow = rows.find((tr) => tr.querySelector('.row-actions .btn-check') && tr.querySelector('.row-actions .regen-btn') && tr.querySelector('.row-actions .btn-cmp') && tr.querySelector('.row-actions .btn-del'));
check('bouton ↻ présent dans le groupe d’actions', Boolean(fullRow));
if (fullRow) {
  const order = [...fullRow.querySelector('.row-actions').children].map((el) => (el.classList.contains('btn-check') ? 'check' : el.classList.contains('regen-btn') ? 'regen' : el.classList.contains('btn-cmp') ? 'cmp' : el.classList.contains('btn-del') ? 'del' : '?'));
  check('ordre ✓ | ↻ | ⇄ | ✕', order.join(',') === 'check,regen,cmp,del', order.join(','));
}
const regenOutsideActions = [...document.querySelectorAll('#splitTableBody [data-regen]')].filter((b) => !b.closest('.row-actions'));
check('aucun ↻ sous le texte du détail', regenOutsideActions.length === 0, regenOutsideActions.length + ' en trop');

// — 5. Comparaison réussie : aperçu + résumé remplacé —
const targetUid = cmpBtns[0].dataset.compare;
const realItem = apiItem(targetUid);
let requestedUrl = '';
let requestedMethod = '';
compareMockFactory = (uid) => {
  return {
    ok: true,
    status: 200,
    json: async () => ({
      ok: true,
      status: 'ok',
      item: { ...apiItem(uid), summary: 'ancienne valeur → nouvelle valeur SMOKE.', ai_status: 'done' },
      warning: 'La page de la base porte la même date…',
      base: { ref: 'AD-2.LFDH-3', date: '6 NOV 2026' },
      kpis: apiSession.kpis,
      ad_summary: apiSession.ad_summary,
      enroute_summary: apiSession.enroute_summary,
    }),
  };
};
window.fetch = ((prev) => async (url, opts) => {
  const u = String(url);
  if (u.includes('/compare')) {
    requestedUrl = u;
    requestedMethod = (opts && opts.method) || 'GET';
  }
  return prev(url, opts);
})(window.fetch);

document.querySelector(`[data-compare=\"${targetUid}\"]`).click();
await sleep(120);
check('appel POST sur la bonne route', requestedUrl === `/api/item/${targetUid}/compare` && requestedMethod === 'POST', requestedUrl);
await sleep(400);
check('aperçu de base affiché', !$('basePreview').classList.contains('hidden'));
check('titre de comparaison', $('basePreviewTitle').textContent.includes('AD-2.LFDH-3'), $('basePreviewTitle').textContent);
check('avertissement affiché', $('basePreviewText').textContent.includes('même date'));
check('texte ancien → nouveau affiché', $('basePreviewText').textContent.includes('ancienne valeur → nouvelle valeur SMOKE.'));
check('vue côte à côte affichée', !$('compareView').classList.contains('hidden') && $('previewCanvas').classList.contains('hidden'));
check('image base à gauche', ($('compareImgBase').getAttribute('src') || '').startsWith('/api/base/image?ref='), $('compareImgBase').getAttribute('src'));
check('image amendement à droite', ($('compareImgNew').getAttribute('src') || '').includes('/api/page/'), $('compareImgNew').getAttribute('src'));
check('libellés des colonnes', $('compareLabelBase').textContent.startsWith('Base — AD-2.LFDH-3') && $('compareLabelNew').textContent.includes('Amendement'), $('compareLabelBase').textContent + ' | ' + $('compareLabelNew').textContent);
const rowText = document.querySelector(`#splitTableBody tr[data-uid=\"${targetUid}\"]`).textContent;
check('résumé remplacé dans la ligne', rowText.includes('ancienne valeur → nouvelle valeur SMOKE.'));

// — Plein écran + bascule avant/après —
$('compareFsBtn').click();
await sleep(150);
check('plein écran ouvert', !$('compareFs').classList.contains('hidden'));
check('fs : titre descriptif', $('compareFsTitle').textContent.includes('AD-2.LFDH-3'), $('compareFsTitle').textContent);
check('fs : images chargées', ($('fsImgBase').getAttribute('src') || '').startsWith('/api/base/image') && ($('fsImgNew').getAttribute('src') || '').includes('/api/page/'));
$('fsBlinkBtn').click();
await sleep(100);
check('bascule : mode une colonne', $('compareFsCols').classList.contains('blink') && $('fsBlinkBtn').classList.contains('is-on'));
const versionAvant = $('fsImgBase').dataset.version;
check('bascule : commence sur la base', versionAvant === 'base', versionAvant);
$('fsBlinkBtn').click();
await sleep(100);
check('bascule : bouton alterne la version', $('fsImgBase').dataset.version === 'new', $('fsImgBase').dataset.version);
check('bascule : src amendement', ($('fsImgBase').getAttribute('src') || '').includes('/api/page/'));
document.dispatchEvent(new window.KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true }));
await sleep(100);
check('bascule : touche Espace', $('fsImgBase').dataset.version === 'base', $('fsImgBase').dataset.version);
document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
await sleep(100);
check('plein écran fermé par Échap', $('compareFs').classList.contains('hidden'));

// — 6. Sélection d'une autre ligne : aperçu de base effacé —
const otherUid = cmpBtns.find((b) => b.dataset.compare !== targetUid).dataset.compare;
document.querySelector(`tr[data-uid=\"${otherUid}\"] [data-compare]`).click();
await sleep(120);
// (clic sur le bouton = comparaison ; testons plutôt la sélection de ligne)
const selectableRow = rows.find((tr) => tr.dataset.uid && tr.dataset.uid !== otherUid);
selectableRow.querySelector('[data-check], .btn-check, td')?.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
await sleep(300);

// — 7. Cas limite : première version —
compareMockFactory = (uid) => ({
  ok: true,
  status: 200,
  json: async () => ({ ok: true, status: 'first_version', message: 'Première version : aucune version de base.', item: apiItem(uid) }),
});
const btn2 = document.querySelector(`[data-compare=\"${otherUid}\"]`);
btn2.click();
await sleep(400);
check('cas limite : message affiché', $('basePreviewText').textContent.includes('Première version'), $('basePreviewText').textContent);
check('cas limite : vue côte à côte masquée', $('compareView').classList.contains('hidden') && !$('previewCanvas').classList.contains('hidden'));

// — 8. Erreur serveur : dialogue, synthèse préservée —
compareMockFactory = () => ({
  ok: false,
  status: 502,
  json: async () => ({ detail: 'La clé API Gemini est refusée par Google (401).' }),
});
const btn3 = document.querySelector(`[data-compare=\"${otherUid}\"]`);
const beforeText = document.querySelector(`#splitTableBody tr[data-uid=\"${otherUid}\"]`).textContent;
btn3.click();
await sleep(400);
const dialogOpen = !$('dialogBackdrop').classList.contains('hidden');
check('dialogue d’erreur comparaison', dialogOpen && $('dialogTitle').textContent === 'Comparaison impossible', $('dialogTitle').textContent);
check('synthèse préservée après erreur', document.querySelector(`#splitTableBody tr[data-uid=\"${otherUid}\"]`).textContent === beforeText);
$('dialogButtons').querySelector('button').click();
await sleep(150);
const btn3After = document.querySelector(`[data-compare=\"${otherUid}\"]`);
check('bouton ⇄ réactivé après erreur', btn3After && !btn3After.disabled && !btn3After.classList.contains('is-loading'));

// — 9. Comparaison dans les vues « Relevées » et « Écartés » —
const regenOk = (it) => it.scope !== 'military' && it.category !== 'Carte' && !it.is_pagination;
const checkedUid = apiSession.items.find((it) => regenOk(it) && !it.checked && !it.excluded).uid;
const excludedUid = apiSession.items.find((it) => regenOk(it) && !it.checked && !it.excluded && it.uid !== checkedUid).uid;
compareMockFactory = (uid) => {
  const flags = uid === checkedUid
    ? { checked: true }
    : uid === excludedUid
      ? { excluded: true, exclude_source: 'manual', exclude_reason: 'SMOKE test' }
      : {};
  return {
    ok: true,
    status: 200,
    json: async () => ({ ok: true, status: 'ok', item: { ...apiItem(uid), ...flags, summary: 'comparé depuis vue spéciale SMOKE.', ai_status: 'done' }, base: { ref: 'AD-2.LFDH-3', date: '6 NOV 2026' }, kpis: apiSession.kpis, ad_summary: apiSession.ad_summary, enroute_summary: apiSession.enroute_summary }),
  };
};
document.querySelector(`[data-check=\"${checkedUid}\"]`)?.click();
await sleep(250);
document.querySelector(`[data-delete=\"${excludedUid}\"]`)?.click();
await sleep(250);

document.querySelector('[data-tab="checked"]').click();
await sleep(350);
let checkedRow = document.querySelector(`#splitTableBody tr[data-uid=\"${checkedUid}\"]`);
check('Relevées : ligne cochée présente', Boolean(checkedRow));
check('Relevées : bouton ⇄ présent', Boolean(checkedRow && checkedRow.querySelector('.btn-cmp')));
check('Relevées : ⇄ coexiste avec Retirer', Boolean(checkedRow && checkedRow.querySelector('[data-uncheck]')));
check('Relevées : ↻ présent, avant le ⇄', Boolean(checkedRow && checkedRow.querySelector('[data-regen]') && checkedRow.querySelector('[data-regen]').compareDocumentPosition(checkedRow.querySelector('[data-compare]')) & 4), checkedRow ? [...checkedRow.querySelectorAll('td')].pop().innerHTML.includes('regen-btn') : '');
checkedRow.querySelector('.btn-cmp').click();
await sleep(400);
check('Relevées : comparaison lancée', !$('compareView').classList.contains('hidden'));
checkedRow = document.querySelector(`#splitTableBody tr[data-uid=\"${checkedUid}\"]`);
check('Relevées : résumé remplacé dans la ligne', Boolean(checkedRow && checkedRow.textContent.includes('comparé depuis vue spéciale SMOKE.')));

document.querySelector('[data-tab="excluded"]').click();
await sleep(350);
let excludedRow = document.querySelector(`#splitTableBody tr[data-uid=\"${excludedUid}\"]`);
check('Écartés : ligne écartée présente', Boolean(excludedRow));
check('Écartés : bouton ⇄ présent', Boolean(excludedRow && excludedRow.querySelector('.btn-cmp')));
check('Écartés : ⇄ coexiste avec Restaurer', Boolean(excludedRow && excludedRow.querySelector('[data-restore]')));
check('Écartés : ↻ présent, avant le ⇄', Boolean(excludedRow && excludedRow.querySelector('[data-regen]') && excludedRow.querySelector('[data-regen]').compareDocumentPosition(excludedRow.querySelector('[data-compare]')) & 4), '');
excludedRow.querySelector('.btn-cmp').click();
await sleep(400);
check('Écartés : comparaison lancée', !$('compareView').classList.contains('hidden'));
excludedRow = document.querySelector(`#splitTableBody tr[data-uid=\"${excludedUid}\"]`);
check('Écartés : résumé remplacé dans la ligne', Boolean(excludedRow && excludedRow.textContent.includes('comparé depuis vue spéciale SMOKE.')));

// — 10. Dialogue avec saisie (numéro de cycle) —
const dialogPromise = window.__t.showDialog({
  title: 'Cycle',
  message: 'Numéro de cycle ?',
  input: { value: '12', placeholder: '12' },
  buttons: [{ id: 'cancel', label: 'Annuler' }, { id: 'ok', label: 'OK', kind: 'primary' }],
});
await sleep(120);
const inputEl = document.querySelector('.dialog-input');
check('champ de saisie affiché', Boolean(inputEl) && inputEl.value === '12');
if (inputEl) inputEl.value = '7';
const okBtn = [...$('dialogButtons').querySelectorAll('button')].find((b) => b.textContent === 'OK');
okBtn.click();
const resolved = await dialogPromise;
check('valeur saisie renvoyée', resolved.button === 'ok' && resolved.input === '7', JSON.stringify(resolved));

// — 10. Aucune erreur JS —
// — 8. Paramètres —
$('homeBtn').click();
await sleep(150);
check('accueil affiché', !$('homeView').classList.contains('hidden'));
check('bouton paramètres visible à l’accueil', !$('settingsBtn').classList.contains('hidden'));
$('settingsBtn').click();
await sleep(160);
check('panneau ouvert + fond assombri', $('settingsPanel').classList.contains('open') && $('settingsBackdrop').classList.contains('open'), $('settingsPanel').className);
check('base : import dans les paramètres', Boolean($('baseImportBtn')) && Boolean($('baseStatusLine')) && Boolean($('baseHint')), $('baseStatusLine').textContent);
check('base : carte absente de l’accueil', !document.querySelector('#homeView #baseImportBtn'));
check('progression import masquée par défaut', $('settingsImportProgress').classList.contains('hidden'));
await sleep(250);
check('résumés des fichiers de config', $('militairesSummary').textContent === '38 aérodromes' && $('chapitresSummary').textContent === '2 règles' && $('donneesSummary').textContent === '3 règles', `${$('militairesSummary').textContent} / ${$('chapitresSummary').textContent} / ${$('donneesSummary').textContent}`);
check('clé floutée sur une ligne', $('aiKeyInput').value === 'AIzaFakeKey2026' && $('aiKeyInput').classList.contains('is-masked') && $('aiKeyStatus').textContent.includes('configurée'), $('aiKeyInput').value);
check('limite de recherche affichée', $('searchLimitInput').value === '24', $('searchLimitInput').value);

// éditeur de fichier (texte brut)
$('editMilitairesBtn').click();
await sleep(150);
const dialogTa = document.querySelector('#dialogBackdrop .dialog-textarea');
check('éditeur de fichier ouvert', $('dialogTitle').textContent.includes('Terrains militaires') && Boolean(dialogTa), $('dialogTitle').textContent);
check('contenu brut du fichier', Boolean(dialogTa) && dialogTa.value.includes('LFBY'), dialogTa ? dialogTa.value.slice(0, 30) : 'absent');
dialogTa.value = '# x\nLFBY\n';
dialogTa.dispatchEvent(new window.Event('input'));
check('compteur en direct', document.querySelector('#dialogBackdrop .dialog-detail').textContent.includes('1 entrée'), document.querySelector('#dialogBackdrop .dialog-detail').textContent);
const saveBtn = [...$('dialogButtons').querySelectorAll('button')].find((b) => b.textContent.includes('Enregistrer'));
check('bouton Enregistrer présent', Boolean(saveBtn));
saveBtn.click();
await sleep(180);
check('PUT config appelé avec le contenu', configPutBodies.militaires === '# x\nLFBY\n', JSON.stringify(configPutBodies.militaires));
check('résumé mis à jour après save', $('militairesSummary').textContent === '1 aérodrome', $('militairesSummary').textContent);

// clé API : révélation + test + enregistrement
$('aiKeyInput').focus();
await sleep(120);
check('clic = édition directe (flou retiré)', !$('aiKeyInput').classList.contains('is-masked') && !$('aiKeyEditor').classList.contains('hidden') && $('aiKeyInput').value === 'AIzaFakeKey2026', $('aiKeyInput').value);
$('aiKeyTestBtn').click();
await sleep(180);
check('test clé : résultat affiché', $('aiKeyTestResult').textContent.includes('acceptée') && $('aiKeyStatus').textContent.includes('vérifiée'), $('aiKeyTestResult').textContent);
$('aiKeyInput').value = 'AIzaNouvelleCle2027';
$('aiKeySaveBtn').click();
await sleep(180);
check('PUT clé appelé', aiKeyPutBody === 'AIzaNouvelleCle2027', String(aiKeyPutBody));
check('clé re-floutée après save', $('aiKeyEditor').classList.contains('hidden') && $('aiKeyInput').classList.contains('is-masked'));

// limite de recherche
$('searchLimitInput').value = '50';
$('searchLimitInput').dispatchEvent(new window.Event('change'));
await sleep(180);
check('PUT préférences appelé', prefsPutBody === 50, String(prefsPutBody));
$('globalSearchInput').value = 'e';
$('globalSearchInput').dispatchEvent(new window.Event('input'));
await sleep(300);
const searchCountText = $('globalSearchCount').textContent;
check('limite appliquée à la recherche', searchCountText.includes('50 affichés sur'), searchCountText);
$('globalSearchInput').value = '';
$('globalSearchInput').dispatchEvent(new window.Event('input'));
await sleep(150);

// import depuis le panneau : progression visible uniquement ici
jobStatusMock = () => ({ running: true, progress: 45, message: 'Import : page 100 / 220', error: null, has_session: false });
Object.defineProperty($('baseFileInput'), 'files', { value: [new window.File(['x'], 'base.pdf', { type: 'application/pdf' })], configurable: true });
$('baseFileInput').dispatchEvent(new window.Event('change'));
await sleep(180);
check('import : dialogue de cycle', $('dialogTitle').textContent.includes('Importer le PDF de base'), $('dialogTitle').textContent);
const importOkBtn = [...$('dialogButtons').querySelectorAll('button')].find((b) => b.textContent.includes('Importer'));
check('import : bouton Importer', Boolean(importOkBtn));
importOkBtn.click();
await sleep(1100);
check('import : progression dans le panneau', !$('settingsImportProgress').classList.contains('hidden') && $('settingsImportFill').style.width === '45%' && $('settingsImportMsg').textContent.includes('page 100'), `${$('settingsImportFill').style.width} / ${$('settingsImportMsg').textContent}`);
check('import : barre animée + pourcentage', $('settingsImportFill').classList.contains('is-running') && $('settingsImportPct').textContent === '45 %' && $('settingsImportTitle').textContent.includes('en cours') && $('settingsImportIcon').classList.contains('is-running'), `${$('settingsImportPct').textContent} / ${$('settingsImportTitle').textContent}`);
jobStatusMock = () => ({ running: false, progress: 100, message: 'Import terminé : 4311 pages', error: null, has_session: false });
await sleep(1100);
check('import : état final vert', $('settingsImportFill').classList.contains('is-done') && $('settingsImportTitle').textContent === 'Import terminé' && $('settingsImportPct').textContent === '100 %' && $('settingsImportMsg').textContent.includes('4311 pages'), `${$('settingsImportTitle').textContent} / ${$('settingsImportMsg').textContent}`);

// fermeture animée (miroir de l'ouverture)
$('settingsCloseBtn').click();
await sleep(120);
check('fermeture animée en cours', !$('settingsPanel').classList.contains('open') && !$('settingsPanel').classList.contains('hidden'), $('settingsPanel').className);
await sleep(400);
check('panneau masqué après animation', $('settingsPanel').classList.contains('hidden') && $('settingsBackdrop').classList.contains('hidden'));

// — Couleurs des tags dans Paramètres —
$('settingsBtn').click();
await sleep(150);
const colorInputs = document.querySelectorAll('#tagColorsList [data-tag-color]');
check('réglage couleurs : 12 sélecteurs', colorInputs.length === 12, colorInputs.length + ' sélecteurs');
check('réglage couleurs : bouton réinitialiser', !!$('tagColorsResetBtn'));
const firstColorPill = document.querySelector('#tagColorsList .tag-pill');
check('réglage couleurs : aperçu coloré', !!firstColorPill && firstColorPill.getAttribute('style').includes('background:'));
document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
await sleep(120);

// ouverture par Échap puis fermeture Échap
$('settingsBtn').click();
await sleep(150);
document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
await sleep(120);
check('Échap déclenche la fermeture', !$('settingsPanel').classList.contains('open'), $('settingsPanel').className);
await sleep(400);

// ⚙ masqué dans l'espace de travail
// (ouverture = appel live /open + reclassement des tags : attente réaliste)
$('openAnalysisBtn') && $('openAnalysisBtn').click();
await sleep(1200);
await sleep(200);
check('bouton paramètres masqué dans le workspace', $('settingsBtn').classList.contains('hidden'));

check('aucune erreur JavaScript', errors.length === 0, errors.join(' | '));

console.log(`\n=== smoke5 : ${failures} échec(s) ===`);
process.exit(failures ? 1 : 0);
