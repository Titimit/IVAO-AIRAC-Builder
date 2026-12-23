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

let compareCalls = 0;
let apiSession = null;
const apiItem = (uid) => JSON.parse(JSON.stringify(apiSession.items.find((i) => i.uid === uid)));
const baseStatusMock = { loaded: true, cycle: '12', cycle_num: 12, page_count: 5945, current_month: 12, stale: false, last_op: { type: 'merge', cycle: '12' } };

window.fetch = async (url, opts) => {
  const u = String(url);
  if (u.includes('/api/base/status')) return { ok: true, status: 200, json: async () => ({ ...baseStatusMock }) };
  if (u.includes('/api/base/image')) return { ok: true, status: 200, json: async () => ({}) };
  if (u.includes('/api/base/history')) return { ok: true, status: 200, json: async () => ({ loaded: false, ops: [] }) };
  if (u.includes('/compare')) {
    compareCalls += 1;
    const uid = u.match(/\/api\/item\/([^/]+)\/compare/)[1];
    await new Promise((r) => setTimeout(r, 800));
    return { ok: true, status: 200, json: async () => ({ ok: true, status: 'ok', item: apiItem(uid), warning: '', base: { ref: 'AD 1.3-2', date: '26 NOV 2026' }, kpis: apiSession.kpis, ad_summary: apiSession.ad_summary, enroute_summary: apiSession.enroute_summary }) };
  }
  return fetch(String(url).startsWith('http') ? String(url) : BASE + url, opts);
};
window.Element.prototype.scrollIntoView = function () {};
window.Element.prototype.scrollTo = function () {};
if (!window.requestAnimationFrame) window.requestAnimationFrame = (cb) => setTimeout(() => cb(Date.now()), 16);

const errors = [];
window.addEventListener('error', (e) => errors.push(String(e.error || e.message)));
window.eval(js + '\n;window.__t = { refreshBaseStatus, renderMainTable, compareItem };');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const $ = (id) => document.getElementById(id);
let failures = 0;
const check = (label, ok, extra = '') => { console.log((ok ? '✓' : '✗') + ' ' + label + (extra ? ' — ' + extra : '')); if (!ok) failures += 1; };

await sleep(1500);
$('analysisList').dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
await sleep(1800);
apiSession = await (await fetch(BASE + '/api/session')).json();
await window.__t.refreshBaseStatus();
await sleep(600);
document.querySelector('[data-tab="enroute"]').click();
await sleep(900);

const btn = document.querySelector('[data-compare]');
check('bouton ⇄ présent', Boolean(btn));
const uid = btn.dataset.compare;

const p1 = window.__t.compareItem(uid);
const p2 = window.__t.compareItem(uid); // double appel simultané : doit être ignoré
await sleep(250);
window.__t.renderMainTable(); // rendu pendant l'attente (autre action sur la table)
const btn2 = document.querySelector(`[data-compare="${uid}"]`);
check('après rendu pendant l’attente : bouton désactivé + spinner', Boolean(btn2) && btn2.disabled && btn2.classList.contains('is-loading'), btn2 ? `disabled=${btn2.disabled}` : 'absent');
await Promise.all([p1, p2]);
check('un seul appel réseau malgré le double clic', compareCalls === 1, `appels=${compareCalls}`);
const btn3 = document.querySelector(`[data-compare="${uid}"]`);
check('après fin : bouton réactivé', Boolean(btn3) && !btn3.disabled);

await window.__t.compareItem(uid);
check('garde libérée : une nouvelle comparaison repart', compareCalls === 2, `appels=${compareCalls}`);
check('aucune erreur JS', errors.length === 0, errors.join(' | '));

console.log(failures ? `\n=== compare_guard : ${failures} échec(s) ===` : '\n=== compare_guard : OK ===');
process.exit(failures ? 1 : 0);
