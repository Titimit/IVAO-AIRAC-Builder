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
EAIP_NOISE_RE = re.compile(r"~~~(?:LEFT|RIGHT|END)~~~")
BATCH_SIZE = 35


# =============================================================================
# FICHIERS DE PARAMÉTRAGE UTILISATEUR (éditables sans toucher au code)
# =============================================================================

DEFAULT_MILITARY_OACI = """# Liste des aérodromes militaires gérés par le département SO (un code OACI par ligne).
# Tu peux ajouter, supprimer ou commenter (avec #) n'importe quel terrain puis relancer une analyse.

# COMALAT
LFBY
LFQE
LFMC
LFQP

# ALAVIA (vérifie si LFTH / LFRH sont gérés par ATC Ops ou SO chez IVAO France)
LFTF
LFTH
LFRJ
LFRL
LFRH

# EMAAE
LFOA
LFBC
LFBG
LFOE
LFMI
LFSX
LFBM
LFSO
LFMO
LFOJ
LFDN
LFSI
LFMY
LFKS
LFPV
"""

DEFAULT_EXCLUDED_CHAPTERS = """# Chapitres AIP écartés automatiquement par défaut (envoyés dans l'onglet 6. Écartés / Supprimés).
# Format : PREFIXE | Raison affichée (la raison après '|' est optionnelle).
# Exemple : écrire 'GEN 3' exclut GEN 3.1, GEN 3.2, GEN 3.3, GEN 3.4, etc.
# Ajoute un '#' devant une ligne pour la désactiver.

GEN 3 | Services / Administratif (GEN 3)
ENR 5.4 | Obstacles (ENR 5.4)
ENR 5.5 | Parachutage / Voltige / Activités (ENR 5.5)
ENR 5.6 | Faune / Rapaces (ENR 5.6)
AD 3 | Héliports (AD 3)

# --- Exemples optionnels (décommente en retirant le '#' si tu n'en as pas besoin) ---
# GEN 1 | Règlements / Adresses (GEN 1)
# ENR 1.10 | Planification des vols (ENR 1.10)
# ENR 1.11 | Adressage des plans de vol (ENR 1.11)
"""


def load_military_oaci(project_dir: Path) -> set[str]:
    """Lit aerodromes_militaires.txt (et le crée avec la liste par défaut s'il n'existe pas)."""
    cfg = project_dir / "aerodromes_militaires.txt"
    if not cfg.exists():
        cfg.write_text(DEFAULT_MILITARY_OACI, encoding="utf-8")
    codes = set()
    for line in cfg.read_text(encoding="utf-8").splitlines():
        clean = line.split("#", 1)[0].strip().upper()
        for m in re.findall(r"\b(LF[A-Z]{2})\b", clean):
            codes.add(m)
    return codes


def load_excluded_chapters(project_dir: Path) -> list[tuple[str, str]]:
    """Lit chapitres_exclus.txt (et le crée avec les règles par défaut s'il n'existe pas)."""
    cfg = project_dir / "chapitres_exclus.txt"
    if not cfg.exists():
        cfg.write_text(DEFAULT_EXCLUDED_CHAPTERS, encoding="utf-8")
    rules = []
    for line in cfg.read_text(encoding="utf-8").splitlines():
        clean = line.split("#", 1)[0].strip()
        if not clean:
            continue
        if "|" in clean:
            prefix, reason = [p.strip() for p in clean.split("|", 1)]
        else:
            prefix, reason = clean, f"Chapitre exclu ({clean.upper()})"
        norm_p = norm_ref(prefix)
        if norm_p:
            rules.append((norm_p, reason or f"Chapitre exclu ({norm_p})"))
    return rules


def matches_chapter_prefix(ref: str, prefix: str) -> bool:
    """Vérifie si une référence AIP appartient au chapitre donné (ex: 'GEN 3' matche 'GEN 3.3-1' mais pas 'GEN 30')."""
    if not prefix:
        return False
    if ref == prefix:
        return True
    return ref.startswith(prefix) and len(ref) > len(prefix) and ref[len(prefix)] in (".", "-", " ")


class BlockAISummary(BaseModel):
    id: int
    synthese: str
    nature: str
    importance: str  # "Important", "À vérifier" ou "Routine"


SYSTEM_PROMPT = """Tu es un expert en information aéronautique française (SIA / AIP France) et opérations ATC pour le réseau IVAO France (mise à jour des fichiers secteurs du logiciel radar Aurora).

On te fournit une liste de blocs extraits d'un amendement AIRAC du SIA (pages GEN, ENR, AD 2 texte ou tableaux DATA).
Un amendement AIP montre le NOUVEL état en vigueur, ou signale un ajout avec 'Ajout (→)' et une suppression avec 'Suppression (←)'.

Règles impératives pour chaque bloc :
1. 'synthese' (en français, 1 à 2 phrases très courtes, orientées action comme un relevé ATC) :
   - Style attendu : "Ajout FIXs MP004, MP005, MP006 (RNAV, SID/STAR)", "Suppression repère entre BAMGO et KELAM", "SIV NICE partie 1 : fréquence NICE INFO 120.855 / 125.580 (SFC–FL115)", "Zone LF R 201 : limites verticales SFC–FL065 (coordonnées présentes)".
   - Indique les valeurs clés visibles à vérifier dans Aurora : fréquences, indicatifs radio, limites verticales, identifiants de points/routes/NAVAID ou codes OACI.
   - S'il y a une longue liste de coordonnées GPS, ne les recopie pas : mentionne "(coordonnées présentes)".
   - NE DEVINE JAMAIS l'ancienne valeur remplacée et n'invente aucune donnée absente de l'extrait.
2. 'nature' (catégorie courte) :
   Exemples : "FIX / Repère", "VOR / NDB", "Route ATS / Airway", "Zone P / R / D", "Espace ATS / Fréquence", "Données aérodrome", "Tableau DATA", "Administratif / Éditorial".
3. 'importance' (impact pour le contrôle ATC / Aurora sur IVAO) :
   - "Important" : fréquences, indicatifs, création/suppression/limites d'espaces (FIR, UIR, TMA, CTR, SIV) ou zones P/R/D, points de report (FIXs), routes ATS, NAVAID, pistes ou procédures d'aérodrome.
   - "Routine" : purement administratif (adresses, téléphones, mails, dépôt plans de vol BRIA/SOFIA, changement de nom d'organisme ex: EMAAE, simple mise en forme).
   - "À vérifier" : cas intermédiaire ou ambigu.
"""


# =============================================================================
# DÉCODEUR DES POLICES CARTOGRAPHIQUES SIA (/Differences /MT<code_unicode>)
# =============================================================================

FALLBACK_GLYPHS = {
    "space": " ", "copyright": "©", "eacute": "é", "egrave": "è", "ecircumflex": "ê",
    "agrave": "à", "ccedilla": "ç", "slash": "/", "colon": ":", "comma": ",",
    "period": ".", "hyphen": "-", "parenleft": "(", "parenright": ")", "degree": "°",
}


