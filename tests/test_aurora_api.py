"""Tests HTTP — vérification Aurora (import zip, snapshots, analyse)."""

import io
import shutil
import sys
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from pathlib import Path as _Path
ROOT = str(_Path(__file__).resolve().parent.parent)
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


TMP = Path("/tmp/aurora_api_test")
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)

web_app.AURORA_IMPORTS_DIR = TMP / ".aurora_imports"
client = TestClient(web_app.app)

# --- fixture session avec items cochés ---
items = [
    {
        "uid": "u1",
        "session_id": "",
        "ref_aip": "ENR 4.4",
        "page_label": "ENR 4.4-1",
        "category": "Fixs",
        "action": "Modification",
        "oaci": "",
        "tag": "Coordonnées",
        "summary": "LACUN : nouvelle position 42°23'58.9\"N 003°17'36.1\"E.",
        "extrait_brut": "",
        "checked": True,
        "excluded": False,
        "is_pagination": False,
    },
    {
        "uid": "u2",
        "session_id": "",
        "ref_aip": "AD 2.18",
        "page_label": "AD 2.18-1",
        "category": "Aérodromes",
        "action": "Modification",
        "oaci": "LFLC",
        "tag": "Fréquence",
        "summary": "LFLC_TWR : nouvelle fréquence 118.800 MHz.",
        "extrait_brut": "",
        "checked": True,
        "excluded": False,
        "is_pagination": False,
    },
    {
        "uid": "u3",
        "session_id": "",
        "ref_aip": "AD 2.12",
        "page_label": "AD 2.12-1",
        "category": "Aérodromes",
        "action": "Modification",
        "oaci": "LFHT",
        "tag": "Piste — orientation / QFU",
        "summary": "Piste 16/34 : QFU 016° / 196°, dimensions 736 × 18 m.",
        "extrait_brut": "",
        "checked": False,
        "excluded": False,
        "is_pagination": False,
    },
]
session = {"session_id": "test-aurora", "items": items}
web_app.CURRENT_SESSION = session

# --- zip synthétique ---
def make_zip(name: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(
            "aurora-branch/SectorFiles/Include/France/Commun/France.fix",
            "LACUN;N042.23.58.900;E003.17.36.100;;;\n",
        )
        zf.writestr(
            "aurora-branch/SectorFiles/Include/France/Commun/France.atc",
            "LFLC_TWR;118.630;LFMM LFLC;;ATIS\\France.atis;1;\n",
        )
        zf.writestr(
            "aurora-branch/SectorFiles/Include/France/Commun/France.rwy",
            "LFHT;16;34;1843;1830;016;196;N045.29.00.000;E003.20.00.000;N045.29.30.000;E003.20.30.000;\n",
        )
    return buffer.getvalue()


# --- liste vide ---
r = client.get("/api/aurora/snapshots")
check("snapshots vide", r.status_code == 200 and r.json()["snapshots"] == [], r.text)

# --- import ---
zip_bytes = make_zip("aurora-test.zip")
r = client.post(
    "/api/aurora/import",
    files={"file": ("aurora-999-Civil-Airac-9999.zip", zip_bytes, "application/zip")},
)
check("import 200", r.status_code == 200, r.text)
payload = r.json()
snapshot = payload.get("snapshot") or {}
check("import non doublon", payload.get("duplicate") is False, r.text)
check("sector_file_count 3", snapshot.get("sector_file_count") == 3, r.text)
snapshot_id = snapshot.get("snapshot_id")
check("selection auto", r.status_code == 200 and snapshot_id, r.text)

# --- doublon ---
r = client.post(
    "/api/aurora/import",
    files={"file": ("aurora-autre-nom.zip", zip_bytes, "application/zip")},
)
check("reimport doublon", r.json().get("duplicate") is True, r.text)
r = client.get("/api/aurora/snapshots")
check("un seul snapshot", len(r.json()["snapshots"]) == 1, r.text)

# --- analyse : items cochés seulement ---
r = client.post("/api/aurora/analyze", json={})
check("analyze 200", r.status_code == 200, r.text)
result = r.json()["result"]
by_uid = {row["uid"]: row for row in result["results"]}
check("analyse 2 cochés", len(result["results"]) == 2, r.text)
check("LACUN ok", by_uid.get("u1", {}).get("verdict") == "ok", str(by_uid.get("u1")))
check("freq a_corriger", by_uid.get("u2", {}).get("verdict") == "a_corriger", str(by_uid.get("u2")))

# --- zip invalide ---
r = client.post(
    "/api/aurora/import",
    files={"file": ("pas-un-zip.zip", b"not a zip", "application/zip")},
)
check("zip invalide 400", r.status_code == 400, r.text)

# --- zip sans SectorFiles ---
buffer = io.BytesIO()
with zipfile.ZipFile(buffer, "w") as zf:
    zf.writestr("README.txt", "hello")
r = client.post(
    "/api/aurora/import",
    files={"file": ("sans-sector.zip", buffer.getvalue(), "application/zip")},
)
check("sans SectorFiles 400", r.status_code == 400, r.text)

# --- suppression ---
r = client.post("/api/aurora/delete", json={"snapshot_id": snapshot_id})
check("delete 200", r.status_code == 200, r.text)
r = client.get("/api/aurora/snapshots")
check("snapshots vide après delete", r.json()["snapshots"] == [], r.text)
r = client.post("/api/aurora/analyze", json={})
check("analyze sans snapshot 400", r.status_code == 400, r.text)

print(f"\n{PASS} ok, {FAIL} échec(s)")
sys.exit(1 if FAIL else 0)
