"""Tests — volumes eAIP outre-mer : registre, parseur, moteur, API.

Isolation totale : bases et analyses redirigées vers /tmp, jamais le vrai
``base/`` ni les vraies ``.sessions/`` de l'utilisateur.
"""

import io
import json
import shutil
import sys
import time
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from pathlib import Path as _Path
ROOT = str(_Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

import bulletin_parser as bp
import volumes as vol
import airac_engine as eng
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


TMP = Path("/tmp/volumes_test")
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)

PAC_PDF = Path("/tmp/arena-coding-uploads/PAN_Amdt_A_2026_11_AIP.pdf")

# =============================================================================
print("== registre des volumes ==")
registry = vol.load_volumes(Path(ROOT))
ids = [v["id"] for v in registry]
check("5 volumes dans l'ordre attendu",
      ids == ["france", "car-sam-nam", "pac-n", "pac-p", "run"], ids)
check("france par défaut", vol.default_volume(registry)["id"] == "france")
check("france garde base/ (compat)",
      vol.base_store_path(Path("/tmp/x"), registry[0]) == Path("/tmp/x/base"))
check("pac-n cloisonné",
      vol.base_store_path(Path("/tmp/x"), vol.resolve_volume(Path("/tmp/x"), "pac-n", registry))
      == Path("/tmp/x/base/pac-n"))
try:
    vol.resolve_volume(Path("/tmp/x"), "inconnu", registry)
    check("volume inconnu rejeté", False)
except ValueError:
    check("volume inconnu rejeté", True)

# validation
bad = {"volumes": [dict(registry[0]), dict(registry[0])]}
try:
    vol.validate_volumes(bad)
    check("doublon rejeté", False)
except ValueError:
    check("doublon rejeté", True)

bad2 = json.loads(json.dumps({"volumes": registry}))
bad2["volumes"][1]["base_dir"] = "ailleurs/pac"
try:
    vol.validate_volumes(bad2)
    check("base_dir hors base/ rejeté", False)
except ValueError:
    check("base_dir hors base/ rejeté", True)

bad3 = json.loads(json.dumps({"volumes": registry}))
bad3["volumes"][0]["base_dir"] = "base/france"
try:
    vol.validate_volumes(bad3)
    check("france déplacée rejetée", False)
except ValueError:
    check("france déplacée rejetée", True)

bad4 = json.loads(json.dumps({"volumes": registry}))
bad4["volumes"] = [v for v in bad4["volumes"] if v["id"] != "france"]
try:
    vol.validate_volumes(bad4)
    check("france obligatoire", False)
except ValueError:
    check("france obligatoire", True)

# détection de volume depuis les libellés
check("détection PAC-N", vol.detect_volume_id_from_text("AIRAC PAC-N eAIP NR 11/2026") == "pac-n")
check("détection CAR", vol.detect_volume_id_from_text("AIP CAR SAM NAM NR 13/26") == "car-sam-nam")
check("détection RUN", vol.detect_volume_id_from_text("AIP RUN NR 13/26") == "run")
check("détection France", vol.detect_volume_id_from_text("AIRAC FRANCE eAIP NR 13/2026") == "france")
check("détection vide", vol.detect_volume_id_from_text("GEN 2.5 SOMMAIRE FRANCE") == "")

# =============================================================================
print("== parseur de bulletin ==")
check("get_oaci TF", bp.get_oaci("AD 2 TFFF IAC RWY16") == "TFFF")
check("get_oaci AD-2.NW", bp.get_oaci("AD-2.NWWL-3") == "NWWL")
check("get_oaci FM", bp.get_oaci("AD 2 FMEE SID RWY12") == "FMEE")
check("carte NT reconnue", bp.is_chart_reference("AD 2 NTAA IAC RWY04") is True)
check("page texte NW pas carte", bp.is_chart_reference("AD 2 NWWL-3") is False)
check("réf standard NWWL", bp.is_reference_value("AD 2 NWWL-3") is True)


class FakePage:
    def __init__(self, text):
        self._text = text

    def get_text(self, *args, **kwargs):
        return self._text


class FakeDoc:
    def __init__(self, text):
        self._page = FakePage(text)

    def __getitem__(self, index):
        return self._page


