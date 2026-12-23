import { JSDOM } from 'jsdom';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';

const ROOT = fileURLToPath(new URL('../../', import.meta.url));
const html = readFileSync(ROOT + 'static/index.html', 'utf8');
const js = readFileSync(ROOT + 'static/app.js', 'utf8');

let failures = 0;
const check = (label, condition) => {
  console.log(`${condition ? 'ok  ' : 'FAIL'} ${label}`);
  if (!condition) failures += 1;
};
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function makePage() {
  const dom = new JSDOM(html, {
    url: 'http://127.0.0.1:8000/',
    pretendToBeVisual: true,
    runScripts: 'outside-only',
  });
  const { window } = dom;
  const { document } = window;
  const calls = [];
  window.fetch = async (url, opts = {}) => {
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url: String(url), method: opts.method || 'GET', body });
    // toggleCheck/toggleExclude : on ne teste ici que l'appel émis par le
    // raccourci ; la réponse en échec évite les rendus aval (couverts par smoke5).
    if (String(url).includes('/api/item/')) {
      return { ok: false, status: 500, json: async () => ({}) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };
  window.eval(
    js + '\n;window.__t = { setSessionData: (v) => { sessionData = v; }, setSelectedUid: (v) => { selectedUid = v; }, openSettings, closeSettings };',
  );
  await sleep(250); // laisse init() terminer (panneau + chargement des prefs stubées)
  return { window, document, calls };
}

const keydown = (window, init) => new window.KeyboardEvent('keydown', {
  bubbles: true, cancelable: true, ...init,
});

const { window, document, calls } = await makePage();
const zoneText = (id) => document
  .querySelector(`[data-shortcut-action="${id}"]`)?.textContent.trim();
const lastSettingsPut = () => [...calls]
  .reverse()
  .find((c) => c.url.includes('/api/settings') && c.method === 'PUT');

// --- défauts affichés sans aucun réglage sauvegardé ---
check('défaut Cocher = V', zoneText('check') === 'V');
check('défaut Écarter = X', zoneText('exclude') === 'X');
check('défaut Recherche globale contient K', zoneText('globalSearch').includes('K'));
check('défaut Paramètres contient la virgule', zoneText('settings').includes(','));
check('défaut Aide = ?', zoneText('help') === '?');

// La capture se fait zone cliquée *dans* le panneau ouvert (usage réel).
window.__t.openSettings();

// --- capture : clic sur la zone puis touche C ---
document.querySelector('[data-shortcut-action="check"]').click();
check('capture : invite affichée', zoneText('check') === 'Appuyez sur une touche…');
document.dispatchEvent(keydown(window, { key: 'c' }));
check('capture : C enregistré dans la zone', zoneText('check') === 'C');
{
  const put = lastSettingsPut();
  check(
    'capture : PUT /api/settings avec check=c',
    put?.body?.shortcuts?.check === 'c' && put.body.search_limit === 24 && !('tag_colors' in put.body),
  );
}

// --- conflit : X est déjà pris par Écarter ---
document.querySelector('[data-shortcut-action="check"]').click();
document.dispatchEvent(keydown(window, { key: 'x' }));
{
  const msg = document.getElementById('shortcutsMsg');
  check(
    'conflit : message nommant Écarter',
    !msg.classList.contains('hidden') && msg.textContent.includes('Écarter'),
  );
  check('conflit : assignation inchangée (C)', zoneText('check') === 'C');
}

// --- capture d'une combinaison avec modificateur ---
document.querySelector('[data-shortcut-action="globalSearch"]').click();
document.dispatchEvent(keydown(window, { key: 'p', ctrlKey: true }));
check(
  'mod+K capturé en mod+p (PUT)',
  lastSettingsPut()?.body?.shortcuts?.globalSearch === 'mod+p',
);

// --- réinitialisation par ligne ---
document.querySelector('[data-shortcut-reset="globalSearch"]').click();
await sleep(30);
check('reset ligne : retour au défaut (K)', zoneText('globalSearch').includes('K'));
check(
  'reset ligne : PUT avec mod+k',
  lastSettingsPut()?.body?.shortcuts?.globalSearch === 'mod+k',
);

// --- déclenchement réel : C coche la modification sélectionnée ---
// (panneau refermé d'abord : les actions lignes sont bloquées quand il est ouvert)
window.__t.closeSettings();
await sleep(750);
document.getElementById('workspaceView').classList.remove('hidden');
window.__t.setSessionData({ items: [{ uid: 'u1', checked: false, excluded: false }] });
window.__t.setSelectedUid('u1');
const itemCalls = () => calls.filter((c) => c.url.includes('/api/item/'));
document.dispatchEvent(keydown(window, { key: 'c' }));
await sleep(50);
check(
  'clavier C : POST /api/item/u1/check {checked:true}',
  itemCalls().length === 1
    && itemCalls()[0].url.includes('/api/item/u1/check')
    && itemCalls()[0].body.checked === true,
);

// --- garde-fou saisie : dans un champ texte, C ne fait rien ---
const input = document.getElementById('globalSearchInput');
input.focus();
document.dispatchEvent(keydown(window, { key: 'c' }));
await sleep(30);
check('saisie en cours : aucun appel', itemCalls().length === 1);
input.blur();

// --- bascule Paramètres au clavier (mod+,) ---
const panel = document.getElementById('settingsPanel');
document.dispatchEvent(keydown(window, { key: ',', ctrlKey: true }));
check('mod+, : Paramètres ouverts', !panel.classList.contains('hidden'));
await sleep(600); // laisse une éventuelle fermeture animée se terminer si déclenchée
document.dispatchEvent(keydown(window, { key: ',', ctrlKey: true }));
await sleep(700);
check('mod+, : Paramètres refermés', panel.classList.contains('hidden'));

// --- aide (?) : rouvre les Paramètres sur la section ---
document.dispatchEvent(keydown(window, { key: '?' }));
check('? : Paramètres rouverts', !panel.classList.contains('hidden'));

window.close();
process.exit(failures ? 1 : 0);
