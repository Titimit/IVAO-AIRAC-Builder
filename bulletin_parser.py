import re

import pymupdf

from volumes import (
    all_oaci_prefixes,
    detect_volume_id_from_text,
    oaci_prefix_pattern,
)


# =============================================================================
# EXPRESSIONS RÉGULIÈRES ET CONSTANTES
# =============================================================================

ILLEGAL_CTRL_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]"
)

EAIP_NOISE_RE = re.compile(
    r"~~~(?:LEFT|RIGHT|END)~~~"
)

DATE_RE = re.compile(
    r"^\d{1,2}\s+[A-Z]{3,4}\s+\d{4}$",
    re.IGNORECASE,
)

PD_RE = re.compile(
    r"^P\.?\s*D\.?$",
    re.IGNORECASE,
)

STANDARD_PAGE_REF_RE = re.compile(
    r"^(?:"
    r"(?:GEN|ENR)\s+\d+(?:\.\d+)?-\d+"
    r"|AD\s+\d+(?:\.\d+)?-\d+"
    r"|AD\s+2\s+[A-Z]{4}(?:\.\d+)?-\d+"
    r")$",
    re.IGNORECASE,
)

AD2_CHART_REF_RE = re.compile(
    r"^AD\s+2\s+([A-Z]{4})\s+\S+",
    re.IGNORECASE,
)

CHART_CONTINUATION_RE = re.compile(
    r"\b(?:"
    r"RWY\d*|ALL|RNAV|RNP|ILS|LOC|VOR|NDB|DME|"
    r"TACAN|CONV|GNSS|FNA|INA|VPT|MVL|IAC|SID|"
    r"STAR|ADC|APDC|GMC|DATA|COM|PATC|VAC|AOC|"
    r"ARR|DEP|INSTR|HLDG"
    r")\b",
    re.IGNORECASE,
)

BULLETIN_HEADER_TOKENS = (
    "PAGE A INSERER",
    "PAGE À INSÉRER",
    "PAGE TO BE INSERTED",
    "PAGE A SUPPRIMER",
    "PAGE À SUPPRIMER",
    "PAGE TO BE REMOVED",
)

IGNORED_TEXT_TOKENS = (
    "BULLETIN DE MISE",
    "AIP AMENDMENT",
    "AIRAC FRANCE",
    "AIP FRANCE",
    "AIRAC PAC-N",
    "AIRAC PAC-P",
    "AIP PAC N",
    "AIP PAC P",
    "AIRAC CAR SAM NAM",
    "AIP CAR SAM NAM",
    "AIRAC RUN",
    "AIP RUN",
    "DATE DE MISE EN VIGUEUR",
    "IMPLEMENTATION DATE",
    "PAGE A INSERER",
    "PAGE À INSÉRER",
    "PAGE TO BE INSERTED",
    "PAGE A SUPPRIMER",
    "PAGE À SUPPRIMER",
    "PAGE TO BE REMOVED",
    "SERVICE DE L'INFORMATION",
    "SIA LA REFERENCE",
    "SIA-QUALITE",
    "CS 90048",
)


# =============================================================================
# NETTOYAGE ET VALIDATION
# =============================================================================

def clean_text(value: str) -> str:
    """
    Nettoie les caractères PDF invisibles et normalise les espaces.
    """
    value = ILLEGAL_CTRL_RE.sub(
        " ",
        value or "",
    )

    value = EAIP_NOISE_RE.sub(
        "",
        value,
    )

    return " ".join(
        value.split()
    ).strip()


def normalize_reference(value: str) -> str:
    """
    Normalise une référence AIP.
    """
    value = clean_text(value).upper()

    return re.sub(
        r"\s*-\s*",
        "-",
        value,
    )


def normalize_date(value: str) -> str:
    """
    Normalise une date ou la mention P.D.
    """
    value = clean_text(value).upper()

    if PD_RE.fullmatch(value):
        return "P.D."

    return value


def is_date_value(value: str) -> bool:
    """
    Vérifie si la valeur correspond à une date ou à P.D.
    """
    value = normalize_date(value)

    return bool(
        value == "P.D."
        or DATE_RE.fullmatch(value)
    )