meta = bp.get_cycle_metadata(FakeDoc(
    "BULLETIN DE MISE A JOUR AIP CAR SAM NAM NR 13/26 "
    "DATE DE MISE EN VIGUEUR / Implementation date 24 DEC 2026 "
    "IL N'Y A PAS DE MISE A JOUR DE L'AIP CAR SAM NAM AU BMJ 13/26 "
    "THERE IS NO AIP CAR SAM NAM AMENDMENT IN THIS UPDATING BULLETIN NR 13/26"
))
check("NR 13/26 -> cycle 13/2026", meta["full_cycle"] == "13/2026", meta)
check("BMJ vide détecté (FR)", meta["empty_bulletin"] is True)
check("volume CAR détecté", meta["volume_id_detected"] == "car-sam-nam")

meta_en = bp.get_cycle_metadata(FakeDoc(
    "AIP RUN NR 13/26 24 DEC 2026 THERE IS NO AIP RUN AMENDMENT IN THIS UPDATING BULLETIN NR 13/26"
))
check("BMJ vide détecté (EN)", meta_en["empty_bulletin"] is True)
check("volume RUN détecté", meta_en["volume_id_detected"] == "run")

doc = pymupdf.open(str(PAC_PDF))
meta_pac, entries = bp.parse_bulletin(doc, oaci_prefixes=["NW", "NL", "NV", "NF"])
check("PAC cycle 11/2026", meta_pac["full_cycle"] == "11/2026", meta_pac)
check("PAC volume détecté", meta_pac["volume_id_detected"] == "pac-n")
check("PAC entrées GEN lues", len(entries) >= 9, len(entries))
check("PAC non vide", meta_pac["empty_bulletin"] is False)
doc.close()

# =============================================================================
print("== moteur : motifs, chapitre, cache, configs ==")
check("chapitre AD 2 NW", eng.get_chapter("AD 2 NWWL") == "AD 2 NWWL")
check("chapitre AD 2 TF", eng.get_chapter("AD 2 TFFF") == "AD 2 TFFF")
check("carte AD 2 FM", eng.is_ad2_chart_ref("AD 2 FMEE IAC RWY12 RNP") is True)
check("page référence NW", eng.BASE_PAGE_REF_RE.search("AD-2.NWWL-3") is not None)
check("page référence TF", eng.BASE_PAGE_REF_RE.search("AD 2 TFFF.11") is not None)
check("ref carte bulletin NW", eng.AD2_CHART_REF_RE.search("AD 2 NWWW IAC RWY12") is not None)

row = {"ref_aip": "ENR 2.1-5", "action": "Modifié (barre)", "extrait_brut": "texte"}
legacy = eng.row_cache_key(row)
check("cache France = ancienne clé",
      legacy == eng.row_cache_key(row, "france"))
check("cache PAC cloisonné", eng.row_cache_key(row, "pac-n") != legacy)
check("cache PAC stable", eng.row_cache_key(row, "pac-n") == eng.row_cache_key(row, "pac-n"))

# configurations par volume : globale + surcharge (union)
proj = TMP / "proj"
proj.mkdir()
(proj / "volumes.json").write_text(json.dumps({"volumes": [
    {"id": "france", "label": "France", "base_dir": "base",
     "oaci_prefixes": ["LF"], "default": True},
    {"id": "pac-n", "label": "PAC N", "base_dir": "base/pac-n",
     "oaci_prefixes": ["NW", "NL"],
     "military_file": "aerodromes_militaires.pac-n.txt",
     "chapters_file": "chapitres_exclus.pac-n.txt",
     "data_file": "donnees_exclues.pac-n.txt"},
]}), encoding="utf-8")
(proj / "aerodromes_militaires.txt").write_text("# global\nLFBY\n", encoding="utf-8")
(proj / "aerodromes_militaires.pac-n.txt").write_text("# pac\nNWWW\n", encoding="utf-8")
(proj / "chapitres_exclus.txt").write_text("AD 3 | Héliports\n", encoding="utf-8")
(proj / "chapitres_exclus.pac-n.txt").write_text("ENR 5.6 | Faune pac\n", encoding="utf-8")
(proj / "donnees_exclues.txt").write_text("COORD | Coordonnées\n", encoding="utf-8")
(proj / "donnees_exclues.pac-n.txt").write_text("MAGVAR | Variation magnétique\n", encoding="utf-8")

