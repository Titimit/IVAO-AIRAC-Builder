"""Tests T17 — tags (nature des modifs) : attribution auto, modification
manuelle, persistance session, réinitialisation, endpoint."""

import sys
from pathlib import Path

from pathlib import Path as _Path
ROOT = str(_Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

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


MIL = {"LFSZ"}
Path("/tmp/base_api_test").mkdir(exist_ok=True)

# ---------------------------------------------------------------------------
# 1) Attribution automatique — règles déterministes (captures SIA réelles)
# ---------------------------------------------------------------------------
cases = [
    # Militaire d'abord (TACAN / militaire / code LFxx)
    (
        {"ref_aip": "ENR 4.1-6", "action": "Modifié",
         "summary": "SOLENZARA | TACAN | SZA | Ch 87X",
         "extrait_brut": "TACAN 41°56 N 56°36 E", "oaci": ""},
        "Militaire",
    ),
    (
        {"ref_aip": "AD 1.3-2", "action": "Modifié",
         "summary": "Terrain sans revêtement", "extrait_brut": "usage AF",
         "oaci": "LFSZ"},
        "Militaire",
    ),
    # Piste ajout / suppression
    (
        {"ref_aip": "AD 1.3-9", "action": "Ajout (→)",
         "summary": "18L 36R | 530 x 50 non revêtue", "extrait_brut": "",
         "oaci": "LFCA"},
        "Piste — ajout / suppression",
    ),
    # QFU / orientation
    (
        {"ref_aip": "AD 1.3-2", "action": "Modifié (barre)",
         "summary": "01 736 x 18 19 revêtue | 16 ° 196 °",
         "extrait_brut": "", "oaci": "LFHT"},
        "Piste — orientation / QFU",
    ),
    # Coordonnées
    (
        {"ref_aip": "AD 2.2", "action": "Modifié",
         "summary": "Modif Coordo AD", "extrait_brut": "position ARP",
         "oaci": "LFTB"},
        "Coordonnées",
    ),
    (
        {"ref_aip": "ENR 4.4", "action": "Modifié",
         "summary": "Modif Coordo FIX DEROL", "extrait_brut": "DEROL FIX",
         "oaci": ""},
        "Coordonnées",
    ),
    # Fréquence COM (Sol/Tour/ATIS non scindés)
    (
        {"ref_aip": "AD 2.18", "action": "Modifié",
         "summary": "Modification fréquence Sol → 121.905",
         "extrait_brut": "ATIS 125.280", "oaci": "LFPX"},
        "Fréquence",
    ),
    # Aide radio (NAVAID) — prime sur le « MHz » de la fréquence
    (
        {"ref_aip": "ENR 4.1-6", "action": "Modifié",
         "summary": "QUIMPER PLUGUFFAN VOR-DME 117.8 MHz",
         "extrait_brut": "", "oaci": ""},
        "Aide radio (NAVAID)",
    ),
    # Route / Airway
    (
        {"ref_aip": "ENR 3.4", "action": "Ajout (→)",
         "summary": "Ajout Airway L16 entre PPG et LACUN",
         "extrait_brut": "", "oaci": ""},
        "Route / Airway",
    ),
    # Espace ATS / SIV
    (
        {"ref_aip": "ENR 2.2-77", "action": "Modifié (barre)",
         "summary": "SIV NICE partie 3", "extrait_brut": "43°40 N",
         "oaci": ""},
        "Espace ATS / SIV",
    ),
    # Zone P / R / D
    (
        {"ref_aip": "ENR 5.1", "action": "Modifié",
         "summary": "Zone interdite P12", "extrait_brut": "", "oaci": ""},
        "Zone P / R / D",
    ),
    # Procédure
    (
        {"ref_aip": "AD 2.LFBX.22", "action": "Nouvelle",
         "summary": "Nouvelle carte IAC", "extrait_brut": "", "oaci": "LFBX"},
        "Procédure (SID / STAR / IAC)",
    ),
    # Administratif / Éditorial
    (
        {"ref_aip": "GEN 3.3", "action": "Modifié",
         "summary": "Texte administratif", "extrait_brut": "", "oaci": ""},
        "Administratif / Éditorial",
    ),
    # Fallback « À vérifier »
    (
        {"ref_aip": "ENR 5.6", "action": "Modifié",
         "summary": "Faune", "extrait_brut": "", "oaci": ""},
        "À vérifier",
    ),
]

print("== 1. Attribution automatique ==")
for item, expected in cases:
    got = eng.classify_tag(item, MIL)
    check(f"auto : {expected}", got == expected, f"-> {got}")

# Idempotence : reclasser ne change rien
sample = dict(cases[0][0])
first = eng.classify_tag(sample, MIL)
second = eng.classify_tag(sample, MIL)
check("auto : classement idempotent", first == second)

# La liste validée contient bien 12 tags
check("TAGS : 12 tags", len(eng.TAGS) == 12, str(len(eng.TAGS)))
check("fallback dans TAGS", eng.TAG_A_VERIFIER in eng.TAGS)

# ---------------------------------------------------------------------------
# 2) add_item (interne à extract_airac_pdf) : câblage + contrat de champs
# ---------------------------------------------------------------------------
print("== 2. add_item ==")
src = Path(ROOT + "/airac_engine.py").read_text(
    encoding="utf-8"
)
check("add_item : classify_tag branché", 'item["tag_auto"] = classify_tag(' in src)
check(
    "add_item : tag/tag_manuel posés",
    'item.setdefault("tag", item["tag_auto"])' in src
    and 'item.setdefault("tag_manuel", False)' in src,
)

# Contrat de champs sur une session annotée (comme le ferait l'extraction)
session = {
    "project_dir": "/tmp/base_api_test",
    "items": [
        {
            "uid": "a-1",
            "scope": "enroute",
            "ref_aip": "ENR 4.1-6",
            "action": "Modifié",
            "summary": "QUIMPER PLUGUFFAN VOR-DME 117.8 MHz",
            "extrait_brut": "",
            "oaci": "",
            "category": "Aéronautique",
        },
    ],
}
web_app.annotate_item_states(session)
item = session["items"][0]
check("champs : tag_auto présent", item.get("tag_auto") == "Aide radio (NAVAID)", str(item.get("tag_auto")))
check("champs : tag = tag_auto", item.get("tag") == item.get("tag_auto"))
check("champs : tag_manuel False", item.get("tag_manuel") is False)

# ---------------------------------------------------------------------------
# 3) Migration des anciens items (« importance » → tag)
# ---------------------------------------------------------------------------
print("== 3. Migration session ==")
legacy = {
    "project_dir": "/tmp/base_api_test",
    "items": [
        {
            "uid": "legacy-1",
            "scope": "enroute",
            "ref_aip": "ENR 4.1-6",
            "action": "Modifié",
            "summary": "SOLENZARA | TACAN | SZA",
            "extrait_brut": "",
            "oaci": "",
            "importance": "Important",
            "category": "Aéronautique",
        },
    ],
}
web_app.annotate_item_states(legacy)
migrated = legacy["items"][0]
check("migration : clé importance disparue", "importance" not in migrated)
check("migration : tag reclassé", migrated.get("tag") == "Militaire", str(migrated.get("tag")))
check("migration : tag_auto figé", migrated.get("tag_auto") == "Militaire")

# ---------------------------------------------------------------------------
# 4) Modification manuelle + conservation (capture / apply)
# ---------------------------------------------------------------------------
print("== 4. Tag manuel ==")
manual_session = {
    "project_dir": "/tmp/base_api_test",
    "items": [
        {
            "uid": "m-1",
            "scope": "enroute",
            "ref_aip": "ENR 4.1-6",
            "action": "Modifié",
            "summary": "SOLENZARA | TACAN | SZA",
            "extrait_brut": "",
            "oaci": "",
            "category": "Aéronautique",
        },
    ],
}
web_app.annotate_item_states(manual_session)
target = manual_session["items"][0]
target["tag"] = "Fréquence"
target["tag_manuel"] = True

states = web_app.capture_manual_states(manual_session["items"])
sig = web_app.item_signature(target)
check("capture : tag manuel capturé", states.get(sig, {}).get("tag") == "Fréquence")

# Simule une réanalyse : item refait (tag auto), puis réapplication
redone = {
    "project_dir": "/tmp/base_api_test",
    "items": [
        {
            "uid": "m-2",
            "scope": "enroute",
            "ref_aip": "ENR 4.1-6",
            "action": "Modifié",
            "summary": "SOLENZARA | TACAN | SZA",
            "extrait_brut": "",
            "oaci": "",
            "category": "Aéronautique",
        },
    ],
}
web_app.annotate_item_states(redone)
check(
    "réanalyse : tag auto recalculé",
    redone["items"][0]["tag"] == "Militaire",
    str(redone["items"][0].get("tag")),
)
web_app.apply_manual_states(redone, states)
check(
    "réanalyse : tag manuel restauré",
    redone["items"][0]["tag"] == "Fréquence"
    and redone["items"][0]["tag_manuel"] is True,
    str(redone["items"][0]),
)

# Un item SANS tag manuel (autre modif, autre empreinte) n'est pas modifié
plain = {
    "project_dir": "/tmp/base_api_test",
    "items": [
        {
            "uid": "m-3",
            "scope": "enroute",
            "ref_aip": "ENR 3.4",
            "action": "Ajout (→)",
            "summary": "Ajout Airway L16 entre PPG et LACUN",
            "extrait_brut": "",
            "oaci": "",
            "category": "Aéronautique",
        },
    ],
}
web_app.annotate_item_states(plain)
web_app.apply_manual_states(plain, states)
check(
    "apply : tag auto non perturbé",
    plain["items"][0]["tag"] == "Route / Airway",
    str(plain["items"][0].get("tag")),
)

# ---------------------------------------------------------------------------
# 5) « Réinitialiser le suivi » remet les tags à zéro
# ---------------------------------------------------------------------------
print("== 5. Réinitialisation ==")
reset_session = {
    "project_dir": "/tmp/base_api_test",
    "items": [
        {
            "uid": "r-1",
            "scope": "enroute",
            "ref_aip": "ENR 4.1-6",
            "action": "Modifié",
            "summary": "SOLENZARA | TACAN | SZA",
            "extrait_brut": "",
            "oaci": "",
            "category": "Aéronautique",
            "tag": "Fréquence",
            "tag_auto": "Militaire",
            "tag_manuel": True,
        },
    ],
}
web_app.apply_reset_tracking(reset_session)
r = reset_session["items"][0]
check("reset : tag revenu à l'auto", r["tag"] == "Militaire", str(r.get("tag")))
check("reset : tag_manuel effacé", r.get("tag_manuel") is False)

# ---------------------------------------------------------------------------
# 6) Endpoint POST /api/item/{uid}/tag + GET /api/tags
# ---------------------------------------------------------------------------
print("== 6. Endpoint ==")
from fastapi.testclient import TestClient

client = TestClient(web_app.app)

# Isolation : jamais d'écriture dans .sessions/ ni dans les configs
web_app.save_session = lambda session: None

saved_base = web_app.BASE_STORE
web_app.BASE_STORE = Path("/tmp/base_api_test") / "base_store_tagtest"
web_app.BASE_STORE.mkdir(parents=True, exist_ok=True)

api_session = {
    "project_dir": "/tmp/base_api_test",
    "mode": "compare",
    "items": [
        {
            "uid": "api-1",
            "scope": "enroute",
            "ref_aip": "ENR 4.1-6",
            "action": "Modifié",
            "summary": "SOLENZARA | TACAN | SZA",
            "extrait_brut": "",
            "oaci": "",
            "category": "Aéronautique",
            "checked": False,
            "excluded": False,
        },
    ],
}
web_app.annotate_item_states(api_session)
web_app.CURRENT_SESSION = api_session

r = client.get("/api/tags")
check(
    "GET /api/tags : 12 tags",
    r.status_code == 200 and len(r.json().get("tags", [])) == 12,
    str(r.json()),
)

r = client.post("/api/item/api-1/tag", json={"tag": "Fréquence"})
check("POST tag : 200", r.status_code == 200, str(r.json()))
check(
    "POST tag : appliqué + manuel",
    r.json()["item"]["tag"] == "Fréquence"
    and r.json()["item"]["tag_manuel"] is True,
    str(r.json()),
)
check(
    "POST tag : kpis renvoyés",
    "enroute_actionable" in (r.json().get("kpis") or {}),
    str(r.json().get("kpis")),
)

r = client.post("/api/item/api-1/tag", json={"tag": "Bidule"})
check("POST tag inconnu : 400", r.status_code == 400)

r = client.post("/api/item/api-1/tag", json={"tag": ""})
check(
    "POST tag auto : retour aux règles",
    r.status_code == 200
    and r.json()["item"]["tag"] == "Militaire"
    and r.json()["item"]["tag_manuel"] is False,
    str(r.json()),
)

r = client.post("/api/item/unknown/tag", json={"tag": "Fréquence"})
check("POST tag inconnu uid : 404", r.status_code == 404)

# /api/status expose bien l'analyse active (sans kpis, comme avant)
r = client.get("/api/status")
check("GET /api/status : 200", r.status_code == 200 and r.json()["has_session"] is True)

web_app.CURRENT_SESSION = None
web_app.BASE_STORE = saved_base

# ---------------------------------------------------------------------------
# 7) Couleurs des tags — palette par défaut, personnalisations, validation
# ---------------------------------------------------------------------------
print("== 7. Couleurs ==")
saved_prefs_file = web_app.SETTINGS_PREFS_FILE
web_app.SETTINGS_PREFS_FILE = Path("/tmp/base_api_test/parametres_tagtest.json")
if web_app.SETTINGS_PREFS_FILE.exists():
    web_app.SETTINGS_PREFS_FILE.unlink()

r = client.get("/api/tags")
data = r.json()
check("couleurs : 12 par défaut", len(data.get("colors", {})) == 12)
check("palette par défaut exposée", len(data.get("defaults", {})) == 12)
check("défauts appliqués sans override", data["colors"] == data["defaults"])

r = client.put(
    "/api/settings",
    json={"search_limit": 24, "tag_colors": {"Fréquence": "#123abc"}},
)
check("PUT couleurs : 200", r.status_code == 200, str(r.json()))
check(
    "override appliqué",
    client.get("/api/tags").json()["colors"]["Fréquence"] == "#123abc",
)

r = client.put("/api/settings", json={"search_limit": 30})
check(
    "PUT sans tag_colors : couleurs conservées",
    client.get("/api/tags").json()["colors"]["Fréquence"] == "#123abc",
)

r = client.put(
    "/api/settings",
    json={"search_limit": 24, "tag_colors": {"Bidule": "#123456"}},
)
check("tag inconnu : 400", r.status_code == 400)

r = client.put(
    "/api/settings",
    json={"search_limit": 24, "tag_colors": {"Fréquence": "rouge"}},
)
check("couleur invalide : 400", r.status_code == 400)

r = client.put("/api/settings", json={"search_limit": 24, "tag_colors": {}})
check(
    "reset : palette par défaut",
    client.get("/api/tags").json()["colors"]
    == client.get("/api/tags").json()["defaults"],
)

web_app.SETTINGS_PREFS_FILE = saved_prefs_file

# ---------------------------------------------------------------------------
# 8) Faux positifs « carte », reclassement à l'ouverture, motifs hélistations
# ---------------------------------------------------------------------------
print("== 8. Régressions + exclusions ==")

# Faux positif : ligne hélistation avec « Voir carte VAC » + nature « Donnée carte »
hosp = {
    "ref_aip": "AD 1.3-67",
    "action": "Modifié (barre)",
    "summary": "BORDEAUX PELLEGRIN CENTRE HOSPITALIER | FATO 21x21 | TLOF 21x21 - Ciment",
    "extrait_brut": "Voir carte atlas VAC hélistations",
    "nature": "Donnée carte (à préciser)",
    "oaci": "",
}
check(
    "hélistation : plus « Procédure »",
    e_tag := eng.classify_tag(hosp, MIL) != "Procédure (SID / STAR / IAC)",
    str(e_tag),
)

# La nature seule ne déclenche plus Procédure
nat_only = {
    "ref_aip": "ENR 4.4",
    "action": "Modifié",
    "summary": "FIX DEROL",
    "extrait_brut": "",
    "nature": "Donnée carte (à préciser)",
    "oaci": "",
}
check(
    "nature « Donnée carte » : pas Procédure",
    eng.classify_tag(nat_only, MIL) != "Procédure (SID / STAR / IAC)",
)

# Les vrais cas procédure restent capturés
sid = {
    "ref_aip": "AD 2.LFPX.22",
    "action": "Modifié",
    "summary": "Modif procédure SID",
    "extrait_brut": "",
    "nature": "Procédure / Repère",
    "oaci": "LFPX",
}
check("SID toujours Procédure", eng.classify_tag(sid, MIL) == "Procédure (SID / STAR / IAC)")
iac = {
    "ref_aip": "AD 2.LFBX.22",
    "action": "Nouvelle",
    "summary": "Nouvelle carte IAC",
    "extrait_brut": "",
    "nature": "Nouvelle carte / procédure",
    "oaci": "LFBX",
}
check("IAC toujours Procédure", eng.classify_tag(iac, MIL) == "Procédure (SID / STAR / IAC)")

# Reclassement à l'ouverture : un tag auto périmé est recalculé, un manuel reste
reopen = {
    "project_dir": "/tmp/base_api_test",
    "items": [
        {
            "uid": "rc-1",
            "scope": "enroute",
            "ref_aip": "AD 1.3-67",
            "action": "Modifié (barre)",
            "summary": "BORDEAUX PELLEGRIN CENTRE HOSPITALIER | FATO 21x21",
            "extrait_brut": "Voir carte atlas VAC hélistations",
            "nature": "Donnée carte (à préciser)",
            "oaci": "",
            "category": "Autres",
            "tag": "Procédure (SID / STAR / IAC)",
            "tag_auto": "Procédure (SID / STAR / IAC)",
            "tag_manuel": False,
        },
        {
            "uid": "rc-2",
            "scope": "enroute",
            "ref_aip": "ENR 3.4",
            "action": "Ajout (→)",
            "summary": "Ajout Airway L16",
            "extrait_brut": "",
            "oaci": "",
            "category": "Aéronautique",
            "tag": "Fréquence",
            "tag_auto": "Route / Airway",
            "tag_manuel": True,
        },
    ],
}
web_app.annotate_item_states(reopen)
check(
    "reclassement : tag auto périmé recalculé",
    reopen["items"][0]["tag"] != "Procédure (SID / STAR / IAC)",
    str(reopen["items"][0]["tag"]),
)
check(
    "reclassement : tag manuel préservé",
    reopen["items"][1]["tag"] == "Fréquence"
    and reopen["items"][1]["tag_manuel"] is True,
)

# Motifs d'exclusion hélistations (règles isolées, jamais le vrai fichier)
rules = [
    ("FATO", "Hélistation (répertoire des hélistations)"),
    ("TLOF", "Hélistation (répertoire des hélistations)"),
    ("Centre hospitalier", "Centre hospitalier (héliport)"),
    ("Hôpital", "Centre hospitalier (héliport)"),
    ("Hélistation", "Hélistation (répertoire des hélistations)"),
]
hosp_row = {
    "ref_aip": "AD 1.3-67",
    "summary": "BORDEAUX PELLEGRIN CENTRE HOSPITALIER",
    "extrait_brut": "FATO 21x21 | TLOF 21x21",
}
r = eng.get_excluded_data_reason(hosp_row, rules)
check("motif FATO : exclu", r == "Hélistation (répertoire des hélistations)", str(r))
tech_row = {
    "ref_aip": "AD 1.3-39",
    "summary": "ARCHAMPS TECHNOPOLE 1650 ft",
    "extrait_brut": "FATO 21 x 21 TLOF 21 x 21",
}
check(
    "motif : hélistation non hospitalière exclue",
    eng.get_excluded_data_reason(tech_row, rules) is not None,
)
normal_row = {
    "ref_aip": "AD 1.3-2",
    "summary": "LFBX 01 736 x 18 revêtue",
    "extrait_brut": "Balisage : OUI",
}
check(
    "ligne normale : non exclue",
    eng.get_excluded_data_reason(normal_row, rules) is None,
)
check(
    "parachutage : pas de faux motif",
    eng.get_excluded_data_reason(
        {"ref_aip": "ENR 5.1", "summary": "Zone de parachutage ZSM", "extrait_brut": ""},
        rules,
    )
    is None,
)

# Le vrai fichier de l'utilisateur contient bien les motifs (lecture seule)
real = Path(ROOT + "/donnees_exclues.txt").read_text(encoding="utf-8")
check("config : motifs présents", all(m in real for m in ("FATO", "TLOF", "Centre hospitalier", "Hôpital", "Hélistation")))
check("config : règles initiales intactes", "Température de référence" in real and "Reference elevation" in real)

# ---------------------------------------------------------------------------
# 9) RMZ / ATZ -> Espace ATS / SIV ; « HOR ATS » ne déclenche plus Route
# ---------------------------------------------------------------------------
print("== 9. RMZ / ATZ ==")
rmz_cases = [
    (
        {
            "ref_aip": "AD 1.7-1",
            "action": "Modifié (barre)",
            "summary": "RMZ MEAUX cercle de 2 NM de rayon centré sur 48°55'37\"N, 002°50'02\"E | G | 1500ft AMSL SFC | MEAUX TWR | HOR ATS MEAUX TWR MEAUX TWR SKED",
            "extrait_brut": "RMZ MEAUX | HOR ATS MEAUX TWR",
            "nature": "Donnée carte (à préciser)",
            "oaci": "",
            "chapitre": "AD 1.7",
            "category": "Autres",
        },
        "Espace ATS / SIV",
    ),
    (
        {
            "ref_aip": "ENR 4.1-6",
            "action": "Modifié",
            "summary": "RMZ VALENCE 004°55'06\"E",
            "extrait_brut": "HOR ATS VALENCE TWR",
            "nature": "",
            "oaci": "",
        },
        "Espace ATS / SIV",
    ),
    (
        {
            "ref_aip": "AD 1.7-1",
            "action": "Modifié (barre)",
            "summary": "changement divers",
            "extrait_brut": "HOR ATS XXX TWR SKED",
            "nature": "Donnée carte (à préciser)",
            "oaci": "",
            "chapitre": "AD 1.7",
        },
        "Espace ATS / SIV",
    ),
    (
        {
            "ref_aip": "ENR 2.1",
            "action": "Modifié",
            "summary": "Création ATZ LFXX",
            "extrait_brut": "",
            "nature": "",
            "oaci": "",
        },
        "Espace ATS / SIV",
    ),
    (
        {
            "ref_aip": "ENR 3.2",
            "action": "Modifié",
            "summary": "Modification des routes ATS L16",
            "extrait_brut": "",
            "nature": "",
            "oaci": "",
        },
        "Route / Airway",
    ),
    (
        {
            "ref_aip": "ENR 3.4",
            "action": "Ajout (→)",
            "summary": "Ajout Airway L16 entre PPG et LACUN",
            "extrait_brut": "",
            "nature": "",
            "oaci": "",
        },
        "Route / Airway",
    ),
]
for item, expected in rmz_cases:
    got = eng.classify_tag(item, MIL)
    check(f"rmz : {expected}", got == expected, f"-> {got}")

print(f"\n=== {PASS} ok, {FAIL} échec(s) ===")
sys.exit(1 if FAIL else 0)
