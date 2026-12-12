from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from pathlib import Path
import re
import sys
import pymupdf


# =============================================================================
# 1. UTILITAIRES & DÉTECTION DU FICHIER / CYCLE
# =============================================================================

def find_pdf() -> Path:
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    folder = Path(__file__).parent
    exclus = {"3_controle_visuel.pdf", "controle_pages_modifiees.pdf"}
    pdfs = [p for p in folder.glob("*.pdf") if p.name not in exclus]
    if not pdfs:
        sys.exit(f"Aucun PDF trouvé dans {folder}.")
    pdfs.sort(key=lambda p: p.stat().st_size, reverse=True)
    return pdfs[0]


def norm_ref(ref: str) -> str:
    """Normalise une référence AIP (ex: 'GEN  3.3 - 1' -> 'GEN 3.3-1')."""
    s = " ".join(ref.upper().split())
    return re.sub(r"\s*-\s*", "-", s)


def estimate_aurora_relevance(ref: str, kind: str) -> str:
    """Pré-classement indicatif pour Aurora (rien n'est supprimé du CSV)."""
    r = norm_ref(ref)
    # Sections purement administratives ou faune
    admin_prefixes = (
        "GEN 0.", "GEN 1.", "GEN 2.1", "GEN 2.3", "GEN 2.4", "GEN 3.1", "GEN 3.2", "GEN 4.",
        "ENR 1.9", "ENR 1.10", "ENR 1.11", "ENR 5.6",
        "AD 1.1", "AD 1.2", "AD 1.5",
    )
    if any(r.startswith(p) for p in admin_prefixes):
        return "FAIBLE (Admin/Autre)"
    if kind == "CARTE" or r.startswith(("AD 2", "ENR 2.", "ENR 3.", "ENR 4.", "ENR 5.1", "ENR 5.2", "ENR 5.3", "ENR 5.5", "GEN 3.3", "GEN 3.4")):
        return "HAUTE (ATC/Aurora)"
    return "MOYENNE (À vérifier)"


# =============================================================================
# 2. LECTURE DU BULLETIN (PAGES 1 À ~5)
# =============================================================================

IGNORE_BULLETIN_TEXT = (
    "BULLETIN DE MISE", "AIP AMENDMENT", "AIRAC FRANCE", "DATE DE MISE",
    "PAGE A INSERER", "PAGE A SUPPRIMER", "PAGE TO BE", "SERVICE DE L'INFORMATION",
    "CS 90048", "SIA-QUALITE", "SIA LA REFERENCE",
)