def parse_mt_encoding(doc, font_xref: int) -> dict[int, str] | None:
    """Extrait la table {code_caractère: lettre_unicode} des polices SIA (/MT<num>)."""
    obj = doc.xref_object(font_xref)
    m_enc = re.search(r"/Encoding\s+(\d+)\s+0\s+R", obj)
    enc_obj = doc.xref_object(int(m_enc.group(1))) if m_enc else obj
    m_diff = re.search(r"/Differences\s*\[(.*?)\]", enc_obj, re.S)
    if not m_diff:
        return None

    mapping = {}
    code = 0
    has_mt = False
    for tok in m_diff.group(1).split():
        if tok.startswith("/"):
            gname = tok[1:]
            m_mt = re.match(r"^MT(\d+)$", gname)
            if m_mt:
                val = int(m_mt.group(1))
                if 0 < val <= 0x10FFFF:
                    mapping[code] = chr(val)
                    has_mt = True
            elif gname in FALLBACK_GLYPHS:
                mapping[code] = FALLBACK_GLYPHS[gname]
            code += 1
        else:
            try:
                code = int(tok)
            except ValueError:
                pass
    return mapping if has_mt else None


def get_page_mt_maps(doc, page, mt_cache: dict) -> list[dict]:
    """Liste les polices /MT utilisées sur la page avec leur style (gras/italique)."""
    entries = []
    for f in page.get_fonts(full=True):
        xref, basefont = f[0], f[3]
        if xref not in mt_cache:
            mt_cache[xref] = parse_mt_encoding(doc, xref)
        mp = mt_cache[xref]
        if mp:
            short = basefont.split("+", 1)[-1]
            low = short.lower()
            entries.append({
                "base": basefont,
                "short": short,
                "bold": "bold" in low,
                "italic": ("obl" in low) or ("ital" in low),
                "map": mp,
            })
    return entries


def decode_span_text(text: str, font_name: str, flags: int, font_entries: list[dict]) -> str:
    if not font_entries or not text:
        return text

    exact = [e for e in font_entries if e["short"] == font_name or e["base"] == font_name]
    if len(exact) == 1:
        mp = exact[0]["map"]
        return "".join(mp.get(ord(c), c) for c in text)

    short_q = font_name.split("+", 1)[-1]
    cands = [e for e in font_entries if e["short"].startswith(short_q)] or font_entries

    is_bold = bool(flags & 16)
    is_italic = bool(flags & 2)
    style_match = [e for e in cands if e["bold"] == is_bold and e["italic"] == is_italic]
    if len(style_match) == 1:
        mp = style_match[0]["map"]
        return "".join(mp.get(ord(c), c) for c in text)

    pool = style_match or cands

    def score_entry(e):
        mp = e["map"]
        covered = sum(1 for c in text if ord(c) in mp)
        decoded = "".join(mp.get(ord(c), c) for c in text)
        readable = sum(1 for ch in decoded if ch.isalnum() or ch in " .,:/-()°'©")
        return (covered, readable)

    best = max(pool, key=score_entry)["map"]
    return "".join(best.get(ord(c), c) for c in text)