def is_reference_value(value: str) -> bool:
    """
    Vérifie qu'une valeur est une vraie référence du bulletin.

    P.D. et les dates ne sont jamais acceptés comme références.
    """
    value = normalize_reference(value)

    if not value:
        return False

    if value == "NIL":
        return True

    if is_date_value(value):
        return False

    if STANDARD_PAGE_REF_RE.fullmatch(value):
        return True

    # Cartes et feuilles DATA :
    # AD 2 LFMP SID RWY15 RNAV
    # AD 2 LFMP DATA 01
    return bool(
        AD2_CHART_REF_RE.match(value)
    )


def get_oaci(
    reference: str,
    oaci_prefixes: list[str] | None = None,
) -> str:
    """
    Extrait le code OACI d'une référence.

    Priorité à la position ancrée « AD 2 <CODE> » (tous volumes : NWxx, TFxx,
    FMxx…), puis à un code nu commençant par un préfixe OACI connu du
    registre des volumes.
    """
    normalized = normalize_reference(reference)

    match = re.search(
        r"\bAD\s*-?\s*2\s*\.?\s*([A-Z]{4})\b",
        normalized,
    )

    if match:
        return match.group(1)

    prefixes = oaci_prefixes or all_oaci_prefixes()
    match = re.search(
        r"\b(" + oaci_prefix_pattern(prefixes) + r"[A-Z]{2})\b",
        normalized,
    )

    return match.group(1) if match else ""


def is_chart_reference(reference: str) -> bool:
    """
    Distingue une carte AD 2 d'une page texte numérotée.
    """
    reference = normalize_reference(reference)

    if not re.match(
        r"^AD\s+2\s+[A-Z]{4}\s+",
        reference,
    ):
        return False

    if re.match(
        r"^AD\s+2\s+[A-Z]{4}(?:\.\d+)?-\d+$",
        reference,
    ):
        return False

    return True


def is_header_or_footer_text(value: str) -> bool:
    """
    Vérifie si un texte fait partie des titres ou pieds de page.
    """
    upper_value = clean_text(value).upper()

    return any(
        token in upper_value
        for token in IGNORED_TEXT_TOKENS
    )


# =============================================================================
# MÉTADONNÉES DU CYCLE
# =============================================================================

def get_cycle_metadata(doc, volumes=None) -> dict:
    """
    Lit le numéro du cycle et sa date d'entrée en vigueur.

    Les bulletins outre-mer écrivent tantôt « NR 11/2026 », tantôt
    « NR 13/26 » (année sur deux chiffres) : les deux formes sont acceptées.
    """
    first_page_text = clean_text(
        doc[0].get_text("text")
    )

    cycle_match = re.search(
        r"(?:NR|BMJ)\s+(\d{1,2})\s*/\s*(\d{2}|\d{4})\b",
        first_page_text,
        re.IGNORECASE,
    )

    cycle_number = (
        int(cycle_match.group(1))
        if cycle_match
        else 0
    )

    cycle_year = 0
    if cycle_match:
        year_text = cycle_match.group(2)
        cycle_year = (
            2000 + int(year_text)
            if len(year_text) == 2
            else int(year_text)
        )

    # Volume détecté d'après les libellés du titre (« AIP PAC N », …) et
    # bulletin explicitement vide (« IL N'Y A PAS DE MISE A JOUR … »), cas
    # fréquent et normal outre-mer.
    upper_first_page = first_page_text.upper()
    empty_bulletin = bool(
        re.search(
            r"IL\s+N[\u2019']Y\s+A\s+PAS\s+DE\s+MISE\s+A\s+JOUR",
            upper_first_page,
        )
        or re.search(
            r"THERE\s+IS\s+NO\b.*\bAMENDMENT\s+IN\s+THIS\s+UPDATING\s+BULLETIN",
            upper_first_page,
        )
    )

    effective_match = re.search(
        r"(?:IMPLEMENTATION DATE|MISE EN VIGUEUR)"
        r"\s*[:/]?\s*"
        r"(\d{1,2}\s+[A-Z]{3,4}\s+\d{4})",
        first_page_text,
        re.IGNORECASE,
    )

    effective_date = (
        effective_match.group(1).upper()
        if effective_match
        else ""
    )

    return {
        "cycle_num": cycle_number,
        "cycle_year": cycle_year,
        "full_cycle": (
            f"{cycle_number:02d}/{cycle_year}"
            if cycle_number and cycle_year
            else "INCONNU"
        ),
        "short_cycle": (
            f"{cycle_number:02d}/{str(cycle_year)[-2:]}"
            if cycle_number and cycle_year
            else ""
        ),
        "eff_date": effective_date,
        "amdt_tag": (
            f"A-{cycle_year}-{cycle_number:02d}"
            if cycle_number and cycle_year
            else ""
        ),
        "volume_id_detected": detect_volume_id_from_text(
            first_page_text,
            volumes,
        ),
        "empty_bulletin": empty_bulletin,
    }


