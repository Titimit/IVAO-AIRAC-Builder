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

print(f"\n{PASS} ok, {FAIL} échec(s)")
sys.exit(1 if FAIL else 0)
