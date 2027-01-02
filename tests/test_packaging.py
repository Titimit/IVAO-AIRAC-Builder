"""Tests — préparation fenêtrage : dossier de données, port libre, --check."""

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import web_app

PASS = 0
FAIL = 0


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok  {label}")
    else:
        FAIL += 1
        print(f"FAIL  {label} {detail}")


ROOT = Path(__file__).resolve().parent.parent

# --- résolution du dossier de données (processus séparé, env contrôlé) ---
def data_dir_under(env_extra):
    env = dict(os.environ)
    env.pop("IVAO_DATA_DIR", None)
    env.update(env_extra)
    out = subprocess.run(
        [sys.executable, "-c", "import web_app; print(web_app.DATA_DIR)"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    return Path(out.stdout.strip().splitlines()[-1])


tmp_data = Path("/tmp/packaging_data_test")
if tmp_data.exists():
    shutil.rmtree(tmp_data)
resolved = data_dir_under({"IVAO_DATA_DIR": str(tmp_data)})
check("IVAO_DATA_DIR respecté", resolved == tmp_data, str(resolved))
check("dossier de données créé avec .sessions", (tmp_data / ".sessions").is_dir())

legacy = data_dir_under({})
check(
    "résolution par défaut (projet existant ou dossier OS)",
    legacy.is_absolute() and (legacy / ".sessions").is_dir(),
    str(legacy),
)

# --- port libre ---
free = web_app.find_free_port(0)
check("port libre attribué", 0 < free < 65536, str(free))
with socket.socket() as blocker:
    blocker.bind(("127.0.0.1", 0))
    busy_port = blocker.getsockname()[1]
    other = web_app.find_free_port(busy_port)
    check("port occupé évité", other != busy_port, f"{busy_port} -> {other}")

# --- app_window --check (démarre le serveur, vérifie, arrête) ---
out = subprocess.run(
    [sys.executable, str(ROOT / "app_window.py"), "--check", "--port", str(free)],
    cwd=ROOT,
    capture_output=True,
    text=True,
    timeout=90,
)
check("app_window --check exit 0", out.returncode == 0, out.stderr[-400:])
check("app_window --check annonce OK", "OK http://127.0.0.1:" in out.stdout, out.stdout[-200:])

# --- identité d'instance : jamais mélanger app packagée et serveur dev ---
import app_window

status_payload = web_app.get_status()
check(
    "status expose packaged (False en dev)",
    status_payload.get("packaged") is False,
    str(status_payload.get("packaged")),
)
check(
    "status expose data_dir",
    status_payload.get("data_dir") == str(web_app.DATA_DIR),
    str(status_payload.get("data_dir")),
)
own_packaged = bool(getattr(sys, "frozen", False))
check(
    "instance identique (type + version) réutilisable",
    app_window._is_reusable_instance(
        {"packaged": own_packaged, "version": web_app.APP_VERSION}
    ),
)
check(
    "instance dev/packagée différente refusée",
    not app_window._is_reusable_instance(
        {"packaged": not own_packaged, "version": web_app.APP_VERSION}
    ),
)
check(
    "instance d'une autre version refusée",
    not app_window._is_reusable_instance(
        {"packaged": own_packaged, "version": "0.0.0"}
    ),
)
check(
    "aucune instance refusée",
    not app_window._is_reusable_instance(None)
    and not app_window._is_reusable_instance({}),
)

# --- sélection de texte dans la fenêtre native ---
# pywebview injecte « user-select: none » sur le document quand
# text_select=False : la fenêtre packagée doit l'activer explicitement,
# sinon aucun texte n'est sélectionnable (contrairement au serveur web).
app_window_src = (ROOT / "app_window.py").read_text(encoding="utf-8")
check(
    "create_window active text_select",
    "text_select=True" in app_window_src,
    app_window_src[-600:],
)
style_css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
check(
    "cellules de tableau sélectionnables (user-select: text)",
    ".data-table th,\n.data-table td {\n  -webkit-user-select: text;\n  user-select: text;\n}" in style_css,
)

# --- écran de lancement (splash) ---
check(
    "logo du splash présent dans static/",
    (ROOT / "static" / "logo.png").is_file(),
)
index_html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
check(
    "splash présent dans index.html",
    'id="splashScreen"' in index_html and "/static/logo.png" in index_html,
)
check(
    "crédit exact sur le splash",
    "Design by Tituan M. (VID : 657050)" in index_html,
)
style_css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
check("fond du splash = fond du logo (#cbc4ba)", "#cbc4ba" in style_css.lower())
credit_block = (
    style_css.split(".splash-credit", 1)[1].split("}", 1)[0]
    if ".splash-credit" in style_css
    else ""
)
check("crédit du splash en italique", "italic" in credit_block)

# --- détection de mise à jour : SSL certifi, délai, cache des échecs ---
import ssl as _ssl
import urllib.request as _urlrequest


class _FakeReleaseResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b'{"tag_name":"v9.9.9","html_url":"https://example.test/r"}'


_captured = {}


def _fake_urlopen(request, timeout=None, context=None):
    _captured["url"] = request.full_url
    _captured["timeout"] = timeout
    _captured["context"] = context
    return _FakeReleaseResponse()


_real_urlopen = _urlrequest.urlopen
_urlrequest.urlopen = _fake_urlopen
try:
    _info = web_app._fetch_latest_release()
finally:
    _urlrequest.urlopen = _real_urlopen

check(
    "fetch release : parsing tag/URL/comparaison",
    _info == {
        "latest_version": "9.9.9",
        "release_url": "https://example.test/r",
        "update_available": True,
    },
    str(_info),
)
check(
    "fetch release : endpoint releases/latest",
    _captured.get("url", "").endswith("/releases/latest"),
    str(_captured.get("url")),
)
check("fetch release : délai 8 s", _captured.get("timeout") == 8, str(_captured.get("timeout")))
check(
    "fetch release : contexte SSL explicite (certifi)",
    isinstance(_captured.get("context"), _ssl.SSLContext),
)

# Repli magasin système si la vérification certifi échoue (CA privée).
# Échec simulé sur tout appel avec contexte explicite ; seuls les
# appels du thread principal sont comptés (le thread de
# rafraîchissement de /api/status peut appeler urlopen pendant la
# fenêtre de simulation — course rendant le test instable sinon).
import threading as _threading

_main_ident = _threading.get_ident()
_flaky = {"contexts": []}


def _flaky_urlopen(request, timeout=None, context=None):
    if _threading.get_ident() == _main_ident:
        _flaky["contexts"].append(context)
    if context is not None:
        raise _urlrequest.URLError(
            _ssl.SSLCertVerificationError(1, "bad cert")
        )
    return _FakeReleaseResponse()


_urlrequest.urlopen = _flaky_urlopen
try:
    _info2 = web_app._fetch_latest_release()
finally:
    _urlrequest.urlopen = _real_urlopen

check(
    "fetch release : repli système après échec de certificat",
    _info2 == _info and len(_flaky["contexts"]) == 2 and _flaky["contexts"][1] is None,
    str(_flaky),
)

_cache = web_app._UPDATE_CACHE
_saved_cache = dict(_cache)
try:
    _now = web_app.time.time()
    _cache.update({
        "checked_at": _now,
        "attempted_at": _now,
        "info": {"latest_version": "1", "release_url": "u", "update_available": False},
        "refreshing": False,
    })
    check("cache succès frais : non périmé", web_app._update_cache_stale(_now) is False)
    check(
        "cache succès périmé après 6 h",
        web_app._update_cache_stale(_now + 6 * 3600 + 1) is True,
    )
    _cache.update({"checked_at": 0.0, "attempted_at": _now, "info": None, "refreshing": False})
    check(
        "échec récent : pas de nouvel essai immédiat",
        web_app._update_cache_stale(_now + 30) is False,
    )
    check(
        "échec de plus de 60 s : nouvel essai possible",
        web_app._update_cache_stale(_now + 61) is True,
    )
finally:
    _cache.clear()
    _cache.update(_saved_cache)

_spec_text = (ROOT / "airac_builder.spec").read_text(encoding="utf-8")
check(
    "spec embarque les certificats certifi",
    "_CERTIFI_DATAS" in _spec_text and '"certifi"' in _spec_text,
)

print(f"\n{PASS} ok, {FAIL} échec(s)")
sys.exit(1 if FAIL else 0)
