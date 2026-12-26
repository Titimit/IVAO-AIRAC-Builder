"""Tests — suppressions à emplacement vide (phase 1 anti-poison IA).

Régression cycle 01/2027 : le point HOMBO (emplacement vide entre
GUSON et HORGO sur ENR 4.4-13) était synthétisé « Suppression
définitive du point de report IBERU » — l'extrait ne contient pas
le nom supprimé (placeholder), le IA en lot inventait un
désignateur et le cache (clé identique pour toute suppression
placeholder de la même page) resservait cette synthèse aux cycles
suivants. Désormais : jamais au IA, jamais en cache, synthèse
déterministe explicite.
"""

import sys
import tempfile
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

import airac_engine as eng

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


def row(extrait, action="Suppression (←)"):
    return {
        "ref_aip": "ENR 4.4-13",
        "action": action,
        "extrait_brut": extrait,
        "category": "FIXs",
        "oaci": "",
        "scope": "enroute",
        "excluded": False,
        "ai_status": "pending",
        "summary": "",
        "nature": "",
        "tag_manuel": False,
    }


# --- helper ---
check(
    "placeholder avec titre détecté",
    eng._is_unnamed_suppression(row("[ENR 4.4-13]\n[Ligne supprimée ←]")),
)
check(
    "placeholder nu détecté",
    eng._is_unnamed_suppression(row("[Ligne supprimée ←]")),
)
check(
    "sentinelle prose détectée",
    eng._is_unnamed_suppression(row("Élément supprimé à cet emplacement")),
)
check(
    "motif combiné barre+suppression placeholder détecté",
    eng._is_unnamed_suppression(
        row("[ENR 4.4]\n[Ligne supprimée ←]", "Modifié (barre) + Suppression (←)")
    ),
)
check(
    "extrait nommé non détecté (HOMBO présent)",
    not eng._is_unnamed_suppression(
        row("HOMBO | 48°21'30.0\"N 007°33'41.0\"E | KY110")
    ),
)
check(
    "extrait vide non détecté",
    not eng._is_unnamed_suppression(row("")),
)
check(
    "texte après le placeholder non détecté",
    not eng._is_unnamed_suppression(
        row("[Ligne supprimée ←]\nquelque chose")
    ),
)

# --- run_ai_enrichment : partition sans clé API ---
with tempfile.TemporaryDirectory() as tmp:
    placeholder = row("[ENR 4.4-13]\n[Ligne supprimée ←]")
    normal = row("DOZIC | 47°25'38.3\"N 007°30'25.7\"E", "Modifié (barre)")
    session = {"items": [placeholder, normal], "meta": {}}

    eng.run_ai_enrichment(session, Path(tmp))

    check(
        "placeholder : synthèse déterministe, statut done",
        placeholder["ai_status"] == "done"
        and placeholder["summary"] == eng.UNNAMED_SUPPRESSION_SUMMARY,
        str(placeholder),
    )
    check(
        "ligne nommée : comportement inchangé sans clé (failed)",
        normal["ai_status"] == "failed"
        and normal["summary"] == "[Clé API Gemini absente]",
        str(normal),
    )
    check(
        "aucun cache écrit pour le placeholder",
        not (Path(tmp) / "cache_ia_airac.json").exists(),
    )

with tempfile.TemporaryDirectory() as tmp:
    only = row("[Ligne supprimée ←]")
    session = {"items": [only], "meta": {}}
    eng.run_ai_enrichment(session, Path(tmp))
    check(
        "session 100 % placeholders : pas d'échec clé absente",
        only["ai_status"] == "done"
        and only["summary"] == eng.UNNAMED_SUPPRESSION_SUMMARY,
        str(only),
    )

# --- régénération unitaire : garde sans appel API ---
with tempfile.TemporaryDirectory() as tmp:
    result = eng.regenerate_item_summary(
        row("[ENR 4.4-13]\n[Ligne supprimée ←]"), Path(tmp)
    )
    check(
        "regenerate placeholder : synthèse déterministe, aucun appel",
        result == eng.UNNAMED_SUPPRESSION_SUMMARY,
        result,
    )