mil_fr = eng.load_military_oaci(proj)
mil_pac = eng.load_military_oaci(proj, "pac-n")
check("militaires france = globale", mil_fr == {"LFBY"}, mil_fr)
check("militaires pac = globale + surcharge", mil_pac == {"LFBY", "NWWW"}, mil_pac)
check("chapitres pac inclut surcharge",
      ("ENR 5.6", "Faune pac") in eng.load_excluded_chapters(proj, "pac-n"))
check("chapitres france sans surcharge pac",
      ("ENR 5.6", "Faune pac") not in eng.load_excluded_chapters(proj))
check("données pac inclut surcharge",
      ("MAGVAR", "Variation magnétique") in eng.load_excluded_data_rules(proj, "pac-n"))

# extraction réelle du PDF PAC-N (projet temporaire)
session = eng.extract_airac_pdf(
    PAC_PDF, session_id="testpacvol", project_dir=proj, volume_id="pac-n")
check("extraction PAC volume", session["volume_id"] == "pac-n")
check("extraction PAC meta", session["meta"]["full_cycle"] == "11/2026")
check("extraction PAC items", len(session["items"]) > 0, len(session["items"]))
check("extraction PAC item.volume_id",
      all(it.get("volume_id") == "pac-n" for it in session["items"]))

try:
    eng.extract_airac_pdf(
        PAC_PDF, session_id="testpacbad", project_dir=proj, volume_id="france")
    check("mauvais volume rejeté", False)
except ValueError as err:
    check("mauvais volume rejeté", "PAC N" in str(err), str(err))

# =============================================================================
print("== API web (isolée) ==")
client = TestClient(web_app.app)


