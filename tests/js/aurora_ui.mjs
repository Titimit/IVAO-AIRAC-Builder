import { JSDOM } from 'jsdom';
import { readFileSync, readdirSync } from 'fs';
import { fileURLToPath } from 'url';

const BASE = 'http://127.0.0.1:8000';
const ROOT = fileURLToPath(new URL('../../', import.meta.url));
const html = readFileSync(ROOT + 'static/index.html', 'utf8');
const js = readFileSync(ROOT + 'static/app.js', 'utf8');

const dom = new JSDOM(html, { url: BASE + '/', pretendToBeVisual: true, runScripts: 'outside-only' });
const { window } = dom;
const { document } = window;

let analyzeBody = null;
let deleteBody = null;
const fakeSnapshots = [{
  snapshot_id: 'aurora-abc123',
  zip_name: 'aurora-127-Civil-Airac-2613.zip',
  imported_at: '2026-12-19',
  sha256: 'abc123...',
  sector_dir: 'SectorFiles',
  entry_count: 2396,
  sector_file_count: 1903,
  counts: { '.fix': 60, '.rwy': 47, '.atc': 46 },
  guessed_cycle: '13/2026',
  cycle_compatible: false,
  duplicate: false,
}];
const fakeAnalyze = {
  ok: true,
  snapshot: fakeSnapshots[0],
  result: {
    summary: { ok: 1, a_corriger: 1, manquant: 0, a_supprimer: 0, ambigu: 1, hors_perimetre: 0, total: 3 },
    results: [
      { uid: 'x1', ref_aip: 'ENR 4.4', entity_type: 'fix', entity: 'LACUN', verdict: 'ok', summary: 'LACUN ok', expected: { coords: [[42.399, 3.293]] }, occurrences: [{ file: 'Include/France/Commun/France.fix', line: 2877, active: true, candidate: false, found: { lat: 'N042.23.58.900', lon: 'E003.17.36.100' } }], notes: [] },
      { uid: 'x2', ref_aip: 'AD 2.18', entity_type: 'atc', entity: 'LFLC_TWR', verdict: 'a_corriger', summary: 'LFLC_TWR 118.800', expected: { freq: '118.800' }, occurrences: [{ file: 'Include/France/France_FIRs/CRNASE/Clermont/Clermont.atc', line: 3, active: true, candidate: false, found: { freq: '118.630' } }], notes: ['Attendu 118.800 MHz.'] },
      { uid: 'x3', ref_aip: 'AD 1.3-2', entity_type: 'runway', entity: 'runway', verdict: 'ambigu', summary: 'Piste QFU 016/196', expected: { bearings: [16, 196] }, occurrences: [{ file: 'Include/France/France_FIRs/CRNASE/Clermont/Clermont.rwy', line: 31, active: true, candidate: true, found: { bearings: ['016', '196'] } }], notes: ['Plusieurs aérodromes correspondent.'] },
    ],
  },
};

const realFetch = (url, opts) => global.fetch(String(url).startsWith('http') ? String(url) : BASE + url, opts);
window.fetch = async (url, opts) => {
  const u = String(url);
  if (u.includes('/api/aurora/snapshots')) {
    return { ok: true, status: 200, json: async () => ({ ok: true, snapshots: fakeSnapshots, selected_id: 'aurora-abc123' }) };
  }
  if (u.includes('/api/aurora/analyze')) {
    analyzeBody = JSON.parse(opts.body);
    return { ok: true, status: 200, json: async () => fakeAnalyze };
  }
  if (u.includes('/api/aurora/delete')) {
    deleteBody = JSON.parse(opts.body);
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  }
  if (u.includes('/api/aurora/select')) {
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  }
  return realFetch(u, opts);
};

window.Element.prototype.scrollIntoView = function () {};
window.Element.prototype.scrollTo = function () {};
if (!window.requestAnimationFrame) window.requestAnimationFrame = (cb) => setTimeout(() => cb(Date.now()), 16);

const errors = [];
window.addEventListener('error', (e) => errors.push(String(e.error || e.message)));
window.eval(js + '\n;window.__t = { loadSession, getSessionData: () => sessionData };');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const $ = (id) => document.getElementById(id);
let failures = 0;
const check = (label, ok, extra = '') => {
  console.log((ok ? '✓' : '✗') + ' ' + label + (extra ? ' — ' + ' ' + extra : ''));
  if (!ok) failures += 1;
};

await sleep(800);
const analysisIds = readdirSync(ROOT + '.sessions/analyses');
await realFetch(`/api/analyses/${analysisIds[0]}/open`, { method: 'POST' });
await window.__t.loadSession();
const data = window.__t.getSessionData();
check('session chargée', Boolean(data && data.items && data.items.length), data ? `${data.items.length} items` : 'aucune');
if (!data) { console.log('ABANDON : pas de session'); process.exit(1); }

// un item coché, hors exclus/pagination
const first = data.items.find((it) => !it.excluded && !it.is_pagination);
first.checked = true;