# --- phase 2 : voisins déterministes sur page réelle ---
import pymupdf

pdf_path = Path(ROOT) / "airac2.pdf"

if pdf_path.exists():
    doc = pymupdf.open(str(pdf_path))
    page = doc[113]  # p.114, ENR 4.4-8 : suppression entre DEVIM et DEXEV
    markers = eng.detect_markers(page)
    horiz, vert = eng.get_table_grid(page)
    blocks = eng.extract_table_blocks(
        page, markers, horiz, vert, title_context="[ENR 4.4-8]"
    )
    placeholder_blocks = [
        b
        for b in blocks
        if eng._is_unnamed_suppression({"extrait_brut": b.get("texte", "")})
    ]
    check(
        "page réelle p.114 : un bloc placeholder détecté",
        len(placeholder_blocks) == 1,
        str([b.get("texte") for b in blocks]),
    )
    if placeholder_blocks:
        labels = eng.extract_surrounding_labels(
            page, placeholder_blocks[0].get("bbox")
        )
        check(
            "voisins réels : DEVIM (avant) / DEXEV (après)",
            labels == {"avant": "DEVIM", "apres": "DEXEV"},
            str(labels),
        )
    doc.close()
else:
    print("  (page réelle p.114 ignorée : airac2.pdf absent)")

check(
    "extract_surrounding_labels : bbox invalide -> vide",
    eng.extract_surrounding_labels(None, None)
    == {"avant": "", "apres": ""},
)

# --- phase 2 : payload de comparaison enrichi ---
import json as _json


class _CapturingModels:
    def __init__(self, capture):
        self.capture = capture

    def list(self):
        class M:
            name = "gemini-fake"

        return [M()]

    def generate_content(self, model, contents, config):
        self.capture.append(contents)

        class R:
            text = _json.dumps(
                [{"id": 1, "synthese": "HOMBO → supprimé"}]
            )

        return R()


class _CapturingClient:
    def __init__(self, capture):
        self.models = _CapturingModels(capture)


captured = []
_orig_client = eng.genai.Client
_orig_key_reader = eng.read_gemini_api_key
eng.read_gemini_api_key = lambda d: "fake-key"
eng.genai.Client = lambda api_key=None, **kw: _CapturingClient(captured)

try:
    compare_item = row("[ENR 4.4-13]\n[Ligne supprimée ←]")
    out = eng.compare_item_to_base(
        compare_item,
        Path(ROOT),
        base_text="GUSON ... HOMBO ... HORGO",
        new_text="GUSON ... HORGO (HOMBO absent)",
        volume_id=None,
        neighbours={"avant": "GUSON", "apres": "HORGO"},
    )
    payload_text = captured[0][0] if captured else ""
    check(
        "compare : synthèse renvoyée",
        out == "HOMBO → supprimé",
        str(out),
    )
    check(
        "compare : voisins présents dans le payload",
        "GUSON" in payload_text and "HORGO" in payload_text,
        payload_text[:200],
    )
    check(
        "compare : consigne emplacement vide présente",
        "emplacement vide" in payload_text,
    )
    check(
        "compare : texte nouvelle version présent",
        "texte_nouvelle_version" in payload_text,
    )

    captured.clear()
    normal_item = row("DOZIC | 47°25'38.3\"N", "Modifié (barre)")
    eng.compare_item_to_base(
        normal_item,
        Path(ROOT),
        base_text="ancienne page",
    )
    payload_text = captured[0][0] if captured else ""
    check(
        "compare (item nommé) : pas de consigne emplacement vide",
        "emplacement vide" not in payload_text,
    )
    check(
        "compare (item nommé) : pas de texte nouvelle version",
        "texte_nouvelle_version" not in payload_text,
    )
finally:
    eng.genai.Client = _orig_client
    eng.read_gemini_api_key = _orig_key_reader

print(f"\n{PASS} ok, {FAIL} échec(s)")
sys.exit(1 if FAIL else 0)
