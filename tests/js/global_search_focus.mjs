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
  window.fetch = async () => ({ ok: true, status: 200, json: async () => ({}) });
  window.eval(
    js + '\n;window.__t = { openGlobalResult, setGlobalResults: (v) => { globalResults = v; }, setSessionData: (v) => { sessionData = v; } };',
  );
  await sleep(250); // laisse init() attacher les écouteurs (fetch stubé)
  return { window, document };
}

// Cas 1 : panneau fermé alors que la barre gardait le focus (cas Échap) :
// un simple clic dans la barre doit le rouvrir.
{
  const { window, document } = await makePage();
  const input = document.getElementById('globalSearchInput');
  const panel = document.getElementById('globalSearchPanel');

  input.value = 'lacun';
  input.focus();
  check('focus : panneau ouvert', !panel.classList.contains('hidden'));

  // Échap / fermeture du panneau alors que la barre garde le focus.
  panel.classList.add('hidden');
  document.getElementById('globalSearchBackdrop').classList.add('hidden');
  check('panneau fermé, barre toujours active', panel.classList.contains('hidden'));

  input.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
  check('un clic dans la barre rouvre le panneau', !panel.classList.contains('hidden'));
  window.close();
}

// Cas 2 : cliquer un résultat désélectionne la barre (blur), pour que le
// prochain clic dedans rouvre le panneau via l'événement focus.
{
  const { window, document } = await makePage();
  const input = document.getElementById('globalSearchInput');
  const panel = document.getElementById('globalSearchPanel');

  input.value = 'lacun';
  input.focus();
  check('avant le clic résultat : barre active', document.activeElement === input);

  // Injection APRÈS le focus : le rendu de la recherche (déclenché par le
  // focus) réécrirait globalResults à partir de la session, encore vide ici.
  window.__t.setSessionData({ items: [], bulletin_pages: [] });
  window.__t.setGlobalResults([{
    type: 'bulletin',
    page: {
      uid: 'p1', page_label: 'p.108', total_entries: 3,
      content_label: 'ENR 4.4-16', replacements: 1, adds: 0, deletes: 0,
      search_text: 'lacun',
    },
  }]);

  try {
    window.__t.openGlobalResult(0);
  } catch (error) {
    // L'environnement factice peut échouer APRÈS le blur (rendus aval) :
    // ce qui est testé ici, c'est le blur lui-même, placé en tête.
  }
  check('après le clic résultat : barre désélectionnée', document.activeElement !== input);
  check('après le clic résultat : panneau fermé', panel.classList.contains('hidden'));
  window.close();
}

process.exit(failures ? 1 : 0);
