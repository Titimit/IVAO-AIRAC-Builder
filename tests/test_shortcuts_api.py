"""Tests HTTP — raccourcis clavier personnalisables (réglages Paramètres)."""

import json
import shutil
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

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


TMP = Path("/tmp/shortcuts_api_test")
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)

# Fichier de préférences isolé : jamais celui du dépôt.
web_app.SETTINGS_PREFS_FILE = TMP / "parametres.json"
client = TestClient(web_app.app)

# --- état initial ---
resp = client.get("/api/settings")
check("GET initial : shortcuts vide", resp.status_code == 200 and resp.json().get("shortcuts") == {}, resp.text[:200])

# --- sauvegarde avec normalisation ---
resp = client.put("/api/settings", json={
    "search_limit": 24,
    "shortcuts": {"check": "C", "globalSearch": "Mod+K"},
})
body = resp.json()
check("PUT normalise les combinaisons", resp.status_code == 200 and body["shortcuts"] == {"check": "c", "globalSearch": "mod+k"}, resp.text[:200])

# --- persistance fichier ---
saved = json.loads((TMP / "parametres.json").read_text(encoding="utf-8"))
check("fichier parametres.json contient les raccourcis", saved.get("shortcuts", {}).get("check") == "c", str(saved)[:200])
check("autres préférences conservées (search_limit)", saved.get("search_limit") == 24, str(saved)[:200])

# --- PUT sans le champ shortcuts (ancien client) : préservé ---
resp = client.put("/api/settings", json={"search_limit": 30})
check("PUT sans shortcuts : raccourcis préservés", resp.status_code == 200 and resp.json()["shortcuts"].get("check") == "c" and resp.json()["search_limit"] == 30, resp.text[:200])

# --- validations ---
resp = client.put("/api/settings", json={"search_limit": 24, "shortcuts": {"inconnue": "x"}})
check("action inconnue refusée (400)", resp.status_code == 400, resp.text[:200])

resp = client.put("/api/settings", json={"search_limit": 24, "shortcuts": {"check": "v", "exclude": "V"}})
check("combinaison en double refusée (400)", resp.status_code == 400, resp.text[:200])

resp = client.put("/api/settings", json={"search_limit": 24, "shortcuts": {"check": "a b"}})
check("combinaison avec espace refusée (400)", resp.status_code == 400, resp.text[:200])

resp = client.put("/api/settings", json={"search_limit": 24, "shortcuts": {"check": "   "}})
check("combinaison vide refusée (400)", resp.status_code == 400, resp.text[:200])

# --- échecs sans effet de bord ---
resp = client.get("/api/settings")
check("après les refus, les raccourcis sont inchangés", resp.json()["shortcuts"].get("check") == "c", resp.text[:200])

print(f"\n{PASS} ok, {FAIL} échec(s)")
sys.exit(1 if FAIL else 0)