# =============================================================================
# EXTRACTION DES CELLULES DU BULLETIN
# =============================================================================

def page_has_bulletin_header(page) -> bool:
    """
    Vérifie que la page contient l'en-tête du tableau du bulletin.
    """
    text = clean_text(
        page.get_text(
            "text",
            clip=pymupdf.Rect(
                0,
                0,
                page.rect.width,
                min(280, page.rect.height),
            ),
        )
    ).upper()

    return any(
        token in text
        for token in BULLETIN_HEADER_TOKENS
    )


def get_page_cells(page) -> list[dict]:
    """
    Extrait les lignes textuelles avec leurs coordonnées.
    """
    cells = []

    page_dict = page.get_text(
        "dict",
        sort=True,
    )

    for block in page_dict["blocks"]:
        if block["type"] != 0:
            continue

        for line in block["lines"]:
            text = clean_text(
                "".join(
                    span["text"]
                    for span in line["spans"]
                )
            )

            if not text:
                continue

            x0, y0, x1, y1 = line["bbox"]

            # Ignore le pied de page institutionnel.
            if y0 >= page.rect.height - 48:
                continue

            cells.append(
                {
                    "text": text,
                    "x0": float(x0),
                    "y0": float(y0),
                    "x1": float(x1),
                    "y1": float(y1),
                }
            )

    return cells


def group_cells_by_row(
    cells: list[dict],
    tolerance: float = 4.5,
) -> list[list[dict]]:
    """
    Regroupe les cellules situées sur la même ligne horizontale.
    """
    rows = []

    for cell in sorted(
        cells,
        key=lambda item: (
            item["y0"],
            item["x0"],
        ),
    ):
        if (
            not rows
            or abs(
                cell["y0"]
                - rows[-1][0]["y0"]
            ) > tolerance
        ):
            rows.append([cell])
        else:
            rows[-1].append(cell)

    return rows


def get_row_bbox(
    page,
    cells: list[dict],
) -> list[float]:
    """
    Retourne une zone couvrant toute la ligne du tableau.
    """
    y0 = min(
        cell["y0"]
        for cell in cells
    )

    y1 = max(
        cell["y1"]
        for cell in cells
    )

    return [
        45.0,
        round(max(0, y0 - 2), 1),
        round(page.rect.width - 45, 1),
        round(
            min(page.rect.height, y1 + 2),
            1,
        ),
    ]


# =============================================================================
# CONTINUATIONS DE RÉFÉRENCES DE CARTES
# =============================================================================

def append_continuation(
    entry: dict,
    side: str,
    text: str,
    bbox: list[float],
    oaci_prefixes: list[str] | None = None,
):
    """
    Ajoute une ligne de continuation à une référence de carte.
    """
    key = (
        "page_inserer"
        if side == "insert"
        else "page_supprimer"
    )

    current_value = entry.get(key, "")

    if current_value and current_value != "NIL":
        entry[key] = normalize_reference(
            f"{current_value} {text}"
        )

    elif not current_value:
        entry[key] = normalize_reference(text)

    entry["bbox"][1] = min(
        entry["bbox"][1],
        bbox[1],
    )

    entry["bbox"][3] = max(
        entry["bbox"][3],
        bbox[3],
    )

    if entry["statut"] == "SUPPRESSION_PAGE":
        entry["ref"] = entry["page_supprimer"]
    else:
        entry["ref"] = entry["page_inserer"]

    entry["oaci"] = get_oaci(
        entry["ref"],
        oaci_prefixes,
    )

    entry["is_chart"] = is_chart_reference(
        entry["ref"]
    )


# =============================================================================
# PARSEUR PRINCIPAL DU BULLETIN
# =============================================================================

