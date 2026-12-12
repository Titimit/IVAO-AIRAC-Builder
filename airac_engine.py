from bisect import bisect_right
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Callable
import pymupdf

from google import genai
from google.genai import types
from pydantic import BaseModel

ILLEGAL_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
BATCH_SIZE = 20


class BlockAISummary(BaseModel):
    id: int
    synthese: str
    nature: str
    importance: str  # "Important", "À vérifier" ou "Routine"


SYSTEM_PROMPT = """Tu es un expert en information aéronautique française (SIA / AIP France) et opérations ATC pour le réseau IVAO France (mise à jour des fichiers secteurs du logiciel radar Aurora).

On te fournit une liste de blocs extraits d'un amendement AIRAC du SIA (pages GEN, ENR ou AD texte).
Un amendement AIP montre le NOUVEL état en vigueur (ou signale une suppression avec 'flèche ←'), sans afficher l'ancienne valeur.

Règles impératives pour chaque bloc :
1. 'synthese' (en français, 1 à 2 phrases courtes et très concrètes) :
   - Commence directement par l'élément concerné (ex: "SIV NICE partie 1 :", "Zone LF R 45 :", "Point KANIG :", "Organismes militaires (EMAAE) :").
   - Indique les valeurs clés à vérifier dans Aurora : fréquences, indicatifs radio, limites verticales (SFC / FL115), horaires, identifiants de points/routes/NAVAID ou codes OACI.
   - S'il y a une longue liste de coordonnées GPS, ne les recopie pas : mentionne simplement "(limites latérales / coordonnées présentes)".
   - NE DEVINE JAMAIS l'ancienne valeur remplacée et n'invente aucune donnée absente de l'extrait.
2. 'nature' (catégorie courte) :
   Exemples : "Fréquence / Espace ATS", "Zone P / R / D", "Activité aérienne (ENR 5.5)", "Route ATS", "Point de report", "Aide radionavigation", "Données aérodrome", "Index aérodromes", "Administratif / Éditorial", "Faune / Obstacles".
3. 'importance' (impact pour le contrôle ATC / Aurora sur IVAO) :
   - "Important" : fréquences, indicatifs, création/suppression/limites d'espaces (FIR, UIR, TMA, CTR, SIV) ou de zones P/R/D/activités, points de report, routes ATS, aides radionavigation, pistes ou données opérationnelles d'aérodrome.
   - "Routine" : purement administratif (adresses, téléphones, mails, dépôt plans de vol BRIA/SOFIA, changement de nom d'organisme ex: EMAAE, zones oiseaux/rapaces ENR 5.6, obstacles ENR 5.4, mise en forme).
   - "À vérifier" : cas intermédiaire ou ambigu.
"""


def clean_str(text: str) -> str:
    return ILLEGAL_CTRL_RE.sub(" ", text)


def norm_ref(ref: str) -> str:
    s = " ".join(clean_str(ref).upper().split())
    return re.sub(r"\s*-\s*", "-", s)


def get_chapter(ref: str) -> str:
    r = norm_ref(ref)
    m_ad2 = re.match(r"^(AD\s+2\s+LF[A-Z]{2})\b", r)
    if m_ad2:
        return m_ad2.group(1)
    m = re.match(r"^((?:GEN|ENR|AD)\s+\d+(?:\.\d+)?)", r)
    return m.group(1) if m else (r.split()[0] if r else "AUTRE")


def is_ad2_chart_ref(ref: str) -> bool:
    r = norm_ref(ref)
    if not re.match(r"^AD\s+2\s+LF[A-Z]{2}\b", r):
        return False
    if re.match(r"^AD\s+2\s+LF[A-Z]{2}(?:\.\d+)?-\d+$", r):
        return False
    return len(r.split()) >= 4


def clean_chg_note(raw_chg: str) -> str:
    s = clean_str(raw_chg)
    s = re.sub(r"^.*?AMDT\s+\d+/\d+\s*CHG\s*:\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*(?:\||©).*$", "", s)
    return " ".join(s.split()).strip().rstrip(".")


def classify_chart_change(action: str, note: str, chart_name: str) -> tuple[str, str]:
    if action == "Supprimée (NIL)":
        return "Suppression de carte / procédure", "Important"
    if action == "Nouvelle" or re.search(r"1[èe]re\s+[ée]dition|1st\s+edition", note, re.I):
        return "Nouvelle carte / procédure", "Important"

    tokens = [
        t.strip(" .:;()").lower()
        for t in re.split(r"[,;/+]|\bet\b|\band\b", note, flags=re.I)
        if t.strip(" .:;()")
    ]
    routine_words = {
        "var", "variation magnétique", "magnetic variation",
        "normalisation", "standardization", "mise en forme", "éditorial", "editorial",
    }
    if tokens and all(t in routine_words for t in tokens):
        return "Routine (VAR / présentation)", "Routine"

    low = f"{note} {chart_name}".lower()
    natures, important = [], False

    if re.search(r"\bfreq|fréquence", low):
        natures.append("Fréquence")
        important = True
    if re.search(r"\bsid\b|\bstar\b|création|suppression|renommage|\bina\b|\bfna\b|\bsdf\b|procédure", low):
        natures.append("Procédure / Repère")
        important = True
    if re.search(r"\bhldg\b|attente", low):
        natures.append("Attente (HLDG)")
        important = True
    if re.search(r"\bmsa\b", low):
        natures.append("MSA")
        important = True
    if re.search(r"\bqfu\b|orientation|\btkof\b", note.lower()):
        natures.append("Piste / TKOF")
        important = True
    if re.search(r"\bpostes?\b|\bprkg\b|parking|stationnement|\btwy\b|taxiway", low):
        natures.append("Sol / Stationnement")
        important = True
    if re.search(r"\bzone\b|\bctr\b|\btma\b|\bsiv\b|\brso\b", note.lower()):
        natures.append("Espace aérien")
        important = True
    if re.search(r"\bmnm\b|\boch\b|\boca\b", note.lower()):
        natures.append("Minima (MNM/OCH)")
    if re.search(r"\brévision\b|\brevision\b", note.lower()) and not natures:
        natures.append("Mise à jour générale (Révision)")

    if natures:
        return " + ".join(natures), ("Important" if important else "À vérifier")
    return "Donnée carte (à préciser)", "À vérifier"