check('panneau caché hors Relevées', $('auroraPanel').classList.contains('hidden'));
document.querySelector('[data-tab="checked"]').click();
await sleep(700);
check('Relevées : panneau visible', !$('auroraPanel').classList.contains('hidden'));
check('Relevées : badge snapshot', $('auroraStateBadge').textContent.includes('aurora-127'), $('auroraStateBadge').textContent);
check('Relevées : ligne snapshot', $('auroraSnapshotLine').textContent.includes('1903 fichiers'), $('auroraSnapshotLine').textContent.slice(0, 120));
check('Relevées : avertissement cycle', !$('auroraCycleWarning').classList.contains('hidden'));
check('Relevées : bouton analyser actif', !$('auroraAnalyzeBtn').disabled);

$('auroraAnalyzeBtn').click();
await sleep(600);
check('analyse : uids cochés envoyés', analyzeBody && analyzeBody.uids.includes(first.uid), JSON.stringify(analyzeBody));
check('analyse : surimpression ouverte', !$('auroraModalBackdrop').classList.contains('hidden'));
check('analyse : 3 résultats dans la surimpression', document.querySelectorAll('#auroraModalResults .aurora-result').length === 3);
check('analyse : compteurs panneau', $('auroraSummaryText').textContent.includes('OK : 1') && $('auroraSummaryText').textContent.includes('À corriger : 1') && $('auroraSummaryText').textContent.includes('Ambigu : 1'), $('auroraSummaryText').textContent);
check('analyse : compteurs surimpression', $('auroraModalSummary').textContent.includes('Ambigu : 1'), $('auroraModalSummary').textContent);
check('analyse : chemin cliquable', Boolean(document.querySelector('[data-aurora-path="SectorFiles/Include/France/Commun/France.fix:2877"]')));
check('analyse : fréquence trouvée affichée', $('auroraModalResults').textContent.includes('118.630'));
check('analyse : libellé fichiers candidats', $('auroraModalResults').textContent.includes('Fichier(s) candidat(s)'), '');

// — ligne traitée —
const firstToggle = document.querySelector('[data-aurora-treated="x1"]');
firstToggle.checked = true;
firstToggle.dispatchEvent(new window.Event('change', { bubbles: true }));
await sleep(150);
check('traitée : carte estompée', Boolean(document.querySelector('.aurora-result.treated')));
check('traitée : persistée localStorage', (window.localStorage.getItem('aurora_treated_aurora-abc123') || '').includes('x1'), window.localStorage.getItem('aurora_treated_aurora-abc123'));
const hideCheck = $('auroraHideTreatedCheck');
hideCheck.checked = true;
hideCheck.dispatchEvent(new window.Event('change', { bubbles: true }));
await sleep(150);
check('traitée : masquée si demandé', Boolean(document.querySelector('.aurora-result.aurora-card-hidden')));

// — fermeture Échap puis réouverture via le panneau —
document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
await sleep(200);
check('Échap : surimpression fermée', $('auroraModalBackdrop').classList.contains('hidden'));
check('Échap : panneau toujours visible', !$('auroraPanel').classList.contains('hidden'));
$('auroraViewResultsBtn').click();
await sleep(200);
check('Voir les résultats : surimpression rouverte', !$('auroraModalBackdrop').classList.contains('hidden'));
$('auroraModalClose').click();
await sleep(150);
check('bouton ✕ : fermée', $('auroraModalBackdrop').classList.contains('hidden'));

// — repli du panneau —
$('auroraCollapseBtn').click();
await sleep(150);
check('repli : corps masqué', $('auroraPanelBody').classList.contains('hidden'));
$('auroraCollapseBtn').click();
await sleep(150);
check('dépli : corps visible', !$('auroraPanelBody').classList.contains('hidden'));

document.querySelector('[data-tab="overview"]').click();
await sleep(200);
check('Vue d’ensemble : panneau caché', $('auroraPanel').classList.contains('hidden'));
document.querySelector('[data-tab="checked"]').click();
await sleep(300);
check('retour Relevées : panneau visible', !$('auroraPanel').classList.contains('hidden'));

// — suppression d'un snapshot (dialogue de confirmation) —
const deleteBtn = document.querySelector('[data-aurora-delete]');
check('suppression : bouton présent', Boolean(deleteBtn));
deleteBtn.click();
await sleep(250);
const dialogBtns = [...document.querySelectorAll('#dialogButtons button')];
check('suppression : dialogue ouvert', !$('dialogBackdrop').classList.contains('hidden'));
check('suppression : libellés Annuler/Supprimer', dialogBtns.map((b) => b.textContent).join('|') === 'Annuler|Supprimer', dialogBtns.map((b) => b.textContent).join('|'));
dialogBtns[0].click(); // Annuler
await sleep(250);
check('suppression : annulation sans appel', deleteBody === null);
document.querySelector('[data-aurora-delete]').click();
await sleep(250);
[...document.querySelectorAll('#dialogButtons button')][1].click(); // Supprimer
await sleep(400);
check('suppression : endpoint appelé', deleteBody && deleteBody.snapshot_id === 'aurora-abc123', JSON.stringify(deleteBody));
check('suppression : dialogue fermé', $('dialogBackdrop').classList.contains('hidden'));

check('aucune erreur JS', errors.length === 0, errors.join(' | '));

console.log(failures ? `\n${failures} échec(s)` : '\nTOUT VERT');
process.exit(failures ? 1 : 0);