def parse_bulletin(
    doc,
    oaci_prefixes: list[str] | None = None,
    volumes=None,
) -> tuple[dict, list[dict]]:
    """
    Extrait toutes les lignes valides du bulletin.

    Les lignes restent détaillées pour l'analyse interne du moteur.
    """
    metadata = get_cycle_metadata(doc, volumes)

    entries = []
    oaci_names = {}

    pending_airport_name = ""
    bulletin_end_page = 0

    technical_seen = set()

    for page_index in range(
        min(25, len(doc))
    ):
        page = doc[page_index]
        full_text = page.get_text("text")

        has_header = page_has_bulletin_header(
            page
        )

        # Une page eAIP normale signale la fin du bulletin.
        if (
            page_index > 0
            and "~~~eaip-amdt~~~" in full_text
            and not has_header
        ):
            break

        cells = get_page_cells(page)

        if not cells:
            continue

        rows = group_cells_by_row(cells)

        entries_before_page = len(entries)
        page_midpoint = page.rect.width / 2

        for row_cells in rows:
            row_cells.sort(
                key=lambda item: item["x0"]
            )

            row_texts = [
                cell["text"]
                for cell in row_cells
            ]

            if all(
                is_header_or_footer_text(text)
                for text in row_texts
            ):
                continue

            insert_ref = ""
            insert_date = ""
            remove_ref = ""
            remove_date = ""

            semantic_cells = []

            for cell in row_cells:
                raw_value = clean_text(
                    cell["text"]
                )

                reference_value = normalize_reference(
                    raw_value
                )

                side = (
                    "insert"
                    if cell["x0"] < page_midpoint
                    else "remove"
                )

                if is_reference_value(
                    reference_value
                ):
                    if side == "insert":
                        insert_ref = reference_value
                    else:
                        remove_ref = reference_value

                    semantic_cells.append(cell)
                    continue

                if is_date_value(raw_value):
                    if side == "insert":
                        insert_date = normalize_date(
                            raw_value
                        )
                    else:
                        remove_date = normalize_date(
                            raw_value
                        )

                    semantic_cells.append(cell)

            # -------------------------------------------------------------
            # Ligne principale du bulletin
            # -------------------------------------------------------------

            if insert_ref or remove_ref:
                if (
                    insert_ref == "NIL"
                    and not remove_ref
                ):
                    continue

                if (
                    remove_ref == "NIL"
                    and not insert_ref
                ):
                    continue

                if insert_ref == "NIL":
                    status = "SUPPRESSION_PAGE"
                    main_reference = remove_ref

                elif remove_ref == "NIL":
                    status = "NOUVELLE_PAGE"
                    main_reference = insert_ref

                else:
                    status = "MODIFICATION_PAGE"
                    main_reference = (
                        insert_ref
                        or remove_ref
                    )

                # P.D. ou une date ne peut jamais devenir une référence.
                if (
                    not main_reference
                    or main_reference == "NIL"
                    or is_date_value(main_reference)
                ):
                    continue

                bbox = get_row_bbox(
                    page,
                    semantic_cells or row_cells,
                )

                oaci = get_oaci(
                    main_reference,
                    oaci_prefixes,
                )

                entry = {
                    "page_bulletin": page_index + 1,
                    "statut": status,
                    "ref": normalize_reference(
                        main_reference
                    ),
                    "oaci": oaci,
                    "is_chart": is_chart_reference(
                        main_reference
                    ),
                    "page_inserer": normalize_reference(
                        insert_ref
                    ),
                    "date_inserer": normalize_date(
                        insert_date
                    ),
                    "page_supprimer": normalize_reference(
                        remove_ref
                    ),
                    "date_supprimer": normalize_date(
                        remove_date
                    ),
                    "bbox": bbox,
                    "row_y": bbox[1],
                    "airport_name": (
                        pending_airport_name
                        if oaci
                        else ""
                    ),
                }

                # Supprime uniquement les doublons techniques correspondant
                # exactement à la même ligne physique.
                technical_key = (
                    entry["page_bulletin"],
                    round(entry["row_y"], 1),
                    entry["page_inserer"],
                    entry["page_supprimer"],
                )

                if technical_key in technical_seen:
                    continue

                technical_seen.add(
                    technical_key
                )

                entries.append(entry)

                if (
                    oaci
                    and pending_airport_name
                    and oaci not in oaci_names
                ):
                    oaci_names[oaci] = (
                        pending_airport_name
                    )

                continue

            # -------------------------------------------------------------
            # Ligne sans référence principale :
            # nom d'aérodrome ou continuation de carte
            # -------------------------------------------------------------

            left_texts = []
            right_texts = []

            for cell in row_cells:
                value = clean_text(
                    cell["text"]
                )

                if (
                    not value
                    or is_header_or_footer_text(value)
                    or value.upper() == "DATE"
                    or is_date_value(value)
                ):
                    continue

                if cell["x0"] < page_midpoint:
                    left_texts.append(value)
                else:
                    right_texts.append(value)

            left_text = " ".join(
                left_texts
            ).strip()

            right_text = " ".join(
                right_texts
            ).strip()

            combined_text = " ".join(
                value
                for value in (
                    left_text,
                    right_text,
                )
                if value
            ).strip()

            if not combined_text:
                continue

            row_bbox = get_row_bbox(
                page,
                row_cells,
            )

            previous_entry = (
                entries[-1]
                if entries
                and entries[-1]["page_bulletin"]
                == page_index + 1
                else None
            )

            if previous_entry:
                continuation_found = False

                if (
                    left_text
                    and (
                        previous_entry["is_chart"]
                        or CHART_CONTINUATION_RE.search(
                            left_text
                        )
                    )
                ):
                    append_continuation(
                        previous_entry,
                        "insert",
                        left_text,
                        row_bbox,
                        oaci_prefixes,
                    )
                    continuation_found = True

                if (
                    right_text
                    and (
                        previous_entry["is_chart"]
                        or CHART_CONTINUATION_RE.search(
                            right_text
                        )
                    )
                ):
                    append_continuation(
                        previous_entry,
                        "remove",
                        right_text,
                        row_bbox,
                        oaci_prefixes,
                    )
                    continuation_found = True

                if continuation_found:
                    continue

            # Les titres GEN, ENR et AD ne sont pas des aérodromes.
            if re.match(
                r"^(GEN|ENR|AD)(?:\s|$)",
                combined_text,
                re.IGNORECASE,
            ):
                continue

            # Mémorisation d'un nom d'aérodrome pour les cartes suivantes.
            if (
                len(combined_text) >= 3
                and not CHART_CONTINUATION_RE.search(
                    combined_text
                )
            ):
                pending_airport_name = (
                    combined_text
                )

        if len(entries) > entries_before_page:
            bulletin_end_page = (
                page_index + 1
            )

    metadata["bulletin_end_page"] = (
        bulletin_end_page or 1
    )

    metadata["oaci_names"] = oaci_names

    return metadata, entries


