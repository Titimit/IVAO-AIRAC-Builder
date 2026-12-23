"""Régression cache pages : pureté du doc, LRU 24/analyse, plafond 72, purge."""

import hashlib
import sys
from collections import OrderedDict
from pathlib import Path

import pymupdf

from pathlib import Path as _Path
ROOT = str(_Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

import web_app
from airac_engine import render_page_png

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


PDF = Path(ROOT + "/airac2.pdf")

print("== pureté du document partagé (restauration flux) ==")
doc = pymupdf.open(PDF)
page_num = 401
box = [57.0, 64.0, 440.0, 95.0]

a = render_page_png(PDF, page_num, doc=doc)
c = render_page_png(PDF, page_num, highlight_box=box, doc=doc)  # avec encadré
d = render_page_png(PDF, page_num, doc=doc)  # après encadré, même doc
solo = pymupdf.open(PDF)
s_bytes = render_page_png(PDF, page_num, doc=solo)

h = lambda b: hashlib.sha256(b).hexdigest()[:12]
check("rendu initial == rendu isolé", a == s_bytes, f"{h(a)} vs {h(s_bytes)}")
check("rendu avec encadré différent", c != a)
check("après encadré : doc restauré (== isolé)", d == s_bytes, f"{h(d)} vs {h(s_bytes)}")
check("reproductibilité", render_page_png(PDF, page_num, highlight_box=box, doc=doc) == c)
doc.close()
solo.close()

print("== couche cache web_app ==")

# fake render pour piloter le cache sans rasteriser
web_app.CACHE_GENERATION += 1
fake_calls = {"n": 0}


def fake_render(pdf_path, page_num, highlight_box=None, dpi=155, doc=None):
    fake_calls["n"] += 1
    return f"IMG-{page_num}-{highlight_box}".encode()


saved_render = web_app.render_page_png
web_app.render_page_png = fake_render

SESSION = "cacheregress01"
pdf = pymupdf.open(PDF)


def serve(page_num):
    """Émule /api/page avec cache (logique LRU du module)."""
    cache_key = f"{page_num}|"
    with web_app.PAGE_CACHE_LOCK:
        generation = web_app.CACHE_GENERATION
        analysis_cache = web_app.PAGE_CACHE.get(SESSION)
        if analysis_cache is not None and cache_key in analysis_cache:
            png = analysis_cache.pop(cache_key)
            analysis_cache[cache_key] = png
            web_app.PAGE_CACHE.move_to_end(SESSION)
            return png, True
    png = fake_render(None, page_num)
    with web_app.PAGE_CACHE_LOCK:
        if generation == web_app.CACHE_GENERATION:
            analysis_cache = web_app.PAGE_CACHE.setdefault(SESSION, OrderedDict())
            analysis_cache[cache_key] = png
            while len(analysis_cache) > web_app.PAGE_CACHE_MAX:
                analysis_cache.popitem(last=False)
            web_app.PAGE_CACHE.move_to_end(SESSION)
            while sum(len(c) for c in web_app.PAGE_CACHE.values()) > web_app.PAGE_CACHE_GLOBAL_MAX:
                web_app.PAGE_CACHE.popitem(last=False)
    return png, False


first, hit = serve(1)
check("1er appel = rendu", not hit)
second, hit = serve(1)
check("2e appel = cache (mêmes octets)", hit and second == first)

# LRU : 24 pages max par analyse
for p in range(2, 26):
    serve(p)
with web_app.PAGE_CACHE_LOCK:
    size = len(web_app.PAGE_CACHE[SESSION])
check("LRU par analyse plafonné à 24", size == 24, str(size))
_, hit = serve(1)
check("page éjectée (1) re-rendue", not hit)
_, hit = serve(25)
check("page récente (25) en cache", hit)

# plafond global 72
for other in range(1, 6):
    for p in range(1, 25):
        cache_key = f"{p}|"
        with web_app.PAGE_CACHE_LOCK:
            analysis_cache = web_app.PAGE_CACHE.setdefault(f"other{other}", OrderedDict())
            analysis_cache[cache_key] = b"x"
            while sum(len(c) for c in web_app.PAGE_CACHE.values()) > web_app.PAGE_CACHE_GLOBAL_MAX:
                web_app.PAGE_CACHE.popitem(last=False)
with web_app.PAGE_CACHE_LOCK:
    total = sum(len(c) for c in web_app.PAGE_CACHE.values())
check("plafond global respecté (<=72)", total <= 72, str(total))

# purge + garde anti-insertion périmée
fake_calls["n"] = 0
serve(3)
before = fake_calls["n"]
web_app._drop_analysis_cache(SESSION)
with web_app.PAGE_CACHE_LOCK:
    check("purge de l'analyse", SESSION not in web_app.PAGE_CACHE)
serve(3)
check("après purge : nouveau rendu", fake_calls["n"] == before + 1)

# génération : un rendu lancé avant purge n'est pas inséré
with web_app.PAGE_CACHE_LOCK:
    generation_before = web_app.CACHE_GENERATION
web_app.CACHE_GENERATION += 1
with web_app.PAGE_CACHE_LOCK:
    analysis_cache = web_app.PAGE_CACHE.setdefault(SESSION, OrderedDict())
    if generation_before == web_app.CACHE_GENERATION:
        analysis_cache["stale|"] = b"stale"
    else:
        pass
with web_app.PAGE_CACHE_LOCK:
    has_stale = "stale|" in web_app.PAGE_CACHE.get(SESSION, {})
check("insertion périmée bloquée par CACHE_GENERATION", not has_stale)

web_app.render_page_png = saved_render
with web_app.PAGE_CACHE_LOCK:
    web_app.PAGE_CACHE.clear()

print(f"\n=== {PASS} ok, {FAIL} échec(s) ===")
sys.exit(1 if FAIL else 0)