def parse_bulletin(doc):
    """Lit le bulletin en début de PDF et extrait le numéro de cycle + les pages touchées."""
    p1_text = doc[0].get_text("text")
    m_cycle = re.search(r"NR\s+(\d{1,2})\s*/\s*(\d{4})", p1_text)
    cycle_num = int(m_cycle.group(1)) if m_cycle else None
    cycle_year = int(m_cycle.group(2)) if m_cycle else None
    short_cycle = f"{cycle_num:02d}/{str(cycle_year)[-2:]}" if cycle_num else None
    amdt_tag = f"A-{cycle_year}-{cycle_num:02d}" if cycle_num else None

    entries = []
    for pno in range(min(15, len(doc))):
        page = doc[pno]
        # Dès qu'une référence AIP apparaît dans l'en-tête haut (y < 45), le bulletin est fini
        top_band = page.get_text("text", clip=pymupdf.Rect(0, 0, page.rect.width, 45))
        if pno > 0 and re.search(r"\b(GEN|ENR|AD)\s+\d", top_band):
            break

        # Repérer le bas de l'en-tête du tableau sur cette page
        header_y = 0
        raw_lines = []
        for b in page.get_text("dict", sort=True)["blocks"]:
            if b["type"] != 0:
                continue
            for line in b["lines"]:
                txt = "".join(s["text"] for s in line["spans"]).strip()
                if not txt:
                    continue
                x0, y0, x1, y1 = line["bbox"]
                up = txt.upper()
                if "PAGE TO BE" in up or "PAGE A INSERER" in up:
                    header_y = max(header_y, y1)
                    continue
                if y0 > 780 or any(tok in up for tok in IGNORE_BULLETIN_TEXT):
                    continue
                raw_lines.append((y0, x0, txt))

        # Regrouper les éléments situés sur la même ligne horizontale (tolérance 4 pt)
        raw_lines = [item for item in raw_lines if item[0] > header_y + 2]
        raw_lines.sort(key=lambda t: (t[0], t[1]))

        rows = []
        for y0, x0, txt in raw_lines:
            if not rows or abs(y0 - rows[-1]["y"]) > 4.5:
                rows.append({"y": y0, "ins_ref": [], "ins_date": [], "sup_ref": [], "sup_date": []})
            row = rows[-1]
            if x0 < 245:
                row["ins_ref"].append(txt)
            elif x0 < 310:
                row["ins_date"].append(txt)
            elif x0 < 505:
                row["sup_ref"].append(txt)
            else:
                row["sup_date"].append(txt)

        for r in rows:
            ins_ref = " ".join(r["ins_ref"]).strip()
            ins_date = " ".join(r["ins_date"]).strip()
            sup_ref = " ".join(r["sup_ref"]).strip()
            sup_date = " ".join(r["sup_date"]).strip()

            # Ignorer les titres de parties seuls ("GEN", "ENR", "AD")
            if ins_ref in {"GEN", "ENR", "AD"} and not ins_date and not sup_ref:
                continue

            # Gérer le retour à la ligne éventuel d'un titre long de carte
            if entries and not ins_date and not sup_date:
                if ins_ref and not re.match(r"^(GEN|ENR|AD|NIL)\b", ins_ref):
                    entries[-1]["page_inserer"] = f"{entries[-1]['page_inserer']} {ins_ref}".strip()
                if sup_ref and not re.match(r"^(GEN|ENR|AD|NIL)\b", sup_ref):
                    entries[-1]["page_supprimer"] = f"{entries[-1]['page_supprimer']} {sup_ref}".strip()
                continue

            if not ins_ref and not sup_ref:
                continue

            if ins_ref.upper() == "NIL":
                statut = "SUPPRESSION_PAGE"
            elif sup_ref.upper() == "NIL":
                statut = "NOUVELLE_PAGE"
            else:
                statut = "MODIFICATION_PAGE"

            entries.append({
                "page_bulletin": pno + 1,
                "statut": statut,
                "page_inserer": ins_ref,
                "date_inserer": ins_date,
                "page_supprimer": sup_ref,
                "date_supprimer": sup_date,
            })

    meta = {
        "cycle_num": cycle_num,
        "cycle_year": cycle_year,
        "short_cycle": short_cycle,   # ex: "13/26"
        "amdt_tag": amdt_tag,         # ex: "A-2026-13"
        "bulletin_end_page": max((e["page_bulletin"] for e in entries), default=5),
    }
    return meta, entries


# =============================================================================
# 3. IDENTIFICATION DES PAGES & EXTRACTION DES MODIFICATIONS
# =============================================================================

AIP_REF_RE = re.compile(
    r"\b((?:GEN|ENR)\s+\d+\.\d+\s*-\s*\d+|AD\s+\d+(?:\.\d+)?(?:\s*-\s*\d+|\s+LF[A-Z]{2}[^\n]*))"
)


def get_page_info(page):
    """Extrait la référence AIP de la page, son code OACI éventuel et sa balise d'amendement."""
    rect = page.rect
    top_txt = page.get_text("text", clip=pymupdf.Rect(0, 0, rect.width, 50))
    bot_txt = page.get_text("text", clip=pymupdf.Rect(0, rect.height - 55, rect.width, rect.height))
    full_txt = page.get_text("text")

    aip_ref = ""
    for zone in (top_txt, bot_txt):
        m = AIP_REF_RE.search(zone)
        if m:
            aip_ref = norm_ref(m.group(1))
            break

    # Code OACI : priorité absolue à "AD 2 LFxx", sinon le code LFxx le plus fréquent
    m_ad2 = re.search(r"\bAD\s*2\s*(LF[A-Z]{2})\b", f"{aip_ref} {top_txt} {bot_txt} {full_txt}")
    if m_ad2:
        oaci = m_ad2.group(1)
    else:
        all_oaci = re.findall(r"\b(LF[A-Z]{2})\b", full_txt)
        oaci = Counter(all_oaci).most_common(1)[0][0] if all_oaci else ""

    m_tag = re.search(r"~~~eaip-amdt~~~(A-\d{4}-\d{2})", full_txt)
    page_tag = m_tag.group(1) if m_tag else ""

    return aip_ref, oaci, page_tag, full_txt


