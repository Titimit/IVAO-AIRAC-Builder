"""Tests — identification des pages GEN 0.2/0.4 et appariement des
cartes nouvelles du bulletin.

Régression cycle 01/2027 : la page de liste GEN 0.4 (en-tête
« GEN 0.4 30 », sans tiret) n'était pas reconnue comme page liste ;
la première référence AD 2 de son texte complet (une ligne LFQA)
la faisait passer pour une page de carte et produisait un item
fantôme « DATA RWY07 RNP Y CODE — p.42 », page liste incluse.
"""

import sys
from pathlib import Path as _Path

ROOT = str(_Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

import pymupdf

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


# ---------------------------------------------------------------------------
# 1) Regex d'en-tête de page texte
# ---------------------------------------------------------------------------
def ref_match(text):
    match = eng.TEXT_PAGE_REF_RE.search(text)
    return match.group(1) if match else ""


check(
    "GEN 0.4 sans tiret reconnu",
    ref_match("GEN 0.4 30").startswith("GEN 0.4"),
    ref_match("GEN 0.4 30"),
)
check(
    "GEN 0.2 sans tiret reconnu",
    ref_match("GEN 0.2 12").startswith("GEN 0.2"),
    ref_match("GEN 0.2 12"),
)
check(
    "GEN 0.4 avec tiret toujours reconnu",
    ref_match("GEN 0.4 - 30").startswith("GEN 0.4"),
    ref_match("GEN 0.4 - 30"),
)
check(
    "GEN 2.1 avec tiret inchangé",
    ref_match("GEN 2.1 - 3") == "GEN 2.1 - 3",
    ref_match("GEN 2.1 - 3"),
)
check(
    "AD 2 avec tiret inchangé",
    ref_match("AD 2 LFQA - 7").startswith("AD 2"),
    ref_match("AD 2 LFQA - 7"),
)
check(
    "GEN générique sans tiret non reconnu (ciblé 0.2/0.4)",
    ref_match("GEN 1.2 5") == "",
    ref_match("GEN 1.2 5"),
)

# ---------------------------------------------------------------------------
# 2) get_page_info sur page GEN 0.4 synthétique (cas réel 01/2027)
# ---------------------------------------------------------------------------
doc = pymupdf.open()
page = doc.new_page(width=595, height=842)
page.insert_text((50, 40), "GEN 0.4 30", fontsize=11)
page.insert_text((50, 58), "21 JAN 2027", fontsize=11)
page.insert_text((440, 40), "AIP FRANCE", fontsize=11)
for i, line in enumerate([
    "AD 2 LFQA IAC RWY07 RNP Y  21 JAN 2027",
    "AD 2 LFQA IAC RWY07 RNP Z  21 JAN 2027",
    "AD 2 LFRN DATA RWY10 RNP CODE  02 NOV 2023",
]):
    page.insert_text((50, 110 + i * 16), line, fontsize=9)

info = eng.get_page_info(doc, page, {}, oaci_prefixes=["LF"])
check(
    "page GEN 0.4 synthétique : aip_ref GEN 0.4 (page sautée)",
    info["aip_ref"].startswith("GEN 0.4"),
    info["aip_ref"],
)

page2 = doc.new_page(width=595, height=842)
page2.insert_text((50, 40), "AD 2 LFQA - 12", fontsize=11)
page2.insert_text((50, 110), "Texte AD 2 LFQA Laon Chambry", fontsize=9)
info2 = eng.get_page_info(doc, page2, {}, oaci_prefixes=["LF"])
check(
    "page AD 2 normale toujours reconnue (non sautée)",
    info2["aip_ref"].startswith("AD 2"),
    info2["aip_ref"],
)
doc.close()

# ---------------------------------------------------------------------------
# 3) Appariement des candidates « nouvelle carte » du bulletin
# ---------------------------------------------------------------------------
def cand(ref):
    return {"ref": ref, "statut": "NOUVELLE_PAGE", "used": False}


y_code = cand("AD 2 LFQA DATA RWY07 RNP Y CODE")
z_code = cand("AD 2 LFQA DATA RWY07 RNP Z CODE")

matched = eng._match_new_chart_candidate(
    [z_code, y_code], "AD 2 LFQA DATA RWY07 RNP Y CODE"
)
check(
    "appariement exact Y CODE (pas la première candidate)",
    matched is y_code,
    str(matched),
)

matched = eng._match_new_chart_candidate(
    [y_code, z_code], "AD 2 LFQA DATA RWY07 RNP Z CODE"
)
check("appariement exact Z CODE", matched is z_code, str(matched))

matched = eng._match_new_chart_candidate(
    [y_code, z_code], "AD 2 LFQA DATA RWY07 RNP"
)
check(
    "référence ambiguë Y/Z : aucun appariement",
    matched is None,
    str(matched),
)

matched = eng._match_new_chart_candidate(
    [y_code, z_code], "AD 2 LFQA DATA RWY07 RNP Y"
)
check(
    "Y CODE tronqué (CODE absent) : Y unique vainqueur",
    matched is y_code,
    str(matched),
)

matched = eng._match_new_chart_candidate(
    [y_code, z_code], "AD 2 LFQA IAC RWY07 RNP Y"
)
check(
    "page IAC non appariée à une candidate DATA",
    matched is None,
    str(matched),
)

matched = eng._match_new_chart_candidate(
    [y_code], "AD 2 LFQA IAC RWY25 RNP"
)
check(
    "score trop faible : aucun appariement",
    matched is None,
    str(matched),
)

check(
    "aucune candidate : aucun appariement",
    eng._match_new_chart_candidate([], "AD 2 LFQA DATA RWY07 RNP Y CODE") is None,
)
check(
    "référence de page vide : aucun appariement",
    eng._match_new_chart_candidate([y_code], "") is None,
)

print(f"\n{PASS} ok, {FAIL} échec(s)")
sys.exit(1 if FAIL else 0)
