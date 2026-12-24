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

function makePage() {
  const dom = new JSDOM(html, {
    url: 'http://127.0.0.1:8000/',
    pretendToBeVisual: true,
    runScripts: 'outside-only',
  });
  const { window } = dom;
  const { document } = window;
  window.fetch = async () => ({ ok: true, status: 200, json: async () => ({}) });
  window.eval(js);
  return { window, document };
}

// Cas 1 : clic pour passer immédiatement l'animation.
{
  const { window, document } = makePage();
  const splash = document.getElementById('splashScreen');
  check('splash présent au lancement', Boolean(splash));
  check(
    'logo présent dans le splash',
    Boolean(document.querySelector('#splashScreen img[src="/static/logo.png"]')),
  );
  check(
    'texte du crédit exact',
    document.querySelector('.splash-credit')?.textContent.trim()
      === 'Design by Tituan M. (VID : 657050)',
  );
  splash.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
  check('le clic ajoute la classe de sortie', splash.classList.contains('is-hidden'));
  await sleep(650);
  check('splash retiré du DOM après le fondu', !document.getElementById('splashScreen'));
  window.close();
}

// Cas 2 : disparition automatique après ~1,5 s.
{
  const { window, document } = makePage();
  check('splash présent au lancement (auto)', Boolean(document.getElementById('splashScreen')));
  await sleep(2200);
  check('splash retiré automatiquement', !document.getElementById('splashScreen'));
  window.close();
}

process.exit(failures ? 1 : 0);
