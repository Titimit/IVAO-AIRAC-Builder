"""Tests HTTP — base de référence : statut, import, merge, image, comparaison."""

import re
import shutil
import sys
import time
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from pathlib import Path as _Path
ROOT = str(_Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

import web_app

client = TestClient(web_app.app)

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


def wait_job(timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = client.get("/api/status").json()
        if not status["running"]:
            return status
        time.sleep(0.15)
    raise TimeoutError("job bloqué")


TMP = Path("/tmp/base_api_test")
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir()

# --- Isolation base : JAMAIS le vrai dossier base/ de l'utilisateur ---
saved_base_store = web_app.BASE_STORE
web_app.BASE_STORE = TMP / "base_store"

# --- PDF de session : page blanche, AD-2.LFDH-3 (en base), page AD absente,
#     carte présente en base, carte absente de la base.
src = pymupdf.open(ROOT + "/airac2.pdf")
sess_pdf = pymupdf.open()
sess_pdf.insert_pdf(src, from_page=11, to_page=11)    # p1 : muette
sess_pdf.insert_pdf(src, from_page=400, to_page=400)  # p2 : AD-2.LFDH-3
sess_pdf.insert_pdf(src, from_page=401, to_page=401)  # p3 : page absente de la base
sess_pdf.insert_pdf(src, from_page=432, to_page=432)  # p4 : carte en base
sess_pdf.insert_pdf(src, from_page=434, to_page=434)  # p5 : carte absente
sess_pdf.save(TMP / "session.pdf")

base_pdf = pymupdf.open()
base_pdf.insert_pdf(src, from_page=400, to_page=400)  # AD-2.LFDH-3
base_pdf.insert_pdf(src, from_page=432, to_page=432)  # carte LFTZ DATA 01
base_pdf.save(TMP / "base.pdf")
src.close()


# --- Isolation : persistance et analyse redirigées vers /tmp ---
saved_persist = web_app.persist_session
saved_save = web_app.save_session
saved_session_file = web_app.analysis_session_file
saved_pdf_file = web_app.analysis_pdf_file
saved_load_session = web_app.load_analysis_session

persisted = {}


def fake_persist(session):
    persisted["session"] = session


def fake_save(session):
    web_app.CURRENT_SESSION = session
    fake_persist(session)


web_app.persist_session = fake_persist
web_app.save_session = fake_save
web_app.analysis_session_file = (
    lambda analysis_id: TMP / "fixture_session.json"
)
web_app.analysis_pdf_file = (
    lambda analysis_id: TMP / "session.pdf"
)
web_app.load_analysis_session = (
    lambda analysis_id: {"filename": "amendement.pdf", "items": []}
)


def craft(uid, page_num, category="T", action="Modifié (barre)",
          is_pagination=False, summary="", ai_status="pending"):
    return {
        "uid": uid,
        "scope": "airport",
        "category": category,
        "oaci": "LFDH",
        "ad_name": "Aérodrome test",
        "chapitre": "AD 2",
        "ref_aip": "AD 2 LFDH.11",
        "page_label": f"p.{page_num}",
        "pdf_page_num": page_num,
        "page_h": 842.0,
        "action": action,
        "nature": "N",
        "importance": "I",
        "summary": summary,
        "extrait_brut": "TAF 180/05 TAF 210/08",
        "ai_status": ai_status,
        "is_pagination": is_pagination,
        "bbox": [10.0, 20.0, 300.0, 220.0],
        "sort_key": ["", 0, page_num, 0],
        "checked": False,
        "excluded": False,
    }


session = {
    "session_id": "testsessbase01",
    "analysis_id": "testanalysisbase01",
    "filename": "session.pdf",
    "pdf_path": str(TMP / "session.pdf"),
    "total_pages": 5,
    "items": [
        craft("it_unreadable", 1),
        craft("it_ok_text", 2, summary="ancien résumé"),
        craft("it_absent", 3),
        craft("it_ok_carte", 4, category="Carte"),
        craft("it_deleted", 4, category="Carte", action="Supprimé (NIL)"),
        craft("it_first", 5, category="Carte"),
        craft("it_pag", 2, is_pagination=True),
    ],
    "meta": {},
}
web_app.annotate_item_states(session)
web_app.CURRENT_SESSION = session

# --- IA factice pour la comparaison ---
saved_compare = web_app.compare_item_to_base
captured = {}


def fake_compare(item, project_dir=None, base_text="", base_image=None,
                 new_image=None, base_date="", new_date="",
                 new_text="", neighbours=None):
    captured["last"] = {
        "uid": item["uid"],
        "base_text": base_text,
        "base_image": base_image,
        "new_image": new_image,
        "base_date": base_date,
        "new_date": new_date,
        "new_text": new_text,
        "neighbours": neighbours,
    }
    return "ANCIEN → NOUVEAU"


print("== statut initial ==")
r = client.get("/api/base/status")
data = r.json()
check("200", r.status_code == 200)
check("non chargée", data["loaded"] is False)
check("pas de rappel sans base", data["stale"] is False)

print("== comparaison sans base -> 400 ==")
r = client.post("/api/item/it_ok_text/compare")
check("400", r.status_code == 400, str(r.json()))
check("message clair", "base" in r.json()["detail"].lower())

print("== import base (cycle 11) + rappel stale ==")
with open(TMP / "base.pdf", "rb") as handle:
    r = client.post(
        "/api/base/import",
        files={"file": ("base.pdf", handle, "application/pdf")},
        data={"cycle": "11"},
    )
check("import accepté", r.status_code == 200, str(r.json()))
status = wait_job()
check("job terminé sans erreur", status["error"] is None, str(status))
check("message final import", "Base France métropolitaine importée" in status["message"], status["message"])

r = client.get("/api/base/status")
data = r.json()
check("base chargée", data["loaded"] is True)
check("cycle 11", data["cycle_num"] == 11)
check("2 pages", data["page_count"] == 2, str(data))
check("stale (mois courant 12)", data["stale"] is True)

print("== image de base ==")
r = client.get("/api/base/image", params={"ref": "AD-2.LFDH-3"})
check("image 200 jpeg", r.status_code == 200 and r.headers["content-type"] == "image/jpeg")
check("octets jpeg", r.content[:2] == b"\xff\xd8")
r = client.get("/api/base/image", params={"ref": "AD 2 LFTZ DATA SID RWY06 RNAV CODE 01"})
check("image carte 200", r.status_code == 200)
r = client.get("/api/base/image", params={"ref": "ZZ 9-9"})
check("image absente 404", r.status_code == 404)

print("== cas limites de comparaison ==")
r = client.post("/api/item/it_unreadable/compare")
d = r.json()
check("page muette -> unreadable", r.status_code == 200 and d["status"] == "unreadable", str(d))
check("unreadable : synthèse intacte", d["item"]["summary"] == "")

r = client.post("/api/item/it_deleted/compare")
d = r.json()
check("carte NIL -> deleted", d["status"] == "deleted", str(d))
check("deleted : message bulletin", "bulletin" in d["message"].lower())

r = client.post("/api/item/it_first/compare")
d = r.json()
check("carte absente -> first_version", d["status"] == "first_version", str(d))
check("first_version : mention", "première version" in d["message"].lower())

r = client.post("/api/item/it_absent/compare")
d = r.json()
check("texte absent -> ref_absent", d["status"] == "ref_absent", str(d))
check("ref_absent : repli annoncé", "absente" in d["message"].lower())

r = client.post("/api/item/it_pag/compare")
check("pagination -> 400", r.status_code == 400)

web_app.COMPARE_IN_FLIGHT["it_ok_text"] = time.monotonic()
r = client.post("/api/item/it_ok_text/compare")
check("comparaison déjà en cours -> 409", r.status_code == 409)
web_app.COMPARE_IN_FLIGHT.pop("it_ok_text", None)

print("== comparaison réussie (texte) ==")
web_app.compare_item_to_base = fake_compare
r = client.post("/api/item/it_ok_text/compare")
d = r.json()
check("ok", r.status_code == 200 and d["status"] == "ok", str(d))
check("synthèse remplacée", d["item"]["summary"] == "ANCIEN → NOUVEAU", str(d))
check("avertissement date identique", "même date" in (d.get("warning") or ""), str(d.get("warning")))
check("infos base renvoyées", d["base"]["ref"] == "AD-2.LFDH-3", str(d["base"]))
check("base_text fourni", "LFDH" in captured["last"]["base_text"][:3000], captured["last"]["base_text"][:80])
check("dates fournies", bool(captured["last"]["base_date"]) and bool(captured["last"]["new_date"]))
check("persisté", persisted["session"]["items"][1]["summary"] == "ANCIEN → NOUVEAU")

print("== entrée périmée du verrou -> comparaison relancée (pas de 409 à vie) ==")
web_app.COMPARE_IN_FLIGHT["it_ok_text"] = time.monotonic() - 10000
r = client.post("/api/item/it_ok_text/compare")
d = r.json()
check("entrée périmée remplacée -> 200 ok", r.status_code == 200 and d["status"] == "ok", str(d)[:200])
check("verrou nettoyé après coup", "it_ok_text" not in web_app.COMPARE_IN_FLIGHT)

print("== comparaison réussie (carte) ==")
r = client.post("/api/item/it_ok_carte/compare")
d = r.json()
check("ok carte", r.status_code == 200 and d["status"] == "ok", str(d))
check("image base jpeg fournie", (captured["last"]["base_image"] or b"")[:2] == b"\xff\xd8")
check("image nouvelle png fournie", (captured["last"]["new_image"] or b"")[:4] == b"\x89PNG")
check("pas de texte pour une carte", captured["last"]["base_text"] == "")

print("== erreur IA -> 502 clair ==")
def failing_compare(*args, **kwargs):
    raise RuntimeError("401 unauthenticated api key not valid")

web_app.compare_item_to_base = failing_compare
r = client.post("/api/item/it_ok_text/compare")
check("502", r.status_code == 502, str(r.json()))
check("message clé API", "AI Studio" in r.json()["detail"], r.json()["detail"])
check("synthèse préservée", persisted["session"]["items"][1]["summary"] == "ANCIEN → NOUVEAU")
web_app.compare_item_to_base = fake_compare

print("== garde job en cours ==")
web_app.set_job(running=True, progress=10, message="test")
r = client.delete("/api/base")
check("suppression bloquée -> 409", r.status_code == 409)
r = client.post("/api/item/it_ok_text/compare")
check("comparaison bloquée -> 409", r.status_code == 409)
web_app.set_job(running=False, progress=100)

print("== merge depuis une analyse ==")
(TMP / "fixture_session.json").write_text("{}", encoding="utf-8")
r = client.post(
    "/api/base/merge",
    json={"analysis_id": "testanalysisbase01", "cycle": "12"},
)
check("merge accepté", r.status_code == 200, str(r.json()))
status = wait_job()
check("job merge ok", status["error"] is None, str(status))
check("message final merge", "Merge terminé (cycle 12/2026)" in status["message"], status["message"])

r = client.get("/api/base/status")
data = r.json()
check("cycle avancé à 12", data["cycle_num"] == 12, str(data))
check("pages enrichies (2 -> 3+)", data["page_count"] >= 3, str(data["page_count"]))
check("rappel levé (cycle == mois)", data["stale"] is False)

print("== cycle invalide -> 400 ==")
r = client.post(
    "/api/base/merge",
    json={"analysis_id": "testanalysisbase01", "cycle": "nawak"},
)
check("merge cycle invalide 400", r.status_code == 400)
with open(TMP / "base.pdf", "rb") as handle:
    r = client.post(
        "/api/base/import",
        files={"file": ("base.pdf", handle, "application/pdf")},
        data={"cycle": "0"},
    )
check("import cycle invalide 400", r.status_code == 400)

print("== merge : preview (aperçu à froid) ==")
r = client.post(
    "/api/base/merge/preview",
    json={"analysis_id": "testanalysisbase01", "cycle": "13"},
)
check("preview 200", r.status_code == 200, str(r.json()))
d = r.json()
check("preview to_update=4", d["to_update"] == 4, str(d))
check("preview to_add=0", d["to_add"] == 0, str(d))
check("preview ignored_no_ref=1", d["ignored_no_ref"] == 1, str(d))
check("preview ignored_older=0", d["ignored_older_amdt"] == 0, str(d))
check("preview total=5", d["total"] == 5, str(d))
check("preview source", d["source_name"] == "amendement.pdf", str(d))
check("preview base existe", d["base_exists"] is True)
check("preview sans avertissement", d["warning"] == "", str(d["warning"]))

r = client.post(
    "/api/base/merge/preview",
    json={"analysis_id": "testanalysisbase01", "cycle": "11"},
)
d = r.json()
check("preview cycle ancien -> avertissement", "plus ancien" in d["warning"], str(d))

print("== avertissement pages en regard (helper) ==")
w = web_app._merge_preview_warning(
    {"ignored_older_amdt": 3}, "13/2026", 13, 12, "12/2026"
)
check("en regard : compte présent", "3 page(s)" in w and "en regard" in w, w)
check(
    "en regard : renvoi Importer",
    "Importer le PDF de Base" in w,
    w,
)
check(
    "en regard seul : pas d'alerte cycle ancien",
    "plus ancien" not in w,
    w,
)
w = web_app._merge_preview_warning(
    {"ignored_older_amdt": 0}, "13/2026", 13, 12, "12/2026"
)
check("aucune page en regard : pas d'avertissement", w == "", repr(w))
w = web_app._merge_preview_warning(
    {"ignored_older_amdt": 2}, "11/2026", 11, 12, "12/2026"
)
check(
    "cycle ancien + en regard : les deux alertes",
    "plus ancien" in w and "Importer le PDF de Base" in w,
    w,
)
w = web_app._merge_preview_warning(
    {"ignored_older_amdt": 5}, "13/2026", 13, 0, ""
)
check(
    "sans base existante : alerte en regard quand même",
    "Importer le PDF de Base" in w,
    w,
)

print("== purge des PDF d'import orphelins ==")
saved_data_dir = web_app.DATA_DIR
web_app.DATA_DIR = TMP
try:
    (TMP / ".base_import_deadbeef01.pdf").write_bytes(b"%PDF-fake")
    (TMP / ".base_import_deadbeef02.pdf").write_bytes(b"%PDF-fake")
    (TMP / "garder.pdf").write_bytes(b"%PDF-fake")
    removed = web_app._cleanup_stale_import_files()
    check("purge: 2 orphelins supprimés", removed == 2, str(removed))
    check(
        "purge: orphelins absents",
        not (TMP / ".base_import_deadbeef01.pdf").exists()
        and not (TMP / ".base_import_deadbeef02.pdf").exists(),
    )
    check("purge: fichier légitime intact", (TMP / "garder.pdf").exists())
    check(
        "purge: deuxième passage sans effet",
        web_app._cleanup_stale_import_files() == 0,
    )
finally:
    web_app.DATA_DIR = saved_data_dir

r = client.post(
    "/api/base/merge/preview",
    json={"analysis_id": "testanalysisbase01", "cycle": "nawak"},
)
check("preview cycle invalide 400", r.status_code == 400)
web_app.analysis_session_file = saved_session_file
web_app.analysis_pdf_file = saved_pdf_file
r = client.post(
    "/api/base/merge/preview",
    json={"analysis_id": "inconnu_xyz", "cycle": "13"},
)
check("preview analyse inconnue 404", r.status_code == 404)
web_app.analysis_session_file = lambda analysis_id: TMP / "fixture_session.json"
web_app.analysis_pdf_file = lambda analysis_id: TMP / "session.pdf"

print("== merge : exécution en un seul bloc ==")
web_app.set_job(running=True, progress=10, message="test")
r = client.post(
    "/api/base/merge",
    json={"analysis_id": "testanalysisbase01", "cycle": "13"},
)
check("merge bloqué si job -> 409", r.status_code == 409)
web_app.set_job(running=False, progress=100)

r = client.post(
    "/api/base/merge",
    json={"analysis_id": "testanalysisbase01", "cycle": "12"},
)
check("merge accepté", r.status_code == 200, str(r.json()))
check("merge cycle renvoyé (N/AAAA)", r.json().get("cycle") == "12/2026", str(r.json()))
status = wait_job()
check("job merge ok", status["error"] is None, str(status))
check("message final merge", "Merge terminé" in status["message"], status["message"])

r = client.get("/api/base/status")
check("cycle enregistré", r.json()["cycle_num"] == 12, str(r.json()))

r = client.post(
    "/api/base/merge",
    json={"analysis_id": "testanalysisbase01", "cycle": "nawak"},
)
check("merge cycle invalide 400", r.status_code == 400)
web_app.analysis_session_file = saved_session_file
web_app.analysis_pdf_file = saved_pdf_file
r = client.post(
    "/api/base/merge",
    json={"analysis_id": "inconnu_xyz", "cycle": "13"},
)
check("merge analyse inconnue 404", r.status_code == 404)
web_app.analysis_session_file = lambda analysis_id: TMP / "fixture_session.json"
web_app.analysis_pdf_file = lambda analysis_id: TMP / "session.pdf"

print("== merge : historique persistant ==")
r = client.get("/api/base/history")
check("history 200", r.status_code == 200)
d = r.json()
ops = d["ops"]
check("history : opérations présentes", len(ops) >= 3, str(len(ops)))
check("history : plus récent en premier", ops[0]["type"] == "merge", str(ops[0]))
check("history : cycle du merge (N/AAAA)", ops[0]["cycle"] == "12/2026", str(ops[0]))
check("history : source du merge", ops[0]["source"] == "amendement.pdf", str(ops[0]))
check("history : compteurs du merge", "pages_added" in ops[0] and "pages_updated" in ops[0], str(ops[0]))
check("history : import initial présent", any(op["type"] == "import" for op in ops))
check("history : opération de seed présente", any(op["type"] == "merge" and op["cycle"] == "12/2026" for op in ops))
check("history : état base", d["loaded"] is True and d["cycle_num"] == 12, str(d))

print("== cycles : libellés canoniques + rappel ordonné ==")
r = client.get("/api/base/status")
d = r.json()
check("status : cycle au format N/AAAA", re.fullmatch(r"\d{2}/\d{4}", d["cycle"] or "") is not None, d["cycle"])
check("status : cycle courant fourni", bool(d.get("current_cycle")), str(d.get("current_cycle")))
check("history : tous les libellés N/AAAA", all(re.fullmatch(r"\d{2}/\d{4}", op["cycle"] or "") for op in client.get("/api/base/history").json()["ops"]))

# merge du cycle 13 : en avance sur le cycle courant -> jamais « pas à jour »
r = client.post(
    "/api/base/merge",
    json={"analysis_id": "testanalysisbase01", "cycle": "13"},
)
check("merge cycle 13 accepté", r.status_code == 200)
wait_job()
r = client.get("/api/base/status")
d = r.json()
check("cycle 13/2026 enregistré", d["cycle"] == "13/2026", str(d))
cur_num, cur_year = (int(x) for x in d["current_cycle"].split("/"))
expected_stale = (2026, 13) < (cur_year, cur_num)
check("en avance -> jamais en retard", d["stale"] == expected_stale, f"stale={d['stale']} courant={d['current_cycle']}")

# rappel : la base revient en retard si on remonte un cycle ancien
r = client.post(
    "/api/base/merge",
    json={"analysis_id": "testanalysisbase01", "cycle": "11"},
)
check("merge cycle 11 accepté", r.status_code == 200)
wait_job()
r = client.get("/api/base/status")
d = r.json()
cur_num, cur_year = (int(x) for x in d["current_cycle"].split("/"))
expected_stale = (2026, 11) < (cur_year, cur_num)
check("cycle 11 -> rappel attendu", d["stale"] == expected_stale and expected_stale is True, f"stale={d['stale']} courant={d['current_cycle']}")

print("== suppression de la base ==")
r = client.delete("/api/base")
check("delete 200", r.status_code == 200)
r = client.get("/api/base/status")
check("base vidée", r.json()["loaded"] is False)
r = client.delete("/api/base")
check("delete idempotent", r.status_code == 200)

print("== paramètres : fichiers de configuration ==")
saved_config_dir = web_app.CONFIG_DIR
saved_env_file = web_app.ENV_FILE
saved_prefs_file = web_app.SETTINGS_PREFS_FILE
web_app.CONFIG_DIR = TMP
web_app.ENV_FILE = TMP / ".env"
web_app.SETTINGS_PREFS_FILE = TMP / "parametres.json"

r = client.get("/api/settings/config/militaires")
check("config militaires 200", r.status_code == 200)
d = r.json()
check("config militaires fichier", d["filename"] == "aerodromes_militaires.txt" and d["content"].startswith("#"), d["filename"])
check("config militaires compteur", d["count"] >= 20, str(d["count"]))

r = client.put("/api/settings/config/militaires", json={"content": "# test\nLFBY\nLFQE\n"})
check("config militaires PUT", r.status_code == 200 and r.json()["count"] == 2, str(r.json()))
r = client.get("/api/settings/config/militaires")
check("config militaires relu", r.json()["content"] == "# test\nLFBY\nLFQE\n", repr(r.json()["content"]))
check("config militaires recompté", r.json()["count"] == 2, str(r.json()["count"]))

r = client.put("/api/settings/config/chapitres", json={"content": "# c\nAD 2.E | Cartes hors département\n"})
check("config chapitres PUT", r.status_code == 200 and r.json()["count"] == 1, str(r.json()))
r = client.put("/api/settings/config/donnees", json={"content": "COORD | Coordonnées\n# commentaire\n"})
check("config donnees PUT", r.status_code == 200 and r.json()["count"] == 1, str(r.json()))
r = client.get("/api/settings/config/donnees")
check("config donnees relu", "COORD | Coordonnées" in r.json()["content"], repr(r.json()["content"]))

r = client.get("/api/settings/config/inconnu")
check("config inconnu 404", r.status_code == 404)

print("== paramètres : clé API ==")
r = client.get("/api/settings/ai-key")
check("clé absente par défaut", r.status_code == 200 and r.json()["present"] is False, str(r.json()))

web_app.ENV_FILE.write_text("# feuille\nAUTRE=valeur\n", encoding="utf-8")

r = client.put("/api/settings/ai-key", json={"key": "AIzaTestCle123"})
check("clé enregistrée", r.status_code == 200 and r.json()["masked"] == "AIza\u2026123", str(r.json()))
env_text = web_app.ENV_FILE.read_text(encoding="utf-8")
check("autre variable .env préservée", "AUTRE=valeur" in env_text, env_text)
check("ligne clé unique", env_text.count("GEMINI_API_KEY=") == 1, env_text)
r = client.get("/api/settings/ai-key")
check("clé relue + masquée", r.json()["present"] is True and r.json()["key"] == "AIzaTestCle123" and r.json()["masked"] == "AIza\u2026123", str(r.json()))

r = client.put("/api/settings/ai-key", json={"key": "   "})
check("clé vide 400", r.status_code == 400)

saved_test_key = web_app.test_gemini_api_key
web_app.test_gemini_api_key = lambda project_dir, api_key=None: (True, "Clé acceptée par Google (test en direct).")
r = client.post("/api/settings/ai-key/test", json={"key": "AIzaTestCle123"})
check("test clé ok", r.status_code == 200 and r.json()["ok"] is True, str(r.json()))
web_app.test_gemini_api_key = saved_test_key

print("== paramètres : préférences ==")
r = client.get("/api/settings")
check("prefs défaut 24", r.status_code == 200 and r.json()["search_limit"] == 24, str(r.json()))
r = client.put("/api/settings", json={"search_limit": 50})
check("prefs mises à jour", r.status_code == 200 and r.json()["search_limit"] == 50, str(r.json()))
r = client.get("/api/settings")
check("prefs persistées", r.json()["search_limit"] == 50, str(r.json()))
r = client.put("/api/settings", json={"search_limit": 3})
check("prefs hors bornes 400", r.status_code == 400)

# --- restauration ---
web_app.CONFIG_DIR = saved_config_dir
web_app.ENV_FILE = saved_env_file
web_app.SETTINGS_PREFS_FILE = saved_prefs_file
web_app.BASE_STORE = saved_base_store
web_app.persist_session = saved_persist
web_app.save_session = saved_save
web_app.analysis_session_file = saved_session_file
web_app.analysis_pdf_file = saved_pdf_file
web_app.load_analysis_session = saved_load_session
web_app.compare_item_to_base = saved_compare
web_app.CURRENT_SESSION = None

shutil.rmtree(TMP, ignore_errors=True)

print(f"\n=== {PASS} ok, {FAIL} échec(s) ===")
sys.exit(1 if FAIL else 0)