def detect_markers(page):
    """Détecte les barres verticales de changement (w≈1.4pt) et les flèches (←/→)."""
    markers = []
    pw, ph = page.rect.width, page.rect.height

    # 1. Flèches typographiques (← ou →)
    for b in page.get_text("dict")["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            for s in line["spans"]:
                txt = s["text"]
                if "←" in txt or "→" in txt or (
                    "Symbol" in s["font"] and any(ord(c) in (0x2190, 0x2192, 0xF0AC, 0xF0AE) for c in txt)
                ):
                    markers.append({"rect": pymupdf.Rect(s["bbox"]), "kind": "flèche"})

    # 2. Barres verticales fines dans les zones de marge (épaisseur ~1.4 pt vs 0.2 pt pour les tableaux)
    for d in page.get_drawings():
        r = d["rect"]
        in_margin = (r.x0 <= 65) or (290 <= r.x0 <= 322) or (r.x0 >= pw - 65)
        if not in_margin or r.height < 4.0 or r.height > ph * 0.90:
            continue

        fill = d.get("fill")
        stroke = d.get("color")
        is_dark_fill = fill is not None and len(fill) >= 3 and max(fill[:3]) < 0.35
        is_dark_stroke = stroke is not None and len(stroke) >= 3 and max(stroke[:3]) < 0.35

        if (0.8 <= r.width <= 3.8 and is_dark_fill) or (
            r.width <= 1.2 and (d.get("width") or 0) >= 1.0 and is_dark_stroke
        ):
            markers.append({"rect": r, "kind": "barre"})

    return markers


def get_table_grid(page):
    """Récupère les lignes horizontales et verticales d'un tableau éventuel."""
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
    """Extrait proprement les lignes de tableau touchées (sans mélanger les colonnes)."""
    spans = []
    for b in page.get_text("dict", sort=True)["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            txt = "".join(s["text"] for s in line["spans"]).strip()
            if txt and 45 < line["bbox"][1] < page.rect.height - 35:
                spans.append((pymupdf.Rect(line["bbox"]), txt))

    # Associer chaque marqueur à sa ligne de tableau [row_y0 .. row_y1]
    row_intervals = {}
    for m in markers:
        mr = m["rect"]
        myc = (mr.y0 + mr.y1) / 2
        above = [y for y in h_rules if y <= mr.y0 + 3.0]
        below = [y for y in h_rules if y >= mr.y1 - 3.0]
        if above and below and (below[0] - above[-1]) <= 260:
            ry0, ry1 = above[-1], below[0]
        else:
            ry0, ry1 = mr.y0 - 3, mr.y1 + 3
        key = (round(ry0, 1), round(ry1, 1))
        if key not in row_intervals:
            row_intervals[key] = set()
        row_intervals[key].add(m["kind"])

    # Formater chaque ligne de tableau cellule par cellule grâce aux colonnes v_rules
    formatted_rows = []
    for (ry0, ry1), kinds in sorted(row_intervals.items()):
        row_spans = [(r, t) for r, t in spans if r.y1 > ry0 + 1 and r.y0 < ry1 - 1 and t not in {"←", "→"}]
        if not row_spans:
            continue

        if len(v_rules) >= 2:
            cols = defaultdict(list)
            for r, t in row_spans:
                cx = (r.x0 + r.x1) / 2
                col_idx = bisect_right(v_rules, cx)
                cols[col_idx].append((r.y0, r.x0, t))
            cells = []
            for idx in sorted(cols):
                cell_txt = " ".join(t for _, _, t in sorted(cols[idx]))
                if cell_txt:
                    cells.append(cell_txt)
            row_text = " | ".join(cells)
            nb_lines = max(len(v) for v in cols.values())
        else:
            row_spans.sort(key=lambda x: (round(x[0].y0 / 3), x[0].x0))
            row_text = " ".join(t for _, t in row_spans)
            nb_lines = len(row_spans)

        box = pymupdf.Rect(55, ry0, page.rect.width - 30, ry1)
        formatted_rows.append({
            "ry0": ry0, "ry1": ry1, "kinds": kinds,
            "text": row_text, "nb_lines": nb_lines, "bbox": box,
        })

    # Regrouper les petites lignes consécutives d'un même tableau (ex: liste EMAAE),
    # mais garder séparées les grosses entrées détaillées (ex: SIV NICE partie 1, 2, 3)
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
                "rows": [row["text"]],
                "kinds": set(row["kinds"]),
                "ry1": row["ry1"],
                "last_nb_lines": row["nb_lines"],
                "bbox": pymupdf.Rect(row["bbox"]),
            })

    return [
        {"motif": "+".join(sorted(b["kinds"])), "texte": "\n".join(b["rows"]), "bbox": b["bbox"]}
        for b in blocks
    ]