# =============================================================================
# ÉVÉNEMENTS DÉTAILLÉS DU BULLETIN
# =============================================================================

def build_bulletin_events(
    entries: list[dict],
    military_oaci: set[str],
) -> list[dict]:
    """
    Transforme les lignes détaillées du bulletin en événements internes.
    """
    events = []

    for index, entry in enumerate(
        entries,
        start=1,
    ):
        status = entry["statut"]

        if status == "SUPPRESSION_PAGE":
            status_label = "Suppression"
            primary_reference = entry[
                "page_supprimer"
            ]

        elif status == "NOUVELLE_PAGE":
            status_label = "Nouvelle"
            primary_reference = entry[
                "page_inserer"
            ]

        else:
            status_label = "Remplacement"
            primary_reference = (
                entry["page_inserer"]
                or entry["page_supprimer"]
            )

        oaci = entry.get("oaci", "")

        if oaci:
            scope = (
                "military"
                if oaci in military_oaci
                else "airport"
            )
        else:
            scope = "enroute"

        if scope == "military":
            scope_label = f"Militaire ({oaci})"

        elif scope == "airport":
            scope_label = (
                f"Aéroport civil ({oaci})"
            )

        else:
            scope_label = (
                "En-Route / National"
            )

        detail = {
            "SUPPRESSION_PAGE": (
                "Suppression sans remplaçante (NIL)"
            ),
            "NOUVELLE_PAGE": (
                "Nouvelle page ou carte (NIL)"
            ),
            "MODIFICATION_PAGE": (
                "Page ou carte remplacée"
            ),
        }.get(
            status,
            "Mouvement du bulletin",
        )

        events.append(
            {
                "uid": f"b{index}",
                "status": status,
                "status_label": status_label,
                "reference": primary_reference,
                "insert_ref": entry.get(
                    "page_inserer",
                    "",
                ),
                "insert_date": entry.get(
                    "date_inserer",
                    "",
                ),
                "remove_ref": entry.get(
                    "page_supprimer",
                    "",
                ),
                "remove_date": entry.get(
                    "date_supprimer",
                    "",
                ),
                "oaci": oaci,
                "airport_name": entry.get(
                    "airport_name",
                    "",
                ),
                "scope": scope,
                "scope_label": scope_label,
                "is_chart": entry.get(
                    "is_chart",
                    False,
                ),
                "bulletin_page": entry[
                    "page_bulletin"
                ],
                "page_label": (
                    f"Bulletin p."
                    f"{entry['page_bulletin']}"
                ),
                "pdf_page_num": entry[
                    "page_bulletin"
                ],
                "bbox": entry.get("bbox"),
                "detail": detail,
                "row_y": entry.get(
                    "row_y",
                    0,
                ),
            }
        )

    return events