def classify_text_section(ref: str, has_markers: bool, statut: str) -> tuple[str, str]:
    r = norm_ref(ref)
    if statut == "MODIFICATION_PAGE" and not has_markers:
        return "Pagination probable (sans marqueur)", "Pagination"

    rules = [
        (("GEN 2.5", "ENR 4.1"), "Aides radionavigation (NAVAID)", "Important"),
        (("ENR 4.4",), "Points de report / Repères", "Important"),
        (("ENR 2.1", "ENR 2.2"), "Espaces aériens & Fréquences ATS", "Important"),
        (("ENR 3.1", "ENR 3.2", "ENR 3.3"), "Routes ATS & Itinéraires", "Important"),
        (("ENR 5.1", "ENR 5.2", "ENR 5.3", "ENR 5.5"), "Zones P / R / D & Activités", "Important"),
        (("AD 2",), "Données aérodrome (AD 2 texte)", "Important"),
        (("GEN 3.3", "GEN 3.4"), "Services ATS / Télécoms", "À vérifier"),
        (("AD 1.3", "AD 1.6", "AD 1.7"), "Index / Statut aérodromes", "À vérifier"),
        (("ENR 5.7",), "Zones diverses (ENR 5.7)", "À vérifier"),
        (("ENR 5.4",), "Obstacles à la navigation", "Routine"),
        (("ENR 5.6",), "Zones faune / oiseaux", "Routine"),
        (("GEN 1.", "GEN 2.1", "GEN 2.4", "GEN 3.1", "GEN 3.2", "GEN 4.",
          "ENR 1.1", "ENR 1.9", "ENR 1.10", "ENR 1.11", "AD 1.1", "AD 1.2"), "Administratif / Procédures générales", "Routine"),
    ]
    for prefixes, nature, imp in rules:
        if r.startswith(prefixes):
            return nature, imp
    return "Autre section AIP", "À vérifier"


# =============================================================================
# LECTURE DU BULLETIN & PARSING PDF
# =============================================================================

IGNORE_BULLETIN_TEXT = (
    "BULLETIN DE MISE", "AIP AMENDMENT", "AIRAC FRANCE", "DATE DE MISE",
    "PAGE A INSERER", "PAGE A SUPPRIMER", "PAGE TO BE", "SERVICE DE L'INFORMATION",
    "CS 90048", "SIA-QUALITE", "SIA LA REFERENCE", "PAGE LAISSEE INTENTIONNELLEMENT",
    "INTENTIONALLY LEFT BLANK",
)

CHART_CONT_TOKENS = re.compile(
    r"\b(RWY\d*|ILS|LOC|RNP|VOR|NDB|DME|TACAN|RNAV|CONV|GNSS|FNA|INA|VPT|MVL|IAC|SID|STAR|ADC|APDC|GMC|DATA|COM|PATC|VAC|\d+)\b",
    re.I,
)

AIP_REF_RE = re.compile(
    r"\b((?:GEN|ENR)\s+\d+\.\d+\s*-\s*\d+|AD\s+\d+(?:\.\d+)?(?:\s*-\s*\d+|\s+LF[A-Z]{2}[^\n]*))"
)