def extract_prose_blocks(page, markers):
    """Extrait les paragraphes modifiés sur une page texte à 2 colonnes (FR à gauche / EN à droite)."""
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
            txt = "".join(s["text"] for s in spans).strip()
            is_bold = any("Bold" in s["font"] or (s["flags"] & 16) for s in spans)
            lines.append({"bbox": pymupdf.Rect(line["bbox"]), "text": txt, "bold": is_bold})

    # Fusionner les marqueurs proches verticalement et du même côté de page
    bands = []
    for m in sorted(markers, key=lambda x: x["rect"].y0):
        mr = m["rect"]
        col_side = "FR" if mr.x0 < 290 else "EN"
        pad = 14.0 if m["kind"] == "flèche" else 3.0
        y0, y1 = mr.y0 - pad, mr.y1 + pad
        if bands and bands[-1]["side"] == col_side and y0 <= bands[-1]["y1"] + 8.0:
            bands[-1]["y1"] = max(bands[-1]["y1"], y1)
            bands[-1]["kinds"].add(m["kind"])
            bands[-1]["m_rect"].include_rect(mr)
        else:
            bands.append({"side": col_side, "y0": y0, "y1": y1, "kinds": {m["kind"]}, "m_rect": pymupdf.Rect(mr)})

    blocks = []
    for band in bands:
        col_lines = [
            ln for ln in lines
            if (ln["bbox"].x0 < 305 if band["side"] == "FR" else ln["bbox"].x0 >= 305)
        ]
        # Si la colonne FR est vide à cet endroit, rabattre sur toutes les colonnes
        hit_lines = [ln for ln in col_lines if ln["bbox"].y1 >= band["y0"] and ln["bbox"].y0 <= band["y1"]]
        if not hit_lines:
            hit_lines = [ln for ln in lines if ln["bbox"].y1 >= band["y0"] and ln["bbox"].y0 <= band["y1"]]

        # Trouver le titre en gras juste au-dessus pour le contexte (ex: "3.3.1 SERVICES COMPETENTS")
        headings = [ln["text"] for ln in col_lines if ln["bold"] and ln["bbox"].y1 <= band["y0"]]
        heading_ctx = f"[{headings[-1]}] " if headings else ""

        if hit_lines:
            box = pymupdf.Rect(hit_lines[0]["bbox"])
            for ln in hit_lines[1:]:
                box.include_rect(ln["bbox"])
            prefix = "[Suppression/Modif ←] " if "flèche" in band["kinds"] and "barre" not in band["kinds"] else ""
            body = " ".join(ln["text"] for ln in hit_lines)
        else:
            box = band["m_rect"]
            prefix = "[Ligne supprimée ←] "
            body = ""

        blocks.append({
            "motif": "+".join(sorted(band["kinds"])),
            "texte": f"{heading_ctx}{prefix}{body}".strip(),
            "bbox": box,
        })

    return blocks


# =============================================================================
# 4. PIPELINE PRINCIPAL & GÉNÉRATION DU PDF DE CONTRÔLE
# =============================================================================