def wait_job(timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = client.get("/api/status").json()
        if not status["running"]:
            return status
        time.sleep(0.15)
    raise TimeoutError("job bloqué")


# redirection des bases et des analyses vers /tmp
web_app.BASE_STORE = TMP / "base_store"
web_app.CONFIG_DIR = TMP / "config"
web_app.CONFIG_DIR.mkdir(exist_ok=True)
(TMP / "config" / "volumes.json").write_text(
    json.dumps({"volumes": vol.default_volumes()}, ensure_ascii=False, indent=2),
    encoding="utf-8")

analyses_dir = TMP / "analyses"
analyses_dir.mkdir()
web_app.analysis_pdf_file = lambda aid: analyses_dir / aid / "source.pdf"
web_app.analysis_session_file = lambda aid: analyses_dir / aid / "session.json"

saved = {}


def fake_save(sess):
    web_app.CURRENT_SESSION = sess
    saved["session"] = sess


web_app.save_session = fake_save
web_app.persist_session = lambda sess: saved.__setitem__("session", sess)

r = client.get("/api/volumes")
check("GET /api/volumes 200", r.status_code == 200)
check("GET /api/volumes 5 volumes", len(r.json()["volumes"]) == 5)
check("GET /api/volumes défaut france", r.json()["default_volume_id"] == "france")

r = client.get("/api/base/status", params={"volume_id": "pac-n"})
check("statut pac-n non chargée (isolée)",
      r.status_code == 200 and r.json()["loaded"] is False
      and r.json()["volume_id"] == "pac-n", r.text[:300])
r = client.get("/api/base/status", params={"volume_id": "inconnu"})
check("statut volume inconnu -> 400", r.status_code == 400)

# analyse PAC-N via l'endpoint, sans IA
pac_bytes = PAC_PDF.read_bytes()
r = client.post("/api/analyze", data={"use_ai": "false", "volume_id": "pac-n"},
                files={"file": ("PAN.pdf", io.BytesIO(pac_bytes), "application/pdf")})
check("POST /api/analyze pac-n accepté", r.status_code == 200, r.text[:300])
aid = r.json()["analysis_id"]
status = wait_job()
check("job pac-n sans erreur", not status["error"], status)
sess = saved.get("session") or {}
check("session pac-n sauvegardée", sess.get("volume_id") == "pac-n", sess.get("volume_id"))
check("session pac-n items", len(sess.get("items", [])) > 0)
check("CURRENT_SESSION pac-n", (web_app.CURRENT_SESSION or {}).get("volume_id") == "pac-n")

entry = web_app.catalog_entry_from_session(sess)
check("catalogue porte le volume", entry["volume_id"] == "pac-n" and entry["volume_label"] == "PAC N")

# mauvais volume : même PDF en France -> erreur claire, aucune session
r = client.post("/api/analyze", data={"use_ai": "false", "volume_id": "france"},
                files={"file": ("PAN.pdf", io.BytesIO(pac_bytes), "application/pdf")})
bad_aid = r.json()["analysis_id"]
status = wait_job()
check("mauvais volume -> erreur", bool(status["error"]) and "PAC N" in status["error"], status)
check("mauvaise analyse non sauvegardée",
      not (analyses_dir / bad_aid / "session.json").exists())

# bulletin vide CAR/SAM/NAM synthétique
empty_pdf = pymupdf.open()
page = empty_pdf.new_page(width=595, height=842)
page.insert_text((40, 80), "BULLETIN DE MISE A JOUR")
page.insert_text((40, 110), "AIP CAR SAM NAM  NR 13/26")
page.insert_text((40, 140), "DATE DE MISE EN VIGUEUR / Implementation date 24 DEC 2026")
page.insert_text((40, 200), "IL N'Y A PAS DE MISE A JOUR DE L'AIP CAR SAM NAM AU BMJ 13/26")
empty_path = TMP / "empty_car.pdf"
empty_pdf.save(str(empty_path))
empty_pdf.close()

r = client.post("/api/analyze", data={"use_ai": "false", "volume_id": "car-sam-nam"},
                files={"file": ("empty.pdf", open(empty_path, "rb"), "application/pdf")})
check("POST bulletin vide accepté", r.status_code == 200, r.text[:300])
empty_aid = r.json()["analysis_id"]
status = wait_job()
check("bulletin vide -> message clair",
      bool(status["error"]) and "Aucune modification" in status["error"]
      and "13/2026" in status["error"], status)
check("bulletin vide -> dossier supprimé",
      not (analyses_dir / empty_aid).exists())
check("bulletin vide -> session active inchangée",
      (web_app.CURRENT_SESSION or {}).get("volume_id") == "pac-n")

# import de base PAC-N cloisonné (France reste vide)
r = client.post("/api/base/import",
                data={"cycle": "11/2026", "volume_id": "pac-n"},
                files={"file": ("base_pac.pdf", io.BytesIO(pac_bytes), "application/pdf")})
check("POST import pac-n accepté", r.status_code == 200, r.text[:300])
status = wait_job()
check("import pac-n sans erreur", not status["error"], status)
r = client.get("/api/base/status", params={"volume_id": "pac-n"})
check("base pac-n chargée", r.json()["loaded"] is True and r.json()["page_count"] > 0, r.text[:300])
r = client.get("/api/base/status", params={"volume_id": "france"})
check("base france toujours vide (cloisonnement)", r.json()["loaded"] is False)

# aperçu de merge : le volume vient de l'analyse, pas du client
(analyses_dir / aid / "session.json").write_text("{}", encoding="utf-8")
real_load = web_app.load_analysis_session
web_app.load_analysis_session = lambda analysis_id: dict(saved["session"])
try:
    r = client.post("/api/base/merge/preview",
                    json={"analysis_id": aid, "cycle": "11/2026"})
    check("aperçu merge 200", r.status_code == 200, r.text[:400])
    check("aperçu merge volume pac-n", r.json().get("volume_id") == "pac-n", r.text[:300])
    check("aperçu merge base pac-n détectée", r.json().get("base_exists") is True)
finally:
    web_app.load_analysis_session = real_load

# suppression de la France : ne doit pas toucher pac-n
r = client.delete("/api/base", params={"volume_id": "france"})
check("DELETE base france 200", r.status_code == 200, r.text[:200])
r = client.get("/api/base/status", params={"volume_id": "pac-n"})
check("pac-n intact après suppression france", r.json()["loaded"] is True)

# registre éditable dans Paramètres (validation)
r = client.get("/api/settings/config/volumes")
check("GET config volumes", r.status_code == 200 and r.json()["count"] == 5, r.text[:200])
r = client.put("/api/settings/config/volumes", json={"content": "{pas du json"})
check("PUT volumes JSON invalide -> 400", r.status_code == 400)
r = client.put("/api/settings/config/volumes",
               json={"content": json.dumps({"volumes": [{"id": "pac-n", "label": "X", "base_dir": "base/pac-n", "oaci_prefixes": ["NW"]}]})})
check("PUT volumes sans france -> 400", r.status_code == 400, r.text[:200])

print(f"\n== {'TOUT VERT' if FAIL == 0 else 'ÉCHECS'} : {PASS} ok, {FAIL} échecs ==")
sys.exit(1 if FAIL else 0)