def extract_zone_lines(page, font_entries: list[dict], clip=None) -> list[tuple[str, list[float]]]:
    """Extrait les lignes visuelles (texte décodé + bbox) d'une page ou zone."""
    raw_spans = []
    for b in page.get_text("dict", clip=clip)["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            for s in line["spans"]:
                txt = decode_span_text(s["text"], s["font"], s.get("flags", 0), font_entries)
                txt = ILLEGAL_CTRL_RE.sub(" ", txt)
                if txt.strip():
                    x0, y0, x1, y1 = s["bbox"]
                    raw_spans.append((y0, x0, x1, y1, txt))

    if not raw_spans:
        return []

    raw_spans.sort(key=lambda t: (t[0], t[1]))
    grouped = []
    for y0, x0, x1, y1, txt in raw_spans:
        if not grouped or abs(y0 - grouped[-1]["y"]) > 3.8:
            grouped.append({"y": y0, "spans": [(x0, x1, y0, y1, txt)]})
        else:
            grouped[-1]["spans"].append((x0, x1, y0, y1, txt))

    out = []
    for row in grouped:
        spans = sorted(row["spans"], key=lambda t: t[0])
        parts = []
        prev_x1 = None
        rx0, ry0, rx1, ry1 = spans[0][0], spans[0][2], spans[0][1], spans[0][3]
        for x0, x1, y0, y1, txt in spans:
            if prev_x1 is not None and (x0 - prev_x1) > 1.5 and parts and not parts[-1].endswith(" ") and not txt.startswith(" "):
                parts.append(" ")
            parts.append(txt)
            prev_x1 = x1
            rx0, ry0, rx1, ry1 = min(rx0, x0), min(ry0, y0), max(rx1, x1), max(ry1, y1)
        line_str = " ".join("".join(parts).split()).strip()
        if line_str:
            out.append((line_str, [round(rx0, 1), round(ry0, 1), round(rx1, 1), round(ry1, 1)]))
    return out


# =============================================================================
# UTILITAIRES MÉTIER ATC / AURORA
# =============================================================================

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


CHART_KEYWORDS_RE = re.compile(
    r"\b(DATA|IAC|SID|STAR|ADC|APDC|GMC|COM|VAC|PATC|AOC|VFR|RWY\d*|ILS|LOC|RNP|VOR|NDB|ARR|DEP|INI|HLDG|ATZ|RMZ|INSTR|MVL|VPT|TMA|CTR|SIV)\b",
    re.I,
)


def is_ad2_chart_ref(ref: str) -> bool:
    r = norm_ref(ref)
    m = re.match(r"^AD\s+2\s+LF[A-Z]{2}\s+(.+)$", r)
    if not m:
        return False
    tail = m.group(1)
    if tail.startswith((".", "-")):
        return False
    return bool(CHART_KEYWORDS_RE.search(tail))


def clean_chg_note(raw_chg: str) -> str:
    s = clean_str(raw_chg)
    s = re.sub(r"^.*?AMDT\s+\d+/\d+\s*CHG\s*:\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*(?:\||©|SIA\s*$|DIA\s*$).*$", "", s)
    return " ".join(s.split()).strip().rstrip(".")


ROUTINE_CHG_WORDS = {
    "var", "variation magnétique", "variation magnetique",
    "magnetic variation", "déclinaison magnétique", "declinaison magnetique",
    "normalisation", "standardization", "standardisation",
}

NON_FREQ_SAFETY_RE = re.compile(
    r"\b(sid|star|hldg|msa|qfu|poste|postes|prkg|parking|zone|piste|rwy|suppr|ajout|créat|creat|renomm|édition|edition|mnm|och|oca|tkof|twy|orientation|orientations|vpt|ina|fna|sdf|obstacle|clôture|balisage|diffusomètre)\b",
    re.I,
)


def classify_chg_redundancy(note: str) -> str | None:
    """
    Vérifie si une note CHG ne contient QUE du routine (VAR/normalisation)
    et/ou un simple report de fréquence (sans aucun autre changement).
    Retourne 'var_norm', 'freq_report' ou None.
    """
    if not note or not note.strip():
        return None
    clauses = [
        c.strip(" .:;()[]-")
        for c in re.split(r"[,;+]|\bet\b|\band\b", note, flags=re.I)
        if c.strip(" .:;()[]-")
    ]
    if not clauses:
        return None

    has_freq = False
    for clause in clauses:
        sub_tokens = [t.strip(" .:;()[]-").lower() for t in clause.split("/") if t.strip(" .:;()[]-")]
        if sub_tokens and all(t in ROUTINE_CHG_WORDS for t in sub_tokens):
            continue
        if re.match(r"^(?:freq(?:uenc(?:e|es|y|ies))?|fr[ée]quences?)\b", clause, re.I) and not NON_FREQ_SAFETY_RE.search(clause):
            has_freq = True
            continue
        return None

    return "freq_report" if has_freq else "var_norm"


def is_only_var_or_norm(note: str) -> bool:
    return classify_chg_redundancy(note) == "var_norm"


def get_enroute_category(ref: str) -> str:
    r = norm_ref(ref)
    if r.startswith("ENR 4.4"):
        return "FIXs"
    if r.startswith(("GEN 2.5", "ENR 4.1")):
        return "VOR / NDB"
    if r.startswith(("ENR 3.1", "ENR 3.2", "ENR 3.3", "ENR 3.")):
        return "Airways"
    if r.startswith(("ENR 5.1", "ENR 5.2", "ENR 5.3")):
        return "Zones P / R / D"
    if r.startswith(("ENR 2.1", "ENR 2.2")):
        return "Espaces ATS"
    return "Autres"


def get_auto_exclude_reason(
    ref: str,
    scope: str,
    ad_name: str = "",
    note_chg: str = "",
    text_sample: str = "",
    is_pagination: bool = False,
    excluded_chapters: list[tuple[str, str]] | None = None,
) -> str | None:
    r = norm_ref(ref)
    if is_pagination:
        return "Décalage de pagination (sans marqueur)"
    for prefix, reason in (excluded_chapters or []):
        if matches_chapter_prefix(r, prefix):
            return reason
    if re.search(r"H[EÉ]LIPORT|H[EÉ]LISTATION|H[EÉ]LISURFACE", f"{r} {ad_name} {text_sample[:250]}", re.I):
        return "Héliport / Hélistation"
    if scope in ("airport", "military") and note_chg:
        redundancy = classify_chg_redundancy(note_chg)
        if redundancy == "var_norm":
            return "VAR / Normalisation uniquement"
        if redundancy == "freq_report" and not re.search(r"\bCOM\b", r):
            return "Fréquence sur carte (déjà dans AD 2.18 / COM)"
    return None


def classify_chart_change(action: str, note: str, chart_name: str) -> tuple[str, str]:
    if action == "Supprimée (NIL)":
        return "Suppression de carte / procédure", "Important"
    if action == "Nouvelle" or re.search(r"1[èe]re\s+[ée]dition|1st\s+edition", note, re.I):
        return "Nouvelle carte / procédure", "Important"
    if is_only_var_or_norm(note):
        return "Routine (VAR / normalisation)", "Routine"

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
        return "Pagination probable", "Pagination"

    rules = [
        (("GEN 2.5", "ENR 4.1"), "VOR / NDB (NAVAID)", "Important"),
        (("ENR 4.4",), "FIX / Point de report", "Important"),
        (("ENR 2.1", "ENR 2.2"), "Espace ATS / Fréquence", "Important"),
        (("ENR 3.1", "ENR 3.2", "ENR 3.3"), "Route ATS / Airway", "Important"),
        (("ENR 5.1", "ENR 5.2", "ENR 5.3"), "Zone P / R / D", "Important"),
        (("ENR 5.5",), "Parachutage / Voltige", "Routine"),
        (("AD 2",), "Données aérodrome (AD 2)", "Important"),
        (("GEN 3.3", "GEN 3.4"), "Services ATS / Télécoms", "Routine"),
        (("AD 1.3", "AD 1.6", "AD 1.7"), "Index / Statut aérodromes", "À vérifier"),
        (("ENR 5.7",), "Zones diverses (ENR 5.7)", "À vérifier"),
        (("ENR 5.4",), "Obstacles", "Routine"),
        (("ENR 5.6",), "Zones faune / rapaces", "Routine"),
        (("GEN 1.", "GEN 2.1", "GEN 2.4", "GEN 3.", "GEN 4.",
          "ENR 1.1", "ENR 1.9", "ENR 1.10", "ENR 1.11", "AD 1.1", "AD 1.2"), "Administratif / Procédures", "Routine"),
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

TEXT_PAGE_REF_RE = re.compile(
    r"\b((?:GEN|ENR)\s+\d+\.\d+\s*-\s*\d+|AD\s+2\s+LF[A-Z]{2}\s*-\s*\d+|AD\s+\d+(?:\.\d+)?\s*-\s*\d+)\b"
)
AD2_CHART_REF_RE = re.compile(r"\b(AD\s+2\s+LF[A-Z]{2}\s+[^\n©]+)")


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
        top_band = EAIP_NOISE_RE.sub("", page.get_text("text", clip=pymupdf.Rect(0, 0, page.rect.width, 45)))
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
                if ins_ref and not sup_ref and not re.match(r"^(GEN|ENR|AD)\b", ins_ref, re.I) and not CHART_KEYWORDS_RE.search(ins_ref):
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


def get_page_info(doc, page, mt_cache: dict):
    rect = page.rect
    font_entries = get_page_mt_maps(doc, page, mt_cache)
    top_clip = pymupdf.Rect(0, 0, rect.width, 75)
    bot_clip = pymupdf.Rect(0, rect.height - 95, rect.width, rect.height)

    if font_entries:
        top_lines = extract_zone_lines(page, font_entries, clip=top_clip)
        bot_lines = extract_zone_lines(page, font_entries, clip=bot_clip)
        top_txt = "\n".join(t for t, _ in top_lines)
        bot_txt = "\n".join(t for t, _ in bot_lines)
        full_txt = f"{top_txt}\n{bot_txt}".strip()
    else:
        bot_lines = extract_zone_lines(page, [], clip=bot_clip)
        top_txt = clean_str(page.get_text("text", clip=top_clip))
        bot_txt = clean_str(page.get_text("text", clip=bot_clip))
        full_txt = clean_str(page.get_text("text"))

    m_tag = re.search(r"~~~eaip-amdt~~~(A-\d{4}-\d{2})", full_txt)
    page_tag = m_tag.group(1) if m_tag else ""

    # Retire les balises invisibles SIA ('~~~LEFT~~~ENR 5.5~~~END~~~-6' -> 'ENR 5.5-6')
    top_txt = EAIP_NOISE_RE.sub("", top_txt)
    bot_txt = EAIP_NOISE_RE.sub("", bot_txt)
    full_txt = EAIP_NOISE_RE.sub("", full_txt)

    text_ref = ""
    for zone in (top_txt, bot_txt):
        m = TEXT_PAGE_REF_RE.search(zone)
        if m:
            text_ref = norm_ref(m.group(1))
            break

    chart_ref = ""
    for zone in (top_txt, bot_txt, full_txt):
        for m in AD2_CHART_REF_RE.finditer(zone):
            cand = norm_ref(m.group(1))
            if is_ad2_chart_ref(cand):
                chart_ref = cand
                break
        if chart_ref:
            break

    has_ad2_subsection = (not font_entries) and bool(re.search(r"\bAD\s+2\s+LF[A-Z]{2}\.\d+\b", full_txt))
    is_ad2_text_page = bool((text_ref and text_ref.startswith("AD 2")) or (has_ad2_subsection and not chart_ref))

    oaci = ""
    for zone in (text_ref, chart_ref, top_txt, bot_txt, full_txt):
        m_ad2 = re.search(r"\bAD\s+2\s+(LF[A-Z]{2})\b", zone)
        if m_ad2:
            oaci = m_ad2.group(1)
            break
    if not oaci:
        all_oaci = re.findall(r"\b(LF[A-Z]{2})\b", f"{top_txt} {bot_txt} {full_txt}")
        oaci = Counter(all_oaci).most_common(1)[0][0] if all_oaci else ""

    aip_ref = text_ref or chart_ref
    if not aip_ref and is_ad2_text_page and oaci:
        aip_ref = f"AD 2 {oaci}"

    return {
        "aip_ref": aip_ref,
        "text_ref": text_ref,
        "chart_ref": chart_ref,
        "is_ad2_text_page": is_ad2_text_page,
        "oaci": oaci,
        "page_tag": page_tag,
        "full_txt": full_txt,
        "bot_lines": bot_lines,
        "has_mt_fonts": bool(font_entries),
        "page_h": round(rect.height, 1),
    }


def detect_markers(page):
    markers = []
    pw, ph = page.rect.width, page.rect.height

    for b in page.get_text("dict")["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            for s in line["spans"]:
                txt = s["text"]
                has_right = "→" in txt or ("Symbol" in s["font"] and any(ord(c) in (0x2192, 0xF0AE) for c in txt))
                has_left = "←" in txt or ("Symbol" in s["font"] and any(ord(c) in (0x2190, 0xF0AC) for c in txt))
                if has_right:
                    markers.append({"rect": pymupdf.Rect(s["bbox"]), "kind": "Ajout (→)"})
                if has_left:
                    markers.append({"rect": pymupdf.Rect(s["bbox"]), "kind": "Suppression (←)"})

    for d in page.get_drawings():
        r = d["rect"]
        in_margin = (r.x0 <= 68) or (290 <= r.x0 <= 322) or (r.x0 >= pw - 65)
        if not in_margin or r.height < 4.0 or r.height > ph * 0.90:
            continue
        fill, stroke = d.get("fill"), d.get("color")
        is_dark_fill = fill is not None and len(fill) >= 3 and max(fill[:3]) < 0.35
        is_dark_stroke = stroke is not None and len(stroke) >= 3 and max(stroke[:3]) < 0.35
        if (0.8 <= r.width <= 3.8 and is_dark_fill) or (
            r.width <= 1.2 and (d.get("width") or 0) >= 1.0 and is_dark_stroke
        ):
            markers.append({"rect": r, "kind": "Modifié (barre)"})

    return markers


def get_table_grid(page):
    h_ys, v_xs = [], []
    for d in page.get_drawings():
        r = d["rect"]
        if r.height <= 1.6 and r.width >= 90 and 45 < r.y0 < page.rect.height - 35:
            h_ys.append(round((r.y0 + r.y1) / 2, 1))
        elif r.width <= 1.3 and r.height >= 12 and r.x0 > 68:
            v_xs.append(round((r.x0 + r.x1) / 2, 1))

    def cluster(vals, tol=3.0):
        out = []
        for v in sorted(vals):
            if not out or abs(v - out[-1]) > tol:
                out.append(v)
        return out

    return cluster(h_ys), cluster(v_xs)


def extract_table_blocks(page, markers, h_rules, v_rules, title_ctx: str = ""):
    spans = []
    for b in page.get_text("dict", sort=True)["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            txt = clean_str("".join(s["text"] for s in line["spans"])).strip()
            if txt and txt not in {"←", "→"} and 45 < line["bbox"][1] < page.rect.height - 35:
                spans.append((pymupdf.Rect(line["bbox"]), txt))

    row_intervals = {}
    for m in markers:
        mr = m["rect"]
        above = [y for y in h_rules if y <= mr.y0 + 3.5]
        below = [y for y in h_rules if y >= mr.y1 - 3.5]
        if above and below and (below[0] - above[-1]) <= 260:
            ry0, ry1 = above[-1], below[0]
        else:
            ry0, ry1 = mr.y0 - 3, mr.y1 + 3
        row_intervals.setdefault((round(ry0, 1), round(ry1, 1)), set()).add(m["kind"])

    formatted_rows = []
    x_left = min(v_rules[0], 55.0) if v_rules else 55.0
    x_right = max(v_rules[-1], page.rect.width - 30) if v_rules else page.rect.width - 30

    for (ry0, ry1), kinds in sorted(row_intervals.items()):
        row_spans = [(r, t) for r, t in spans if r.y1 > ry0 + 1 and r.y0 < ry1 - 1]
        if not row_spans:
            if any("Suppression" in k for k in kinds):
                prev_cands = [(r.y1, t) for r, t in spans if r.y1 <= ry0 + 2 and (ry0 - r.y1) <= 28 and r.x0 < 220]
                next_cands = [(r.y0, t) for r, t in spans if r.y0 >= ry1 - 2 and (r.y0 - ry1) <= 28 and r.x0 < 220]
                prev_txt = max(prev_cands, key=lambda x: x[0])[1] if prev_cands else ""
                next_txt = min(next_cands, key=lambda x: x[0])[1] if next_cands else ""
                if prev_txt and next_txt:
                    row_text = f"[Ligne supprimée ← entre '{prev_txt}' et '{next_txt}']"
                elif next_txt:
                    row_text = f"[Ligne supprimée ← juste avant '{next_txt}']"
                elif prev_txt:
                    row_text = f"[Ligne supprimée ← juste après '{prev_txt}']"
                else:
                    row_text = "[Ligne supprimée ←]"
                nb_lines = 1
            else:
                continue
        elif len(v_rules) >= 2:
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

        box = pymupdf.Rect(min(x_left, 55.0), ry0, min(x_right + 10, page.rect.width - 15), ry1)
        formatted_rows.append({"ry0": ry0, "ry1": ry1, "kinds": kinds, "text": row_text, "nb_lines": nb_lines, "bbox": box})

    blocks = []
    for row in formatted_rows:
        if (
            blocks
            and row["nb_lines"] <= 2
            and blocks[-1]["last_nb_lines"] <= 2
            and row["kinds"] == blocks[-1]["kinds"]
            and (row["ry0"] - blocks[-1]["ry1"]) <= 6.0
            and len(blocks[-1]["rows"]) < 20
        ):
            blocks[-1]["rows"].append(row["text"])
            blocks[-1]["ry1"] = row["ry1"]
            blocks[-1]["bbox"].include_rect(row["bbox"])
        else:
            blocks.append({
                "rows": [row["text"]], "kinds": set(row["kinds"]),
                "ry1": row["ry1"], "last_nb_lines": row["nb_lines"], "bbox": pymupdf.Rect(row["bbox"]),
            })

    prefix = f"[{title_ctx}]\n" if title_ctx else ""
    return [
        {"motif": " + ".join(sorted(b["kinds"])), "texte": prefix + "\n".join(b["rows"]), "bbox": [round(x, 1) for x in b["bbox"]]}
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
        pad = 14.0 if ("←" in m["kind"] or "→" in m["kind"]) else 3.0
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
# CALCUL DES COMPTEURS & EXTRACTION COMPLÈTE
# =============================================================================

ENROUTE_CAT_ORDER = ["FIXs", "VOR / NDB", "Airways", "Zones P / R / D", "Espaces ATS", "Autres"]


def recompute_summaries(session: dict) -> dict:
    items = session["items"]
    meta = session["meta"]

    active_enroute = [it for it in items if not it["excluded"] and it["scope"] == "enroute"]
    active_airports = [it for it in items if not it["excluded"] and it["scope"] == "airport"]
    active_military = [it for it in items if not it["excluded"] and it["scope"] == "military"]
    checked_items = [it for it in items if not it["excluded"] and it.get("checked")]
    excluded_items = [it for it in items if it["excluded"]]

    ad_stats = defaultdict(lambda: {"new": 0, "mod": 0, "del": 0, "data": 0, "txt": 0})
    for it in active_airports:
        oaci = it["oaci"] or "N/A"
        if it["category"] == "Carte":
            if it["action"] == "Nouvelle":
                ad_stats[oaci]["new"] += 1
            elif it["action"] == "Supprimée (NIL)":
                ad_stats[oaci]["del"] += 1
            else:
                ad_stats[oaci]["mod"] += 1
        elif it["category"] == "Tableau DATA":
            ad_stats[oaci]["data"] += 1
        else:
            ad_stats[oaci]["txt"] += 1

    ad_summary = []
    for oaci in sorted(ad_stats):
        st = ad_stats[oaci]
        if st["new"] > 0 and st["del"] > 0:
            diag = "Refonte de procédures (créations + suppressions)"
        elif st["del"] > 0:
            diag = "Suppression(s) de carte(s)"
        elif st["new"] > 0:
            diag = "Nouvelle(s) carte(s)"
        elif st["mod"] > 0 or st["data"] > 0:
            diag = "Mise à jour cartes / DATA"
        else:
            diag = "Texte AD 2 uniquement"
        ad_summary.append({"oaci": oaci, "name": meta["oaci_names"].get(oaci, ""), **st, "diag": diag})

    enr_stats = {cat: {"total": 0, "important": 0} for cat in ENROUTE_CAT_ORDER}
    for it in active_enroute:
        cat = it["category"] if it["category"] in enr_stats else "Autres"
        enr_stats[cat]["total"] += 1
        if it["importance"] == "Important":
            enr_stats[cat]["important"] += 1
    enroute_summary = [{"category": cat, **enr_stats[cat]} for cat in ENROUTE_CAT_ORDER if enr_stats[cat]["total"] > 0]

    mil_oacis = {it["oaci"] for it in active_military if it["oaci"]}

    session["kpis"] = {
        "total_pages": session["total_pages"],
        "enroute_total": len(active_enroute),
        "enroute_important": sum(1 for it in active_enroute if it["importance"] == "Important"),
        "airports_total": len(active_airports),
        "airports_important": sum(1 for it in active_airports if it["importance"] == "Important"),
        "airports_count": len(ad_stats),
        "military_total": len(active_military),
        "military_airports_count": len(mil_oacis),
        "checked_total": len(checked_items),
        "excluded_total": len(excluded_items),
        "excluded_auto": sum(1 for it in excluded_items if it["exclude_source"] == "auto"),
        "excluded_manual": sum(1 for it in excluded_items if it["exclude_source"] == "manual"),
        "ai_failed": sum(1 for it in items if not it["excluded"] and it["scope"] != "military" and it["ai_status"] in ("pending", "failed")),
    }
    session["ad_summary"] = ad_summary
    session["enroute_summary"] = enroute_summary
    return session


def extract_airac_pdf(
    pdf_path: Path,
    session_id: str,
    on_progress: Callable[[int, str], None] | None = None,
    project_dir: Path | None = None,
) -> dict:
    def report(pct: int, msg: str):
        if on_progress:
            on_progress(pct, msg)

    base = project_dir or Path(__file__).parent
    mil_oaci = load_military_oaci(base)
    excluded_chapters = load_excluded_chapters(base)

    doc = pymupdf.open(pdf_path)
    total_pages = len(doc)
    mt_cache = {}
    report(5, f"Lecture du bulletin ({total_pages} pages)...")
    meta, bulletin = parse_bulletin(doc)

    inserted_text_refs = {}
    bulletin_charts_by_oaci = defaultdict(list)
    items = []
    uid_seq = 0

    def add_item(item: dict):
        nonlocal uid_seq
        uid_seq += 1
        item["uid"] = f"i{uid_seq}"
        item["checked"] = False
        if item["scope"] == "airport" and item.get("oaci") in mil_oaci:
            item["scope"] = "military"
            if item["ai_status"] == "pending":
                item["ai_status"] = "skipped"
        reason = get_auto_exclude_reason(
            ref=item["ref_aip"],
            scope=item["scope"],
            ad_name=item.get("ad_name", ""),
            note_chg=item.get("summary", "") if item["category"] == "Carte" else "",
            text_sample=item.get("extrait_brut", ""),
            is_pagination=item.get("is_pagination", False),
            excluded_chapters=excluded_chapters,
        )
        if reason:
            item["excluded"] = True
            item["exclude_source"] = "auto"
            item["exclude_reason"] = reason
            if item["ai_status"] == "pending":
                item["ai_status"] = "skipped"
        else:
            item["excluded"] = False
            item["exclude_source"] = None
            item["exclude_reason"] = ""
        items.append(item)

    # 1. Traitement du bulletin (suppressions NIL + index des pages/cartes)
    for e in bulletin:
        if e["ref"].startswith(("GEN 0.2", "GEN 0.4")):
            continue
        p_h = round(doc[min(e["page_bulletin"] - 1, total_pages - 1)].rect.height, 1)
        if e["statut"] == "SUPPRESSION_PAGE":
            if e["is_chart"] or e["ref"].startswith("AD 2"):
                short_name = re.sub(rf"^AD\s+2\s+{e['oaci']}\s*", "", e["ref"]) if e["oaci"] else e["ref"]
                nature, imp = classify_chart_change("Supprimée (NIL)", "", short_name)
                add_item({
                    "scope": "airport", "category": "Carte" if e["is_chart"] else "Texte AD 2",
                    "oaci": e["oaci"], "ad_name": meta["oaci_names"].get(e["oaci"], ""),
                    "chapitre": get_chapter(e["ref"]), "ref_aip": short_name or e["ref"],
                    "page_label": f"Bulletin p.{e['page_bulletin']}", "pdf_page_num": e["page_bulletin"], "page_h": p_h,
                    "action": "Supprimée (NIL)", "nature": nature, "importance": imp,
                    "summary": "Page / carte retirée de l'AIP (mention NIL au bulletin)",
                    "extrait_brut": f"Suppression définitive au bulletin : {e['ref']}",
                    "ai_status": "skipped", "is_pagination": False, "bbox": None,
                    "sort_key": [e["oaci"], 0, e["page_bulletin"]],
                })
            else:
                nature, imp = classify_text_section(e["ref"], has_markers=True, statut="SUPPRESSION_PAGE")
                cat = get_enroute_category(e["ref"])
                add_item({
                    "scope": "enroute", "category": cat, "oaci": "", "ad_name": "",
                    "chapitre": get_chapter(e["ref"]), "ref_aip": e["ref"],
                    "page_label": f"Bulletin p.{e['page_bulletin']}", "pdf_page_num": e["page_bulletin"], "page_h": p_h,
                    "action": "Supprimée (NIL)", "nature": nature,
                    "importance": "Important" if imp != "Routine" else "Routine",
                    "summary": f"Suppression définitive de la page {e['ref']} (NIL au bulletin).",
                    "extrait_brut": f"Page {e['ref']} retirée sans remplaçante.",
                    "ai_status": "skipped", "is_pagination": False, "bbox": None,
                    "sort_key": [ENROUTE_CAT_ORDER.index(cat), e["page_bulletin"], 0],
                })
        else:
            if e["is_chart"]:
                bulletin_charts_by_oaci[e["oaci"]].append({"ref": e["ref"], "statut": e["statut"], "used": False})
            else:
                inserted_text_refs[e["ref"]] = e["statut"]

    if meta["short_cycle"]:
        chg_re = re.compile(rf"AMDT\s+{re.escape(meta['short_cycle'])}\s*CHG\s*:\s*([^\n]+)", re.IGNORECASE)
        amdt_re = re.compile(rf"\bAMDT\s+{re.escape(meta['short_cycle'])}\b", re.IGNORECASE)
    else:
        chg_re = re.compile(r"AMDT\s+\d+/\d+\s*CHG\s*:\s*([^\n]+)", re.IGNORECASE)
        amdt_re = re.compile(r"\bAMDT\s+\d+/\d+\b", re.IGNORECASE)

    start_pno = meta["bulletin_end_page"]
    span_pages = max(1, total_pages - start_pno)

    # 2. Parcours des pages de contenu
    for pno in range(start_pno, total_pages):
        if (pno - start_pno) % 15 == 0:
            pct = 8 + int(32 * (pno - start_pno) / span_pages)
            report(pct, f"Analyse des pages du PDF ({pno + 1}/{total_pages})...")

        page = doc[pno]
        info = get_page_info(doc, page, mt_cache)
        full_txt = info["full_txt"]
        aip_ref = info["aip_ref"]
        oaci = info["oaci"]

        if not full_txt.strip() or aip_ref.startswith(("GEN 0.2", "GEN 0.4")):
            continue

        # Recherche exacte de la ligne "AMDT XX/YY CHG : ..." (avec sa bbox précise)
        m_chg = None
        chg_box = None
        for line_txt, line_bbox in info["bot_lines"]:
            m = chg_re.search(line_txt)
            if m:
                m_chg = m
                chg_box = line_bbox
                break
        if m_chg is None:
            m_chg = chg_re.search(full_txt)
            chg_box = [20.0, round(page.rect.height - 65, 1), round(min(page.rect.width - 20, 620.0), 1), round(page.rect.height - 10, 1)]

        has_current_tag = bool(meta["amdt_tag"] and info["page_tag"] == meta["amdt_tag"])
        has_current_amdt = bool(amdt_re.search(full_txt) or (meta["eff_date"] and meta["eff_date"] in full_txt))

        # --- CAS A : CARTE AVEC MENTION EXPLICITE "AMDT XX/YY CHG :" (civiles © SIA ET militaires © DIA) ---
        if m_chg and not info["is_ad2_text_page"]:
            note = clean_chg_note(m_chg.group(0))
            if oaci and (info["chart_ref"] or oaci in bulletin_charts_by_oaci or "AD 2" in full_txt):
                candidates = [c for c in bulletin_charts_by_oaci.get(oaci, []) if not c["used"]]
                matched = None
                if candidates:
                    ref_target = (info["chart_ref"] or full_txt).upper()
                    best_score, best_c = -1, None
                    for c in candidates:
                        if info["chart_ref"] and norm_ref(c["ref"]) == norm_ref(info["chart_ref"]):
                            best_c = c
                            break
                        toks = [t for t in c["ref"].split()[3:] if len(t) >= 2]
                        sc = sum(1 for t in toks if t in ref_target)
                        if sc > best_score:
                            best_score, best_c = sc, c
                    if best_c and (best_score > 0 or (info["chart_ref"] and norm_ref(best_c["ref"]) == norm_ref(info["chart_ref"]))):
                        matched = best_c
                        matched["used"] = True

                official_ref = info["chart_ref"] or (matched["ref"] if matched else f"AD 2 {oaci} CARTE")
                short_chart = re.sub(rf"^AD\s+2\s+{oaci}\s*", "", official_ref).strip() or official_ref
                statut_chart = matched["statut"] if matched else "MODIFICATION_PAGE"
                action = "Nouvelle" if (statut_chart == "NOUVELLE_PAGE" or re.search(r"1[èe]re\s+[ée]dition|1st\s+edition", note, re.I)) else "Modifiée"
                nature, imp = classify_chart_change(action, note, short_chart)

                add_item({
                    "scope": "airport", "category": "Carte", "oaci": oaci,
                    "ad_name": meta["oaci_names"].get(oaci, ""), "chapitre": f"AD 2 {oaci}",
                    "ref_aip": short_chart, "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1, "page_h": info["page_h"],
                    "action": action, "nature": nature, "importance": imp,
                    "summary": note, "extrait_brut": m_chg.group(0).strip(),
                    "ai_status": "skipped", "is_pagination": False, "bbox": chg_box,
                    "sort_key": [oaci, 1, pno + 1],
                })
            else:
                cat = get_enroute_category(aip_ref)
                nature, imp = classify_text_section(aip_ref, has_markers=True, statut="MODIFICATION_PAGE")
                add_item({
                    "scope": "enroute", "category": cat, "oaci": "", "ad_name": "",
                    "chapitre": get_chapter(aip_ref), "ref_aip": aip_ref or "CARTE ENR",
                    "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1, "page_h": info["page_h"],
                    "action": "Carte (CHG)", "nature": nature, "importance": imp,
                    "summary": note, "extrait_brut": m_chg.group(0).strip(),
                    "ai_status": "skipped", "is_pagination": False, "bbox": chg_box,
                    "sort_key": [ENROUTE_CAT_ORDER.index(cat), pno + 1, 0],
                })
            continue

        # --- CAS B : FEUILLE AD 2 DATA / CARTE SANS "CHG :" (ex: p.485 POINTS / REPERES avec flèches → / ←) ---
        if info["chart_ref"] and not info["is_ad2_text_page"] and oaci:
            if not (has_current_amdt or has_current_tag):
                continue
            markers = detect_markers(page) if not info["has_mt_fonts"] else []
            short_chart = re.sub(rf"^AD\s+2\s+{oaci}\s*", "", info["chart_ref"]).strip() or info["chart_ref"]

            if markers:
                h_rules, v_rules = get_table_grid(page)
                title_lines = [ln.strip() for ln in full_txt.splitlines()[:4] if ln.strip() and ln.strip() != "DATA"]
                title_ctx = f"{oaci} {short_chart} — {' / '.join(title_lines[:2])}"
                blocks = extract_table_blocks(page, markers, h_rules, v_rules, title_ctx=title_ctx) if len(h_rules) >= 2 else extract_prose_blocks(page, markers)
                for b_idx, b in enumerate(blocks):
                    add_item({
                        "scope": "airport", "category": "Tableau DATA", "oaci": oaci,
                        "ad_name": meta["oaci_names"].get(oaci, ""), "chapitre": f"AD 2 {oaci}",
                        "ref_aip": short_chart, "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1, "page_h": info["page_h"],
                        "action": b["motif"], "nature": "Tableau DATA / Repères", "importance": "Important",
                        "summary": "", "extrait_brut": b["texte"],
                        "ai_status": "pending", "is_pagination": False, "bbox": b["bbox"],
                        "sort_key": [oaci, 2, pno + 1, b_idx],
                    })
                continue

            new_cands = [c for c in bulletin_charts_by_oaci.get(oaci, []) if not c["used"] and c["statut"] == "NOUVELLE_PAGE"]
            matched_new = None
            ref_target = info["chart_ref"].upper()
            for c in new_cands:
                toks = [t for t in c["ref"].split()[3:] if len(t) >= 2]
                if toks and sum(1 for t in toks if t in ref_target) >= max(1, len(toks) // 2):
                    matched_new = c
                    break
            if matched_new:
                matched_new["used"] = True
                short_new = re.sub(rf"^AD\s+2\s+{oaci}\s*", "", matched_new["ref"]).strip() or matched_new["ref"]
                add_item({
                    "scope": "airport", "category": "Carte", "oaci": oaci,
                    "ad_name": meta["oaci_names"].get(oaci, ""), "chapitre": f"AD 2 {oaci}",
                    "ref_aip": short_new, "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1, "page_h": info["page_h"],
                    "action": "Nouvelle", "nature": "Nouvelle carte / procédure", "importance": "Important",
                    "summary": "Nouvelle carte ajoutée au bulletin (1ère édition / NIL)",
                    "extrait_brut": matched_new["ref"],
                    "ai_status": "skipped", "is_pagination": False, "bbox": None,
                    "sort_key": [oaci, 1, pno + 1],
                })
            continue

        # --- CAS C : PAGE TEXTE / TABLEAU (GEN, ENR, AD 1, AD 2 texte ex: p.353 LFKJ, AD 3) ---
        in_bulletin = aip_ref in inserted_text_refs
        if not in_bulletin and not has_current_tag:
            continue

        statut_page = inserted_text_refs.get(aip_ref, "MODIFICATION_PAGE")
        markers = detect_markers(page)
        is_airport_scope = bool(aip_ref.startswith("AD 2") or (info["is_ad2_text_page"] and oaci))
        scope = "airport" if is_airport_scope else "enroute"
        cat = "Texte AD 2" if is_airport_scope else get_enroute_category(aip_ref)
        ad_name = meta["oaci_names"].get(oaci, "") if is_airport_scope else ""

        if markers:
            h_rules, v_rules = get_table_grid(page)
            blocks = extract_table_blocks(page, markers, h_rules, v_rules) if len(h_rules) >= 2 else extract_prose_blocks(page, markers)
            nature, imp = classify_text_section(aip_ref, has_markers=True, statut=statut_page)

            for b_idx, b in enumerate(blocks):
                add_item({
                    "scope": scope, "category": cat, "oaci": oaci if is_airport_scope else "",
                    "ad_name": ad_name, "chapitre": get_chapter(aip_ref), "ref_aip": aip_ref,
                    "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1, "page_h": info["page_h"],
                    "action": b["motif"], "nature": nature, "importance": imp,
                    "summary": "", "extrait_brut": b["texte"],
                    "ai_status": "pending", "is_pagination": False, "bbox": b["bbox"],
                    "sort_key": [oaci, 3, pno + 1, b_idx] if is_airport_scope else [ENROUTE_CAT_ORDER.index(cat), pno + 1, b_idx],
                })
        else:
            extrait = " ".join(ln.strip() for ln in full_txt.splitlines() if ln.strip() and "~~~eaip" not in ln and "AIP FRANCE" not in ln)[:500]
            nature, imp = classify_text_section(aip_ref, has_markers=False, statut=statut_page)
            is_new = statut_page == "NOUVELLE_PAGE"
            add_item({
                "scope": scope, "category": cat, "oaci": oaci if is_airport_scope else "",
                "ad_name": ad_name, "chapitre": get_chapter(aip_ref), "ref_aip": aip_ref,
                "page_label": f"p.{pno + 1}", "pdf_page_num": pno + 1, "page_h": info["page_h"],
                "action": "Nouvelle page" if is_new else "Sans marqueur",
                "nature": nature, "importance": imp,
                "summary": "" if is_new else "Aucun marqueur détecté (réédition probable pour décalage de pagination).",
                "extrait_brut": extrait,
                "ai_status": "pending" if is_new else "skipped",
                "is_pagination": not is_new,
                "bbox": [25.0, 45.0, round(page.rect.width - 25, 1), round(page.rect.height - 35, 1)] if is_new else None,
                "sort_key": [oaci, 4, pno + 1, 0] if is_airport_scope else [ENROUTE_CAT_ORDER.index(cat), pno + 1, 0],
            })

    doc.close()
    scope_order = {"enroute": 0, "airport": 1, "military": 2}
    items.sort(key=lambda r: (scope_order.get(r["scope"], 9), r["sort_key"]))

    session = {
        "session_id": session_id,
        "filename": pdf_path.name,
        "pdf_path": str(pdf_path),
        "total_pages": total_pages,
        "meta": meta,
        "items": items,
    }
    recompute_summaries(session)
    report(
        42,
        f"Extraction terminée : {session['kpis']['enroute_total']} En-Route, "
        f"{session['kpis']['airports_total']} Civils, {session['kpis']['military_total']} Militaires "
        f"({session['kpis']['excluded_auto']} écartés par défaut).",
    )
    return session


# =============================================================================
# SYNTHÈSE IA GEMINI (CACHE + BASCULE AUTO SUR QUOTA 429 / 503 / 404)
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
    return hashlib.sha256(f"v2|{row['ref_aip']}|{row['action']}|{row['extrait_brut']}".encode("utf-8")).hexdigest()[:20]


def run_ai_enrichment(
    session: dict,
    project_dir: Path,
    on_progress: Callable[[int, str], None] | None = None,
    start_pct: int = 45,
) -> dict:
    def report(pct: int, msg: str):
        if on_progress:
            on_progress(pct, msg)

    targets = [r for r in session["items"] if not r["excluded"] and r["scope"] != "military" and r.get("ai_status") in ("pending", "failed")]
    if not targets:
        recompute_summaries(session)
        report(100, "Tous les blocs actifs sont déjà résumés.")
        return session

    api_key = read_gemini_api_key(project_dir)
    if not api_key:
        for r in targets:
            r["ai_status"] = "failed"
            r["summary"] = "[Clé API Gemini absente dans le fichier .env]"
        recompute_summaries(session)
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
            r["summary"] = c["synthese"]
            r["nature"] = c.get("nature") or r["nature"]
            if c.get("importance") in {"Important", "À vérifier", "Routine"}:
                r["importance"] = c["importance"]
            r["ai_status"] = "done"
        else:
            todo.append((ck, r))

    if not todo:
        recompute_summaries(session)
        report(100, "Tous les résumés ont été récupérés depuis le cache local.")
        return session

    client = genai.Client(api_key=api_key)
    models_queue = list_candidate_models(client)
    model_idx = 0
    total_batches = (len(todo) + BATCH_SIZE - 1) // BATCH_SIZE
    quota_exhausted = False

    for b_idx in range(total_batches):
        batch = todo[b_idx * BATCH_SIZE : (b_idx + 1) * BATCH_SIZE]

        if quota_exhausted:
            for _, r in batch:
                r["ai_status"] = "failed"
                r["summary"] = "[Quota gratuit Gemini atteint — relançable plus tard]"
            continue

        pct = start_pct + int((98 - start_pct) * b_idx / max(1, total_batches))
        report(pct, f"Synthèse IA Gemini : lot {b_idx + 1}/{total_batches} ({models_queue[min(model_idx, len(models_queue)-1)]})...")

        payload = [
            {
                "id": local_id, "reference_aip": r["ref_aip"], "oaci": r["oaci"],
                "categorie": r["category"], "marqueur": r["action"],
                "extrait": compact_extract(r["extrait_brut"]),
            }
            for local_id, (_, r) in enumerate(batch, start=1)
        ]
        prompt = (
            "Voici un lot de blocs modifiés extraits du PDF de l'amendement AIRAC. "
            "Produis un résumé opérationnel court pour chaque 'id' :\n"
            + json.dumps(payload, ensure_ascii=False, indent=2)
        )

        success = False
        transient_tries = 0
        rate_tries = 0
        local_model_idx = model_idx

        while local_model_idx < len(models_queue):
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
                items_res = json.loads(resp.text or "[]")
                by_id = {item["id"]: item for item in items_res if isinstance(item, dict) and "id" in item}

                for local_id, (ck, r) in enumerate(batch, start=1):
                    res = by_id.get(local_id)
                    if res and res.get("synthese", "").strip():
                        r["summary"] = res["synthese"].strip()
                        if res.get("nature", "").strip():
                            r["nature"] = res["nature"].strip()
                        if res.get("importance", "").strip() in {"Important", "À vérifier", "Routine"}:
                            r["importance"] = res["importance"].strip()
                        r["ai_status"] = "done"
                        cache[ck] = {"synthese": r["summary"], "nature": r["nature"], "importance": r["importance"]}
                    else:
                        r["ai_status"] = "failed"
                        if not r["summary"]:
                            r["summary"] = "[Échec partiel IA — clique sur 'Relancer l'IA']"

                cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
                success = True
                elapsed = time.time() - t0
                if b_idx + 1 < total_batches and elapsed < 4.5:
                    time.sleep(4.5 - elapsed)
                break

            except Exception as err:
                msg = str(err)
                low = msg.lower()
                if "404" in msg or "not_found" in low or "no longer available" in low:
                    local_model_idx += 1
                    model_idx = local_model_idx
                    continue
                elif "429" in msg or "resource_exhausted" in low or "quota" in low:
                    is_daily = "perday" in low or "daily" in low or "limit: 0" in low
                    if not is_daily and rate_tries == 0:
                        rate_tries += 1
                        report(pct, f"Limite par minute sur {current_model} — pause courte (10s)...")
                        time.sleep(10)
                        continue
                    local_model_idx += 1
                    model_idx = local_model_idx
                    rate_tries = 0
                    if local_model_idx < len(models_queue):
                        report(pct, f"Quota plein sur {current_model} — bascule vers {models_queue[local_model_idx]}...")
                        continue
                    quota_exhausted = True
                    report(pct, "Quota gratuit atteint sur tous les modèles Gemini — ouverture des résultats...")
                    break
                elif "503" in msg or "unavailable" in low or "overloaded" in low or "500" in msg:
                    transient_tries += 1
                    if transient_tries <= 2:
                        report(pct, f"Surcharge (503) sur {current_model} — réessai {transient_tries}/2 dans 5s...")
                        time.sleep(5)
                        continue
                    local_model_idx += 1
                    transient_tries = 0
                    if local_model_idx < len(models_queue):
                        report(pct, f"{current_model} surchargé — bascule vers {models_queue[local_model_idx]}...")
                        continue
                    break
                else:
                    report(pct, f"Erreur sur le lot {b_idx + 1} : {msg[:100]}")
                    break

        if not success:
            for _, r in batch:
                r["ai_status"] = "failed"
                r["summary"] = "[Quota / erreur IA — clique sur 'Relancer l'IA' plus tard]"

    recompute_summaries(session)
    failed_left = session["kpis"]["ai_failed"]
    report(100, f"Terminé ({failed_left} bloc(s) en échec IA relançables)." if failed_left else "Analyse et synthèse IA terminées !")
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