def parse_bulletin(doc):
    p1_text = clean_str(doc[0].get_text("text"))
    m_cycle = re.search(r"NR\s+(\d{1,2})\s*/\s*(\d{4})", p1_text)
    cycle_num = int(m_cycle.group(1)) if m_cycle else 0
    cycle_year = int(m_cycle.group(2)) if m_cycle else 2026
    short_cycle = f"{cycle_num:02d}/{str(cycle_year)[-2:]}" if cycle_num else ""
    amdt_tag = f"A-{cycle_year}-{cycle_num:02d}" if cycle_num else ""

    m_eff = re.search(r"(?:IMPLEMENTATION DATE|MISE EN VIGUEUR)\s*[:/]?\s*(\d{1,2}\s+[A-Z]{3,4}\s+\d{4})", p1_text)
    eff_date = m_eff.group(1) if m_eff else ""

    entries, oaci_names = [], {}
    pending_ad_name = ""
    last_bulletin_page = 1

    for pno in range(min(18, len(doc))):
        page = doc[pno]
        top_band = page.get_text("text", clip=pymupdf.Rect(0, 0, page.rect.width, 45))
        if pno > 0 and re.search(r"\b(GEN|ENR|AD)\s+\d", top_band):
            break

        header_y, raw_lines = 0, []
        for b in page.get_text("dict", sort=True)["blocks"]:
            if b["type"] != 0:
                continue
            for line in b["lines"]:
                txt = clean_str("".join(s["text"] for s in line["spans"])).strip()
                if not txt:
                    continue
                x0, y0, x1, y1 = line["bbox"]
                up = txt.upper()
                if "PAGE TO BE" in up or "PAGE A INSERER" in up:
                    header_y = max(header_y, y1)
                    continue
                if y0 > 780 or any(tok in up for tok in IGNORE_BULLETIN_TEXT):
                    continue
                if up == "DATE" and y0 < 245:
                    continue
                raw_lines.append((y0, x0, txt))

        if not raw_lines and pno > 0:
            continue

        raw_lines = [item for item in raw_lines if item[0] > header_y + 2]
        if raw_lines:
            last_bulletin_page = pno + 1
        raw_lines.sort(key=lambda t: (t[0], t[1]))

        rows = []
        for y0, x0, txt in raw_lines:
            if not rows or abs(y0 - rows[-1]["y"]) > 4.5:
                rows.append({"y": y0, "ins_ref": [], "ins_date": [], "sup_ref": [], "sup_date": []})
            row = rows[-1]
            if x0 < 252:
                row["ins_ref"].append(txt)
            elif x0 < 312:
                row["ins_date"].append(txt)
            elif x0 < 510:
                row["sup_ref"].append(txt)
            else:
                row["sup_date"].append(txt)

        for r in rows:
            ins_ref = " ".join(r["ins_ref"]).strip()
            ins_date = " ".join(r["ins_date"]).strip()
            sup_ref = " ".join(r["sup_ref"]).strip()
            sup_date = " ".join(r["sup_date"]).strip()

            if ins_ref.upper() in {"GEN", "ENR", "AD", "AD 2", "AD 3"} and not ins_date and not sup_ref:
                continue

            if not ins_date and not sup_date and "NIL" not in (ins_ref.upper(), sup_ref.upper()):
                if ins_ref and not sup_ref and not re.match(r"^(GEN|ENR|AD)\b", ins_ref, re.I) and not CHART_CONT_TOKENS.search(ins_ref):
                    pending_ad_name = ins_ref.strip()
                    continue
                if entries:
                    if ins_ref and not re.match(r"^(GEN|ENR|AD|NIL)\b", ins_ref, re.I):
                        entries[-1]["page_inserer"] = norm_ref(f"{entries[-1]['page_inserer']} {ins_ref}")
                        entries[-1]["ref"] = entries[-1]["page_inserer"]
                    if sup_ref and not re.match(r"^(GEN|ENR|AD|NIL)\b", sup_ref, re.I):
                        entries[-1]["page_supprimer"] = norm_ref(f"{entries[-1]['page_supprimer']} {sup_ref}")
                        if entries[-1]["statut"] == "SUPPRESSION_PAGE":
                            entries[-1]["ref"] = entries[-1]["page_supprimer"]
                    entries[-1]["is_chart"] = is_ad2_chart_ref(entries[-1]["ref"])
                continue

            if not ins_ref and not sup_ref:
                continue

            if not eff_date and ins_date and ins_date.upper() != "P.D.":
                eff_date = ins_date

            if ins_ref.upper() == "NIL":
                statut, main_ref = "SUPPRESSION_PAGE", norm_ref(sup_ref)
            elif sup_ref.upper() == "NIL":
                statut, main_ref = "NOUVELLE_PAGE", norm_ref(ins_ref)
            else:
                statut, main_ref = "MODIFICATION_PAGE", norm_ref(ins_ref)

            m_oaci = re.search(r"\b(LF[A-Z]{2})\b", main_ref)
            oaci = m_oaci.group(1) if m_oaci else ""
            if oaci and pending_ad_name and oaci not in oaci_names:
                oaci_names[oaci] = pending_ad_name

            entries.append({
                "page_bulletin": pno + 1,
                "statut": statut,
                "ref": main_ref,
                "oaci": oaci,
                "is_chart": is_ad2_chart_ref(main_ref),
                "page_inserer": norm_ref(ins_ref),
                "page_supprimer": norm_ref(sup_ref),
            })

    meta = {
        "cycle_num": cycle_num,
        "cycle_year": cycle_year,
        "full_cycle": f"{cycle_num:02d}/{cycle_year}" if cycle_num else "INCONNU",
        "short_cycle": short_cycle,
        "eff_date": eff_date,
        "amdt_tag": amdt_tag,
        "bulletin_end_page": last_bulletin_page,
        "oaci_names": oaci_names,
    }
    return meta, entries


def get_page_info(page):
    rect = page.rect
    top_txt = clean_str(page.get_text("text", clip=pymupdf.Rect(0, 0, rect.width, 55)))
    bot_txt = clean_str(page.get_text("text", clip=pymupdf.Rect(0, rect.height - 75, rect.width, rect.height)))
    full_txt = clean_str(page.get_text("text"))

    aip_ref = ""
    for zone in (top_txt, bot_txt, full_txt):
        m = AIP_REF_RE.search(zone)
        if m:
            aip_ref = norm_ref(m.group(1))
            break

    m_ad2 = re.search(r"\bAD\s+2\s+(LF[A-Z]{2})\b", full_txt)
    if m_ad2:
        oaci = m_ad2.group(1)
    else:
        all_oaci = re.findall(r"\b(LF[A-Z]{2})\b", full_txt)
        oaci = Counter(all_oaci).most_common(1)[0][0] if all_oaci else ""

    chart_hint = ""
    if m_ad2:
        m_chart = re.search(r"\bAD\s+2\s+LF[A-Z]{2}\s+([^\n©]+)", full_txt)
        if m_chart:
            chart_hint = norm_ref(f"AD 2 {oaci} {m_chart.group(1)}")

    m_tag = re.search(r"~~~eaip-amdt~~~(A-\d{4}-\d{2})", full_txt)
    page_tag = m_tag.group(1) if m_tag else ""
    return aip_ref, chart_hint, oaci, page_tag, full_txt