# =============================================================================
# VUE SYNTHÉTIQUE : UNE LIGNE PAR PAGE DU BULLETIN
# =============================================================================

def build_bulletin_pages(
    entries: list[dict],
    doc,
    bulletin_end_page: int,
) -> list[dict]:
    """
    Construit la vue utilisée par l'interface :
    une seule entrée par page physique du bulletin.

    Les lignes détaillées restent disponibles dans `entries`.
    """
    entries_by_page = {}

    for entry in entries:
        page_number = entry.get(
            "page_bulletin"
        )

        if not page_number:
            continue

        entries_by_page.setdefault(
            page_number,
            [],
        ).append(entry)

    pages = []

    for page_number in range(
        1,
        bulletin_end_page + 1,
    ):
        page_entries = entries_by_page.get(
            page_number,
            [],
        )

        replacements = sum(
            entry.get("statut")
            == "MODIFICATION_PAGE"
            for entry in page_entries
        )

        new_pages = sum(
            entry.get("statut")
            == "NOUVELLE_PAGE"
            for entry in page_entries
        )

        deletions = sum(
            entry.get("statut")
            == "SUPPRESSION_PAGE"
            for entry in page_entries
        )

        references = []
        sections = set()

        for entry in page_entries:
            for reference in (
                entry.get(
                    "page_inserer",
                    "",
                ),
                entry.get(
                    "page_supprimer",
                    "",
                ),
            ):
                reference = normalize_reference(
                    reference
                )

                if (
                    not reference
                    or reference == "NIL"
                    or is_date_value(reference)
                ):
                    continue

                if reference not in references:
                    references.append(reference)

                if reference.startswith("GEN"):
                    sections.add("GEN")

                elif reference.startswith("ENR"):
                    sections.add("ENR")

                elif reference.startswith("AD 2"):
                    sections.add(
                        "AD 2 / Cartes"
                    )

                elif reference.startswith("AD"):
                    sections.add("AD")

        section_order = (
            "GEN",
            "ENR",
            "AD",
            "AD 2 / Cartes",
        )

        ordered_sections = [
            section
            for section in section_order
            if section in sections
        ]

        content_label = (
            " / ".join(ordered_sections)
            if ordered_sections
            else "Bulletin"
        )

        valid_boxes = [
            entry.get("bbox")
            for entry in page_entries
            if (
                entry.get("bbox")
                and len(entry["bbox"]) == 4
            )
        ]

        pdf_page = doc[
            min(
                page_number - 1,
                len(doc) - 1,
            )
        ]

        if valid_boxes:
            bbox = [
                min(
                    box[0]
                    for box in valid_boxes
                ),
                min(
                    box[1]
                    for box in valid_boxes
                ),
                max(
                    box[2]
                    for box in valid_boxes
                ),
                max(
                    box[3]
                    for box in valid_boxes
                ),
            ]

        else:
            bbox = [
                40.0,
                150.0,
                round(
                    pdf_page.rect.width - 40,
                    1,
                ),
                round(
                    pdf_page.rect.height - 45,
                    1,
                ),
            ]

        search_text = " ".join(
            [
                f"Bulletin p.{page_number}",
                content_label,
                *references,
            ]
        ).lower()

        pages.append(
            {
                "uid": f"bp{page_number}",
                "bulletin_page": page_number,
                "pdf_page_num": page_number,
                "page_label": (
                    f"Bulletin p.{page_number}"
                ),
                "page_h": round(
                    pdf_page.rect.height,
                    1,
                ),
                "total_entries": len(
                    page_entries
                ),
                "replacements": replacements,
                "new_pages": new_pages,
                "deletions": deletions,
                "content_label": content_label,
                "references": references,
                "search_text": search_text,
                "bbox": [
                    round(value, 1)
                    for value in bbox
                ],
            }
        )

    return pages