def main():
    pdf_path = find_pdf()
    doc = pymupdf.open(pdf_path)
    out_dir = pdf_path.parent
    print(f"Analyse de : {pdf_path.name} ({len(doc)} pages)")

    # --- Étape A : Lecture du Bulletin ---
    meta, bulletin = parse_bulletin(doc)
    print(f"Cycle détecté : AIRAC {meta['short_cycle']} (balise {meta['amdt_tag']}) | Bulletin p.1-{meta['bulletin_end_page']}")

    bulletin_csv = out_dir / "1_bulletin.csv"
    with open(bulletin_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["page_bulletin", "statut", "page_inserer", "date_inserer", "page_supprimer", "date_supprimer"],
            delimiter=";",
        )
        w.writeheader()
        w.writerows(bulletin)

    # Indexer les pages attendues (hors GEN 0.2 et GEN 0.4)
    inserted_map = {}
    deleted_entries = []
    for e in bulletin:
        if e["statut"] == "SUPPRESSION_PAGE":
            deleted_entries.append(e)
        else:
            ref = norm_ref(e["page_inserer"])
            if not ref.startswith(("GEN 0.2", "GEN 0.4")):
                inserted_map[ref] = e["statut"]

    # --- Étape B : Parcours des pages de contenu ---
    modifs = []
    boxes_by_page = defaultdict(list)
    seen_bulletin_refs = set()

    # 1. Enregistrer d'abord les pages supprimées sans remplaçante (NIL)
    for e in deleted_entries:
        ref = norm_ref(e["page_supprimer"])
        modifs.append({
            "page_pdf": f"Bulletin p.{e['page_bulletin']}",
            "ref_aip": ref,
            "oaci": (re.search(r"\b(LF[A-Z]{2})\b", ref) or [None, ""])[1],
            "type_modif": "SUPPRESSION_PAGE",
            "pertinence_aurora": estimate_aurora_relevance(ref, "TEXTE"),
            "detail": f"Page supprimée définitivement (NIL) : {ref}",
        })

    # Expression régulière ciblée sur le cycle courant pour les cartes (évite un vieux CHG en verso)
    if meta["short_cycle"]:
        cy_re = re.escape(meta["short_cycle"])
        chg_re = re.compile(rf"AMDT\s+{cy_re}\s*CHG\s*:\s*(.+)", re.IGNORECASE)
    else:
        chg_re = re.compile(r"AMDT\s+\d+/\d+\s*CHG\s*:\s*(.+)", re.IGNORECASE)

    # 2. Parcourir toutes les pages après le bulletin
    for pno in range(meta["bulletin_end_page"], len(doc)):
        page = doc[pno]
        aip_ref, oaci, page_tag, full_txt = get_page_info(page)

        # Ignorer pages blanches et pages d'index GEN 0.2 / GEN 0.4
        if not full_txt.strip() or aip_ref.startswith(("GEN 0.2", "GEN 0.4")):
            continue

        # Cas 1 : Carte aéronautique avec mention "AMDT xx/yy CHG :"
        m_chg = chg_re.search(full_txt)
        if m_chg:
            # Essayer de rattacher à une entrée du bulletin
            for bref in inserted_map:
                if bref == aip_ref or (oaci and oaci in bref and aip_ref and aip_ref in bref):
                    seen_bulletin_refs.add(bref)
            title_lines = " | ".join(
                ln.strip() for ln in full_txt.splitlines()[:5]
                if ln.strip() and "~~~eaip" not in ln
            )
            modifs.append({
                "page_pdf": pno + 1,
                "ref_aip": aip_ref or f"CARTE {oaci}",
                "oaci": oaci,
                "type_modif": "CARTE (CHG)",
                "pertinence_aurora": "HAUTE (ATC/Aurora)",
                "detail": f"{m_chg.group(0).strip()}  [En-tête: {title_lines[:90]}]",
            })
            boxes_by_page[pno + 1].append(pymupdf.Rect(20, page.rect.height - 90, page.rect.width - 20, page.rect.height - 10))
            continue

        # Vérifier si la page fait bien partie de cet amendement (pas une page "en regard" inchangée)
        in_bulletin = aip_ref in inserted_map
        has_current_tag = bool(meta["amdt_tag"] and page_tag == meta["amdt_tag"])
        if not in_bulletin and not has_current_tag:
            continue

        if in_bulletin:
            seen_bulletin_refs.add(aip_ref)

        # Cas 2 : Page texte ou tableau -> détection des barres et flèches
        markers = detect_markers(page)
        if markers:
            h_rules, v_rules = get_table_grid(page)
            if len(h_rules) >= 2:
                blocks = extract_table_blocks(page, markers, h_rules, v_rules)
            else:
                blocks = extract_prose_blocks(page, markers)

            for b in blocks:
                modifs.append({
                    "page_pdf": pno + 1,
                    "ref_aip": aip_ref,
                    "oaci": oaci,
                    "type_modif": f"TEXTE/TABLEAU ({b['motif']})",
                    "pertinence_aurora": estimate_aurora_relevance(aip_ref, "TEXTE"),
                    "detail": b["texte"],
                })
                boxes_by_page[pno + 1].append(b["bbox"])
        else:
            # Filet de sécurité : la page est dans le bulletin mais sans barre/flèche (ex: nouvelle page)
            statut = inserted_map.get(aip_ref, "MODIFICATION_PAGE")
            extrait = " ".join(
                ln.strip() for ln in full_txt.splitlines()
                if ln.strip() and "~~~eaip" not in ln and "AIP FRANCE" not in ln
            )[:220]
            modifs.append({
                "page_pdf": pno + 1,
                "ref_aip": aip_ref,
                "oaci": oaci,
                "type_modif": f"{statut} (sans barre détectée - à vérifier)",
                "pertinence_aurora": estimate_aurora_relevance(aip_ref, "TEXTE"),
                "detail": extrait,
            })
            boxes_by_page[pno + 1].append(pymupdf.Rect(25, 45, page.rect.width - 25, page.rect.height - 35))

    # --- Étape C : Export CSV + PDF de contrôle visuel ---
    modifs_csv = out_dir / "2_modifs_extraites.csv"
    with open(modifs_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["page_pdf", "ref_aip", "oaci", "type_modif", "pertinence_aurora", "detail"],
            delimiter=";",
        )
        w.writeheader()
        w.writerows(modifs)

    ctrl_pdf = out_dir / "3_controle_visuel.pdf"
    out_doc = pymupdf.open()
    for pno in sorted(boxes_by_page):
        out_doc.insert_pdf(doc, from_page=pno - 1, to_page=pno - 1)
        pg = out_doc[-1]
        for box in boxes_by_page[pno]:
            pg.draw_rect(box, color=(0.9, 0.0, 0.6), width=1.3)
    if len(out_doc) > 0:
        out_doc.save(ctrl_pdf)

    # --- Résumé console ---
    nb_cartes = sum(1 for m in modifs if m["type_modif"].startswith("CARTE"))
    nb_suppr = sum(1 for m in modifs if m["type_modif"] == "SUPPRESSION_PAGE")
    nb_blocs = sum(1 for m in modifs if m["type_modif"].startswith("TEXTE/TABLEAU"))
    nb_verif = sum(1 for m in modifs if "sans barre" in m["type_modif"])

    print("\n" + "=" * 65)
    print(f"RÉSULTAT DE L'EXTRACTION ({len(modifs)} entrées au total)")
    print("=" * 65)
    print(f" - Pages supprimées (NIL)          : {nb_suppr}")
    print(f" - Cartes modifiées (CHG)          : {nb_cartes}")
    print(f" - Blocs texte/tableaux extraits   : {nb_blocs}")
    print(f" - Pages bulletin sans marqueur    : {nb_verif} (conservées par sécurité)")
    print(f" - Pages retenues dans le PDF ctrl : {len(boxes_by_page)} / {len(doc)}")
    print("-" * 65)
    print(f"Fichiers générés :\n  1. {bulletin_csv.name}\n  2. {modifs_csv.name}\n  3. {ctrl_pdf.name}")


if __name__ == "__main__":
    main()