def detect_markers(page):
    markers = []
    pw, ph = page.rect.width, page.rect.height

    for b in page.get_text("dict")["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            for s in line["spans"]:
                txt = s["text"]
                if "←" in txt or "→" in txt or (
                    "Symbol" in s["font"] and any(ord(c) in (0x2190, 0x2192, 0xF0AC, 0xF0AE) for c in txt)
                ):
                    markers.append({"rect": pymupdf.Rect(s["bbox"]), "kind": "flèche ←"})

    for d in page.get_drawings():
        r = d["rect"]
        in_margin = (r.x0 <= 65) or (290 <= r.x0 <= 322) or (r.x0 >= pw - 65)
        if not in_margin or r.height < 4.0 or r.height > ph * 0.90:
            continue
        fill, stroke = d.get("fill"), d.get("color")
        is_dark_fill = fill is not None and len(fill) >= 3 and max(fill[:3]) < 0.35
        is_dark_stroke = stroke is not None and len(stroke) >= 3 and max(stroke[:3]) < 0.35
        if (0.8 <= r.width <= 3.8 and is_dark_fill) or (
            r.width <= 1.2 and (d.get("width") or 0) >= 1.0 and is_dark_stroke
        ):
            markers.append({"rect": r, "kind": "barre"})

    return markers


def get_table_grid(page):
    h_ys, v_xs = [], []
    for d in page.get_drawings():
        r = d["rect"]
        if r.height <= 1.5 and r.width >= 90 and 45 < r.y0 < page.rect.height - 35:
            h_ys.append(round((r.y0 + r.y1) / 2, 1))
        elif r.width <= 0.7 and r.height >= 12 and r.x0 > 52:
            v_xs.append(round((r.x0 + r.x1) / 2, 1))

    def cluster(vals, tol=3.0):
        out = []
        for v in sorted(vals):
            if not out or abs(v - out[-1]) > tol:
                out.append(v)
        return out

    return cluster(h_ys), cluster(v_xs)


def extract_table_blocks(page, markers, h_rules, v_rules):
    spans = []
    for b in page.get_text("dict", sort=True)["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            txt = clean_str("".join(s["text"] for s in line["spans"])).strip()
            if txt and 45 < line["bbox"][1] < page.rect.height - 35:
                spans.append((pymupdf.Rect(line["bbox"]), txt))

    row_intervals = {}
    for m in markers:
        mr = m["rect"]
        above = [y for y in h_rules if y <= mr.y0 + 3.0]
        below = [y for y in h_rules if y >= mr.y1 - 3.0]
        if above and below and (below[0] - above[-1]) <= 260:
            ry0, ry1 = above[-1], below[0]
        else:
            ry0, ry1 = mr.y0 - 3, mr.y1 + 3
        row_intervals.setdefault((round(ry0, 1), round(ry1, 1)), set()).add(m["kind"])

    formatted_rows = []
    for (ry0, ry1), kinds in sorted(row_intervals.items()):
        row_spans = [(r, t) for r, t in spans if r.y1 > ry0 + 1 and r.y0 < ry1 - 1 and t not in {"←", "→"}]
        if not row_spans:
            continue

        if len(v_rules) >= 2:
            cols = defaultdict(list)
            for r, t in row_spans:
                cols[bisect_right(v_rules, (r.x0 + r.x1) / 2)].append((r.y0, r.x0, t))
            cells = [" ".join(t for _, _, t in sorted(cols[idx])) for idx in sorted(cols)]
            row_text = " | ".join(c for c in cells if c)
            nb_lines = max(len(v) for v in cols.values())
        else:
            row_spans.sort(key=lambda x: (round(x[0].y0 / 3), x[0].x0))
            row_text = " ".join(t for _, t in row_spans)
            nb_lines = len(row_spans)

        box = pymupdf.Rect(55, ry0, page.rect.width - 30, ry1)
        formatted_rows.append({"ry0": ry0, "ry1": ry1, "kinds": kinds, "text": row_text, "nb_lines": nb_lines, "bbox": box})

    blocks = []
    for row in formatted_rows:
        if (
            blocks
            and row["nb_lines"] <= 2
            and blocks[-1]["last_nb_lines"] <= 2
            and (row["ry0"] - blocks[-1]["ry1"]) <= 6.0
            and len(blocks[-1]["rows"]) < 20
        ):
            blocks[-1]["rows"].append(row["text"])
            blocks[-1]["kinds"] |= row["kinds"]
            blocks[-1]["ry1"] = row["ry1"]
            blocks[-1]["bbox"].include_rect(row["bbox"])
        else:
            blocks.append({
                "rows": [row["text"]], "kinds": set(row["kinds"]),
                "ry1": row["ry1"], "last_nb_lines": row["nb_lines"], "bbox": pymupdf.Rect(row["bbox"]),
            })

    return [
        {"motif": " + ".join(sorted(b["kinds"])), "texte": "\n".join(b["rows"]), "bbox": [round(x, 1) for x in b["bbox"]]}
        for b in blocks
    ]


def extract_prose_blocks(page, markers):
    lines = []
    for b in page.get_text("dict", sort=True)["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            spans = [s for s in line["spans"] if s["text"].strip() and s["text"].strip() not in {"←", "→"}]
            if not spans:
                continue
            y0 = line["bbox"][1]
            if y0 < 45 or y0 > page.rect.height - 35:
                continue
            txt = clean_str("".join(s["text"] for s in spans)).strip()
            if not txt:
                continue
            is_bold = any("Bold" in s["font"] or (s["flags"] & 16) for s in spans)
            lines.append({"bbox": pymupdf.Rect(line["bbox"]), "text": txt, "bold": is_bold})

    bands = []
    for m in sorted(markers, key=lambda x: (0 if x["rect"].x0 < 290 else 1, x["rect"].y0)):
        mr = m["rect"]
        col_side = "FR" if mr.x0 < 290 else "EN"
        pad = 14.0 if "flèche" in m["kind"] else 3.0
        y0, y1 = mr.y0 - pad, mr.y1 + pad
        if bands and bands[-1]["side"] == col_side and y0 <= bands[-1]["y1"] + 8.0:
            bands[-1]["y1"] = max(bands[-1]["y1"], y1)
            bands[-1]["kinds"].add(m["kind"])
            bands[-1]["m_rect"].include_rect(mr)
        else:
            bands.append({"side": col_side, "y0": y0, "y1": y1, "kinds": {m["kind"]}, "m_rect": pymupdf.Rect(mr)})

    fr_bands = [b for b in bands if b["side"] == "FR"]
    filtered = list(fr_bands)
    for b in bands:
        if b["side"] == "EN" and not any(min(b["y1"], fb["y1"]) - max(b["y0"], fb["y0"]) > 4.0 for fb in fr_bands):
            filtered.append(b)
    filtered.sort(key=lambda b: b["y0"])

    blocks = []
    for band in filtered:
        col_lines = [ln for ln in lines if (ln["bbox"].x0 < 305 if band["side"] == "FR" else ln["bbox"].x0 >= 305)]
        hit = [ln for ln in col_lines if ln["bbox"].y1 >= band["y0"] and ln["bbox"].y0 <= band["y1"]]
        if not hit:
            hit = [ln for ln in lines if ln["bbox"].y1 >= band["y0"] and ln["bbox"].y0 <= band["y1"]]

        headings = [ln["text"] for ln in col_lines if ln["bold"] and ln["bbox"].y1 <= band["y0"]]
        heading_ctx = f"[{headings[-1]}] " if headings else ""
        lang_tag = "[EN seul] " if band["side"] == "EN" else ""

        if hit:
            box = pymupdf.Rect(hit[0]["bbox"])
            for ln in hit[1:]:
                box.include_rect(ln["bbox"])
            body = " ".join(ln["text"] for ln in hit)
        else:
            box = band["m_rect"]
            body = "(Élément supprimé à cet emplacement)"

        blocks.append({
            "motif": " + ".join(sorted(band["kinds"])),
            "texte": f"{lang_tag}{heading_ctx}{body}".strip(),
            "bbox": [round(x, 1) for x in box],
        })

    return blocks


# =============================================================================
# EXTRACTION COMPLÈTE -> DICTIONNAIRE DE SESSION JSON
# =============================================================================

def build_summaries(meta: dict, bulletin: list, charts: list, texts: list, total_pages: int) -> dict:
    ad_stats = defaultdict(lambda: {"new": 0, "mod": 0, "del": 0, "txt": 0})
    for r in charts:
        if r["oaci"]:
            if r["action"] == "Nouvelle":
                ad_stats[r["oaci"]]["new"] += 1
            elif r["action"] == "Supprimée (NIL)":
                ad_stats[r["oaci"]]["del"] += 1
            else:
                ad_stats[r["oaci"]]["mod"] += 1
    for r in texts:
        if r["oaci"] and r["importance"] != "Pagination":
            ad_stats[r["oaci"]]["txt"] += 1

    ad_summary = []
    for oaci in sorted(ad_stats):
        st = ad_stats[oaci]
        if st["new"] > 0 and st["del"] > 0:
            diag = "Refonte de procédures (créations + suppressions)"
        elif st["del"] > 0:
            diag = "Suppression(s) de carte(s)"
        elif st["new"] > 0:
            diag = "Nouvelle(s) carte(s)"
        elif st["mod"] > 0:
            diag = "Mise à jour de cartes"
        else:
            diag = "Texte AD 2 uniquement"
        ad_summary.append({"oaci": oaci, "name": meta["oaci_names"].get(oaci, ""), **st, "diag": diag})

    chap_stats = defaultdict(lambda: {"ins": 0, "del": 0, "chg": 0, "pag": 0})
    for e in bulletin:
        if e["ref"].startswith(("GEN 0.2", "GEN 0.4")):
            continue
        ch = "AD 2 (Cartes & Texte)" if e["ref"].startswith("AD 2") else get_chapter(e["ref"])
        chap_stats[ch]["del" if e["statut"] == "SUPPRESSION_PAGE" else "ins"] += 1
    for _ in charts:
        chap_stats["AD 2 (Cartes & Texte)"]["chg"] += 1
    for r in texts:
        ch = "AD 2 (Cartes & Texte)" if r["ref_aip"].startswith("AD 2") else r["chapitre"]
        chap_stats[ch]["pag" if r["importance"] == "Pagination" else "chg"] += 1

    chapter_summary = [{"chapitre": ch, **chap_stats[ch]} for ch in sorted(chap_stats)]
    ai_failed = sum(1 for r in texts if r.get("ai_status") in ("failed", "pending"))
    nb_pagin = sum(1 for r in texts if r["importance"] == "Pagination")

    return {
        "kpis": {
            "total_pages": total_pages,
            "charts_total": len(charts),
            "charts_important": sum(1 for r in charts if r["importance"] == "Important"),
            "texts_total": len(texts) - nb_pagin,
            "texts_important": sum(1 for r in texts if r["importance"] == "Important"),
            "pagination_pages": nb_pagin,
            "ai_failed": ai_failed,
        },
        "ad_summary": ad_summary,
        "chapter_summary": chapter_summary,
    }


def extract_airac_pdf(pdf_path: Path, session_id: str, on_progress: Callable[[int, str], None] | None = None) -> dict:
    def report(pct: int, msg: str):
        if on_progress:
            on_progress(pct, msg)

    doc = pymupdf.open(pdf_path)
    total_pages = len(doc)
    report(5, f"Lecture du bulletin ({total_pages} pages)...")
    meta, bulletin = parse_bulletin(doc)

    inserted_text_refs = {}
    bulletin_charts_by_oaci = defaultdict(list)
    charts, texts = [], []
    uid_c, uid_t = 0, 0

    for e in bulletin:
        if e["ref"].startswith(("GEN 0.2", "GEN 0.4")):
            continue
        if e["statut"] == "SUPPRESSION_PAGE":
            if e["is_chart"]:
                uid_c += 1
                short_name = re.sub(rf"^AD\s+2\s+{e['oaci']}\s*", "", e["ref"])
                nature, imp = classify_chart_change("Supprimée (NIL)", "", short_name)
                charts.append({
                    "uid": f"c{uid_c}", "oaci": e["oaci"], "ad_name": meta["oaci_names"].get(e["oaci"], ""),
                    "page_label": f"Bulletin p.{e['page_bulletin']}", "pdf_page_num": e["page_bulletin"],
                    "carte": short_name or e["ref"], "action": "Supprimée (NIL)",
                    "note_chg": "Carte retirée de l'AIP (mention NIL au bulletin)",
                    "nature": nature, "importance": imp, "bbox": None,
                    "sort_key": [e["oaci"], 0, e["page_bulletin"]],
                })
            else:
                uid_t += 1
                nature, imp = classify_text_section(e["ref"], has_markers=True, statut="SUPPRESSION_PAGE")
                texts.append({
                    "uid": f"t{uid_t}", "chapitre": get_chapter(e["ref"]), "ref_aip": e["ref"], "oaci": e["oaci"],
                    "page_label": f"Bulletin p.{e['page_bulletin']}", "pdf_page_num": e["page_bulletin"],
                    "action": "Supprimée (NIL)", "nature": nature,
                    "importance": "Important" if imp != "Routine" else "Routine",
                    "synthese_ia": f"Suppression définitive de la page {e['ref']} (NIL au bulletin).",
                    "extrait_brut": f"Page {e['ref']} retirée sans remplaçante.",
                    "ai_status": "skipped", "is_pagination": 0, "pno_sort": e["page_bulletin"], "bbox": None,
                })
        else:
            if e["is_chart"]:
                bulletin_charts_by_oaci[e["oaci"]].append({"ref": e["ref"], "statut": e["statut"], "used": False})
            else:
                inserted_text_refs[e["ref"]] = e["statut"]

    if meta["short_cycle"]:
        chg_re = re.compile(rf"AMDT\s+{re.escape(meta['short_cycle'])}\s*CHG\s*:\s*([^\n]+)", re.IGNORECASE)
    else:
        chg_re = re.compile(r"AMDT\s+\d+/\d+\s*CHG\s*:\s*([^\n]+)", re.IGNORECASE)

    start_pno = meta["bulletin_end_page"]
    span_pages = max(1, total_pages - start_pno)

    for pno in range(start_pno, total_pages):
        if (pno - start_pno) % 15 == 0:
            pct = 8 + int(32 * (pno - start_pno) / span_pages)
            report(pct, f"Analyse des pages du PDF ({pno + 1}/{total_pages})...")

        page = doc[pno]
        aip_ref, chart_hint, oaci, page_tag, full_txt = get_page_info(page)
        if not full_txt.strip() or aip_ref.startswith(("GEN 0.2", "GEN 0.4")):
            continue

        m_chg = chg_re.search(full_txt)
        has_current_tag = bool(meta["amdt_tag"] and page_tag == meta["amdt_tag"])
        footer_box = [20.0, round(page.rect.height - 90, 1), round(page.rect.width - 20, 1), round(page.rect.height - 10, 1)]

        # Cas 1 : Carte AD 2
        if oaci and (m_chg or (is_ad2_chart_ref(chart_hint) and has_current_tag)):
            candidates = [c for c in bulletin_charts_by_oaci.get(oaci, []) if not c["used"]]
            matched = None
            if candidates:
                up_txt = full_txt.upper()
                best_score, best_c = -1, candidates[0]
                for c in candidates:
                    toks = [t for t in c["ref"].split()[3:] if len(t) >= 2]
                    sc = sum(1 for t in toks if t in up_txt)
                    if sc > best_score:
                        best_score, best_c = sc, c
                matched = best_c
                matched["used"] = True

            official_ref = matched["ref"] if matched else (chart_hint or aip_ref or f"CARTE {oaci}")
            short_chart = re.sub(rf"^AD\s+2\s+{oaci}\s*", "", official_ref).strip() or official_ref
            statut_chart = matched["statut"] if matched else "MODIFICATION_PAGE"
            note = clean_chg_note(m_chg.group(0)) if m_chg else "Nouvelle carte (sans note CHG)"
            action = "Nouvelle" if (statut_chart == "NOUVELLE_PAGE" or re.search(r"1[èe]re\s+[ée]dition", note, re.I)) else "Modifiée"
            nature, imp = classify_chart_change(action, note, short_chart)

            uid_c += 1
            charts.append({
                "uid": f"c{uid_c}", "oaci": oaci, "ad_name": meta["oaci_names"].get(oaci, ""),
                "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1, "carte": short_chart,
                "action": action, "note_chg": note, "nature": nature, "importance": imp,
                "bbox": footer_box, "sort_key": [oaci, 1, pno + 1],
            })
            continue

        # Cas 2 : Carte ENR avec CHG
        if m_chg and not oaci:
            uid_t += 1
            note = clean_chg_note(m_chg.group(0))
            nature, imp = classify_text_section(aip_ref, has_markers=True, statut="MODIFICATION_PAGE")
            texts.append({
                "uid": f"t{uid_t}", "chapitre": get_chapter(aip_ref), "ref_aip": aip_ref or "CARTE ENR", "oaci": "",
                "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1, "action": "Carte (CHG)",
                "nature": nature, "importance": imp, "synthese_ia": f"Note CHG de la carte : {note}",
                "extrait_brut": m_chg.group(0).strip(), "ai_status": "skipped", "is_pagination": 0,
                "pno_sort": pno + 1, "bbox": footer_box,
            })
            continue

        in_bulletin = aip_ref in inserted_text_refs
        if not in_bulletin and not has_current_tag:
            continue

        statut_page = inserted_text_refs.get(aip_ref, "MODIFICATION_PAGE")
        markers = detect_markers(page)

        if markers:
            h_rules, v_rules = get_table_grid(page)
            blocks = extract_table_blocks(page, markers, h_rules, v_rules) if len(h_rules) >= 2 else extract_prose_blocks(page, markers)
            nature, imp = classify_text_section(aip_ref, has_markers=True, statut=statut_page)
            for b in blocks:
                uid_t += 1
                texts.append({
                    "uid": f"t{uid_t}", "chapitre": get_chapter(aip_ref), "ref_aip": aip_ref,
                    "oaci": oaci if aip_ref.startswith("AD 2") else "",
                    "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1,
                    "action": f"Modifié ({b['motif']})", "nature": nature, "importance": imp,
                    "synthese_ia": "", "extrait_brut": b["texte"], "ai_status": "pending",
                    "is_pagination": 0, "pno_sort": pno + 1, "bbox": b["bbox"],
                })
        else:
            uid_t += 1
            extrait = " ".join(ln.strip() for ln in full_txt.splitlines() if ln.strip() and "~~~eaip" not in ln and "AIP FRANCE" not in ln)[:500]
            nature, imp = classify_text_section(aip_ref, has_markers=False, statut=statut_page)
            is_new = statut_page == "NOUVELLE_PAGE"
            texts.append({
                "uid": f"t{uid_t}", "chapitre": get_chapter(aip_ref), "ref_aip": aip_ref,
                "oaci": oaci if aip_ref.startswith("AD 2") else "",
                "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1,
                "action": "Nouvelle page" if is_new else "Sans marqueur",
                "nature": nature, "importance": imp,
                "synthese_ia": "" if is_new else "Aucun marqueur détecté (réédition probable pour décalage de pagination).",
                "extrait_brut": extrait,
                "ai_status": "pending" if is_new else "skipped",
                "is_pagination": 0 if is_new else 1, "pno_sort": pno + 1,
                "bbox": [25.0, 45.0, round(page.rect.width - 25, 1), round(page.rect.height - 35, 1)] if is_new else None,
            })

    doc.close()
    charts.sort(key=lambda r: r["sort_key"])
    texts.sort(key=lambda r: (r["is_pagination"], r["pno_sort"]))

    session = {
        "session_id": session_id,
        "filename": pdf_path.name,
        "pdf_path": str(pdf_path),
        "total_pages": total_pages,
        "meta": meta,
        "bulletin": bulletin,
        "charts": charts,
        "texts": texts,
    }
    session.update(build_summaries(meta, bulletin, charts, texts, total_pages))
    report(42, f"Extraction PDF terminée : {len(charts)} cartes et {len(texts)} blocs texte.")
    return session


# =============================================================================
# SYNTHÈSE IA GEMINI (CACHE + RETRY AUTO SUR 503 / 429 / 404)
# =============================================================================

def read_gemini_api_key(project_dir: Path) -> str:
    env_file = project_dir / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("GEMINI_API_KEY="):
                key = line.split("=", 1)[1].strip().strip('"').strip("'")
                if key:
                    return key
    return os.environ.get("GEMINI_API_KEY", "").strip()


def list_candidate_models(client) -> list[str]:
    candidates = []
    try:
        for m in client.models.list():
            name = (m.name or "").removeprefix("models/")
            actions = getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or []
            if actions and "generateContent" not in actions:
                continue
            low = name.lower()
            if not low.startswith("gemini-"):
                continue
            if any(bad in low for bad in ("image", "tts", "audio", "live", "embedding", "robotics", "computer", "veo", "learnlm")):
                continue
            candidates.append(name)
    except Exception:
        pass

    if not candidates:
        return ["gemini-flash-latest", "gemini-2.5-flash-lite", "gemini-2.0-flash"]

    def score(name: str):
        low = name.lower()
        m_ver = re.search(r"gemini-(\d+)(?:\.(\d+))?", low)
        ver = (int(m_ver.group(1)), int(m_ver.group(2) or 0)) if m_ver else (0, 0)
        return (1 if "flash" in low else 0, 1 if "latest" in low else 0, ver, 0 if ("preview" in low or "exp" in low) else 1, 0 if "lite" in low else 1)

    candidates.sort(key=score, reverse=True)
    return candidates


def compact_extract(text: str, max_len: int = 1400) -> str:
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    return f"{clean[:750]} ... [coordonnées intermédiaires tronquées] ... {clean[-550:]}"


def row_cache_key(row: dict) -> str:
    return hashlib.sha256(f"{row['ref_aip']}|{row['action']}|{row['extrait_brut']}".encode("utf-8")).hexdigest()[:20]


def run_ai_enrichment(
    session: dict,
    project_dir: Path,
    on_progress: Callable[[int, str], None] | None = None,
    start_pct: int = 45,
) -> dict:
    def report(pct: int, msg: str):
        if on_progress:
            on_progress(pct, msg)

    targets = [r for r in session["texts"] if r.get("ai_status") in ("pending", "failed")]
    if not targets:
        report(100, "Tous les blocs sont déjà résumés.")
        return session

    api_key = read_gemini_api_key(project_dir)
    if not api_key:
        for r in targets:
            r["ai_status"] = "failed"
            r["synthese_ia"] = "[Clé API Gemini absente dans le fichier .env]"
        session.update(build_summaries(session["meta"], session["bulletin"], session["charts"], session["texts"], session["total_pages"]))
        report(100, "Clé API Gemini introuvable dans .env.")
        return session

    cache_path = project_dir / "cache_ia_airac.json"
    cache = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    todo = []
    for r in targets:
        ck = row_cache_key(r)
        if ck in cache:
            c = cache[ck]
            r["synthese_ia"] = c["synthese"]
            r["nature"] = c.get("nature") or r["nature"]
            if c.get("importance") in {"Important", "À vérifier", "Routine"}:
                r["importance"] = c["importance"]
            r["ai_status"] = "done"
        else:
            todo.append((ck, r))

    if not todo:
        session.update(build_summaries(session["meta"], session["bulletin"], session["charts"], session["texts"], session["total_pages"]))
        report(100, "Tous les résumés ont été récupérés depuis le cache local.")
        return session

    client = genai.Client(api_key=api_key)
    models_queue = list_candidate_models(client)
    model_idx = 0
    total_batches = (len(todo) + BATCH_SIZE - 1) // BATCH_SIZE

    for b_idx in range(total_batches):
        batch = todo[b_idx * BATCH_SIZE : (b_idx + 1) * BATCH_SIZE]
        pct = start_pct + int((98 - start_pct) * b_idx / max(1, total_batches))
        report(pct, f"Synthèse IA Gemini : lot {b_idx + 1}/{total_batches} ({models_queue[min(model_idx, len(models_queue)-1)]})...")

        payload = [
            {
                "id": local_id, "reference_aip": r["ref_aip"], "oaci": r["oaci"],
                "marqueur": r["action"], "extrait": compact_extract(r["extrait_brut"]),
            }
            for local_id, (_, r) in enumerate(batch, start=1)
        ]
        prompt = (
            "Voici un lot de blocs modifiés extraits du PDF de l'amendement AIRAC. "
            "Produis un résumé opérationnel pour chaque 'id' :\n"
            + json.dumps(payload, ensure_ascii=False, indent=2)
        )

        success = False
        transient_tries = 0
        local_model_idx = model_idx

        while transient_tries < 4 and local_model_idx < len(models_queue):
            current_model = models_queue[local_model_idx]
            try:
                t0 = time.time()
                resp = client.models.generate_content(
                    model=current_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_PROMPT,
                        temperature=0.1,
                        response_mime_type="application/json",
                        response_schema=list[BlockAISummary],
                    ),
                )
                items = json.loads(resp.text or "[]")
                by_id = {item["id"]: item for item in items if isinstance(item, dict) and "id" in item}

                for local_id, (ck, r) in enumerate(batch, start=1):
                    res = by_id.get(local_id)
                    if res and res.get("synthese", "").strip():
                        r["synthese_ia"] = res["synthese"].strip()
                        if res.get("nature", "").strip():
                            r["nature"] = res["nature"].strip()
                        if res.get("importance", "").strip() in {"Important", "À vérifier", "Routine"}:
                            r["importance"] = res["importance"].strip()
                        r["ai_status"] = "done"
                        cache[ck] = {"synthese": r["synthese_ia"], "nature": r["nature"], "importance": r["importance"]}
                    else:
                        r["ai_status"] = "failed"
                        if not r["synthese_ia"]:
                            r["synthese_ia"] = "[Échec partiel IA — clique sur 'Relancer l'IA']"

                cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
                success = True
                elapsed = time.time() - t0
                if b_idx + 1 < total_batches and elapsed < 5.5:
                    time.sleep(5.5 - elapsed)
                break

            except Exception as err:
                msg = str(err)
                low = msg.lower()
                if "404" in msg or "not_found" in low or "no longer available" in low:
                    local_model_idx += 1
                    model_idx = local_model_idx
                    continue
                elif "503" in msg or "unavailable" in low or "overloaded" in low or "500" in msg:
                    transient_tries += 1
                    wait_s = 6 * transient_tries
                    report(pct, f"Surcharge temporaire (503) sur {current_model} — réessai {transient_tries}/3 dans {wait_s}s...")
                    time.sleep(wait_s)
                    # Après 2 échecs 503 sur le même modèle, tente le modèle de secours suivant s'il existe
                    if transient_tries >= 2 and local_model_idx + 1 < len(models_queue):
                        local_model_idx += 1
                elif "429" in msg or "resource_exhausted" in low or "quota" in low:
                    transient_tries += 1
                    wait_s = 20 * transient_tries
                    report(pct, f"Pause quota gratuit Gemini ({wait_s}s) avant reprise du lot {b_idx + 1}...")
                    time.sleep(wait_s)
                else:
                    report(pct, f"Erreur sur le lot {b_idx + 1} : {msg[:100]}")
                    break

        if not success:
            for _, r in batch:
                r["ai_status"] = "failed"
                r["synthese_ia"] = "[Échec temporaire IA (ex: 503) — utilise le bouton 'Relancer l'IA']"

    session.update(build_summaries(session["meta"], session["bulletin"], session["charts"], session["texts"], session["total_pages"]))
    failed_left = session["kpis"]["ai_failed"]
    if failed_left:
        report(100, f"Terminé avec {failed_left} bloc(s) en échec IA (relançables en 1 clic).")
    else:
        report(100, "Analyse et synthèse IA terminées avec succès !")
    return session


# =============================================================================
# RENDU PNG D'UNE PAGE PDF AVEC ENCADREMENT DE LA ZONE SÉLECTIONNÉE
# =============================================================================

def render_page_png(pdf_path: Path, page_num: int, highlight_box: list[float] | None = None, dpi: int = 155) -> bytes:
    with pymupdf.open(pdf_path) as doc:
        idx = max(0, min(page_num - 1, len(doc) - 1))
        page = doc[idx]
        if highlight_box and len(highlight_box) == 4:
            rect = pymupdf.Rect(highlight_box)
            rect = pymupdf.Rect(rect.x0 - 4, rect.y0 - 4, rect.x1 + 4, rect.y1 + 4)
            shape = page.new_shape()
            shape.draw_rect(rect)
            shape.finish(color=(0.88, 0.0, 0.45), fill=(0.95, 0.1, 0.55), fill_opacity=0.10, width=2.2)
            shape.commit()
        pix = page.get_pixmap(dpi=dpi)
        return pix.tobytes("png")